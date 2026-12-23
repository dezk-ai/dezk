"""Authenticated company group editor over existing team/network policy records."""
import json
from uuid import UUID, uuid4

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workspaces.errors import ProviderDenied
from .browser_automation import newest_profile
from .groups import (administrator, dependency_catalog, group_dependencies,
                     group_dependencies_message, remove_group, save_group)
from .computer_features import (current_group_access_policy, group_access, save_group_access_policy,
                                apps_enabled as inbound_apps_enabled)
# An extension may add group policy features (``policy.features``), the entries of each group row (the part
# 'group_row' of tenancy.bootstrap_view.extended) and group actions (``group.action``); the open edition reads its
# features as off, has only the open entries and takes no further action. A tree with extensions that lacks the
# group.action hook refuses (``required_around``).
from workspaces.extensions import required_around, required_contribution
from .group_model_policy import (current_group_model_policy, describe_group_model_keys, effective_group_model,
                                 model_choices, save_group_model_policy)
from .hostname_policy import create_hostname_policy, current_hostname_policy, parse_hostname_lines
from .managed_policy import resolve_subject_policy
from .models import GroupDeviceSshPolicy, GroupModelPolicy, Membership, PolicyTeamMembership, ReviewPolicy, Team
from .review_policy import (NO_REVIEW_MODEL, REVIEW_CLASSES, current_review_policy, effective_review,
                            save_review_policy)
from .review_model import (current_review_model_selection, eligibility, review_endpoint_choices,
                           select_review_model)
from workspaces.review_model import REVIEW_MODEL_NAMES, SUPPORTED_REVIEW_MODELS
from .people import display_name
from .edition_text import text
from .capability_contract import Capability as C


def _actor(request):
    from .views import selected
    try:
        return administrator(selected(request), C.GROUPS)
    except ValidationError:
        raise Http404 from None


def _display(person):
    return display_name(person.user)


def _served_choices(choices):
    """Group model choices: since ADR 0200 every choice is a registered
    endpoint, which any launcher with the registry serves."""
    return list(choices)


def _newest_by_team(model, groups, **scope):
    """Each group's newest revision of one per-group policy, in one query."""
    from django.db.models import OuterRef, Subquery
    newest = model.objects.filter(team=OuterRef('team'), **scope).order_by('-revision').values('revision')[:1]
    return {row.team_id: row for row in model.objects.filter(team__in=groups, revision=Subquery(newest), **scope)}


