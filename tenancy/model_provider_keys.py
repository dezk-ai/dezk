"""Registering a tenant's model-provider API key: first in custody, then the handle row.

ADR 0045 gives each tenant one current Anthropic key, owned by the tenant and its
provider workspace, resolvable only by the model broker for an admitted round.
ADR 0015 says registration accepts the bytes once over an authenticated channel
that does not log them, and that the control plane stores only the handle.

ADR 0199 lets a company hold several named keys of each provider type. Each
version row belongs to one named key; rotation and retirement change only that
key. The default named key of a provider serves callers that name no key.

This module is that registration. The key exists in this process only on its
way to model-provider custody. A new key is created in custody
before the previous one is retired, so a failed registration leaves the old key
serving; a retire that custody did not confirm leaves the old row `retiring`
rather than pretending it is gone. A rotation of a key with
enabled models retires the previous version only after the new one passes
the registry's Test against each of them (ADR 0199 amendment 2026-10-28).
The models of the key move to the new version before that retire.
"""
import base64
import json
import time

from .capability_contract import Capability as C
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from workspaces.service_rpc import rpc
from workspaces.errors import ProviderDenied
from .models import Membership, ModelKey, ModelProviderKey, Organization, WorldAssignment, default_model_key

KEY_READY_SECONDS = 5  # The longest wait for the runtime's published copy of a new key.

KEY_ROLES = (Membership.Role.SECURITY_ADMIN,)
KEY_PREFIX = "sk-ant-"
MIN_KEY_BYTES, MAX_KEY_BYTES = 20, 4096


def key_binding(record):
    return {"class": "model-provider-key", "provider": record.provider,
            "owner": {"tenant": str(record.organization_id)},
            "provider_workspace": record.provider_workspace, "key_id": record.key_id,
            "key_version": record.key_version}


def custody(operation):
    if not settings.MODEL_PROVIDER_CUSTODY_SOCKET:
        raise ProviderDenied("Model-provider custody is not configured.")
    return rpc(settings.MODEL_PROVIDER_CUSTODY_SOCKET, operation)


def current_version(named_key):
    """ADR 0199: a named key's newest active version, or None."""
    return named_key.versions.filter(state=ModelProviderKey.State.ACTIVE).order_by("-key_version").first()


def default_named_key(organization, provider=ModelProviderKey.Provider.ANTHROPIC):
    return ModelKey.objects.filter(organization=organization, provider=provider, default=True).first()


def current_key(organization, provider=ModelProviderKey.Provider.ANTHROPIC):
    """The current version of the provider's default named key, or None."""
    named = default_named_key(organization, provider)
    return None if named is None else current_version(named)


def current_for(organization, provider, key_version):
    """ADR 0199: the current version of the named key that holds this version."""
    record = ModelProviderKey.objects.filter(organization=organization, provider=provider,
                                             key_version=key_version).select_related("named_key").first()
    return None if record is None else current_version(record.named_key)


def named_key_checked(member, value, provider=None):
    """One of the member's company's named keys, by id, of `provider` when given."""
    named = ModelKey.objects.filter(organization_id=member.organization_id, pk=value).first() if _uuid(value) else None
    if named is None or (provider is not None and named.provider != provider):
        raise ValidationError("Choose one of your company's keys of the matching type.")
    return named


def _uuid(value):
    import uuid
    try:
        return str(uuid.UUID(str(value))) == str(value).lower()
    except (TypeError, ValueError, AttributeError):
        return False


def key_name_checked(value):
    value = value.strip() if isinstance(value, str) else ""
    if not value or len(value) > 64 or any(not c.isprintable() or (c.isspace() and c != " ") for c in value):
        raise ValidationError("A key name must be one line of printable text, at most 64 characters.")
    return value


def _administrator(member):
    if (member is None or member.status != Membership.Status.ACTIVE
            or not member.has_capability(C.MODELS)):
        raise ValidationError("Model-provider keys require a Company administrator.")


def _label(value, what):
    value = value.strip() if isinstance(value, str) else ""
    if (not value or len(value.encode("utf-8")) > 256
            or any(not c.isprintable() or (c.isspace() and c != " ") for c in value)):
        raise ValidationError(f"{what} must be one line of printable text, at most 256 bytes.")
    return value


def mask_bedrock_access_key_id(access_key_id):
    """Return a masked display hint (for example ``AKIA…XXXX``) for an AWS access key ID."""
    if not isinstance(access_key_id, str) or len(access_key_id) < 8:
        return "****"
    return f"{access_key_id[:4]}…{access_key_id[-4:]}"


