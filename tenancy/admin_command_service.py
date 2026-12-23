"""ADR 0155 administrative command service: reads, proposals, confirmation.

Each trusted adapter calls this module with a
trusted `AdminPrincipal`; neither the model nor the client supplies identity.
Reads return bounded metadata. A proposal is a server-owned preview bound to
the initiating membership, the canonical command, the target state, the role
revision, and an expiry; it changes nothing. Only `confirm`, which the
website calls after its own CSRF check, applies one
through the existing service and gives the exact outcome to the audit sink. Every check here
is an application guard in the control plane, not a security boundary.
"""
import base64
import hashlib
import json
import secrets
import threading
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from workspaces.errors import ProviderDenied

from . import audit_sink
from .admin_commands import (
    ACTION_CAPABILITY, ANNOUNCEMENT_ACTIONS, CLIENT_KINDS, INTERACTIVE_ONLY_KINDS, PROPOSAL_SECONDS,
    PROPOSALS_PER_HOUR, READ_CAPABILITIES, Action, AdminCommandError,
    Adapter, Failure, Operation, ReadKind, Reason, _OPEN_ACTIONS, _OPEN_KINDS, _added_map, _kinds, action_capability,
    admits, authorize, checked_call, digest,
)
from .authority_write_hooks import routed_write
from .capabilities import capabilities, current_member
from .capability_contract import Capability as C
from .models import (
    AdminProposal, Membership, Organization, Team,
)
from .people import display_name

PAGE = 100
INVITATION_HOURS = 48  # CASA 1.1.2: tenancy.enrollment.MAX_INVITATION_LIFETIME.
HIDDEN_STATUSES = (Membership.Status.DELETED, Membership.Status.PROVISIONED, Membership.Status.SETUP)
# ADR 0209 section 4: the kinds of outside content a proposal can be marked with, and the closed
# high-risk actions with the fixed phrase that the review page asks the member to type when such a
# proposal was prepared after workspace content. The control plane sets both from its own records.
# ADR 0209: the kinds of outside content a marked proposal names; phase 2 adds the
# computer's files, notes, profile, and guest tool results (workspaces.assistant_contract).
OUTSIDE_KINDS = frozenset({'connector', 'skill', 'conversation', 'file', 'note', 'profile', 'tool', 'web'})
TYPED_PHRASES = {
    Action.SET_MEMBER_ROLES: 'change roles',
    Action.SET_NETWORK_HOSTS: 'change network policy',
    Action.SET_NETWORK_ADDRESSES: 'change network addresses',
    Action.SET_CONNECTOR_TOOLS: 'change connector tools',
    Action.SET_CONNECTOR: 'change connector access',
    Action.REGISTER_CONNECTOR: 'add connector',
    # A model that the assistant may have read from the web. A price change is low risk
    # and takes Confirm only (owner, 2026-11-21).
    Action.ADD_MODEL: 'add model',
    Action.SET_MODEL_STATUS: 'change model status',
    **_added_map('TYPED_PHRASES', Action),
}
TYPED_REFUSED = ('The typed phrase does not match. Nothing was changed. '
                 'Type the phrase shown on this page to confirm.')
_CONFIRM_STATE = threading.local()


class TypedConfirmationRefused(AdminCommandError):
    """ADR 0209: a marked high-risk proposal was confirmed without its exact
    phrase. Nothing changed, no audit capacity was reserved, and the proposal
    stays pending until its expiry."""

    def __init__(self):
        super().__init__(Failure.INVALID_ARGUMENTS, TYPED_REFUSED, reason=Reason.OPERATION_RULE)


class KeyInputRefused(AdminCommandError):
    """Invalid API key input on an add-model confirmation; nothing changed and
    the proposal stays pending until its expiry."""

    def __init__(self, detail):
        super().__init__(Failure.INVALID_ARGUMENTS, detail, reason=Reason.OPERATION_RULE)


def typed_phrase(proposal):
    """The phrase a stored proposal needs at confirmation, or None. It comes
    from the stored mark and the stored action, never from a request."""
    preview = proposal.preview if isinstance(proposal.preview, dict) else {}
    if not preview.get('outside_content') or not preview.get('typed_confirmation'):
        return None
    try:
        return TYPED_PHRASES.get(Action(proposal.action))
    except ValueError:
        return None


def _check_typed(proposal, typed):
    """ADR 0209: the typed confirmation of a marked high-risk proposal. Outer
    spaces and letter case are ignored; anything else must match. A typed text
    for a proposal that does not need one is an unknown field."""
    phrase = typed_phrase(proposal)
    if phrase is None:
        if typed is not None:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, reason=Reason.UNKNOWN_FIELD)
        return
    if type(typed) is not str or typed.strip().casefold() != phrase.casefold():
        raise TypedConfirmationRefused


class MembershipPrincipal:
    """The website adapter's principal: built only from the signed-in
    session's selected membership. Its capabilities are read afresh on every
    call and are empty once the role revision it was built at changes."""

    def __init__(self, membership, *, adapter=Adapter.WEBSITE):
        if not isinstance(membership, Membership) or membership.pk is None:
            raise AdminCommandError(Failure.NOT_PERMITTED, reason=Reason.AUTHORITY_CHANGED)
        self.membership_id = str(membership.pk)
        self.organization_id = str(membership.organization_id)
        self.role_revision = membership.role_revision
        self.adapter = Adapter(adapter)

    def current_capabilities(self):
        member = _current(self)
        return frozenset() if member is None else capabilities(member)


def _current(principal):
    try:
        probe = Membership(pk=UUID(principal.membership_id), organization_id=UUID(principal.organization_id))
    except (TypeError, ValueError):
        return None
    member = current_member(probe)
    if member is None or member.role_revision != principal.role_revision:
        return None
    return member


def _member(principal, *, lock=False):
    if lock:
        Organization.objects.select_for_update().filter(pk=principal.organization_id).first()
        Membership.objects.select_for_update().filter(pk=principal.membership_id).values_list('pk').first()
    member = _current(principal)
    if member is None:
        raise AdminCommandError(Failure.NOT_PERMITTED, reason=Reason.AUTHORITY_CHANGED)
    return member


def _token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def encode_cursor(payload):
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b'=').decode()


_encode = encode_cursor


def decode_cursor(cursor):
    return json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))


_decode = decode_cursor


def _cursor(after):
    return _encode({'after': after})


def _after(cursor):
    if cursor is None:
        return None
    try:
        value = _decode(cursor)
        return str(UUID(value['after']))
    except (ValueError, TypeError, KeyError):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, field='cursor', reason=Reason.BAD_FORMAT) from None


def _page(queryset, cursor, row):
    after = _after(cursor)
    if after is not None:
        queryset = queryset.filter(pk__gt=after)
    items = list(queryset.order_by('pk')[:PAGE + 1])
    answer = {'rows': [row(item) for item in items[:PAGE]]}
    if len(items) > PAGE:
        answer['cursor'] = _cursor(str(items[PAGE - 1].pk))
    return answer


def _member_row(row):
    return {'subject': str(row.pk), 'name': display_name(row.user), 'email': row.user.email,
            'roles': row.get_role_display(), 'role_keys': sorted(row.assigned_roles),
            'role_revision': row.role_revision, 'status': row.status}


def visible_members(organization_id):
    return Membership.objects.filter(organization_id=organization_id).exclude(
        status__in=HIDDEN_STATUSES).select_related('user').prefetch_related('role_assignments')


_visible_members = visible_members


def _pending_invitations(organization_id, now):
    from .invitations import pending_invitations
    return pending_invitations(organization_id, now)


def _group_models(team):
    from .group_model_policy import current_group_model_policy
    policy = current_group_model_policy(team)
    if policy is None:
        return {'revision': None, 'allowed_models': None, 'default_model': '', 'follows_company_catalog': True}
    # A null allowed list follows the company catalog; an empty list allows no model (ADR 0083).
    return {'revision': policy.revision, 'allowed_models': policy.allowed_models,
            'default_model': policy.default_model, 'follows_company_catalog': policy.allowed_models is None}


def _group_members(team):
    from .groups import active_memberships
    ids = list(active_memberships(team).values_list('subject_id', flat=True)[:500])
    rows = Membership.objects.filter(pk__in=ids).select_related('user')
    return sorted(({'subject': str(row.pk), 'name': display_name(row.user)} for row in rows),
                  key=lambda item: item['name'].lower())


def _team(organization_id, target):
    team = Team.objects.filter(pk=target, organization_id=organization_id, active=True).first()
    if team is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    return team


def _choices(organization):
    from .group_model_policy import model_choices
    return model_choices(organization)


def _selection(organization):
    from .model_selection import current_model_selection
    record = current_model_selection(organization)
    if record is None:
        return {'revision': None, 'transport': 'default', 'local_model': '', 'endpoint': None}
    return {'revision': record.revision, 'transport': record.transport, 'local_model': record.local_model,
            'endpoint': None if record.endpoint_id is None else str(record.endpoint_id)}


# The API origin of each provider a proposed model can name, as the Models page presets store them.
MODEL_ORIGINS = {'anthropic': 'https://api.anthropic.com', 'openai': 'https://api.openai.com'}
_SUGGESTED_KEY_HOSTS = (
    ('generativelanguage.googleapis.com', 'Google Gemini'),
    ('openrouter.ai', 'OpenRouter'),
    ('api.deepseek.com', 'DeepSeek'),
    ('api.moonshot.ai', 'Moonshot Kimi'),
    ('api.groq.com', 'Groq'),
    ('api.x.ai', 'xAI'),
    ('api.mistral.ai', 'Mistral'),
    ('api.together.xyz', 'Together AI'),
)


def _add_model_endpoint(changes):
    provider = changes['provider']
    if provider in MODEL_ORIGINS:
        return provider, MODEL_ORIGINS[provider]
    kind = 'openai' if provider == 'openai_compatible' else provider
    return kind, changes['base_url']