def group_snapshot(member):
    """Return credential-free group authoring data for the Company drawer."""
    member = administrator(member, C.GROUPS)
    people = list(Membership.objects.filter(
        organization_id=member.organization_id,
        status=Membership.Status.ACTIVE,
    ).select_related('user').order_by('user__username', 'id')[:501])
    if len(people) > 500:
        raise ValidationError('This group editor supports up to 500 company members.')
    network = current_hostname_policy(member.organization)
    choices = _served_choices(model_choices(member.organization))
    profile = newest_profile(member.organization)
    features = required_contribution('policy.features', profile=profile)
    apps_on = inbound_apps_enabled(profile)
    company_review = current_review_policy(member.organization)
    rows = []
    groups = list(Team.objects.filter(organization_id=member.organization_id, active=True).order_by('name', 'id'))
    # Each per-group record is read once for every group, not once per group.
    from django.utils import timezone
    now = timezone.now()
    members = {}
    from django.db.models import Q
    for team_id, subject in (PolicyTeamMembership.objects.filter(team__in=groups, starts_at__lte=now)
                             .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
                             .values_list('team_id', 'subject_id')):
        members.setdefault(team_id, []).append(str(subject))
    model_policies = _newest_by_team(GroupModelPolicy, groups)
    reviews = _newest_by_team(ReviewPolicy, groups, organization=member.organization)
    ssh_policies = _newest_by_team(GroupDeviceSshPolicy, groups)
    catalog = dependency_catalog(member.organization)
    from .bootstrap_view import extended
    # The context of the part 'group_row': an extension keeps what it reads once for every group in 'read'.
    shared = {'profile': profile, 'features': features, 'groups': groups, 'newest': _newest_by_team, 'read': {}}
    for group in groups:
        subjects = sorted(members.get(group.pk, []))
        model_policy = model_policies.get(group.pk)
        review = reviews.get(group.pk)
        ssh_policy = ssh_policies.get(group.pk)
        found = group_dependencies(member.organization, group, catalog)
        rows.append(extended('group_row', {
            'ssh_revision': None if ssh_policy is None else ssh_policy.revision,
            'apps_enabled': apps_on and ssh_policy is not None and ssh_policy.apps_enabled,
            'id': str(group.pk),
            'name': group.name,
            'revision': group.revision,
            'subjects': subjects,
            'hostnames': list(network.team_grants.get(str(group.pk), [])) if network else [],
            'address_grants': len(network.team_address_grants.get(str(group.pk), [])) if network else 0,
            'removal_blocked': group_dependencies_message(found) if found else '',
            'model_revision': None if model_policy is None else model_policy.revision,
            'inherit_models': model_policy is None or model_policy.allowed_models is None,
            'allowed_models': [] if model_policy is None else list(model_policy.allowed_models or []),
            'default_model': '' if model_policy is None else model_policy.default_model,
            'review_revision': None if review is None else review.revision,
            'review': {} if review is None else dict(review.modes),
        }, {**shared, 'group': group, 'setting': ssh_policy}))
    available_keys = {choice['key'] for choice in choices}
    extra_keys = sorted({
        key for row in rows
        for key in (*(row.get('allowed_models') or ()), row.get('default_model') or '')
        if key and key not in available_keys
    })
    if extra_keys:
        extra = describe_group_model_keys(member.organization, extra_keys)
        choices.extend(sorted(extra.values(), key=lambda item: (item['name'].casefold(), item['label'].casefold(), item['key'])))
    # One current authority read for every flag, not one per flag.
    from .capabilities import capabilities
    permissions = capabilities(member)
    # An extension may add the company switches of its own group features (the part 'groups' of
    # tenancy.bootstrap_view.extended).
    return extended('groups', {
        'can_manage_models': C.MODELS in permissions,
        'can_manage_security': C.SECURITY in permissions,
        'can_manage_network': C.NETWORK in permissions,
        'can_manage_members': C.SECURITY in permissions,
        'can_manage_sharing': C.SHARING in permissions,
        'action': reverse('company-groups'),
        'effective_action': reverse('company-groups'),
        'network_preview': reverse('network-policy-preview'),
        'network_revision': None if network is None else network.revision,
        'people': [{'id': str(person.pk), 'name': _display(person), 'email': person.user.email}
                   for person in people],
        'model_choices': choices,
        'inbound_apps_enabled': apps_on,
        'groups': rows,
        'review_classes': list(REVIEW_CLASSES),
        'company_review_revision': None if company_review is None else company_review.revision,
        'company_review': None if company_review is None else dict(company_review.modes),
        'review_model': review_model_snapshot(member.organization),
    }, {'profile': profile, 'features': features})


def _model_name(model):
    name = REVIEW_MODEL_NAMES.get(model)
    return f'{name} ({model})' if name else model


def review_model_warning(endpoint):
    """Why the selected endpoint revision could not be chosen today, or ''.

    The selection keeps naming that revision; reviews use it until another
    review model is chosen or the selection is cleared, and they hold when its
    key can no longer be resolved."""
    ok, reason = eligibility(endpoint)
    return '' if ok else (f'The selected endpoint revision could not be chosen now ({reason}). '
                          'Reviews keep using it until you choose another review model or clear it; '
                          'a review whose key cannot be resolved is held.')


