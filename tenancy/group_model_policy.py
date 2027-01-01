"""Group model authoring and deterministic subject resolution for ADR 0083."""
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from publication.models import AuthorityRecord
from publication.services import reserve_authority_change
from workspaces.errors import ProviderDenied

from .groups import administrator
from .capability_contract import Capability as C
from .model_selection import current_model_selection
from .models import (BotModelChoice, GroupModelPolicy, Membership, ModelEndpoint, ModelSelection,
                     Organization, Team)

from .removed_models import removed_key

# ADR 0200: a company without a selected model; never a model choice.
NO_COMPANY_MODEL = None


def current_group_model_policy(team):
    if not isinstance(team, Team):
        raise ValidationError("A group is required.")
    return team.model_policies.order_by("-revision").first()


def key_transport(key):
    """The model transport a group model key names: 'endpoint', or None for a
    removed built-in choice (ADR 0200) or an unknown key. The one mapping the
    editor and the selection answer share."""
    if type(key) is str and key.startswith("endpoint:"):
        return "endpoint"
    return None


def _endpoint_key(endpoint):
    return f"endpoint:{endpoint.pk}"


def model_choices(organization, *, ignore_security=False):
    """Current model identifiers available for group authoring."""
    if not isinstance(organization, Organization):
        raise ValidationError("A tenant is required.")
    from .model_access import allowed, current
    policy = None if ignore_security else current(organization)
    # ADR 0200: only the company's own registered endpoints; no built-in choice.
    choices = []
    newest = {}
    for endpoint in ModelEndpoint.objects.filter(organization=organization).select_related("key").order_by("label", "-revision"):
        newest.setdefault(endpoint.label, endpoint)
    from .model_endpoints import endpoint_lifecycles, recorded_digests, selectable
    newest_records = list(newest.values())
    digests = {} if ignore_security else recorded_digests(newest_records)
    lifecycles = endpoint_lifecycles(organization, newest_records)
    # `name` is the admin's display name alone, for places that show one model (the composer line).
    for endpoint in newest_records:
        if endpoint.removed or not (ignore_security or selectable(endpoint, policy=policy, digests=digests, lifecycles=lifecycles)[0]):
            continue
        lc = lifecycles.get(str(endpoint.pk)) or {}
        entry = {"key": _endpoint_key(endpoint), "label": f"{endpoint.name} · {endpoint.model}",
                 "name": endpoint.name, "registration_label": endpoint.label}
        if lc:
            entry["lifecycle"] = lc["lifecycle"]
            if lc["retires_on"]:
                entry["retires_on"] = lc["retires_on"]
            if lc["replacement"]:
                entry["replacement"] = lc["replacement"]
            if lc["replacement_label"]:
                entry["replacement_label"] = lc["replacement_label"]
        choices.append(entry)
    endpoints = {_endpoint_key(record): record for record in newest.values()}
    filtered = choices if ignore_security else [
        row for row in choices
        if allowed(organization, row['key'], policy=policy, endpoint=endpoints.get(row['key']))
    ]
    filtered.sort(key=lambda item: (item['name'].casefold(), item['label'].casefold(), item['key']))
    return filtered


def _checked_key(organization, key, available=None, *, carried=()):
    if not isinstance(key, str):
        raise ValidationError("Choose current company models.")
    available = available if available is not None else {choice["key"] for choice in model_choices(organization)}
    if key not in available and key not in carried:
        raise ValidationError("Choose current company models.")
    return key


def carried_group_model_keys(current):
    """Model keys already named by a group's current policy."""
    if current is None or not isinstance(current.allowed_models, list):
        return frozenset()
    return frozenset(current.allowed_models)