def _suggested_key_name(organization, provider, base_url, model_name):
    from .models import ModelKey
    if provider == 'anthropic':
        base = 'Anthropic'
    elif provider == 'openai':
        base = 'OpenAI'
    else:
        host = (urlsplit(base_url).hostname or '').lower()
        if ((host.startswith('bedrock-mantle.') and host.endswith('.api.aws'))
                or (host.startswith('bedrock') and host.endswith('.amazonaws.com'))):
            base = 'AWS Bedrock'
        elif 'dashscope' in host:
            base = 'Alibaba DashScope'
        else:
            base = next((label for pattern, label in _SUGGESTED_KEY_HOSTS if host == pattern),
                        host or model_name or 'API Key')
    base = base[:64]
    existing = set(ModelKey.objects.filter(organization=organization).values_list('name', flat=True))
    if base not in existing:
        return base
    for index in range(2, 100):
        suffix = f' {index}'
        candidate = base[:64 - len(suffix)] + suffix
        if candidate not in existing:
            return candidate
    return base


def _model_labels_now(organization):
    from .model_endpoints import current_model_endpoints
    return sorted(record.label for record in current_model_endpoints(organization))


def _read(member, call, now):
    organization = member.organization
    kind = ReadKind(call.arguments['kind'])
    if kind in CLIENT_KINDS:
        # A client-answered read: the rows stay in the data plane, and the website panel answers from the node.
        return {'kind': kind.value, 'answered_by': 'client'}
    if kind not in _OPEN_KINDS:
        # docs/editions.md: a read kind that an admin tool kind registered.
        return {'kind': kind.value, **_kinds(kind).read(member, call, now)}
    from .admin_access_reads import INSPECT_READS as ACCESS_READS
    from .admin_settings_reads import INSPECT_READS, LIST_READS
    settings_read = (LIST_READS if call.operation is Operation.LIST else {**INSPECT_READS, **ACCESS_READS}).get(kind)
    if settings_read is not None:
        # Settings reads, metadata only.
        return {'kind': kind.value, **settings_read(member, call)}
    if kind is ReadKind.ANNOUNCEMENTS:
        from .admin_announcements import read
        return {'kind': kind.value, **read(member, call, now)}
    if call.operation is Operation.LIST and kind in CATALOG_READS:
        return {'kind': kind.value, 'rows': CATALOG_READS[kind](organization)}
    if call.operation is Operation.LIST:
        cursor = call.arguments.get('cursor')
        if kind is ReadKind.MEMBERS:
            rows = _visible_members(organization.pk)
            if 'status' in call.arguments['filters']:
                rows = rows.filter(status=call.arguments['filters']['status'])
            return {'kind': kind.value, **_page(rows, cursor, _member_row)}
        if kind is ReadKind.INVITATIONS:
            rows = _pending_invitations(organization.pk, now).select_related('invited_by')
            return {'kind': kind.value, **_page(rows, cursor, lambda row: {
                'invitation': str(row.pk), 'email': row.email, 'expires_at': row.expires_at.isoformat(),
                'invited_by': display_name(row.invited_by)})}
        rows = Team.objects.filter(organization=organization, active=True)
        return {'kind': kind.value, **_page(rows, cursor, lambda team: {
            'group': str(team.pk), 'name': team.name, 'models': _group_models(team)})}
    if kind is ReadKind.MEMBERS:
        row = _visible_members(organization.pk).filter(pk=call.arguments['target']).first() if _uuid(
            call.arguments['target']) else None
        if row is None:
            raise AdminCommandError(Failure.NOT_FOUND)
        return {'kind': kind.value, 'member': _member_row(row)}
    if kind is ReadKind.GROUPS:
        from .group_model_policy import describe_group_model_keys
        team = _team(organization.pk, call.arguments['target'])
        choices = _choices(organization)
        models = _group_models(team)
        current_keys = {choice['key'] for choice in choices}
        carried_keys = [key for key in (*(models['allowed_models'] or ()), models['default_model'])
                        if key and key not in current_keys]
        answer = {'kind': kind.value, 'group': str(team.pk), 'name': team.name, 'revision': team.revision,
                  'members': _group_members(team), 'models': models, 'choices': choices}
        if carried_keys:
            answer['models'] = {**models, 'unavailable_models': describe_group_model_keys(organization, carried_keys)}
        return answer
    if kind is ReadKind.COMPANY_MODEL:
        selection = _selection(organization)
        key = _key_of(selection)
        # The name the Models tab shows, so an answer never quotes an endpoint identifier.
        value = {'kind': kind.value, **selection, 'current': {'key': key, 'label': _model_labels(organization).get(key, key) if key else 'No model'},
                 'choices': _choices(organization)}
        from .company_prices import current as current_prices, extension_prices
        if not extension_prices():
            # docs/editions.md owner decision of 2026-11-25: the open edition's company prices and the revision
            # that a price change binds; an edition with a price policy extension reads them with that policy.
            revision, own = current_prices(organization)
            value['model_prices'] = {'revision': revision, 'rates': own,
                                     'unit': 'micro_usd per million tokens; 1,000,000 is 1 US dollar'}
        return value
    if kind is ReadKind.CONNECTOR:
        from .admin_setup_helpers import connector_view
        return {'kind': kind.value, **connector_view(
            member, call.arguments['target'], call.arguments.get('cursor'), call.arguments.get('include_schemas', False))}
    if kind is ReadKind.NETWORK_POLICY:
        return {'kind': kind.value, **_network_policy_view(organization, call.arguments.get('cursor'))}
    raise AdminCommandError(Failure.UNKNOWN_OPERATION)


def audience_view(organization_id, audience):
    from .teams import team_names
    if audience == 'everyone':
        return {'audience': 'everyone', 'audience_names': ['Everyone']}
    return {'audience': sorted(audience), 'audience_names': team_names(organization_id, audience)}


_audience_view = audience_view


def _connector_rows(organization):
    # Only connectors the assistant can change; a removed one or a
    # stored non-MCP row (ADR 0128) is not offered to the model.
    from .connector_endpoints import MCP, current_connectors
    return [{'label': row.label, 'kind': row.kind, 'origin': row.origin, 'enabled': row.enabled,
             'revision': row.revision, 'credential_mode': row.credential_mode, 'route': row.route,
             'operations': len(row.operations or []), **_audience_view(organization.pk, row.audience)}
            for row in current_connectors(organization)
            if row.kind == MCP and not getattr(row, 'removed', False)][:100]


def _plugin_rows(organization):
    from .company_plugins import current_company_plugins
    return [{'name': row.name, 'enabled': row.enabled, 'revision': row.revision, 'tools': list(row.tools or []),
             'scan_verdict': row.scan_verdict, **_audience_view(organization.pk, row.audience)}
            for row in current_company_plugins(organization)][:100]


def _skill_rows(organization):
    from .models import TenantSkillRevision
    rows = TenantSkillRevision.objects.filter(organization=organization).order_by('name', '-revision')[:100]
    return [{'skill': str(row.pk), 'name': row.name, 'revision': row.revision, 'state': row.state,
             'trust_level': row.trust_level, 'scan_verdict': row.scan_verdict,
             **_audience_view(organization.pk, row.audience if row.audience == 'everyone' else list(row.audience or []))}
            for row in rows]


CATALOG_READS = {ReadKind.CONNECTORS: _connector_rows, ReadKind.PLUGINS: _plugin_rows, ReadKind.SKILLS: _skill_rows}


def _access_preview(organization_id, current, changes):
    """Before and after of a connector or plugin's enabled flag and audience."""
    from .teams import audience_team_ids
    audience = changes.get('audience', current.audience)
    if audience != 'everyone':
        carried = current.audience if isinstance(current.audience, list) else ()
        try:
            audience = audience_team_ids(organization_id, audience, carried=carried)
        except ValidationError as error:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, error.messages[0]) from None
    enabled = changes.get('enabled', current.enabled)
    before = _audience_view(organization_id, current.audience)
    after = _audience_view(organization_id, audience)
    widened = (enabled and not current.enabled) or (after['audience'] == 'everyone' and before['audience'] != 'everyone') \
        or (after['audience'] != 'everyone' and before['audience'] != 'everyone'
            and not set(after['audience']) <= set(before['audience']))
    return {'before': {'enabled': current.enabled, 'audience_names': before['audience_names']},
            'after': {'enabled': enabled, 'audience_names': after['audience_names']},
            'audience': after['audience'], 'enabled': enabled,
            'warning': 'More people get this tool after the change.' if widened else '',
            'consequence': 'Agents follow the change within a few minutes.'}


NETWORK_FIELDS = ('mode', 'company_defaults', 'company_restrictions', 'company_locks', 'team_grants',
                  'company_address_grants', 'company_address_restrictions', 'company_address_locks',
                  'team_address_grants')


def _network_fields(document):
    from copy import deepcopy
    return {field: deepcopy(getattr(document, field)) for field in NETWORK_FIELDS}


def _network_policy_view(organization, cursor=None):
    from .hostname_policy import current_hostname_policy
    document = current_hostname_policy(organization)
    if document is None:
        return {'revision': None, 'note': 'No network policy is saved yet; save one on the Network tab first.'}
    names = dict(Team.objects.filter(organization=organization).values_list('pk', 'name'))
    groups = [{'group': key, 'name': names.get(UUID(key), 'Removed group'), 'hosts': sorted(hosts)[:200]}
              for key, hosts in sorted((document.team_grants or {}).items())]
    return {'revision': document.revision, 'mode': document.mode,
            'company_defaults': list(document.company_defaults or [])[:200],
            'company_restrictions': list(document.company_restrictions or [])[:200],
            'company_locks': list(document.company_locks or [])[:200], 'group_grants': groups,
            **_address_page(document, cursor)}


def _address_page(document, cursor):
    from copy import deepcopy
    from .admin_setup_helpers import page
    items = []
    for field in ('company_address_grants', 'company_address_restrictions', 'company_address_locks'):
        items.extend({'scope': field, **deepcopy(rule)} for rule in getattr(document, field) or [])
    for group, rules in sorted((document.team_address_grants or {}).items()):
        items.extend({'scope': 'group_grants', 'group': group, **deepcopy(rule)} for rule in rules)
    metadata = page(items, document.revision, cursor, size=32)
    return {'address_rules': metadata['total'], 'address_entries': metadata['rows'],
            **({'cursor': metadata['cursor']} if 'cursor' in metadata else {})}