def review_model_snapshot(organization):
    """The review model picker: the current selection and every current Anthropic endpoint."""
    current = current_review_model_selection(organization)
    endpoint = None if current is None else current.endpoint
    return {
        'revision': None if current is None else current.revision,
        'selected': None if endpoint is None else {
            'id': str(endpoint.pk), 'label': endpoint.name, 'model': endpoint.model,
            'name': _model_name(endpoint.model), 'warning': review_model_warning(endpoint)},
        'choices': [{'id': str(row['record'].pk), 'label': row['record'].name, 'model': row['record'].model,
                     'name': _model_name(row['record'].model), 'eligible': row['eligible'], 'reason': row['reason']}
                    for row in review_endpoint_choices(organization)],
        'supported': [_model_name(model) for model in SUPPORTED_REVIEW_MODELS],
    }


def _effective_snapshot(member, subject):
    people = Membership.objects.filter(
        organization_id=member.organization_id,
        status=Membership.Status.ACTIVE,
    ).select_related('user')
    try:
        principal = people.get(pk=subject)
    except (Membership.DoesNotExist, ValueError, TypeError):
        raise Http404 from None
    try:
        resolved = resolve_subject_policy(principal)
        explanation = json.loads(resolved.explanation.encode())
        return {
            'subject': {'id': str(principal.pk), 'name': _display(principal)},
            'dimensions': [
                {'name': dimension.name, 'value': dimension.encoded()['value']}
                for dimension in resolved.policy.dimensions
            ],
            'explanation': explanation,
            'model': effective_group_model(principal),
            'review': _named_sources(member, effective_review(principal)),
        }
    except ProviderDenied:
        return {'error': "We couldn't load this member's current access. Reload in a moment."}


def _named_sources(member, review):
    names = {f'group:{team.pk}': team.name for team in Team.objects.filter(organization_id=member.organization_id)}
    names[NO_REVIEW_MODEL] = 'no review model selected'
    return {'modes': review['modes'], 'sources': {
        action_class: [names.get(source, source) for source in sources]
        for action_class, sources in review['sources'].items()}}


def _review_modes(data, *, company):
    modes = {}
    for action_class in REVIEW_CLASSES:
        value = data.get(f'review_{action_class}', '' if company else 'inherit')
        if value != 'inherit' or company:
            modes[action_class] = value
    return modes


def _review_revision(data):
    raw = data.get('review_revision', '')
    try:
        return None if raw == '' else int(raw)
    except (ValueError, TypeError):
        raise ValidationError('The review settings changed. Reload before saving.') from None


def _posted_subjects(data):
    return data.getlist('subjects') if hasattr(data, 'getlist') else list(data.get('subjects', ()))


def network_candidate(member, data, team=None):
    """The candidate network document a group form implies, or None when its grants are unchanged.

    `team` is the saved group; before the save (the preview) the form's group
    id names it, and a group being created gets a provisional identifier. The
    posted membership is returned as the delta's override so the comparison
    reflects the members the save will give the group. Returns
    `(candidate, membership)`.
    """
    from .network_delta import candidate_document
    document = current_hostname_policy(member.organization)
    if document is None or data.get('network_revision') != str(document.revision):
        raise ValidationError('The network policy changed. Reload before saving.')
    hosts = parse_hostname_lines(data.get('hostnames', ''))
    grants = dict(document.team_grants)
    provisional = ()
    if team is not None:
        key = str(team.pk)
    elif data.get('group'):
        try:
            key = str(UUID(str(data['group'])))
        except ValueError:
            raise ValidationError('Reload this group before saving.') from None
        if not Team.objects.filter(pk=key, organization_id=member.organization_id, active=True).exists():
            raise ValidationError('Reload this group before saving.')
    else:
        key = str(uuid4())
        provisional = (key,)
    if hosts == grants.get(key, []):
        return None, None
    if hosts:
        grants[key] = hosts
    else:
        grants.pop(key, None)
    candidate = candidate_document(member.organization, mode=document.mode,
        company_defaults=document.company_defaults, company_restrictions=document.company_restrictions,
        company_locks=document.company_locks, team_grants=grants,
        company_address_grants=document.company_address_grants,
        company_address_restrictions=document.company_address_restrictions,
        company_address_locks=document.company_address_locks,
        team_address_grants=document.team_address_grants, provisional_teams=provisional)
    return candidate, {key: frozenset(_posted_subjects(data))}