def describe_group_model_keys(organization, keys):
    """Describe non-current group model keys within ``organization`` (tenant-scoped)."""
    ordered = list(dict.fromkeys(key for key in keys if isinstance(key, str) and key))
    if not ordered:
        return {}
    uuids = []
    for key in ordered:
        if key.startswith("endpoint:"):
            try:
                uuids.append(UUID(key.removeprefix("endpoint:")))
            except ValueError:
                pass
    by_id, newest, lifecycles = {}, {}, {}
    if uuids:
        from .model_endpoints import endpoint_lifecycles, recorded_digests, selectable
        from .model_access import current as current_access
        policy = current_access(organization)
        for record in ModelEndpoint.objects.filter(organization=organization, pk__in=uuids).select_related("key"):
            by_id[f"endpoint:{record.pk}"] = record
        labels = {record.label for record in by_id.values()}
        if labels:
            for head in (ModelEndpoint.objects.filter(organization=organization, label__in=labels)
                         .order_by("label", "-revision")):
                newest.setdefault(head.label, head)
        digests = recorded_digests(list(by_id.values()))
        lifecycles = endpoint_lifecycles(organization, list(by_id.values()))
    from .removed_models import removed_label
    described = {}
    for key in ordered:
        record = by_id.get(key)
        if record is not None:
            head = newest.get(record.label)
            if record.removed or (head is not None and head.removed):
                reason = "removed"
            elif head is not None and head.pk != record.pk:
                reason = "earlier revision"
            else:
                ok, why = selectable(record, policy=policy, digests=digests, lifecycles=lifecycles)
                reason = why or "unavailable"
            described[key] = {"key": key, "label": f"{record.name} · {record.model}",
                              "name": record.name, "unavailable": reason}
        elif removed_key(key):
            name = removed_label(key) or key
            described[key] = {"key": key, "label": name, "name": name, "unavailable": "retired built-in model"}
        else:
            described[key] = {"key": key, "label": key, "name": key, "unavailable": "not found"}
    return described


@transaction.atomic
def save_group_model_policy(member, team, *, allowed_models, default_model="", expected_revision=None):
    """Write one immutable desired-state revision through the authority outbox."""
    member = administrator(member, C.MODELS)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    member = administrator(member, C.MODELS)
    try:
        team = Team.objects.select_for_update().get(
            pk=team.pk if isinstance(team, Team) else team,
            organization_id=member.organization_id,
            active=True,
        )
    except (Team.DoesNotExist, ValueError, TypeError, ValidationError):
        raise ValidationError("Group unavailable.") from None
    current = current_group_model_policy(team)
    if expected_revision != (None if current is None else current.revision):
        raise ValidationError("The group model settings changed. Reload before saving.")
    if allowed_models is not None and type(allowed_models) is not list:
        raise ValidationError("Choose current company models.")
    available = {
        choice["key"]
        for choice in model_choices(member.organization)
        if choice.get("lifecycle", "active") == "active"
    }
    carried = carried_group_model_keys(current)
    carried_default = {current.default_model} if current is not None and current.default_model else ()
    allowed = None if allowed_models is None else sorted(
        {_checked_key(member.organization, key, available, carried=carried) for key in allowed_models}
    )
    default = "" if not default_model else _checked_key(
        member.organization, default_model, available, carried=carried_default
    )
    if default and allowed is not None and default not in allowed:
        raise ValidationError("The group default must be one of its allowed models.")
    if current is not None and current.allowed_models == allowed and current.default_model == default:
        return current
    record = reserve_authority_change(
        organization_id=member.organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION,
        payload={
            "schema": 1,
            "operation": "group-model-policy-update",
            "actor": str(member.pk),
            "group": str(team.pk),
            "previous_revision": None if current is None else current.revision,
            "allowed_models": allowed,
            "default_model": default,
        },
    )
    return GroupModelPolicy.objects.create(
        organization=member.organization,
        team=team,
        revision=record.revision,
        allowed_models=allowed,
        default_model=default,
        created_by=member,
    )


def _company_key(organization):
    """The company model's key, or NO_COMPANY_MODEL when nothing usable is
    selected; a removed built-in selection is no selection (ADR 0200)."""
    record = current_model_selection(organization)
    if record is None or record.transport != ModelSelection.Transport.ENDPOINT:
        return NO_COMPANY_MODEL, record
    return _endpoint_key(record.endpoint), record