def _key_of(selection):
    """A company model selection as the key of its model choice; '' for no
    model (ADR 0200: a removed built-in selection is no model)."""
    return f"endpoint:{selection['endpoint']}" if selection['transport'] == 'endpoint' else ''


def _model_labels(organization):
    """Each current company model's key and the name the Models tab shows for it."""
    return {choice['key']: choice['label'] for choice in _choices(organization)}


def _delta_text(document, result):
    from .network_delta import counts_summary
    if not any(result['counts'].values()):
        if document.mode == 'allow-all':
            return 'None: in allow-all mode every host is already reachable, so grants do not change access.'
        return 'None: no member gains or loses access.'
    return counts_summary(result['counts'])


def _network_candidate(member, organization, call):
    """The complete next network policy with one list changed, its delta,
    and the delta's confirmation token, as the Network tab computes them."""
    from .hostname_policy import current_hostname_policy
    from .network_delta import candidate_document, confirm_token, policy_delta, refusal_message
    document = current_hostname_policy(organization)
    if document is None:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Save a network policy on the Network tab first.')
    _expected(document.revision, call)
    changes = call.arguments['changes']
    fields = _network_fields(document)
    target = call.arguments.get('target')
    if changes['list'] == 'group_grants':
        if target is None:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Name the group whose access changes.',
                                    field='group', reason=Reason.MISSING)
        team = _team(organization.pk, target)
        key = str(team.pk)
        before = sorted(fields['team_grants'].get(key, []))
        after = sorted((set(before) | set(changes['add'])) - set(changes['remove']))
        if after:
            fields['team_grants'][key] = after
        else:
            fields['team_grants'].pop(key, None)
        where = f'group {team.name}'
    else:
        if target is not None:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, field='group', reason=Reason.CONFLICT)
        before = sorted(fields[changes['list']] or [])
        after = sorted((set(before) | set(changes['add'])) - set(changes['remove']))
        fields[changes['list']] = after
        where = changes['list'].replace('_', ' ')
    try:
        result = policy_delta(organization, candidate_document(organization, **fields))
    except ValidationError as error:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, error.messages[0]) from None
    if result['refused']:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, refusal_message(result))
    return document, fields, result, confirm_token(result), where, before, after


def is_uuid(value):
    try:
        UUID(value)
    except (TypeError, ValueError):
        return False
    return True


_uuid = is_uuid


def _invitation_state(organization_id, emails, now):
    by_user, by_email = Q(), Q()
    for email in emails:
        by_user |= Q(user__email__iexact=email)
        by_email |= Q(email__iexact=email)
    if (_visible_members(organization_id).filter(by_user).exists()
            or _pending_invitations(organization_id, now).filter(by_email).exists()):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                'An address is already a member or already has a pending invitation.')
    return digest({'emails': emails, 'new': True})


def expected_revision(current, call):
    if call.arguments['expected_revision'] != current:
        raise AdminCommandError(Failure.STALE_REVISION)


_expected = expected_revision


def expected_price_revision(current, call):
    """A revision of the company prices, where 0 and an absent value both mean "none yet"
    (``tenancy.company_prices.same_revision``), as inspect gives 0 and the tool schema says to use 0."""
    from .company_prices import same_revision
    if not same_revision(call.arguments['expected_revision'], current):
        raise AdminCommandError(Failure.STALE_REVISION)


_expected_price = expected_price_revision


def _bind_invite_members(member, call, now):
    emails = call.arguments['changes']['emails']
    state = _invitation_state(member.organization.pk, emails, now)
    return state, {'before': {}, 'after': {'invite': emails, 'role': 'Member',
                                            'expires_hours': INVITATION_HOURS},
                   'consequence': 'Each address receives a one-time sign-in invitation as an ordinary member.'}


def _bind_announcement(member, call, now):
    from .admin_announcements import bind
    return bind(member, call, now)


def _bind_revoke_invitation(member, call, now):
    row = _pending_invitations(member.organization.pk, now).filter(pk=call.arguments['target']).first()
    if row is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    return digest({'invitation': str(row.pk), 'expires_at': row.expires_at.isoformat()}), {
        'target': {'name': row.email}, 'before': {'state': 'pending'}, 'after': {'state': 'revoked'},
        'consequence': 'The sign-in link stops working at once. Invite them again to give them a new link.'}


def _bind_group_models(member, call, now):
    from .group_model_policy import describe_group_model_keys
    organization = member.organization
    changes = call.arguments['changes']
    team = _team(organization.pk, call.arguments['target'])
    current = _group_models(team)
    _expected(current['revision'], call)
    labels = _model_labels(organization)
    carried = set(current['allowed_models'] or ())
    carried_default = {current['default_model']} if current['default_model'] else set()
    if not set(changes['allowed_models'] or ()) <= (set(labels) | carried) or (
            changes['default_model'] and changes['default_model'] not in labels
            and changes['default_model'] not in carried_default):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Choose current company models.')
    if changes['default_model'] and changes['allowed_models'] is not None and (
            changes['default_model'] not in changes['allowed_models']):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'The group default must be one of its allowed models.')
    extra = [key for key in (*(changes['allowed_models'] or ()), *(current['allowed_models'] or ()),
                             changes['default_model'], current['default_model'])
             if key and key not in labels]
    unavailable = describe_group_model_keys(organization, extra)

    def display(key):
        if key in labels:
            return labels[key]
        info = unavailable.get(key)
        return f"{info['label']} ({info['unavailable']})" if info else key

    def named(models):
        return {'allowed_models': None if models['allowed_models'] is None
                else [display(key) for key in models['allowed_models']],
                'default_model': display(models['default_model']) if models['default_model'] else ''}

    return digest({'group': str(team.pk), 'revision': current['revision']}), {
        'target': {'group': str(team.pk), 'name': team.name},
        'before': named(current), 'after': named(changes),
        'warning': ('Members of this group will be able to use no model.' if changes['allowed_models'] == [] else ''),
        'consequence': ("Within a few minutes, this group follows the company's model list."
                        if changes['allowed_models'] is None
                        else "Within a few minutes, agents of this group's members may use only the allowed models.")}


def _bind_member_change(member, call, now):
    from .member_status import checked_target
    action = Action(call.arguments['action'])
    changes = call.arguments['changes']
    try:
        # set_roles refuses only a change that drops the last owner or security
        # administrator, so a role proposal does not apply the status rule's blanket protection.
        target = checked_target(member, call.arguments['target'],
                                protect_last=action is Action.SET_MEMBER_STATUS)
    except (ValueError, Membership.DoesNotExist):
        raise AdminCommandError(Failure.NOT_FOUND) from None
    except ValidationError as error:
        raise AdminCommandError(Failure.NOT_PERMITTED, error.messages[0]) from None
    name = display_name(target.user)
    if action is Action.SET_MEMBER_STATUS:
        return digest({'member': str(target.pk), 'status': target.status, 'roles': target.role_revision}), {
            'target': {'subject': str(target.pk), 'name': name},
            'before': {'status': target.status}, 'after': {'status': changes['status']},
            'warning': ('Suspending signs them out within a few minutes and removes their agents '
                        'from every room.' if changes['status'] == 'suspended' else ''),
            'consequence': 'Their records are kept.'}
    _expected(target.role_revision, call)
    return digest({'member': str(target.pk), 'roles': target.role_revision}), {
        'target': {'subject': str(target.pk), 'name': name},
        'before': {'roles': sorted(target.assigned_roles)}, 'after': {'roles': changes['roles']},
        'warning': 'Roles decide what this person can see and change in the company.',
        'consequence': 'Access changes take effect within a few minutes.'}


def _bind_save_group(member, call, now):
    organization = member.organization
    changes = call.arguments['changes']
    target = call.arguments.get('target')
    if target is None:
        _expected(None, call)
        current_ids, team, name_before = [], None, ''
    else:
        team = _team(organization.pk, target)
        _expected(team.revision, call)
        current_ids = [item['subject'] for item in _group_members(team)]
        name_before = team.name
    # Only an active member can be added; any current member, suspended too, can be removed.
    added = {str(pk) for pk in _visible_members(organization.pk).filter(
        pk__in=changes['add'], status=Membership.Status.ACTIVE).values_list('pk', flat=True)}
    if added != set(changes['add']) or not set(changes['remove']) <= set(current_ids):
        raise AdminCommandError(Failure.NOT_FOUND)
    after_ids = sorted((set(current_ids) | set(changes['add'])) - set(changes['remove']))
    if after_ids != sorted(current_ids) and not member.has_capability(C.SECURITY):
        # The same rule save_group applies at confirmation, stated before the administrator opens the review page.
        raise AdminCommandError(Failure.NOT_PERMITTED, 'A Security administrator must change group membership '
                                                       'because it affects access and restrictions.')
    names = {str(row.pk): display_name(row.user) for row in Membership.objects.filter(
        pk__in=[*after_ids, *current_ids]).select_related('user')}
    return digest({'group': target, 'revision': None if team is None else team.revision}), {
        'target': {'name': changes['name']} if team is None else {'group': str(team.pk), 'name': team.name},
        'before': {} if team is None else {'name': name_before, 'members': sorted(names[item] for item in current_ids)},
        'after': {'name': changes['name'], 'members': sorted(names[item] for item in after_ids)},
        'subjects': after_ids,
        'warning': 'Group membership decides access and restrictions.' if after_ids != sorted(current_ids) else '',
        'consequence': 'Access changes take effect within a few minutes.'}


def _bind_connector(member, call, now):
    from .connector_endpoints import current_connector
    organization = member.organization
    current = current_connector(organization, call.arguments['target'])
    if current is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    if getattr(current, 'removed', False):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                'This connector was removed. Add it again on the Connectors tab first.')
    _expected(current.revision, call)
    return digest({'connector': current.label, 'revision': current.revision}), {
        'target': {'name': f'connector {current.label}'},
        **_access_preview(organization.pk, current, call.arguments['changes'])}


def _bind_connector_setup(member, call, now):
    from .admin_connector_setup import setup_preview
    return setup_preview(member, Action(call.arguments['action']), call)


def _bind_connector_tools(member, call, now):
    from .admin_setup_helpers import connector, tools_preview
    record = connector(member, call.arguments['target'], call.arguments['expected_revision'])
    return digest({'connector': record.label, 'revision': record.revision}), tools_preview(
        member, record, call.arguments['changes'])