SECURITY_REQUIRED = 'A Security administrator manages access and review requirements.'


def _no_settings(member, action, data, **context):
    """Default handler for extension group settings (``group.action`` 'save'): the open edition has none, so it
    saves only the open fields above and ignores any other field."""
    return None


def _no_page_action(member, action, data, **context):
    """The page actions of the Groups tab that an extension serves (``group.action`` 'page'): the open edition has
    none, so the POST goes on to the group form. An extension answers the notice of the action that it took."""
    return None


def _checked(member, action, data, **context):
    """The permission checks of a posted group form (``group.action`` 'check'). An extension checks the fields of
    its own settings first."""
    if any(field in data for field in ('review_policy', 'ssh_policy')) and not member.has_capability(C.SECURITY):
        raise ValidationError(SECURITY_REQUIRED)
    if 'hostnames' in data and not member.has_capability(C.NETWORK):
        raise ValidationError('Network access policy requires network administration permission.')
    if any(field in data for field in ('browser_policy', 'browser_revision', 'browser_enabled')):
        raise ValidationError('Browser tools are now always included. Reload this page.')


def _access_policy(member, data, team, group):
    """The group setting row of a posted group form: its inbound apps choice, and the choices that an extension reads
    from the form (``group_access``)."""
    raw = data.get('ssh_revision', '')
    try:
        revision = None if raw == '' else int(raw)
    except (ValueError, TypeError):
        raise ValidationError(text('computers.changed')) from None
    initial = current_group_access_policy(team)
    if group is None:
        revision = None if initial is None else initial.revision
    profile = newest_profile(member.organization)
    access = group_access(profile)
    choices = {} if access is None else access.posted(member, data, initial)
    apps = (data.get('apps_enabled') == 'on' if inbound_apps_enabled(profile) and member.has_capability(C.SHARING)
            else bool(initial and initial.apps_enabled))
    save_group_access_policy(member, team, apps=apps, expected_revision=revision, **choices)