def _selection_answer(organization, key, revision):
    tenant = str(organization.pk)
    if key is NO_COMPANY_MODEL:
        return None
    transport = key_transport(key)
    if transport == "endpoint":
        try:
            endpoint_record = ModelEndpoint.objects.get(
                pk=UUID(key.removeprefix("endpoint:")), organization=organization, enabled=True
            )
        except (ModelEndpoint.DoesNotExist, ValueError):
            raise ProviderDenied("Effective group model is unavailable.") from None
        latest = ModelEndpoint.objects.filter(
            organization=organization, label=endpoint_record.label
        ).order_by("-revision").first()
        if latest != endpoint_record:
            raise ProviderDenied("Effective group model is unavailable.")
        from .model_endpoints import endpoint_answer, selectable
        if not selectable(endpoint_record)[0]:
            raise ProviderDenied("Effective group model is unavailable.")
        resident, endpoint = None, endpoint_answer(endpoint_record)
    else:
        raise ProviderDenied("Effective group model is unavailable.")
    return {"tenant": tenant, "revision": revision, "transport": transport,
            "local_model": resident, "endpoint": endpoint}


def effective_group_model(member, *, now=None, sources=None):
    """Resolve one subject's concrete selection and explain unavailable ambiguity."""
    if not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE:
        raise ProviderDenied("Effective group model is unavailable.")
    now = now or timezone.now()
    if sources is None:
        from .policy_sources import MemberPolicySources
        sources = MemberPolicySources(member, now)
    candidates = sources.model_policies(member)
    policies = []
    for policy in candidates:
        if policy is not None:
            if (policy.allowed_models is not None and (
                    type(policy.allowed_models) is not list
                    or any(not isinstance(value, str) for value in policy.allowed_models))):
                raise ProviderDenied("Effective group model is unavailable.")
            policies.append(policy)
    # ADR 0200: a saved name of a removed built-in choice is read as absent; a
    # list that named only removed choices allows nothing until it is saved again.
    explicit = [{key for key in policy.allowed_models if not removed_key(key)}
                for policy in policies if policy.allowed_models is not None]
    allowed = None if not explicit else set.intersection(*explicit)
    company_key, company_record = sources.company_key()
    defaults = sorted({policy.default_model for policy in policies
                       if policy.default_model and not removed_key(policy.default_model)
                       and (allowed is None or policy.default_model in allowed)})
    if len(defaults) == 1:
        selected, source = defaults[0], "group-default"
    elif company_key is NO_COMPANY_MODEL or allowed is None or company_key in allowed:
        # Without a company model the member has no model: each turn ends with
        # the plain `no-company-model` notice rather than a group conflict.
        selected, source = company_key, "company-default"
    else:
        return {"available": False, "key": None, "selection": None,
                "allowed": [] if allowed is not None else None,
                "source": "unavailable", "reason": "This member's groups set different default models. Set one default, or choose a company default the groups allow."}
    revision = max([policy.revision for policy in policies] +
                   ([company_record.revision] if company_record is not None else [1]))
    # Each bot's choice remains limited by the company security ceiling.
    if selected is not NO_COMPANY_MODEL and not sources.permitted(selected):
        return {'available': False, 'key': None, 'selection': None, 'allowed': [],
                'source': 'security-restriction',
                'reason': 'Company security restrictions do not permit this model.'}
    policy = sources.access
    if policy is not None:
        revision = max(revision, policy.revision)
    selection = sources.selection(selected, revision)
    if selection is not None and policy is not None:
        selection['revision']=max(selection['revision'],policy.revision)
    return {"available": True, "key": selected, "selection": selection,
            "allowed": None if allowed is None else sorted(allowed), "source": source, "reason": "",
            "default": selected, "choosable": sources.choosable(allowed), "revision": revision}


_UNSET = object()