def _bind_network_addresses(member, call, now):
    from .admin_setup_helpers import address_candidate
    document, _, result, token, name, before, after = address_candidate(member, call)
    return digest({'network': document.revision, 'delta': token}), {
        'target': {'name': f'network group {name}'}, 'before': {'addresses': before},
        'after': {'addresses': after}, 'delta': _delta_text(document, result),
        'warning': 'Network access changes only for members of this group.',
        'consequence': 'Computers follow the new rules within a few minutes.'}


def _bind_plugin(member, call, now):
    from .company_plugins import current_company_plugin
    organization = member.organization
    current = current_company_plugin(organization, call.arguments['target'])
    if current is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    _expected(current.revision, call)
    return digest({'plugin': current.name, 'revision': current.revision}), {
        'target': {'name': f'plugin {current.name}'},
        **_access_preview(organization.pk, current, call.arguments['changes'])}


def _bind_network_hosts(member, call, now):
    document, _, result, token, where, before, after = _network_candidate(member, member.organization, call)
    return digest({'network': document.revision, 'delta': token}), {
        'target': {'name': f'network {where}'}, 'before': {'hosts': before}, 'after': {'hosts': after},
        'delta': _delta_text(document, result),
        'warning': 'Network access changes for the members this rule covers.',
        'consequence': 'Computers follow the new rules within a few minutes.'}


def _bind_skill_state(member, call, now):
    from .models import TenantSkillRevision
    changes = call.arguments['changes']
    row = TenantSkillRevision.objects.filter(
        organization=member.organization, pk=call.arguments['target'],
    ).first()
    if row is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    needed = {'published': (TenantSkillRevision.State.CANDIDATE, TenantSkillRevision.State.VERIFIED),
              'retired': (TenantSkillRevision.State.PUBLISHED,)}
    if row.state not in needed[changes['state']]:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                f'Only a {" or ".join(needed[changes["state"]])} skill can become {changes["state"]}.')
    return digest({'skill': str(row.pk), 'state': row.state}), {
        'target': {'name': f'{row.name} revision {row.revision}'},
        'before': {'state': row.state}, 'after': {'state': changes['state']}, 'reason': changes['reason'],
        'warning': ('Published skills are offered to the agents of their audience.' if changes['state'] == 'published'
                    else 'Retiring is permanent. A retired revision cannot be published again.'),
        'consequence': 'Agents follow the change on their next turn.'}


def _bind_company_model(member, call, now):
    organization = member.organization
    current = _selection(organization)
    _expected(current['revision'], call)
    labels = _model_labels(organization)
    key = _key_of(call.arguments['changes'])
    if key not in labels:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Choose one of the current company models.')
    return digest({'selection': current['revision']}), {
        'before': {'model': labels.get(_key_of(current), _key_of(current)) or 'No model'},
        'after': {'model': labels[key]},
        'consequence': "The company's agents answer with this model from their next turn."}


def _bind_model_rate(member, call, now):
    # docs/editions.md owner decision of 2026-11-25: the prices of the price policy of an extension, and the
    # company's own prices in the open edition (tenancy.company_prices).
    from .company_prices import current, estimated, revision_key
    from .edition_text import text
    changes = call.arguments['changes']
    revision, own = current(member.organization)
    _expected_price(revision, call)
    model = changes['model']
    if changes['rates'] is None and model not in own:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'The company has no own price for this model.')
    if changes['rates'] is not None and model not in own and len(own) >= 64:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'The company can set its own price for at most 64 models.')
    listed = estimated(None, model)
    return digest({revision_key(): revision}), {
        'target': {'model': model}, 'before': {'rates': own.get(model)}, 'after': {'rates': changes['rates']},
        'reason': changes['reason'],
        'consequence': ('Applies from each member\'s next message.' if changes['rates'] is not None else
                        'The model returns to ' + (text('admin.default_price') if listed is not None
                                                   else _no_price_text()))}


def _bind_add_model(member, call, now):
    from workspaces.model_endpoint import CONTEXT_TOKENS, OUTPUT_TOKENS, endpoint_key_provider
    from .model_access import origin_allowed
    from .model_endpoints import _binding_key, _check_display_name
    from .model_provider_keys import current_key
    from .models import ModelProviderKey
    organization = member.organization
    changes = call.arguments['changes']
    kind, base_url = _add_model_endpoint(changes)
    if not origin_allowed(organization, base_url):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                'Company security restrictions do not permit this provider origin.')
    labels = _model_labels_now(organization)
    if changes['name'] in labels:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'A company model already has this name.')
    try:
        _check_display_name(organization, changes['name'], changes['name'])
    except ValidationError as error:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                error.messages[0] if error.messages else None) from None
    key_provider = endpoint_key_provider(kind, base_url)
    key_entry = None
    if changes.get('model_key'):
        try:
            bound = _binding_key(member, kind, base_url, True, changes['model_key'])
        except ValidationError as error:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                    error.messages[0] if error.messages else None) from None
        authentication = bound.named_key.name
    elif changes['provider'] in ('anthropic', 'openai'):
        default_key = current_key(organization, key_provider)
        if default_key is not None:
            authentication = f'{default_key.named_key.name} (company default)'
        elif changes['provider'] == 'anthropic' and not settings.MODEL_PROVIDER_KEYS_ENABLED:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Your company has no active Anthropic key.')
        else:
            if settings.MODEL_PROVIDER_KEYS_ENABLED:
                key_entry = {
                    'provider': key_provider,
                    'provider_label': f'{ModelProviderKey.Provider(key_provider).label} key',
                    'suggested_name': _suggested_key_name(organization, changes['provider'], base_url, changes['name']),
                    'required': changes['provider'] == 'anthropic',
                }
            authentication = ('Enter an Anthropic key below' if changes['provider'] == 'anthropic'
                              else 'None yet (optional: enter below or add in Admin › Models)')
    elif changes['provider'] == 'openai_compatible':
        # Never bind a default OpenAI-compatible key to another third-party host without explicit selection.
        if settings.MODEL_PROVIDER_KEYS_ENABLED:
            key_entry = {
                'provider': key_provider,
                'provider_label': f'{ModelProviderKey.Provider(key_provider).label} key',
                'suggested_name': _suggested_key_name(organization, 'openai_compatible', base_url, changes['name']),
                'required': False,
            }
            authentication = 'None yet (enter below or add later in Admin › Models)'
        else:
            authentication = 'No key'
    else:
        authentication = 'No key'
    after = {'provider': changes['provider']}
    if changes['provider'] not in MODEL_ORIGINS:
        after['base_url'] = base_url
    after.update({
        'model': changes['model'],
        'authentication': authentication,
        'context_tokens': changes['context_tokens'],
        'max_output_tokens': changes['max_output_tokens'],
        'enabled': False,
    })
    if key_entry is not None and key_entry['required']:
        lead = 'It is added turned off. Enter an Anthropic API key below, or add one in Admin › Models first.'
    elif key_entry is not None:
        lead = 'It is added turned off. Enter an API key below now, or add one later in Admin › Models.'
    elif changes['provider'] in ('ollama', 'llama-server'):
        lead = 'It is added turned off with no API key.'
    else:
        lead = "It is added turned off, with the company's key for this provider."
    preview = {
        'target': {'name': changes['name']},
        'before': {},
        'after': after,
        'warning': lead + ''.join(
            f' The platform uses at most {most:,} tokens of {kind_name}, so a larger limit of the model is lowered to it.'
            for kind_name, most, value in (('context', CONTEXT_TOKENS[1], changes['context_tokens']),
                                           ('reply', OUTPUT_TOKENS[1], changes['max_output_tokens']))
            if value == most),
        'consequence': 'Open Admin › Models to test the connection, or ask me to enable it once ready. '
                       'Then groups can allow it and agents can use it.',
    }
    if key_entry is not None:
        preview['key_entry'] = key_entry
    return digest({'models': labels}), preview


def _bind_model_status(member, call, now):
    from .model_access import allowed, origin_allowed
    from .model_endpoints import _binding_key, is_current
    from .models import ModelEndpoint
    organization = member.organization
    record = ModelEndpoint.objects.select_related('key__named_key').filter(
        pk=call.arguments['target'], organization_id=organization.pk, removed=False,
    ).first()
    if record is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    if not is_current(record):
        raise AdminCommandError(Failure.STALE_REVISION)
    _expected(record.revision, call)
    enabled = call.arguments['changes']['enabled']
    if enabled:
        if not origin_allowed(organization, record.base_url) or not allowed(
                organization, f'endpoint:{record.pk}', endpoint=record):
            raise AdminCommandError(Failure.NOT_PERMITTED,
                                    'Company security restrictions do not permit enabling this model.',
                                    reason=Reason.OPERATION_RULE)
        try:
            _binding_key(member, record.kind, record.base_url, record.key is not None,
                         record.key.named_key_id if record.key is not None else None)
        except ValidationError as error:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                    error.messages[0] if error.messages else None) from None
    return digest({'endpoint': str(record.pk), 'revision': record.revision}), {
        'target': {'endpoint': str(record.pk), 'name': record.name, 'model': record.model},
        'before': {'enabled': record.enabled},
        'after': {'enabled': enabled},
        'warning': ('' if enabled else
                    'Members and groups using this model will no longer be able to start new turns with it.'),
        'consequence': ('Confirming runs a connection test first, then enables this model so groups can allow it and '
                        'agents can use it.' if enabled else
                        'Existing conversations remain readable. Choose another model for your company or affected '
                        'groups if needed.'),
    }


def _bind_model_tuning(member, call, now):
    from .model_access import allowed
    from .model_endpoint_tuning import validate_tuned_changes
    from .model_endpoints import is_current
    from .models import ModelEndpoint
    organization = member.organization
    record = ModelEndpoint.objects.filter(
        pk=call.arguments['target'], organization_id=organization.pk, removed=False,
    ).first()
    if record is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    if not is_current(record):
        raise AdminCommandError(Failure.STALE_REVISION)
    _expected(record.revision, call)
    if not allowed(organization, f'endpoint:{record.pk}', endpoint=record):
        raise AdminCommandError(Failure.NOT_PERMITTED,
                                'Company security restrictions do not permit editing this model.',
                                reason=Reason.OPERATION_RULE)
    try:
        validated = validate_tuned_changes(record, call.arguments['changes'])
    except ValidationError as error:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                error.messages[0] if error.messages else None) from None
    before = {field: getattr(record, field) for field in validated}
    return digest({'endpoint': str(record.pk), 'revision': record.revision}), {
        'target': {'endpoint': str(record.pk), 'name': record.name, 'model': record.model},
        'before': before, 'after': validated,
        'consequence': 'Agents using this model follow the updated settings from their next turn.'}