@transaction.atomic
def _save(member, data):
    required_around('group.action', _checked)(member, 'check', data)
    # save_group takes the tenant lock and revalidates actor and group revision.
    group = data.get('group') or None
    try:
        revision = int(data['revision']) if group else None
    except (ValueError, KeyError, TypeError):
        raise ValidationError('Reload this group before saving.') from None
    team = save_group(member, name=data.get('name'), subjects=data.getlist('subjects'),
                      group=group, expected_revision=revision)
    if 'hostnames' in data:
        from .network_delta import CONFIRM_NOTICE, confirmed, policy_delta, refusal_message
        candidate, membership = network_candidate(member, data, team)
        if candidate is not None:
            # The delta is recomputed here, under the tenant lock save_group
            # took, and the preview's confirmation must match it (ADR 0120).
            result = policy_delta(member.organization, candidate, membership=membership)
            if result['refused']:
                raise ValidationError(refusal_message(result))
            if not confirmed(data.get('confirm', ''), result):
                raise ValidationError(CONFIRM_NOTICE)
            create_hostname_policy(member, mode=candidate.mode, company_defaults=candidate.company_defaults,
                company_restrictions=candidate.company_restrictions, company_locks=candidate.company_locks,
                team_grants=candidate.team_grants,
                company_address_grants=candidate.company_address_grants,
                company_address_restrictions=candidate.company_address_restrictions,
                company_address_locks=candidate.company_address_locks,
                team_address_grants=candidate.team_address_grants,
                delta_counts=result['counts'])
    if 'model_policy' in data:
        current = current_group_model_policy(team)
        raw_revision = data.get('model_revision', '')
        try:
            model_revision = None if raw_revision == '' else int(raw_revision)
        except (ValueError, TypeError):
            raise ValidationError('The group model settings changed. Reload before saving.') from None
        inherit = data.get('inherit_models') == 'on'
        allowed = None if inherit else data.getlist('allowed_models')
        default = data.get('default_model', '')
        if current is not None or allowed is not None or default:
            save_group_model_policy(member, team, allowed_models=allowed,
                                    default_model=default, expected_revision=model_revision)
    if 'review_policy' in data:
        save_review_policy(member, team=team, modes=_review_modes(data, company=False),
                           expected_revision=_review_revision(data))
    # An extension saves the posted settings of its own feature groups here; the open edition has none.
    required_around('group.action', _no_settings)(member, 'save', data, team=team, group=group)
    if 'ssh_policy' in data:
        _access_policy(member, data, team, group)
    if 'apps_policy' in data:
        if not member.has_capability(C.SHARING):
            raise ValidationError('App sharing requires company product administration permission.')
        raw=data.get('ssh_revision','')
        try:
            app_revision=None if raw=='' else int(raw)
        except (ValueError,TypeError):
            raise ValidationError('App sharing settings changed. Reload before saving.') from None
        # The other choices of the row keep their saved values.
        save_group_access_policy(member,team,expected_revision=app_revision,apps=data.get('apps_enabled')=='on')
    return team


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def groups(request):
    member = _actor(request)
    if request.method == 'GET' and request.GET.get('format') == 'json':
        subject = request.GET.get('subject')
        if not subject:
            return JsonResponse({'error': 'Choose a member.'}, status=400)
        snapshot = _effective_snapshot(member, subject)
        return JsonResponse(snapshot, status=409 if 'error' in snapshot else 200)
    if request.method == 'GET':
        # The app's Groups tab is the only editor; it reads ?format=json above.
        return _to_groups_tab(request, None)
    try:
        notice = None
        if request.POST.get('review_model_select'):
            raw = request.POST.get('review_model_revision', '')
            try:
                revision = None if raw == '' else int(raw)
            except (ValueError, TypeError):
                raise ValidationError('The review model changed. Reload before saving.') from None
            select_review_model(member, endpoint=request.POST.get('review_model_endpoint') or None,
                                expected_revision=revision)
        elif request.POST.get('company_review'):
            save_review_policy(member, modes=_review_modes(request.POST, company=True),
                               expected_revision=_review_revision(request.POST))
        elif (notice := required_around('group.action', _no_page_action)(member, 'page', request.POST)) is not None:
            pass
        elif request.POST.get('remove_group'):
            try:
                revision = int(request.POST.get('revision', ''))
            except (ValueError, TypeError):
                raise ValidationError('Reload this group before removing it.') from None
            remove_group(member, request.POST.get('remove_group'), expected_revision=revision)
        else:
            _save(member, request.POST)
    except ValidationError as exc:
        # An unconfirmed network change lands here too; the editor previews it again.
        return _to_groups_tab(request, ' '.join(exc.messages))
    return _to_groups_tab(request,
        'Review model saved. It applies to each member\'s agents within a few minutes.'
        if request.POST.get('review_model_select') else
        'Review settings saved. They apply to each member\'s agents within a few minutes.'
        if request.POST.get('company_review') else
        notice if notice is not None else
        'Group removed. Its access ends within a few minutes.'
        if request.POST.get('remove_group') else
        'Group saved. Access changes take effect within a few minutes.')


def _to_groups_tab(request, notice):
    if notice:
        request.session['settings_notice'] = notice
    request.session['settings_tab'] = 'groups'
    return redirect('home')