def bedrock_key_hint(raw_secret):
    """Extract a masked access-key hint from a Bedrock JSON credential without retaining secrets."""
    from workspaces.aws_sigv4 import parse_bedrock_credential
    parsed = None
    try:
        parsed = parse_bedrock_credential(raw_secret.strip() if isinstance(raw_secret, str) else "")
        return mask_bedrock_access_key_id(parsed["access_key_id"])
    except ValueError:
        return None
    finally:
        if isinstance(parsed, dict):
            parsed.clear()


def checked_key(secret, provider=ModelProviderKey.Provider.ANTHROPIC):
    """The typed key, or a ValidationError that names no part of it."""
    if provider not in ModelProviderKey.Provider.values:
        raise ValidationError("Choose a supported model key provider.")
    secret = secret.strip() if isinstance(secret, str) else ""
    if provider == ModelProviderKey.Provider.AWS_BEDROCK:
        from workspaces.aws_sigv4 import parse_bedrock_credential
        parsed = None
        try:
            parsed = parse_bedrock_credential(secret)
            compact = json.dumps(
                {key: value for key, value in parsed.items() if value is not None},
                separators=(",", ":"),
            )
            parse_bedrock_credential(compact)
            return compact
        except ValueError:
            raise ValidationError(
                "Enter valid AWS Bedrock credentials (Access Key ID and Secret Access Key, "
                "and valid optional Role ARN / External ID). Nothing was stored."
            ) from None
        finally:
            if isinstance(parsed, dict):
                parsed.clear()
    minimum = MIN_KEY_BYTES if provider == ModelProviderKey.Provider.ANTHROPIC else 1
    if (not minimum <= len(secret) <= MAX_KEY_BYTES
            or any(ord(c) < 33 or ord(c) > 126 for c in secret)
            or (provider == ModelProviderKey.Provider.ANTHROPIC and not secret.startswith(KEY_PREFIX))):
        raise ValidationError("That is not an Anthropic API key (paste the key value only). Nothing was stored."
                              if provider == ModelProviderKey.Provider.ANTHROPIC else
                              "Enter a bearer key of 1–4096 printable ASCII characters without spaces. Nothing was stored.")
    return secret


# The refusal of a key save of a company that its world has not made ready.
NOT_SERVED = "Your company is not ready for model keys yet. Try again in a minute. Nothing was saved."


def _served(organization):
    """Custody admits a key only for a company its world serves, and refuses
    any other without saying why. A company that its world has not made ready is refused here,
    before custody is asked; one without an assignment is left to custody. An extension part
    (``world_admission``) may give the refusal words."""
    assignment = WorldAssignment.objects.filter(organization=organization).first()
    if assignment is None or assignment.state == WorldAssignment.State.READY:
        return
    from .world_assignment import admission_part
    part = admission_part()
    raise ValidationError(NOT_SERVED if part is None else part.KEY_REFUSALS[assignment.state])