def _bind_model_limits(member, call, now):
    from .model_access import allowed
    from .model_endpoints import is_current
    from .models import ModelEndpoint
    organization = member.organization
    items = call.arguments['changes']['models']
    records = []
    before_models = []
    after_models = []
    needs_self_hosted_warning = False
    for item in items:
        record = ModelEndpoint.objects.filter(
            pk=item['endpoint'], organization_id=organization.pk, removed=False,
        ).first()
        if record is None:
            raise AdminCommandError(Failure.NOT_FOUND)
        new_context = item.get('context_tokens', record.context_tokens)
        new_output = item.get('max_output_tokens', record.max_output_tokens)
        changed = {field: value for field, value in (
            ('context_tokens', new_context), ('max_output_tokens', new_output))
            if field in item and value != getattr(record, field)}
        if not changed:
            continue
        if not is_current(record) or record.revision != item['expected_revision']:
            raise AdminCommandError(Failure.STALE_REVISION)
        if not allowed(organization, f'endpoint:{record.pk}', endpoint=record):
            raise AdminCommandError(Failure.NOT_PERMITTED,
                                    'Company security restrictions do not permit editing this model.',
                                    reason=Reason.OPERATION_RULE)
        if record.kind in ('ollama', 'llama-server'):
            needs_self_hosted_warning = True
        if new_output >= new_context:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS,
                                    'The maximum reply length must be smaller than the context size.')
        records.append(record)
        before_models.append({'endpoint': str(record.pk), 'name': record.name, 'model': record.model,
                              **{field: getattr(record, field) for field in changed}})
        after_models.append({'endpoint': str(record.pk), 'name': record.name, 'model': record.model, **changed})
    if not records:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Nothing would change.')
    target = ({'endpoint': str(records[0].pk), 'name': records[0].name, 'model': records[0].model}
              if len(records) == 1 else {'name': f'{len(records)} models'})
    state = digest({'models': sorted([{'endpoint': str(r.pk), 'revision': r.revision} for r in records],
                                     key=lambda item: item['endpoint'])})
    preview = {
        'target': target,
        'before': {'models': before_models},
        'after': {'models': after_models},
        'consequence': ('Agents using this model follow the updated limits from their next turn.'
                        if len(records) == 1 else
                        'Agents using these models follow the updated limits from their next turn.'),
    }
    if needs_self_hosted_warning:
        preview['warning'] = (
            'For a self-hosted model, confirm each limit matches the server’s configured maximum.')
    return state, preview


_BIND_HANDLERS = {
    Action.INVITE_MEMBERS: _bind_invite_members,
    **{action: _bind_announcement for action in ANNOUNCEMENT_ACTIONS},
    Action.REVOKE_INVITATION: _bind_revoke_invitation,
    Action.SET_GROUP_MODELS: _bind_group_models,
    Action.SET_MEMBER_STATUS: _bind_member_change,
    Action.SET_MEMBER_ROLES: _bind_member_change,
    Action.SAVE_GROUP: _bind_save_group,
    Action.SET_CONNECTOR: _bind_connector,
    Action.REGISTER_CONNECTOR: _bind_connector_setup,
    Action.DISCOVER_CONNECTOR_TOOLS: _bind_connector_setup,
    Action.SET_CONNECTOR_TOOLS: _bind_connector_tools,
    Action.SET_NETWORK_ADDRESSES: _bind_network_addresses,
    Action.SET_PLUGIN: _bind_plugin,
    Action.SET_NETWORK_HOSTS: _bind_network_hosts,
    Action.SET_SKILL_STATE: _bind_skill_state,
    Action.SET_COMPANY_MODEL: _bind_company_model,
    Action.SET_MODEL_RATE: _bind_model_rate,
    Action.ADD_MODEL: _bind_add_model,
    Action.APPLY_MODEL_TUNING: _bind_model_tuning,
    Action.SET_MODEL_LIMITS: _bind_model_limits,
    Action.SET_MODEL_STATUS: _bind_model_status,
}


def _bind(member, call, now):
    """The preview and the state digest a proposal is bound to. Confirmation
    recomputes the digest and refuses a change on any difference."""
    action = Action(call.arguments['action'])
    if action not in _OPEN_ACTIONS:
        # docs/editions.md: an action that an admin tool kind registered.
        return _kinds(action).bind(member, call, now)
    handler = _BIND_HANDLERS.get(action)
    if handler is None:
        raise AdminCommandError(Failure.UNKNOWN_OPERATION)
    return handler(member, call, now)


def _propose(principal, call, now, outside_content=()):
    member = _member(principal, lock=True)
    if AdminProposal.objects.filter(membership=member, created_at__gt=now - timedelta(hours=1)).count() \
            >= PROPOSALS_PER_HOUR:
        raise AdminCommandError(Failure.RATE_LIMITED)
    if Action(call.arguments['action']) in (Action.CREATE_ANNOUNCEMENT, Action.EDIT_ANNOUNCEMENT):
        # Only a new proposal is refused for a past start; at confirmation it begins then.
        from .admin_announcements import check_start
        check_start(call, now)
    state, preview = _bind(member, call, now)
    if preview.get('before') and preview.get('before') == preview.get('after'):
        # A proposal that changes nothing is refused, not recorded as applied later.
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Nothing would change.')
    action = Action(call.arguments['action'])
    preview = {'action': action.value, 'capability': action_capability(action).value, **preview}
    kinds = sorted(OUTSIDE_KINDS.intersection(outside_content))
    if kinds:
        # ADR 0209: the mark and, for a high-risk action, the typed confirmation it needs.
        preview['outside_content'] = kinds
        if action in TYPED_PHRASES:
            preview['typed_confirmation'] = TYPED_PHRASES[action]
    token = secrets.token_urlsafe(24)
    proposal = AdminProposal.objects.create(
        organization=member.organization, membership=member, token_sha256=_token_digest(token),
        adapter=principal.adapter.value, credential_id=getattr(principal, 'credential_id', None) or '', action=action.value,
        arguments=call.arguments, command_sha256=call.digest, state_sha256=state,
        role_revision=member.role_revision, preview=preview, created_at=now,
        expires_at=now + timedelta(seconds=PROPOSAL_SECONDS))
    return {'proposal': token, 'preview': preview, 'expires_at': proposal.expires_at.isoformat()}


def _receipt(proposal, now):
    state = proposal.state
    if state == AdminProposal.State.PENDING and now >= proposal.expires_at:
        state = AdminProposal.State.EXPIRED
    return {'action': proposal.action, 'state': state, 'preview': proposal.preview,
            'expires_at': proposal.expires_at.isoformat(), 'outcome': proposal.outcome}


def owned_proposal(member, token, *, lock=False):
    rows = AdminProposal.objects.select_for_update() if lock else AdminProposal.objects
    proposal = rows.filter(token_sha256=_token_digest(token), organization_id=member.organization_id,
                           membership=member).first()
    if proposal is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    return proposal


_owned = owned_proposal


def access_summary(principal):
    """The principal's own current roles and capabilities as plain
    labels, and the read kinds and proposal actions they admit now. It is built
    afresh from the trusted principal on each call, so a changed role revision
    gives empty lists. The model and the client never supply any of it."""
    member = _current(principal)
    held = frozenset() if member is None else principal.current_capabilities()
    return summary_of(member, held, principal.adapter)


def summary_of(member, held, adapter):
    """`access_summary` from a current member that the caller has read, its
    held capabilities, and the adapter. It reads no row."""
    from .capabilities import labels
    known = labels()
    names = dict(Membership.Role.choices)
    roles = [] if member is None else sorted(names[role] for role in member.assigned_roles if role in names)
    offered = [kind for kind in READ_CAPABILITIES if kind is not ReadKind.MY_ACCESS
               # A read that the page answers from the node is offered on the website adapter only.
               and not (adapter is not Adapter.WEBSITE and kind in CLIENT_KINDS)
               # Interactive-only diagnostics (such as model tuning probes) are never offered to routines.
               and not (adapter is Adapter.ROUTINE and kind in INTERACTIVE_ONLY_KINDS)]
    # A routine run reads only, so it is offered no proposal.
    proposals = [] if adapter is Adapter.ROUTINE else sorted(
        action.value for action in ACTION_CAPABILITY if action_capability(action) in held)
    return {'roles': roles, 'capabilities': sorted(known[value] for value in held if value in known),
            'reads': sorted(kind.value for kind in offered if admits(kind, held)),
            'proposals': proposals}