def bot_model(member, bot, effective=None, *, stored=_UNSET):
    """One bot's model for its owner (ADR 0083 amendment 2026-10-11, per bot):
    the bot's pick when the member's groups still allow it, else the default.
    Returns the effective key, the source, and whether a stored pick was dropped."""
    effective = effective if effective is not None else effective_group_model(member)
    if not effective["available"]:
        return {"key": None, "source": "unavailable", "choice": "", "choice_dropped": False}
    if stored is _UNSET:
        stored = BotModelChoice.objects.filter(membership=member, bot=bot).values_list("model_key", flat=True).first()
    if stored and stored in effective["choosable"]:
        return {"key": stored, "source": "bot-choice", "choice": stored, "choice_dropped": False}
    return {"key": effective["key"], "source": effective["source"], "choice": "", "choice_dropped": bool(stored)}


def bot_selections(member, effective=None, *, rows=None, sources=None):
    """Each bot's published selection where its pick or its effort differs
    from the default: {bot: selection}. A pick no longer allowed is left out, and
    an effort the bot's model does not accept is ignored, so the bot uses the
    subject's default selection or its model's own effort."""
    effective = effective if effective is not None else effective_group_model(member)
    if not effective["available"]:
        return {}
    from workspaces.node_model_registry import MAX_BOT_PICKS
    if sources is None:
        from .policy_sources import MemberPolicySources
        sources = MemberPolicySources(member, timezone.now())
    picks, records = {}, {}
    if rows is None:
        rows = (picked_rows(BotModelChoice.objects.filter(membership=member))
                .order_by("-updated_at").values_list("bot", "model_key", "effort")[:MAX_BOT_PICKS])
    for bot, key, effort, *_ in rows:
        own = key in effective["choosable"] and key != effective["key"]
        chosen = key if own else effective["key"]
        level = _agent_effort(member.organization, chosen, effort, records) if effort else None
        if not own and level is None:
            continue
        selection = sources.selection(chosen, effective["revision"]) if own else effective["selection"]
        if level is not None and selection is not None:
            # A new answer: the sources may hand the same selection to other bots and subjects.
            selection = {**selection, "endpoint": {**selection["endpoint"], "effort": level}}
        picks[str(bot)] = selection
    return picks


def job_selections(effective, rows, sources):
    """ADR 0316: the published selection of each bot whose background jobs have their own model: {bot: selection}.
    A pick no longer allowed is left out, so those jobs use the bot's own model, and so is a pick of the bot's own
    model, which keeps the bot's effort. ``rows`` are the member's picked rows as (bot, model key, effort, job model
    key)."""
    if not effective["available"]:
        return {}
    return {str(bot): (effective["selection"] if job == effective["key"] else sources.selection(job, effective["revision"]))
            for bot, key, _, job in rows if job and job in effective["choosable"]
            and job != (key if key in effective["choosable"] else effective["key"])}


def picked_rows(queryset):
    """The rows that change a bot's model, its effort or the model of its jobs; the others name only defaults."""
    return queryset.exclude(model_key="", effort="", job_model_key="")


def _agent_effort(organization, key, effort, records):
    """The bot's effort on the model `key` names, or None; one read per key."""
    if not key or key is NO_COMPANY_MODEL or key_transport(key) != "endpoint":
        return None
    if key not in records:
        try:
            records[key] = ModelEndpoint.objects.filter(
                pk=UUID(key.removeprefix("endpoint:")), organization=organization, enabled=True).first()
        except ValueError:
            records[key] = None
    from .model_endpoints import agent_effort
    return agent_effort(records[key], effort)


def member_choosable(organization, allowed):
    """The models a member may pick from: their groups' explicit allowlist, or
    the whole company catalog when the groups inherit it, limited to
    models the company can serve now. With fewer than two there is no choice."""
    return choosable_keys(allowed, {choice["key"] for choice in model_choices(organization)})


def choosable_keys(allowed, available):
    keys = sorted(available if allowed is None else (key for key in allowed if key in available))
    return keys if len(keys) > 1 else []