def register_key(member, secret, *, provider_workspace, key_id, provider=ModelProviderKey.Provider.ANTHROPIC,
                 named_key=None, name=None, moved=None):
    """Create the new version in custody, record its handle, then retire the
    previous version of the same named key (ADR 0199).

    `named_key` rotates that key; `name` creates a new named key; neither
    rotates the provider's default key, creating it when the company has none.
    A new named key made here is removed again if custody refuses the version.
    A rotation of a key with enabled models retires the previous version only
    after the new one passes a Test against each of them, and only
    after its models move to the new version. `moved` maps the primary key of a
    model that the caller saves next to its new kind, base_url and model: the
    Test then uses that connection, not the saved one it replaces."""
    from .model_access import origin_allowed
    from .model_endpoints import rotation_targets
    moved = moved or {}
    _administrator(member)
    _served(member.organization)
    provider_workspace = _label(provider_workspace, "Provider workspace")
    key_id = _label(key_id, "Key identifier")
    if named_key is not None and name is not None:
        raise ValidationError("Choose an existing key or a new key name, not both.")
    if named_key is not None:
        named_key = named_key_checked(member, getattr(named_key, "pk", named_key))
        provider = named_key.provider
    name = key_name_checked(name) if name is not None else None
    secret = checked_key(secret, provider)
    # Reserve the version durably before contacting custody, as store_grant
    # does. A concurrent registration that takes the same version fails
    # here, before custody, instead of orphaning a custody secret and returning
    # a 500. The reserved row resolves no key until custody acknowledges it:
    # RETIRING is never current. A refusal removes the reservation; an
    # ambiguous failure keeps it, so the handle custody may hold stays known.
    created = False
    try:
        with transaction.atomic():
            Organization.objects.select_for_update().filter(pk=member.organization_id).first()
            _administrator(member)
            if name is not None:
                if ModelKey.objects.filter(organization_id=member.organization_id).count() >= ModelKey.MAX_PER_COMPANY:
                    raise ValidationError(f"A company can hold at most {ModelKey.MAX_PER_COMPANY} model keys. Nothing was stored.")
                if ModelKey.objects.filter(organization_id=member.organization_id, name=name).exists():
                    raise ValidationError("Another key already has that name. Choose a different name. Nothing was stored.")
                named_key = ModelKey.objects.create(
                    organization_id=member.organization_id, provider=provider, name=name, created_by=member,
                    default=not ModelKey.objects.filter(organization_id=member.organization_id, provider=provider,
                                                        default=True).exists())
                created = True
            elif named_key is None:
                named_key = default_model_key(member.organization, provider, member)
            previous = current_version(named_key)
            # A rotation keeps the previous version until the new one
            # works with every enabled model of this key, so a mistyped key
            # never replaces a working one. Without a registry nothing can be
            # tested, and the rotation is refused before custody is asked.
            targets = [] if previous is None else rotation_targets(member.organization, named_key)
            # Refuse before any request carries the new key to an address that company security does not permit.
            if any(not origin_allowed(member.organization, moved[target.pk]['base_url'])
                   for target in targets if target.pk in moved):
                raise ValidationError('Company security restrictions do not permit this provider origin.')
            if targets and not settings.MODEL_SELECTION_REGISTRY_SOCKET:
                raise ValidationError("The new key can't be tested right now, so it was not saved. "
                                      "The previous key is still in use. Try again later.")
            # Versions stay unique per company and provider across named keys,
            # so a custody binding still names exactly one version.
            version = 1 + max((k.key_version for k in ModelProviderKey.objects.filter(
                organization=member.organization, provider=provider)), default=0)
            record = ModelProviderKey.objects.create(
                organization=member.organization, provider=provider, named_key=named_key,
                provider_workspace=provider_workspace, key_id=key_id,
                key_version=version, registered_by=member,
                state=ModelProviderKey.State.RETIRING)
    except IntegrityError as exc:
        # Drop the reference; del here would leave the name unbound for the code below (ruff F821).
        secret = None
        raise ValidationError("Another key registration is in progress. Try again.") from exc
    try:
        custody({"action": "create", "handle": str(record.handle), "binding": key_binding(record),
                 "secret": base64.b64encode(secret.encode("ascii")).decode("ascii")})
    except ProviderDenied:
        ModelProviderKey.objects.filter(pk=record.pk).delete()
        if created:
            ModelKey.objects.filter(pk=named_key.pk).delete()
        raise
    except OSError as exc:
        # An ambiguous transport failure leaves the RETIRING row for standalone callers;
        # callers inside an outer savepoint read `model_provider_key` to retire or persist it.
        exc.model_provider_key = record
        raise
    finally:
        del secret
    ModelProviderKey.objects.filter(pk=record.pk).update(state=ModelProviderKey.State.ACTIVE)
    record.state = ModelProviderKey.State.ACTIVE
    # The registry's Test resolves only a named key's current version, so the
    # new version is current while it is probed. A failed probe makes the
    # previous version current again.
    _verify_rotation(member, record, targets, moved)
    if previous is not None:
        # The models of this key move to the new version before the
        # previous one is retired, as Save models would move them; a retired
        # version makes each model bound to it unavailable to every turn. A
        # model that refuses the save stays on its version and the page names it.
        from .model_endpoints import rebind_to_current_version
        rebind_to_current_version(member, named_key)
        _retire(previous)
    return record


def ready_probe(member, target):
    """`registry_probe`, repeated while the runtime cannot load the key of `target` yet.
    The runtime reads its own published copy of the keys, which can be a moment behind a new key.
    Only that local refusal is retried, for at most KEY_READY_SECONDS. No provider request
    was made; a provider authentication refusal has no such flag."""
    from .model_endpoints import registry_probe
    deadline = time.monotonic() + KEY_READY_SECONDS
    while True:
        result = registry_probe(member, target)
        remaining = deadline - time.monotonic()
        if result.get('credential_unavailable') is not True or remaining <= 0:
            return result
        time.sleep(min(0.1, remaining))