def _tune_model_read(principal, call):
    """ADR 0310: run bounded tuning probes outside any outer database transaction."""
    from .model_access import allowed
    from .model_endpoint_tuning import endpoint_tuning_state, tune_model_endpoint
    from .model_endpoints import is_current, recorded_digest
    from .models import ModelEndpoint
    member = _member(principal)
    record = ModelEndpoint.objects.filter(
        pk=call.arguments['target'], organization_id=member.organization_id, removed=False,
    ).select_related('key').first()
    if record is None or not is_current(record):
        raise AdminCommandError(Failure.NOT_FOUND)
    if not record.enabled:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Enable this model before tuning it.',
                                field='target', reason=Reason.OPERATION_RULE)
    if not allowed(member.organization, f'endpoint:{record.pk}', endpoint=record):
        raise AdminCommandError(Failure.NOT_PERMITTED,
                                'Company security restrictions do not permit tuning this model.',
                                reason=Reason.OPERATION_RULE)
    try:
        test = tune_model_endpoint(member, record=record)
    except ValidationError as error:
        raise AdminCommandError(Failure.UNAVAILABLE, error.messages[0] if error.messages else None) from None
    generation = test.generation if isinstance(test.generation, dict) else {}
    tuning = generation.get('tuning') if isinstance(generation.get('tuning'), dict) else {}
    answer = {
        'kind': ReadKind.MODEL_TUNING.value,
        'endpoint': str(record.pk),
        'name': record.name,
        'model': record.model,
        'revision': record.revision,
        'connection_outcome': test.outcome,
        'status': tuning.get('status') or generation.get('status') or 'not-run',
        'message': tuning.get('message') or generation.get('message') or '',
        'rounds_run': tuning.get('rounds_run', 0),
        'elapsed_ms': tuning.get('elapsed_ms', 0),
        'probes': tuning.get('probes', []),
        'recommendations': tuning.get('recommendations', []),
        'advisories': tuning.get('advisories', []),
        'tuning_state': endpoint_tuning_state(
            record, tuning or None, digest=getattr(test, 'model_digest', '') or recorded_digest(record),
        ),
        'note': ('Up to 8 short test prompts ran (capped at $1.00) and saved no setting changes. '
                 'Use propose_model_tuning with this revision to propose any recommended ergonomic changes.'),
    }
    if generation.get('connection_error'):
        answer['connection_error'] = generation['connection_error']
    return answer


def execute(principal, value, *, now=None, outside_content=()):
    """Run one model-callable operation. There is no apply operation here.

    ADR 0209: `outside_content` names the kinds of workspace content that the
    calling conversation read, from the assistant's own stored records. It is
    never part of the closed call, so the model and the client cannot set it."""
    now = now or timezone.now()
    call = authorize(principal, checked_call(value))
    if principal.adapter is Adapter.ROUTINE and (
            call.operation in (Operation.PROPOSE, Operation.RESULT)
            or ReadKind(call.arguments.get('kind', ReadKind.MY_ACCESS)) in CLIENT_KINDS | INTERACTIVE_ONLY_KINDS):
        # A routine run never prepares a change, runs interactive probes, or answers data-plane reads.
        from .edition_text import text
        raise AdminCommandError(Failure.NOT_PERMITTED, text('admin.routine_read_only'), reason=Reason.OPERATION_RULE)
    if call.operation is Operation.INSPECT and call.arguments['kind'] == ReadKind.MODEL_TUNING.value:
        return _tune_model_read(principal, call)
    with transaction.atomic():
        if call.operation is Operation.PROPOSE:
            return _propose(principal, call, now, outside_content)
        member = _member(principal)
        if call.operation is Operation.RESULT:
            return _receipt(_owned(member, call.arguments['proposal']), now)
        if call.arguments['kind'] == ReadKind.MY_ACCESS:
            return {'kind': ReadKind.MY_ACCESS.value, **access_summary(principal)}
        return _read(member, call, now)


def client_rows(principal, value, rows):
    """Check rows the website panel read from the node for a client-answered
    read before they become the model's tool result."""
    call = authorize(principal, checked_call(value))
    if call.operation not in (Operation.LIST, Operation.INSPECT) or ReadKind(call.arguments['kind']) not in CLIENT_KINDS:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, field='kind', reason=Reason.NOT_ALLOWED_VALUE)
    _member(principal)
    kind = ReadKind(call.arguments['kind'])
    return {'kind': kind.value, 'rows': _kinds(kind).CHECKED_ROWS[kind.value](rows)}


def _decide(proposal, state, outcome, now):
    proposal.state, proposal.outcome, proposal.decided_at = state, outcome, now
    proposal.save(update_fields=['state', 'outcome', 'decided_at'])


def _stored_call(arguments):
    """A stored proposal's arguments as the call that proposed them."""
    return checked_call({'schema': 1, 'operation': Operation.PROPOSE.value, 'arguments': arguments})


def _refused(proposal, code, detail, now):
    _decide(proposal, AdminProposal.State.REFUSED, {'failure': code.value, **({'detail': detail} if detail else {})}, now)


def _confirmation_failure(member, proposal, now):
    from .admin_proposal_checks import proposal_admitted
    if member.role_revision != proposal.role_revision:
        return Failure.STALE_REVISION, None
    if not proposal_admitted(proposal, now, lock=True):
        return Failure.NOT_PERMITTED, None
    try:
        action = Action(proposal.action)
    except ValueError:
        # docs/editions.md: a stored action of a feature group that this edition does not offer fails closed.
        return Failure.UNKNOWN_OPERATION, None
    if action_capability(action) not in capabilities(member):
        return Failure.NOT_PERMITTED, None
    try:
        state, _ = _bind(member, _stored_call(proposal.arguments), now)
    except AdminCommandError as error:
        return error.code, error.detail
    if state != proposal.state_sha256:
        return Failure.STALE_REVISION, None
    return None, None


def _proposal_audit_record(member, proposal, request, composer):
    """The record of a confirmed proposal from its identifier outcome fields (:func:`audit_sink.composed`): the
    stored values of the proposal, the outside-content kinds that it held (ADR 0209), and its typed phrase, which
    confirmation reaches only after the member typed it."""
    preview = proposal.preview if isinstance(proposal.preview, dict) else {}
    kinds = [kind for kind in preview.get('outside_content') or () if kind in OUTSIDE_KINDS]
    return audit_sink.composed('admin.proposal', {
        'tenant': str(member.organization_id), 'member': str(member.pk), 'proposal': str(proposal.pk),
        'action': proposal.action, 'command': proposal.command_sha256, 'method': proposal.adapter,
        'credential': proposal.credential_id or '', 'request': request, 'outside': kinds,
        'phrase': typed_phrase(proposal)}, composer)


def _apply(member, proposal, now, login=None):
    action = Action(proposal.action)
    arguments = proposal.arguments
    changes = arguments['changes']
    if action not in _OPEN_ACTIONS:
        # docs/editions.md: an action that an admin tool kind registered.
        return _kinds(action).apply(member, proposal, now, login)
    if action in ANNOUNCEMENT_ACTIONS:
        # ADR 0208: the management page's own function, with its validation and change record.
        from .admin_announcements import apply
        return apply(member, proposal, now), []
    if action is Action.REVOKE_INVITATION:
        from .invitations import revoke_invitation
        from .models import CohortInvitation
        try:
            invitation = revoke_invitation(member, arguments['target'], now, audit=False)
        except CohortInvitation.DoesNotExist:
            raise ValidationError('This invitation is no longer pending.') from None
        return {'revoked': invitation.email}, []
    if action is Action.INVITE_MEMBERS:
        from .enrollment import EnrollmentDenied, issue_invitation
        issued = []
        try:
            for email in changes['emails']:
                issued.append(issue_invitation(organization=member.organization, actor=member.user, email=email,
                                               expires_at=now + timedelta(hours=INVITATION_HOURS), now=now))
        except EnrollmentDenied:
            raise ValidationError('The invitations could not be created.') from None
        return {'invited': changes['emails']}, issued
    if action is Action.SET_GROUP_MODELS:
        from .group_model_policy import save_group_model_policy
        record = save_group_model_policy(member, arguments['target'], allowed_models=changes['allowed_models'],
                                         default_model=changes['default_model'],
                                         expected_revision=arguments['expected_revision'])
        return {'saved_revision': record.revision, 'publication': 'pending'}, []
    if action is Action.SET_MEMBER_STATUS:
        from .member_status import checked_target, set_member_status
        target = checked_target(member, arguments['target'])
        set_member_status(member, target, changes['status'])
        return {'status': changes['status'], 'publication': 'pending'}, []
    if action is Action.SET_MEMBER_ROLES:
        from .role_authoring import set_roles
        target = set_roles(member, arguments['target'], roles=changes['roles'],
                           expected_revision=arguments['expected_revision'])
        return {'saved_revision': target.role_revision, 'publication': 'pending'}, []
    if action is Action.SAVE_GROUP:
        from .groups import save_group
        team = save_group(member, name=changes['name'], subjects=proposal.preview['subjects'],
                          group=arguments.get('target'), expected_revision=arguments['expected_revision'])
        return {'group': str(team.pk), 'saved_revision': team.revision, 'publication': 'pending'}, []
    if action is Action.SET_CONNECTOR:
        from .connector_endpoints import current_connector, set_connector_access
        current = current_connector(member.organization, arguments['target'])
        record = set_connector_access(member, current, enabled=proposal.preview['enabled'],
                                      audience=proposal.preview['audience'])
        return {'saved_revision': record.revision, 'publication': 'pending'}, []
    if action is Action.SET_PLUGIN:
        from .company_plugins import audience_checked, current_company_plugin, update_company_plugin
        current = current_company_plugin(member.organization, arguments['target'])
        carried = current.audience if isinstance(current.audience, list) else ()
        record = update_company_plugin(member, current, tools=list(current.tools or []), hooks=list(current.hooks or []),
                                       audience=audience_checked(member.organization_id, proposal.preview['audience'],
                                                                 carried=carried),
                                       enabled=proposal.preview['enabled'])
        return {'saved_revision': record.revision, 'publication': 'pending'}, []
    if action in (Action.REGISTER_CONNECTOR, Action.DISCOVER_CONNECTOR_TOOLS):
        from .admin_connector_setup import apply_setup
        return apply_setup(member, action, arguments), []
    if action is Action.SET_CONNECTOR_TOOLS:
        from .admin_setup_helpers import connector
        from .connector_endpoints import set_connector_operations
        record = connector(member, arguments['target'], arguments['expected_revision'])
        updated = set_connector_operations(member, record, changes['operations'], changes['effects'])
        return {'saved_revision': updated.revision, 'publication': 'pending'}, []
    if action is Action.SET_NETWORK_ADDRESSES:
        from .admin_setup_helpers import address_candidate
        from .hostname_policy import create_hostname_policy
        call = _stored_call(arguments)
        _, fields, result, _, _, _, _ = address_candidate(member, call)
        document = create_hostname_policy(member, **fields, delta_counts=result['counts'])
        return {'saved_revision': document.revision, 'publication': 'pending'}, []
    if action is Action.SET_NETWORK_HOSTS:
        from .hostname_policy import create_hostname_policy
        call = _stored_call(arguments)
        _, fields, result, _, _, _, _ = _network_candidate(member, member.organization, call)
        document = create_hostname_policy(member, **fields, delta_counts=result['counts'])
        return {'saved_revision': document.revision, 'publication': 'pending'}, []
    if action is Action.SET_SKILL_STATE:
        from .tenant_skills import publish, retire
        (publish if changes['state'] == 'published' else retire)(member, arguments['target'], reason=changes['reason'])
        return {'state': changes['state'], 'publication': 'pending'}, []
    if action is Action.SET_COMPANY_MODEL:
        from .model_selection import select_model
        record = select_model(member, transport=changes['transport'], local_model=changes['local_model'],
                              endpoint=changes['endpoint'])
        return {'saved_revision': record.revision, 'publication': 'next_turn'}, []
    if action is Action.SET_MODEL_RATE:
        from .company_prices import _price_policy, save
        policy = _price_policy()
        if policy is None:
            # The open edition: the company's own prices alone.
            revision = save(member, model=changes['model'], rates=changes['rates'],
                            expected_revision=arguments['expected_revision'])
            return {'saved_revision': revision, 'publication': 'next_turn'}, []
        # docs/editions.md R5-W: an extension's price part saves the rate in its own policy.
        return policy.save_model_rate(member, changes, arguments['expected_revision']), []
    if action is Action.ADD_MODEL:
        from workspaces.model_endpoint import endpoint_key_provider
        from .model_endpoints import register_model_endpoint
        from .model_provider_keys import _retire, current_key, custody, key_binding, register_key
        extra = getattr(_CONFIRM_STATE, 'pending', None)
        key_spec = extra.pop('key_spec', None) if isinstance(extra, dict) else None
        secret = key_spec.pop('secret', '') if isinstance(key_spec, dict) else ''
        created_key_record = None
        try:
            if key_spec is not None:
                try:
                    created_key_record = register_key(
                        member, secret, provider_workspace=key_spec['name'], key_id=key_spec['name'],
                        provider=key_spec['provider'], name=key_spec['name'],
                    )
                except ValidationError as error:
                    raise KeyInputRefused(error.messages[0] if error.messages else 'Invalid API key.') from None
                except ProviderDenied:
                    raise KeyInputRefused(
                        "We couldn't finish saving the key. Try again in a minute, or add it in Admin › Models."
                    ) from None
                except OSError as error:
                    reserved_key = getattr(error, 'model_provider_key', None)
                    if reserved_key is not None:
                        try:
                            custody({'action': 'retire', 'handle': str(reserved_key.handle),
                                     'binding': key_binding(reserved_key)})
                        except Exception:
                            if isinstance(extra, dict):
                                extra['uncertain_key_record'] = reserved_key
                    raise AdminCommandError(Failure.UNKNOWN_OUTCOME) from None
                if isinstance(extra, dict):
                    extra['created_key_record'] = created_key_record
        finally:
            secret = ''
        kind, base_url = _add_model_endpoint(changes)
        key_provider = endpoint_key_provider(kind, base_url)
        if created_key_record is not None:
            use_key, model_key = True, str(created_key_record.named_key.pk)
        elif changes.get('model_key'):
            use_key, model_key = True, changes['model_key']
        elif changes['provider'] in MODEL_ORIGINS:
            use_key, model_key = current_key(member.organization, key_provider) is not None, None
        else:
            use_key, model_key = False, None
        try:
            record = register_model_endpoint(
                member, label=changes['name'], kind=kind, base_url=base_url,
                model=changes['model'], context_tokens=changes['context_tokens'],
                max_output_tokens=changes['max_output_tokens'], use_key=use_key, model_key=model_key, enabled=False)
        except BaseException:
            if created_key_record is not None:
                if isinstance(extra, dict):
                    extra.pop('created_key_record', None)
                try:
                    _retire(created_key_record)
                except Exception:
                    if isinstance(extra, dict):
                        extra['uncertain_key_record'] = created_key_record
                    raise AdminCommandError(Failure.UNKNOWN_OUTCOME) from None
            raise
        return {'saved_revision': record.revision, 'endpoint': str(record.pk), 'publication': 'pending',
                **({'key_name': created_key_record.named_key.name} if created_key_record is not None else {})}, []
    if action is Action.APPLY_MODEL_TUNING:
        from .model_endpoint_tuning import apply_tuned_settings
        from .models import ModelEndpoint
        record = ModelEndpoint.objects.filter(
            pk=arguments['target'], organization=member.organization, removed=False,
        ).first()
        if record is None:
            raise ValidationError('This model is no longer available.')
        revised = apply_tuned_settings(member, record, revision=arguments['expected_revision'], changes=changes)
        return {'saved_revision': revised.revision, 'endpoint': str(revised.pk), 'publication': 'next_turn'}, []
    if action is Action.SET_MODEL_LIMITS:
        from .model_access import allowed
        from .model_endpoints import carry_selections, is_current, record_test, revise_model_endpoint
        from .models import ModelEndpoint
        updated = []
        for item in changes['models']:
            record = ModelEndpoint.objects.select_related('key').filter(
                pk=item['endpoint'], organization=member.organization, removed=False,
            ).first()
            if record is None:
                raise ValidationError('This model changed before confirmation.')
            new_context = item.get('context_tokens', record.context_tokens)
            new_output = item.get('max_output_tokens', record.max_output_tokens)
            if new_context == record.context_tokens and new_output == record.max_output_tokens:
                continue
            if not is_current(record) or record.revision != item['expected_revision']:
                raise ValidationError('This model changed before confirmation.')
            if not allowed(member.organization, f'endpoint:{record.pk}', endpoint=record):
                raise ValidationError('Company security restrictions do not permit editing this model.')
            revised = revise_model_endpoint(
                member, record, kind=record.kind, base_url=record.base_url, model=record.model,
                context_tokens=new_context, max_output_tokens=new_output,
                use_key=record.key is not None, enabled=record.enabled, probed=False)
            if record.kind in ('ollama', 'llama-server') and record.enabled:
                prev_test = record.tests.filter(outcome='reachable').order_by('-tested_at', '-pk').first()
                if prev_test is not None:
                    record_test(member, revised, {
                        'outcome': prev_test.outcome, 'server_version': prev_test.server_version,
                        'model_digest': prev_test.model_digest, 'model_path': prev_test.model_path,
                        'thinking': prev_test.thinking, 'efforts': prev_test.efforts,
                    })
                carry_selections(member, record, revised)
            updated.append({'endpoint': str(revised.pk), 'saved_revision': revised.revision})
        if not updated:
            raise ValidationError('Nothing would change.')
        return {'endpoints': updated, 'saved_revision': updated[0]['saved_revision'],
                'endpoint': updated[0]['endpoint'], 'publication': 'next_turn'}, []
    if action is Action.SET_MODEL_STATUS:
        from .model_endpoints import record_test, set_enabled
        from .models import ModelEndpoint
        extra = getattr(_CONFIRM_STATE, 'pending', None) or {}
        probe_state = extra.get('probe_state') or {}
        if 'error' in probe_state:
            raise probe_state['error']
        record = ModelEndpoint.objects.select_related('key').filter(
            pk=arguments['target'], organization=member.organization, removed=False,
        ).first()
        if record is None:
            raise ValidationError('This model is no longer available.')
        probed = probe_state.get('probed', False)
        revised = set_enabled(member, record, changes['enabled'], probed=probed)
        if changes['enabled'] and probe_state.get('result') is not None:
            record_test(member, revised, probe_state['result'])
        return {'saved_revision': revised.revision, 'endpoint': str(revised.pk), 'enabled': revised.enabled,
                'publication': 'next_turn'}, []
    raise AdminCommandError(Failure.UNKNOWN_OPERATION)


def discard(principal, token, *, now=None):
    """The owner (2026-10-23): the initiating administrator closes a pending
    proposal without applying it. It is recorded as expired with `discarded`,
    so the stored states do not change. Discarding removes an option and makes
    no change, so it needs no audit reservation. A
    decided or expired proposal returns its recorded receipt."""
    now = now or timezone.now()
    if type(token) is not str or not 20 <= len(token) <= 256:
        raise AdminCommandError(Failure.NOT_FOUND)
    with transaction.atomic():
        member = _member(principal, lock=True)
        proposal = _owned(member, token, lock=True)
        if proposal.state == AdminProposal.State.PENDING:
            outcome = {'failure': Failure.EXPIRED.value}
            if now < proposal.expires_at:
                outcome['discarded'] = True
            _decide(proposal, AdminProposal.State.EXPIRED, outcome, now)
        return _receipt(proposal, now)


def _prepare_model_probe(principal, token, *, now, typed, key_input):
    """Run an external endpoint probe outside any SQL lock when confirming
    ``set_model_status`` with ``enabled=True``."""
    if type(token) is not str or not 20 <= len(token) <= 256:
        raise AdminCommandError(Failure.NOT_FOUND)
    with transaction.atomic():
        member = _member(principal)
        proposal = _owned(member, token)
        key_entry = (proposal.preview or {}).get('key_entry') if isinstance(proposal.preview, dict) else None
        if (proposal.action != Action.ADD_MODEL.value or not isinstance(key_entry, dict)) and key_input is not None:
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, reason=Reason.UNKNOWN_FIELD)
        if proposal.action != Action.SET_MODEL_STATUS.value or (
                proposal.arguments.get('changes') or {}).get('enabled') is not True:
            return None
        pending = proposal.state == AdminProposal.State.PENDING and now < proposal.expires_at
        if pending:
            _check_typed(proposal, typed)
            failure, _ = _confirmation_failure(member, proposal, now)
        else:
            failure = Failure.EXPIRED
    if not pending or failure is not None:
        return None
    from .model_endpoints import proposed_target, validated_probe
    from .models import ModelEndpoint
    record = ModelEndpoint.objects.select_related('key').filter(
        pk=proposal.arguments.get('target'), organization_id=member.organization_id, removed=False,
    ).first()
    if record is None:
        return None
    try:
        target, probed = proposed_target(
            member, previous=record, kind=record.kind, base_url=record.base_url, model=record.model,
            use_key=record.key is not None,
            model_key=record.key.named_key_id if record.key is not None else None,
        )
        result = validated_probe(member, target, replacing=True)
    except ValidationError as error:
        return {'error': error}
    return {'probed': probed, 'result': result}