def _verify_rotation(member, record, targets, moved):
    """Probe the new version against each target, at its `moved` connection if it has one; on any
    outcome but reachable, or no answer, retire it and refuse the rotation."""
    from .model_endpoints import OUTCOME_TEXT, rotation_target
    for endpoint in targets:
        outcome, unavailable = None, False
        try:
            target = rotation_target(endpoint, record)
            if endpoint.pk in moved:
                target = {**target, 'digest': None, **moved[endpoint.pk]}
            result = ready_probe(member, target)
            outcome = result['outcome']
            unavailable = result.get('credential_unavailable') is True
        except (ProviderDenied, OSError):
            pass
        if outcome == 'reachable':
            continue
        try:
            _retire(record)
        except (ProviderDenied, OSError):
            pass  # The row is already RETIRING, which is never current; custody retire can be retried.
        raise ValidationError(
            "The new key was not saved because we couldn't test it. The previous key is still in use. "
            "Try again in a minute." if outcome is None or unavailable else
            f"The new key was not saved because it did not work with {endpoint.name}: "
            f"{OUTCOME_TEXT.get(outcome, outcome)} The previous key is still in use.")


def disable_key(member, provider=ModelProviderKey.Provider.ANTHROPIC, named_key=None):
    """Retire a named key's current version so no later round can resolve it;
    without `named_key`, the provider's default key."""
    _administrator(member)
    if provider not in ModelProviderKey.Provider.values:
        raise ValidationError("Choose a supported model key provider.")
    if named_key is not None:
        named = named_key_checked(member, getattr(named_key, "pk", named_key))
        record = current_version(named)
    else:
        record = current_key(member.organization, provider)
    if record is None:
        raise ValidationError("There is no active key to disable.")
    _retire(record)
    return record


def _retire(record):
    ModelProviderKey.objects.filter(pk=record.pk).update(state=ModelProviderKey.State.RETIRING)
    try:
        custody({"action": "retire", "handle": str(record.handle), "binding": key_binding(record)})
    except (ProviderDenied, OSError):
        raise
    ModelProviderKey.objects.filter(pk=record.pk).update(
        state=ModelProviderKey.State.RETIRED, retired_at=timezone.now())


def key_users(organization, named):
    """The current models that use any version of this named key."""
    from .model_endpoints import current_model_endpoints
    return [record.name for record in current_model_endpoints(organization)
            if record.key is not None and record.key.named_key_id == named.pk]


def delete_key(member, named_key):
    """Owner, 2026-11-12: delete a key that no current model uses and that is not the
    default of its type. Each active version is retired in custody first; if custody does not
    confirm, the key stays. The row stays too, so old revisions still name it;
    it leaves every list and choice and frees its name and its place in the company limit."""
    _administrator(member)
    named = named_key_checked(member, getattr(named_key, "pk", named_key))
    if named.default:
        raise ValidationError(f"{named.name} is the default {named.get_provider_display()} key. "
                              "Make another key the default first.")
    users = key_users(member.organization, named)
    if users:
        raise ValidationError(f"{', '.join(users)} {'uses' if len(users) == 1 else 'use'} {named.name}. "
                              "Choose another key for "
                              f"{'it' if len(users) == 1 else 'them'} first.")
    for record in named.versions.filter(state__in=(ModelProviderKey.State.ACTIVE, ModelProviderKey.State.RETIRING)):
        _retire(record)
    with transaction.atomic():
        Organization.objects.select_for_update().filter(pk=member.organization_id).first()
        named = named_key_checked(member, named.pk)
        if named.default or key_users(member.organization, named):
            raise ValidationError("The key came into use while it was being deleted. Nothing was deleted.")
        named.deleted_at = timezone.now()
        named.save(update_fields=["deleted_at"])
    return named


def rename_key(member, named_key, name):
    """ADR 0199: a new display name; no version, binding or endpoint changes."""
    _administrator(member)
    name = key_name_checked(name)
    with transaction.atomic():
        Organization.objects.select_for_update().filter(pk=member.organization_id).first()
        named = named_key_checked(member, getattr(named_key, "pk", named_key))
        if ModelKey.objects.filter(organization_id=member.organization_id, name=name).exclude(pk=named.pk).exists():
            raise ValidationError("Another key already has that name. Choose a different name.")
        named.name = name
        named.save(update_fields=["name"])
    return named


def make_default(member, named_key):
    """ADR 0199: make this the default key of its provider type. Routes that
    name no endpoint key follow the default; bound endpoints are unchanged."""
    _administrator(member)
    with transaction.atomic():
        Organization.objects.select_for_update().filter(pk=member.organization_id).first()
        named = named_key_checked(member, getattr(named_key, "pk", named_key))
        if current_version(named) is None:
            raise ValidationError("A retired key cannot be the default. Rotate it first.")
        # Clear the old default first: at most one default per provider at any time.
        # Each row is saved, not bulk-updated, so each change runs the saved-row hooks.
        for previous in ModelKey.objects.filter(organization_id=member.organization_id, provider=named.provider,
                                                default=True).exclude(pk=named.pk):
            previous.default = False
            previous.save(update_fields=["default"])
        if not named.default:
            named.default = True
            named.save(update_fields=["default"])
    return named