def _validate_inline_key_input(member, proposal, key_input):
    """Validate optional inline key input read-only before audit reservation."""
    key_entry = (proposal.preview or {}).get('key_entry') if isinstance(proposal.preview, dict) else None
    if proposal.action != Action.ADD_MODEL.value or not isinstance(key_entry, dict):
        return None
    secret = (key_input.get('secret') or '') if isinstance(key_input, dict) else ''
    key_name = ((key_input.get('name') or '') if isinstance(key_input, dict) else '').strip()
    if not secret.strip():
        if key_entry.get('required'):
            raise KeyInputRefused('Enter an Anthropic API key below, or add one in Admin › Models first.')
        return None
    if not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise KeyInputRefused('Model provider keys are not enabled.')
    from workspaces.model_endpoint import endpoint_key_provider
    from .model_provider_keys import _administrator, _label, _served, checked_key, key_name_checked
    from .models import ModelKey
    kind, base_url = _add_model_endpoint(proposal.arguments['changes'])
    provider = endpoint_key_provider(kind, base_url)
    chosen_name = key_name or key_entry['suggested_name']
    try:
        _administrator(member)
        _served(member.organization)
        chosen_name = key_name_checked(chosen_name)
        _label(chosen_name, 'Provider workspace')
        _label(chosen_name, 'Key identifier')
        checked_secret = checked_key(secret, provider)
        if ModelKey.objects.filter(organization_id=member.organization_id).count() >= ModelKey.MAX_PER_COMPANY:
            raise ValidationError(f'A company can hold at most {ModelKey.MAX_PER_COMPANY} model keys. Nothing was stored.')
        if ModelKey.objects.filter(organization_id=member.organization_id, name=chosen_name).exists():
            raise ValidationError('Another key already has that name. Choose a different name. Nothing was stored.')
    except ValidationError as error:
        raise KeyInputRefused(error.messages[0] if error.messages else 'Invalid API key.') from None
    return {'provider': provider, 'name': chosen_name, 'secret': checked_secret}


def _retire_created_inline_key(pending):
    """Retire an inline custody handle after savepoint rollback.

    Returns False if custody retirement itself failed or was uncertain."""
    if not isinstance(pending, dict):
        return True
    key_record = pending.pop('created_key_record', None)
    if key_record is None:
        return True
    from .model_provider_keys import custody, key_binding
    try:
        custody({'action': 'retire', 'handle': str(key_record.handle), 'binding': key_binding(key_record)})
    except Exception:
        pending['uncertain_key_record'] = key_record
        return False
    return True


def _persist_retiring_key_handle(member, key_record, now):
    """Persist an unretired inline custody handle as RETIRING after savepoint rollback.

    Marks the companion ModelKey deleted and non-default so retries are unblocked
    and the custody handle and binding stay durable for reconciliation."""
    if key_record is None:
        return
    from .models import ModelKey, ModelProviderKey
    named = ModelKey.all_objects.create(
        organization_id=key_record.organization_id, provider=key_record.provider,
        name=key_record.named_key.name, default=False, created_by=member, deleted_at=now,
    )
    ModelProviderKey.objects.create(
        organization_id=key_record.organization_id, provider=key_record.provider,
        named_key=named, handle=key_record.handle,
        provider_workspace=key_record.provider_workspace, key_id=key_record.key_id,
        key_version=key_record.key_version, registered_by=member,
        state=ModelProviderKey.State.RETIRING,
    )


def _persist_uncertain_inline_key(member, pending, now):
    if isinstance(pending, dict):
        _persist_retiring_key_handle(member, pending.pop('uncertain_key_record', None), now)


def confirm(principal, token, *, now=None, login=None, typed=None, key_input=None):
    """Apply one pending proposal for its initiating administrator. The
    website calls this only after its CSRF check.

    Returns the receipt and, for invitations, the issued (invitation, secret)
    pairs for one-time delivery by the caller; secrets are never stored here.
    A repeated confirmation returns the recorded receipt without effects.
    ADR 0209: `typed` is the text the member typed for a marked high-risk
    proposal; it is checked before the change and before the audit sink hears of it.
    """
    pending = {'key_input': key_input, 'probe_state': None, 'created_key_record': None, 'committed': False}
    _CONFIRM_STATE.pending = pending
    try:
        try:
            pending['probe_state'] = _prepare_model_probe(
                principal, token, now=now or timezone.now(), typed=typed, key_input=key_input,
            )
        except (ProviderDenied, OSError):
            raise AdminCommandError(Failure.UNAVAILABLE) from None
        try:
            return _confirm(principal, token, now=now, login=login, typed=typed)
        except (ProviderDenied, OSError):
            # Authority entry and completion can fail outside the apply savepoint.
            # Completion can fail after SQL committed. Do not claim rollback,
            # change the saved receipt, repeat the effect, or invent an audit fact.
            if not pending['committed']:
                _retire_created_inline_key(pending)
            raise AdminCommandError(Failure.UNKNOWN_OUTCOME) from None
        except BaseException:
            if not pending['committed'] and not _retire_created_inline_key(pending):
                raise AdminCommandError(Failure.UNKNOWN_OUTCOME) from None
            raise
    finally:
        key_spec = pending.pop('key_spec', None)
        if isinstance(key_spec, dict) and 'secret' in key_spec:
            key_spec['secret'] = ''
        if isinstance(key_input, dict) and 'secret' in key_input:
            key_input['secret'] = ''
        _CONFIRM_STATE.pending = None


@routed_write
def _confirm(principal, token, *, now=None, login=None, typed=None):
    """A writer that an extension routes this write to (``authority.write``) may confirm a proposal in place of this
    path, or run it in its own transaction."""
    now = now or timezone.now()
    composer = audit_sink.records()
    if type(token) is not str or not 20 <= len(token) <= 256:
        raise AdminCommandError(Failure.NOT_FOUND)
    pending = getattr(_CONFIRM_STATE, 'pending', None)
    key_input = pending.get('key_input') if isinstance(pending, dict) else None
    try:
        with transaction.atomic():
            member = _member(principal, lock=True)
            proposal = _owned(member, token, lock=True)
            key_entry = (proposal.preview or {}).get('key_entry') if isinstance(proposal.preview, dict) else None
            if (proposal.action != Action.ADD_MODEL.value or not isinstance(key_entry, dict)) and key_input is not None:
                raise AdminCommandError(Failure.INVALID_ARGUMENTS, reason=Reason.UNKNOWN_FIELD)
            if proposal.action != Action.SET_MODEL_STATUS.value and isinstance(pending, dict):
                pending.pop('probe_state', None)
            if proposal.state != AdminProposal.State.PENDING:
                return _receipt(proposal, now), []
            if now >= proposal.expires_at:
                _decide(proposal, AdminProposal.State.EXPIRED, {'failure': Failure.EXPIRED.value}, now)
                return _receipt(proposal, now), []
            _check_typed(proposal, typed)
            failure, detail = _confirmation_failure(member, proposal, now)
            if failure is not None:
                _refused(proposal, failure, detail, now)
                return _receipt(proposal, now), []
            key_spec = _validate_inline_key_input(member, proposal, key_input)
            if isinstance(pending, dict):
                pending['key_spec'] = key_spec
            record = _proposal_audit_record(member, proposal, uuid4().hex, composer)
            try:
                with transaction.atomic():
                    # The audit sink hears of the change before the effect; a refusal leaves nothing changed.
                    audit_sink.emit({**record, 'outcome': 'reserved'}, required=True)
                    outcome, issued = _apply(member, proposal, now, login)
                    _decide(proposal, AdminProposal.State.APPLIED, outcome, now)
            except audit_sink.AuditUnavailable:
                raise AdminCommandError(Failure.AUDIT_UNAVAILABLE) from None
            except KeyInputRefused:
                audit_sink.emit({**record, 'outcome': 'failed'})
                raise
            except ValidationError as error:
                if not _retire_created_inline_key(pending):
                    _persist_uncertain_inline_key(member, pending, now)
                    audit_sink.emit({**record, 'outcome': 'unknown'})
                    _refused(proposal, Failure.UNKNOWN_OUTCOME, None, now)
                    return _receipt(proposal, now), []
                audit_sink.emit({**record, 'outcome': 'refused'})
                detail = error.messages[0] if error.messages else None
                _refused(proposal, Failure.INVALID_ARGUMENTS, detail, now)
                return _receipt(proposal, now), []
            except AdminCommandError as error:
                if not _retire_created_inline_key(pending):
                    _persist_uncertain_inline_key(member, pending, now)
                    audit_sink.emit({**record, 'outcome': 'unknown'})
                    _refused(proposal, Failure.UNKNOWN_OUTCOME, None, now)
                    return _receipt(proposal, now), []
                if error.code is Failure.UNKNOWN_OUTCOME:
                    _persist_uncertain_inline_key(member, pending, now)
                # A lost host reply can leave an external cancellation uncertain.
                audit_sink.emit({**record, 'outcome': 'unknown' if error.code is Failure.UNKNOWN_OUTCOME else 'refused'})
                _refused(proposal, error.code, error.detail, now)
                return _receipt(proposal, now), []
            except Exception:
                if not _retire_created_inline_key(pending):
                    _persist_uncertain_inline_key(member, pending, now)
                    audit_sink.emit({**record, 'outcome': 'unknown'})
                    _refused(proposal, Failure.UNKNOWN_OUTCOME, None, now)
                    return _receipt(proposal, now), []
                # Any other failure rolled the effect back; record that, and leave the proposal to retry.
                audit_sink.emit({**record, 'outcome': 'failed'})
                raise AdminCommandError(Failure.UNAVAILABLE) from None
            if isinstance(pending, dict):
                transaction.on_commit(lambda: pending.__setitem__('committed', True))
            transaction.on_commit(lambda: audit_sink.emit({**record, 'outcome': 'succeeded'}))
            return _receipt(proposal, now), issued
    except BaseException:
        if isinstance(pending, dict) and not pending.get('committed') and not _retire_created_inline_key(pending):
            raise AdminCommandError(Failure.UNKNOWN_OUTCOME) from None
        raise


def _no_price_text():
    from .edition_text import text
    return text('admin.no_price')
