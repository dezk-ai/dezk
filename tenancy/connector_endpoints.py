"""The tenant's connector catalog, registered from the Company drawer's Connectors tab.

ADR 0077 turns the endpoint registration of ADR 0075 into a catalog of
remote MCP servers: a security administrator writes an immutable revision per label
naming a connector's kind, where it reaches its provider (the origin, the
trust store, the pinned addresses), the operations it offers, who receives
it (everyone, or the members of the named policy teams) and whether it is
enabled. The runtime asks the control plane for the newest revision before
each call and evaluates the audience at each turn's grant. Nothing here
reaches a provider; the page only records the registration, and a member's
token is still verified against the registered origin when it is connected.
"""
import ipaddress
import json
import re
from .catalog_access import require_catalog_administrator
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from workspaces.connector_endpoint_registry import (EndpointInvalid, KINDS, LABEL_LIMIT, normalized_addresses,
                                                    normalized_label, normalized_origin, resolve_endpoint)
from workspaces.connector_service import GrantRevoked, TransportFailed
from workspaces.extensions import around, required_run
from workspaces.errors import ProviderDenied
from workspaces.mcp_names import rules_checked, rules_published
from workspaces.mcp_tools import (EFFECT_CLASSES, MCP_CATALOG_BYTES, MCP_CATALOG_TOOLS, READ_NAME_PREFIXES, TOOL_NAME,
                                  declaration, default_effect, tool_checked, tool_name, tool_records)
from workspaces.mcp_transport import PROTOCOL_REVISIONS, discover, normalized_path
from .model_selection import SELECTION_ROLES
from .models import Connector, Membership, Organization, Team
from .teams import active_team_ids, team_names
from .edition_text import text as _text

ENDPOINT_ROLES = SELECTION_ROLES
EVERYONE = Connector.EVERYONE
MCP = Connector.Kind.MCP
# Labels no MCP connector may take: the built-in grant providers, including
# the retired GitLab adapter's, whose stored rows keep the label (ADR 0128).
RESERVED_LABELS = ('google', 'gitlab', 'google-admin')
# Every kind the catalog lists: a remote MCP server is the only one (product
# decision 2026-09-18; the built-in GitLab adapter is removed, ADR 0128).
KINDS_KNOWN = {
    MCP: {
        'label': 'MCP server',
        'description': 'A remote MCP server over public HTTPS (Streamable HTTP, protocol revision '
                       f'{" or ".join(PROTOCOL_REVISIONS)}, whichever it proves at discovery): '
                       'register its origin, discover its tools, then turn on the tools agents may use.',
        'credential_mode': Connector.CredentialMode.NONE,
    },
}
KINDS_OFFERED = {MCP: KINDS_KNOWN[MCP]}
CREDENTIAL_MODE_DESCRIPTIONS = {
    Connector.CredentialMode.NONE: 'The server needs no credential; nothing is sent.',
    Connector.CredentialMode.PER_USER: 'Each member pastes their own token under Connections; '
                                       'it is saved and never reaches the agent.',
    Connector.CredentialMode.TEAM: 'One shared team token: not available yet. Choose each member\'s own token or no credential.',
}
TRUST_STORE_DESCRIPTIONS = {
    Connector.TrustStore.SYSTEM: 'The host\'s public certificate authorities.',
    Connector.TrustStore.LAUNCHER: 'The CA bundle the operator pinned in the launcher environment.',
}
# Host names an `mcp` origin may never name: the host itself, mDNS and the
# cloud metadata service; the addresses are refused separately.
MCP_REFUSED_SUFFIXES = ('localhost', '.localhost', '.local', '.internal', '.home.arpa', '.lan')


def trust_store_choices():
    """The trust stores this deployment offers, in choice order."""
    offered = settings.CONNECTOR_CA_CHOICES
    return [{'value': value, 'label': label, 'description': TRUST_STORE_DESCRIPTIONS.get(value, '')}
            for value, label in Connector.TrustStore.choices if value in offered]


def kind_choices():
    """The types the page registers: `mcp` only; its operations are discovered."""
    return [{'value': value, 'label': KINDS_OFFERED[value]['label'], 'description': KINDS_OFFERED[value]['description'],
             'operations': []}
            for value in KINDS_OFFERED]


def _pinned_private_address(value):
    """An RFC 1918 or unique-local address, never loopback, link-local
    (cloud metadata), multicast, unspecified or reserved."""
    address = ipaddress.ip_address(value)
    return (address.is_private and not (address.is_loopback or address.is_link_local or address.is_multicast
                                        or address.is_unspecified or address.is_reserved))


def credential_mode_choices():
    return [{'value': value, 'label': label, 'description': CREDENTIAL_MODE_DESCRIPTIONS.get(value, ''),
             'offered': value != Connector.CredentialMode.TEAM}
            for value, label in Connector.CredentialMode.choices]


def current_connector(organization, label):
    """The newest revision of the tenant's connector with this label, or None."""
    if not isinstance(organization, Organization):
        raise ValidationError('A tenant is required.')
    if not isinstance(label, str) or len(label) > LABEL_LIMIT:
        raise ValidationError('Choose one of the listed connectors.')
    return organization.connectors.filter(label=label).order_by('-revision').first()


def current_connectors(organization):
    """The newest revision per label, in label order."""
    if not isinstance(organization, Organization):
        raise ValidationError('A tenant is required.')
    from .revisions import newest
    return list(newest(organization.connectors, 'label').order_by('label').select_related('created_by__user'))


def registration_answer(record, tenant=None):
    """The registry's answer for a catalog entry: what the runtime needs and
    no more (no administrator, no time). A stored row of the removed
    built-in GitLab adapter answers nothing (ADR 0128)."""
    if record is None or record.kind != MCP:
        return None
    if record.route not in Connector.Route.values:
        raise ProviderDenied('Invalid connector route publication.')
    result = {'tenant': str(record.organization_id) if tenant is None else tenant, 'provider': record.label,
            'label': record.label, 'kind': record.kind, 'revision': record.revision, 'origin': record.origin,
            'path': record.path, 'ca': record.ca, 'addresses': list(record.addresses),
            'allow_private': record.allow_private, 'operations': list(record.operations),
            'effects': dict(record.effects), 'tools': [dict(tool) for tool in record.tools],
            'protocol_revision': record.protocol_revision,
            'audience': record.audience, 'credential_mode': record.credential_mode, 'enabled': record.enabled}
    rules = rules_published(record.name_rules, result['effects'])
    if rules:
        result['name_rules'] = rules  # Only when saved, so the answer keeps its earlier shape otherwise.
    if record.enabled:
        # ADR 0157: with the read-only review control on, an unattested MCP connector is served as disabled.
        from .company_control_guards import mcp_served
        result['enabled'] = mcp_served(record)
    # Direct-host keeps the legacy wire shape during rollout. A legacy reader
    # refuses the extended shape of another route instead of treating it as host.
    if record.route != Connector.Route.DIRECT_HOST:
        result.update(schema=2, route=str(record.route))
    return result


def served_answer(organization, record, tenant=None):
    """The registry's answer as the runtime is served it: when the company
    denies connector writes (operator lockdown, or the company controls with
    connector writes off, ADR 0157), no tool marked write is offered, as no
    provider write operation is published then (the amendment of ADR 0127)."""
    answer = registration_answer(record, tenant)
    if answer is None or not any(effect == 'write' for effect in answer['effects'].values()):
        return answer
    from .policy import WorkspaceOperation
    from .company_control_guards import denies
    try:
        writes_denied = denies(organization, WorkspaceOperation.CONNECTOR_WRITE)
    except ValueError:
        writes_denied = True
    if writes_denied:
        answer['operations'] = [op for op in answer['operations'] if answer['effects'].get(op) != 'write']
        answer['effects'] = {op: answer['effects'][op] for op in answer['operations']}
    return answer


def route_refusal(source):
    """The refusal text of a connector whose source is that of a route that this server does not serve, or None.
    Only an extension has such a route (tenancy.edition_text); the open sources have the texts of their callers."""
    return _text('connectors.route_refusals').get(source)


def effective_configuration(organization, label):
    """What the connector reaches for this tenant now: `source` is
    `registered`, `disabled`, `unavailable` or `none`, and `transport` the
    configuration the token check uses, or None."""
    return resolve_endpoint(None,
                            registration_answer(current_connector(organization, label)),
                            ca_choices=settings.CONNECTOR_CA_CHOICES,
                            private_allowed=settings.CONNECTOR_PRIVATE_ALLOWED)


def _team_names(organization, record):
    if record is None or record.audience == EVERYONE:
        return []
    return team_names(organization.pk, record.audience)


def _row(organization, record, label, launch):
    resolved = resolve_endpoint(launch, registration_answer(record), ca_choices=settings.CONNECTOR_CA_CHOICES,
                                private_allowed=settings.CONNECTOR_PRIVATE_ALLOWED)
    kind = record.kind if record else MCP
    offered = KINDS_KNOWN.get(kind, {})
    operations = list(record.operations) if record else []
    teams = _team_names(organization, record)
    tools = tool_rows(record) if record is not None and record.kind == MCP else []
    return {'label': label, 'kind': kind, 'kind_label': offered.get('label', kind),
            'route': record.route if record else Connector.Route.DIRECT_HOST,
            'description': offered.get('description', ''),
            'registration': record, 'source': resolved['source'],
            'origin': record.origin if record else (launch['api_base'] if launch else ''),
            'path': record.path if record and record.kind == MCP else '',
            'audience': 'everyone' if record is None or record.audience == EVERYONE else ', '.join(teams),
            'audience_teams': teams, 'team_ids': record.team_ids if record else [],
            'credential_mode': (record.get_credential_mode_display() if record
                                else Connector.CredentialMode.PER_USER.label),
            'credential_mode_value': record.credential_mode if record else Connector.CredentialMode.PER_USER,
            'operations': operations,
            'operation_text': ', '.join(operations),
            'tools': tools,
            'discovered': bool(record and record.kind == MCP and record.tools),
            'suspended': list(record.suspended) if record else [],
            'registrable': kind in KINDS_OFFERED,
            'launch_origin': launch['api_base'] if launch else '',
            'launch_addresses': ', '.join(launch.get('addresses', [])) if launch else '',
            'form': {'label': label, 'kind': kind,
                     'route': record.route if record else Connector.Route.DIRECT_HOST,
                     'origin': record.origin if record else (launch['api_base'] if launch else ''),
                     'path': record.path if record else '',
                     'addresses': ', '.join(record.addresses) if record else
                     (', '.join(launch.get('addresses', [])) if launch else ''),
                     'ca': record.ca if record else Connector.TrustStore.SYSTEM,
                     'allow_private': record.allow_private if record else False,
                     'enabled': record.enabled if record else True,
                     'audience': 'teams' if record and record.audience != EVERYONE else 'everyone',
                     'teams': record.team_ids if record else [],
                     'credential_mode': record.credential_mode if record else Connector.CredentialMode.PER_USER,
                     'operations': operations}}


# The hint for an unmarked tool whose name reads like a read. Each tool starts as Write
# (`default_effect`); the administrator can choose Read.
READ_NAME_HINT = 'Looks read-only (name starts with get_/list_/search_/read_)'


def read_name_hint(tool):
    """The hint text for a tool the server did not mark read-only and whose
    name starts with a read prefix, else ''."""
    if tool.get('read_only') is True or not isinstance(tool.get('name'), str):
        return ''
    return READ_NAME_HINT if tool['name'].lower().startswith(READ_NAME_PREFIXES) else ''


def tool_rows(record):
    """The discovered tools of an `mcp` revision for the page: each with its
    tool name, whether it is enabled, suspended (schema changed since it was
    enabled) or not offerable (schema outside the bounded subset), and the
    effect class chosen for it."""
    enabled, suspended = set(record.operations), set(record.suspended)
    rows = []
    for tool in record.tools:
        name = tool_name(record.label, tool['name'])
        offerable = tool['offerable'] and name is not None
        rows.append({'name': tool['name'], 'tool': name or f'connector.{record.label}.{tool["name"]}',
                     'description': tool['description'], 'fingerprint': tool['fingerprint'][:12],
                     'enabled': tool['name'] in enabled, 'suspended': tool['name'] in suspended,
                     'offerable': offerable,
                     'reason': tool['reason'] if not tool['offerable'] else ('' if name else 'The tool name is too long for the tool table.'),
                     'effect': record.effects.get(tool['name'], default_effect(tool)),
                     'read_only': tool.get('read_only') is True,
                     'name_hint': read_name_hint(tool),
                     # The date the approval change made this enabled tool Write, or ''.
                     'changed_to_write': (record.changed_to_write or {}).get(tool['name'], ''),
                     # The saved rule that names an identifier on this Write tool's card, or None.
                     'name_rule': ((record.name_rules or {}).get(tool['name']) or [None])[0],
                     'schema': json.dumps(tool['input_schema'], sort_keys=True)})
    return rows


def connector_summaries(organization):
    """One row per registered MCP server for the Connectors tab, in label
    order; removed servers and the removed GitLab adapter's rows are not shown."""
    rows = []
    records = {record.label: record for record in current_connectors(organization)
               if not record.removed and record.kind == MCP}
    for label in sorted(records):
        rows.append(_row(organization, records[label], label, None))
    return rows


def team_connectors(organization):
    """Per active team id (string), the labels of the current, enabled
    connectors it receives, for the Network tab's team list; `everyone`
    connectors count for every team."""
    received = {str(team_id): [] for team_id in Team.objects.filter(organization=organization, active=True)
                .values_list('pk', flat=True)}
    for record in current_connectors(organization):
        if not record.enabled:
            continue
        teams = list(received) if record.audience == EVERYONE else [t for t in record.audience if t in received]
        for team in teams:
            received[team].append(record.label)
    return received


def _administrator(member):
    require_catalog_administrator(member, 'Connector registration requires a Company administrator.')


PATH_MESSAGE = ('The endpoint path is the absolute path of the MCP endpoint under the origin, '
                'such as /mcp: no query, fragment or parent segment.')


def _pasted_token(record):
    return 'token', ''


def connecting(record):
    """How a member connects to an MCP server, and any refusal reason. Defaults to a pasted token unless an
    extension handles ``connector.connecting``."""
    from workspaces.extensions import required_around
    return required_around('connector.connecting', _pasted_token)(record)


def _no_sign_in(value):
    """Default validator for ``connector.settings``: refuses when no extension validates settings."""
    return False


def validate_connector(record):
    """The catalog rules, checked on every save whoever writes the row: the
    label is a short lowercase identifier, the origin and pins follow ADR
    0075, the operations are the kind's, the audience names the tenant's
    active teams, and an `mcp` origin is never the host or a private address."""
    try:
        label = normalized_label(record.label)
        origin = normalized_origin(record.origin, allow_http=True)
        addresses = normalized_addresses(list(record.addresses) if isinstance(record.addresses, list) else record.addresses)
    except EndpointInvalid as exc:
        raise ValidationError(str(exc)) from None
    if label != record.label or origin != record.origin or addresses != list(record.addresses):
        raise ValidationError('The connector registration is not normalized.')
    if record.kind not in KINDS or record.kind not in Connector.Kind.values:
        raise ValidationError('Choose one of the listed connector kinds.')
    if record.ca not in Connector.TrustStore.values:
        raise ValidationError('Choose one of the listed trust stores.')
    if record.credential_mode not in Connector.CredentialMode.values:
        raise ValidationError('Choose one of the listed credential modes.')
    if record.route not in Connector.Route.values:
        raise ValidationError(_text('connectors.choose_route'))
    mcp = record.kind == MCP
    if record.route != Connector.Route.DIRECT_HOST:
        from workspaces.connector_manifest import route_transport
        try:
            # docs/editions.md: a route needs the transport of a connector kind, which checks the registration
            # on that route and raises ValidationError with the administrator's text.
            route_transport(record.route).check_registration(record, mcp)
        except ProviderDenied as refusal:
            raise ValidationError(str(refusal)) from None
    if not mcp and (record.path or record.tools or record.effects or record.suspended):
        raise ValidationError('Only an MCP server has a path, discovered tools and effect classes.')
    if origin.startswith('http://') and not mcp:
        raise ValidationError('The origin must use https.')
    if origin.startswith('http://') and not record.allow_private:
        raise ValidationError(_text('connectors.plain_http'))
    if mcp:
        # ADR 0051's public profile: loopback, link-local, metadata and
        # private destinations are refused for a remote server, whoever asks.
        host = origin.split('://', 1)[1].rsplit(':', 1)[0]
        if host == 'localhost' or host.endswith(MCP_REFUSED_SUFFIXES) or host.startswith('metadata.'):
            raise ValidationError('A remote MCP server must be a public host: loopback, local and metadata names are refused.')
        if record.allow_private:
            # ADR 0126 amends ADR 0051's public profile: an administrator may
            # register a server inside the company's own network, reached only
            # at the addresses pinned here (as ADR 0064 pins the GitLab
            # adapter), never loopback, link-local, metadata or multicast.
            if not addresses:
                raise ValidationError('A private MCP server needs its addresses pinned: list the address or '
                                      'addresses its host name resolves to.')
            if any(not _pinned_private_address(a) for a in addresses):
                raise ValidationError(_text('connectors.private_pins'))
        elif any(not ipaddress.ip_address(a).is_global for a in addresses):
            raise ValidationError(_text('connectors.public_only'))
        if record.label in RESERVED_LABELS:
            raise ValidationError('That label names a built-in connector; choose another.')
        try:
            path = normalized_path(record.path)
        except ProviderDenied:
            raise ValidationError(PATH_MESSAGE) from None
        if record.path not in ('', path):
            raise ValidationError('The connector registration is not normalized.')
        tools = record.tools
        if not isinstance(tools, list) or len(tools) > 256:
            raise ValidationError('The discovered tools are not a bounded list.')
        try:
            checked = [tool_checked(tool) for tool in tools]
        except ProviderDenied:
            raise ValidationError('The discovered tools are not valid tool records.') from None
        if len({tool['name'] for tool in checked}) != len(checked):
            raise ValidationError('The discovered tools repeat a name.')
        offerable = {tool['name'] for tool in checked if tool['offerable'] and tool_name(record.label, tool['name'])}
        suspended = record.suspended
        if (not isinstance(suspended, list) or any(not isinstance(op, str) or not TOOL_NAME.fullmatch(op) for op in suspended)
                or len(set(suspended)) != len(suspended)):
            raise ValidationError('The suspended operations are not valid tool names.')
    operations = record.operations
    pattern = TOOL_NAME if mcp else re.compile(r'[a-z][a-z0-9_.]{0,63}')
    # An MCP server may enable up to the catalog budget; 64 refused a GitLab
    # server's Select all with the wrong reason (iteration 561).
    limit = MCP_CATALOG_TOOLS if mcp else 64
    if isinstance(operations, list) and len(operations) > limit:
        raise ValidationError(f'Enable at most {limit} operations on one connector.')
    if (not isinstance(operations, list) or (not operations and not mcp)
            or any(not isinstance(op, str) or not pattern.fullmatch(op) for op in operations)
            or len(set(operations)) != len(operations)):
        raise ValidationError('Enable at least one of the listed operations.')
    # Extension settings require a validator on ``connector.settings``; otherwise refuse.
    if record.sign_in and (not mcp or record.credential_mode != Connector.CredentialMode.PER_USER
                           or not around('connector.settings', _no_sign_in)(record.sign_in)):
        raise ValidationError('The sign-in settings are not valid for this connector.')
    if mcp:
        if any(op not in offerable for op in operations):
            raise ValidationError('Enable only discovered, offerable tools.')
        if set(operations) & set(suspended):
            raise ValidationError('A suspended operation is not enabled until re-enabled on a new revision.')
        marks = record.changed_to_write
        written = record.effects if isinstance(record.effects, dict) else {}
        if (not isinstance(marks, dict) or any(op not in operations or written.get(op) != 'write'
                                               or not isinstance(on, str) or len(on) > 10
                                               for op, on in marks.items())):
            raise ValidationError('The changed-to-write notes name only enabled Write tools.')
        effects = record.effects
        if (not isinstance(effects, dict) or set(effects) != set(operations)
                or any(effect not in EFFECT_CLASSES for effect in effects.values())):
            raise ValidationError('Choose Read or Write for every tool you turn on.')
    audience = record.audience
    if audience != EVERYONE:
        if (not isinstance(audience, list) or not audience or len(audience) > 256
                or any(not isinstance(t, str) for t in audience) or len(set(audience)) != len(audience)):
            raise ValidationError('Choose everyone or at least one team.')
        try:
            ids = [UUID(t) for t in audience]
            if [str(i) for i in ids] != audience:
                raise ValueError
        except (ValueError, TypeError):
            raise ValidationError('Choose everyone or at least one team.') from None
        from .teams import audience_team_ids, carried_audience
        audience_team_ids(record.organization_id, audience, limit=256,
                          carried=carried_audience(Connector, record, 'label'))


def _operations_list(operations):
    if isinstance(operations, str):
        operations = [op.strip() for op in operations.replace('\n', ',').split(',') if op.strip()]
    if not isinstance(operations, list) or any(not isinstance(op, str) for op in operations):
        raise ValidationError('Enable at least one of the listed operations.')
    return list(operations)


def member_mcp_budget(member):
    """The MCP tools one member's bot turns carry, against the catalog's
    budget (ADR 0095): the enabled tools of the servers offered to the member,
    a per-member server only once the member connected it. The company page
    summed every server, so one group's server took every member's budget
    (2026-10-04); the worker still drops what does not fit at turn time."""
    used_bytes = used_tools = 0
    if isinstance(member, Membership):
        records = {record.label: record for record in current_connectors(member.organization)}
        for row in member_mcp_connectors(member):
            if row['per_user'] and not row['grants']:
                continue
            record = records.get(row['label'])
            for tool in (record.tools if record is not None else []):
                if tool['name'] in record.operations:
                    declared = declaration(record.label, tool)
                    if declared is not None:
                        used_bytes += len(json.dumps(declared, sort_keys=True, separators=(',', ':'),
                                                     ensure_ascii=False).encode('utf-8'))
                        used_tools += 1
    return {'bytes': used_bytes, 'tools': used_tools, 'limit_bytes': MCP_CATALOG_BYTES, 'limit_tools': MCP_CATALOG_TOOLS}


def _mcp_operations(current, operations, effects, label):
    """The enabled operations and effects of a new `mcp` revision from the
    current revision's discovered tools: None keeps the current enabled set
    (minus anything no longer offerable); a list enables exactly those."""
    tools = list(current.tools) if current is not None else []
    offerable = {tool['name'] for tool in tools if tool['offerable'] and tool_name(label, tool['name'])}
    defaults = {tool['name']: default_effect(tool) for tool in tools}
    suspended = list(current.suspended) if current is not None else []
    if operations is None:
        operations = [op for op in current.operations if op in offerable] if current is not None else []
        effects = {op: current.effects.get(op, defaults[op]) for op in operations}
    else:
        operations = _operations_list(operations)
        if any(op not in offerable for op in operations):
            raise ValidationError('Enable only discovered, offerable tools; discover the server first.')
        if not isinstance(effects, dict):
            effects = {}
        chosen = {}
        for op in operations:
            # The amendments of ADR 0127: a tool posted without a class
            # keeps its saved class, and a newly enabled one takes its default.
            effect = effects.get(op, (current.effects if current is not None else {}).get(op, defaults[op]))
            if effect not in EFFECT_CLASSES:
                raise ValidationError('Choose Read or Write for every tool you turn on.')
            chosen[op] = effect
        effects = chosen
        # Enabling an operation on a new revision ends its suspension.
        suspended = [op for op in suspended if op not in operations]
    return operations, effects, tools, suspended


@transaction.atomic
def register_connector(member, *, label, kind=MCP, origin, addresses='', ca='system', allow_private=False,
                       operations=None, audience=EVERYONE, enabled=True, credential_mode=None, path='',
                       effects=None, route=None):
    """Record a new immutable revision of the tenant's connector with this
    label. A new `mcp` label starts with no discovered tools and no enabled
    operation; an edit of an existing one keeps its discovery."""
    _administrator(member)
    if not isinstance(kind, str) or kind not in KINDS_KNOWN:
        raise ValidationError('Choose one of the listed connector types.')
    try:
        label = normalized_label(label)
        origin = normalized_origin(origin, allow_http=True)
        addresses = normalized_addresses(addresses)
    except EndpointInvalid as exc:
        raise ValidationError(str(exc)) from None
    if credential_mode is None:
        credential_mode = KINDS_KNOWN[kind]['credential_mode']
    if not isinstance(credential_mode, str) or credential_mode not in Connector.CredentialMode.values:
        raise ValidationError('Choose one of the listed credential modes.')
    if credential_mode == Connector.CredentialMode.TEAM:
        raise ValidationError("Shared team tokens aren't available yet. Choose each member's own token "
                              'or no credential.')
    if kind == MCP and (not isinstance(path, str) or len(path) > 253):
        raise ValidationError('The endpoint path is not valid.')
    path = path.strip() if kind == MCP else ''
    if not isinstance(ca, str) or ca not in Connector.TrustStore.values:
        raise ValidationError('Choose one of the listed trust stores.')
    if ca not in settings.CONNECTOR_CA_CHOICES:
        raise ValidationError("A company certificate isn't set up for your company. Use standard public certificates, or ask whoever runs Dezk for your company.")
    if audience != EVERYONE:
        if isinstance(audience, str):
            audience = [t.strip() for t in audience.replace('\n', ',').split(',') if t.strip()]
        if not isinstance(audience, list) or any(not isinstance(t, str) for t in audience):
            raise ValidationError('Choose everyone or at least one team.')
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    _administrator(member)
    current = current_connector(organization, label)
    if current is not None and current.kind != kind:
        raise ValidationError('A label keeps its type; register another label for a different type.')
    route = (current.route if current and not current.removed else Connector.Route.DIRECT_HOST) if route is None else route
    if not isinstance(route, str) or route not in Connector.Route.values:
        raise ValidationError(_text('connectors.choose_route'))
    route = str(route)
    # The connector service reaches private addresses only where the
    # operator allows it; a disabled revision may keep the flag so it can be switched off.
    if (allow_private is True and enabled is True and route == Connector.Route.DIRECT_HOST
            and not settings.CONNECTOR_PRIVATE_ALLOWED):
        raise ValidationError('This platform does not reach servers at private addresses. '
                              'Ask whoever runs Dezk for your company to allow it.')
    tools, suspended = [], []
    if kind == MCP:
        operations, effects, tools, suspended = _mcp_operations(current, operations, effects, label)
        if current is not None and (current.origin != origin or current.route != route):
            # Another origin or route needs its own discovery before tools are offered.
            tools, operations, effects, suspended = [], [], {}, []
    # ADR 0095: the proven revision belongs to this origin and path; another
    # one is unproven until discovery runs again, and offers no tool until then.
    protocol_revision = ''
    if kind == MCP and current is not None and current.origin == origin and current.route == route:
        try:
            if normalized_path(current.path) == normalized_path(path):  # a blank path is /mcp
                protocol_revision = current.protocol_revision
        except ProviderDenied:
            pass  # an invalid path is refused when the revision is saved
    record = Connector(
        organization=organization, label=label, kind=kind,
        revision=1 if current is None else current.revision + 1,
        origin=origin, path=path if kind == MCP else '', ca=ca, addresses=addresses, allow_private=allow_private is True,
        route=route,
        operations=list(operations), effects=dict(effects or {}) if kind == MCP else {},
        tools=tools, suspended=suspended, protocol_revision=protocol_revision, audience=audience,
        credential_mode=credential_mode if kind == MCP else KINDS_KNOWN[kind]['credential_mode'],
        changed_to_write=carried_marks(current, operations, effects) if kind == MCP else {},
        name_rules=rules_published(current.name_rules, effects) if kind == MCP and current is not None else {},
        enabled=enabled is True, created_by=member)
    # Carry extension sign-in settings only when the connector destination is unchanged.
    if current is not None and not current.removed and kind == MCP and _destination(record) == _destination(current):
        record.sign_in = dict(current.sign_in)
    record.save()
    revoke_moved_grants(current, record)
    return record


# The saved settings that decide where a member's credential goes.
# The enabled flag and the audience are left out: they change who may use the
# connector, not its destination, and the runtime checks both on every call.
CREDENTIAL_DESTINATION_FIELDS = ('route', 'origin', 'path', 'ca', 'addresses', 'allow_private', 'credential_mode')


def _destination(record):
    values = {field: getattr(record, field) for field in CREDENTIAL_DESTINATION_FIELDS}
    try:
        values['path'] = normalized_path(record.path)  # a blank path is /mcp
    except ProviderDenied:
        pass
    values['addresses'] = list(record.addresses)
    return values


def revoke_moved_grants(current, record):
    """A connector whose credential destination changed revokes its
    members' active grants, so each member connects again. Since an internal change this
    holds for every route: a grant is keyed by label, so a kept grant would
    send a member's token to the new origin.

    The rows are revoked in the saving transaction, so no later grant
    publication offers them; custody retires each handle after commit, as a
    replaced grant is retired (`store_grant`). Returns the revoked count.
    """
    from .connector_grants import _retire_replaced_handle
    from .models import ConnectorGrant
    if (current is None or current.removed or record.kind != MCP
            or (not record.removed and _destination(current) == _destination(record))):
        return 0
    grants = list(ConnectorGrant.objects.select_for_update(of=('self',)).filter(
        organization_id=record.organization_id, provider=record.label,
        status=ConnectorGrant.Status.ACTIVE).order_by('pk').select_related('subject'))
    ConnectorGrant.objects.filter(pk__in=[grant.pk for grant in grants]).update(
        status=ConnectorGrant.Status.REVOKED, revoked_at=timezone.now())
    for grant in grants:
        transaction.on_commit(lambda grant=grant: _retire_replaced_handle(grant.subject, grant))
    return len(grants)


def carried_marks(current, operations, effects, chosen=()):
    """The changed-to-write marks a new revision keeps: a tool
    still enabled as a write whose class no administrator chose since."""
    marks = getattr(current, 'changed_to_write', None) or {}
    effects = effects or {}
    return {op: on for op, on in marks.items()
            if op in operations and effects.get(op) == 'write' and op not in chosen}


def _revision_of(member, organization, current, **changes):
    """A new revision carrying every field of `current` but the changes."""
    fields = {'organization': organization, 'label': current.label, 'kind': current.kind,
              'revision': current.revision + 1, 'origin': current.origin, 'path': current.path, 'ca': current.ca,
              'addresses': list(current.addresses), 'allow_private': current.allow_private, 'route': current.route,
              'operations': list(current.operations), 'effects': dict(current.effects),
              'tools': [dict(tool) for tool in current.tools], 'suspended': list(current.suspended),
              'protocol_revision': current.protocol_revision, 'audience': current.audience, 'credential_mode': current.credential_mode,
              'sign_in': dict(current.sign_in), 'enabled': current.enabled, 'created_by': member}
    fields.update(changes)
    # A rule whose tools changed class or were turned off is dropped, never published.
    fields['name_rules'] = rules_published(fields.get('name_rules', current.name_rules), fields['effects'])
    if 'changed_to_write' not in fields:
        fields['changed_to_write'] = carried_marks(current, fields['operations'], fields['effects'])
    record = Connector(**fields)
    record.save()
    return record


def _current_mcp(member, record, *, lock=True):
    if not isinstance(record, Connector) or record.organization_id != member.organization_id or record.kind != MCP:
        raise ValidationError('Choose one of the listed MCP servers.')
    organization = (Organization.objects.select_for_update() if lock else Organization.objects).get(
        pk=member.organization_id)
    current = current_connector(organization, record.label)
    if current is None or current.pk != record.pk:
        raise ValidationError('Only the current revision can be changed.')
    return organization, current


DISCOVERY_FAILURES = {
    'protocol': (f'The server proved none of the protocol revisions this connector speaks '
                 f'({", ".join(PROTOCOL_REVISIONS)}); nothing was recorded.'),
    'destination': 'The origin resolves to an address the connector refuses; nothing was recorded.',
    'redirect': 'The server answered with a redirect, which the connector never follows; nothing was recorded.',
    'tls': 'TLS refused: the certificate did not verify against the chosen trust store; nothing was recorded.',
    'connection': 'The server could not be reached; nothing was recorded.',
    'capabilities': 'The server declares no tools capability; nothing was recorded.',
    '401': 'The server refused the session (401): it needs a credential for discovery; paste a token for this '
           'discovery only. Nothing was recorded.',
    '403': 'The server refused the session (403); nothing was recorded.',
    'not found': 'The server answered 404 at the endpoint path; check the path. Nothing was recorded.',
}


def discover_connector(member, record, token=None, *, enable_defaults=True):
    """ADR 0077 step two, registration step (b): negotiate a protocol
    revision with the registered origin (ADR 0095), list the server's tools
    and record them and the revision on a new revision as untrusted metadata
    with fingerprints. Discovery always negotiates again, so a server that
    moved to another listed revision is recorded at it on the administrator's
    action and never silently on a call. An enabled operation whose fingerprint changed is suspended
    (offered to no bot) until the administrator re-enables it; one that
    vanished is dropped. `token`, when the server needs one for discovery, is
    used once here and kept nowhere.

    The server is asked with no transaction open. This deployment's SQLite
    takes its write lock when a transaction begins, so a discovery inside one
    held the lock across the network round trip, stalled the server's own writes
    and failed on a busy database (2026-09-23). The result is recorded in a
    short transaction against the connector as it is then; one that changed
    meanwhile is refused and nothing is recorded."""
    _administrator(member)
    organization, current = _current_mcp(member, record, lock=False)
    resolved = effective_configuration(organization, current.label)
    if resolved['transport'] is None:
        if refusal := route_refusal(resolved['source']):
            raise ValidationError(refusal)
        raise ValidationError('The connector is disabled or reaches no origin; enable it before discovering.')
    transport = {key: value for key, value in resolved['transport'].items() if key != 'protocol_revision'}
    try:
        revision, info, declared = discover(transport, token)
    except GrantRevoked:
        raise ValidationError('The server did not accept the token pasted for discovery; nothing was recorded.') from None
    except TransportFailed as exc:
        raise ValidationError(DISCOVERY_FAILURES.get(str(exc), 'The server did not answer a valid MCP session; '
                                                                'nothing was recorded.')) from None
    except ProviderDenied as exc:
        raise ValidationError(str(exc)) from None
    finally:
        del token
    try:
        tools = tool_records(declared)
    except ProviderDenied as exc:
        raise ValidationError(f'The server\'s tool list is not usable: {exc} Nothing was recorded.') from None
    if len(tools) > 256:
        raise ValidationError('The server declares more tools than the catalog keeps (256); nothing was recorded.')
    return _record_discovery(member, record, tools, revision, info, enable_defaults=enable_defaults)


@transaction.atomic
def _record_discovery(member, record, tools, revision, info, *, enable_defaults=True):
    """Write a discovery's new revision, if the connector is still the
    revision the server was asked for."""
    try:
        organization, current = _current_mcp(member, record)
    except ValidationError:
        raise ValidationError('The connector changed while its tools were being discovered; nothing was recorded. '
                              'Discover again.') from None
    before = {tool['name']: tool for tool in current.tools}
    discovered = {tool['name']: tool for tool in tools}
    fingerprints = {tool['name']: tool['fingerprint'] for tool in tools}
    kept, suspended = [], [op for op in current.suspended if op in fingerprints]
    for op in current.operations:
        if op not in fingerprints:
            continue  # the server no longer declares it
        previous = before.get(op, {})
        if (fingerprints[op] != previous.get('fingerprint')
                or discovered[op].get('description', '') != previous.get('description', '')):
            suspended.append(op)  # its schema or description changed: not offered until re-enabled
        elif tool_name(current.label, op) and discovered[op]['offerable']:
            kept.append(op)
    # Owner, 2026-10-31: every offerable tool is turned on by default,
    # with its default class, when it is new, or when nothing is enabled yet. A tool
    # the earlier discovery listed keeps its state, so an administrator's choice is
    # never reversed; at most the per-connector limit is enabled.
    # Owner, 2026-12-30 (amends 2026-10-31): drop the "or when nothing is enabled yet"
    # fallback so rediscovery never turns back on tools an administrator explicitly
    # disabled (or that an assistant discovery recorded with enable_defaults=False).
    # A tool whose prior record explicitly had offerable=False turns on once offerable.
    defaults = [t['name'] for t in tools
                if enable_defaults and t['offerable'] and tool_name(current.label, t['name'])
                and t['name'] not in kept and t['name'] not in suspended
                and (t['name'] not in before or before[t['name']].get('offerable') is False)]
    enabled = list(kept) + defaults[:max(0, MCP_CATALOG_TOOLS - len(kept))]
    default_effects = {t['name']: default_effect(t) for t in tools}
    record = _revision_of(member, organization, current, tools=tools, operations=enabled,
                          effects={op: current.effects.get(op, default_effects[op]) for op in enabled},
                          suspended=sorted(set(suspended)), protocol_revision=revision)
    return record, {'server': info, 'tools': len(tools), 'protocol_revision': revision, 'suspended': sorted(set(suspended) - set(current.suspended)),
                    'new': [t['name'] for t in tools if t['name'] not in before],
                    'enabled_by_default': [name for name in enabled if name not in kept]}


def remove_connector(member, record, retire=None):
    """Remove a registered MCP server: its members' stored tokens are retired
    from custody and revoked, then a final revision records it disabled, with
    no tools, and removed. The history is kept; the label may be registered
    again. ``retire(grant)`` retires one grant's custody handle; a failure
    leaves the connector and its remaining grants as they were."""
    from .models import ConnectorGrant
    _administrator(member)
    organization, current = _current_mcp(member, record, lock=False)
    if current.removed:
        raise ValidationError('That connector is already removed.')
    # Audit 17 (P2H-13): the connector.removed guard refuses here, before the first effect.
    from workspaces.extensions import check_guard
    check_guard('connector.removed', 'notify')
    grants = list(ConnectorGrant.objects.filter(organization=organization, provider=current.label,
                                                status=ConnectorGrant.Status.ACTIVE).select_related('subject'))
    for grant in grants:
        if retire is not None:
            retire(grant)  # raises; nothing below runs for an unconfirmed retirement
        ConnectorGrant.objects.filter(pk=grant.pk).update(status=ConnectorGrant.Status.REVOKED,
                                                         revoked_at=timezone.now())
    with transaction.atomic():
        organization, current = _current_mcp(member, record)
        removed = _revision_of(member, organization, current, enabled=False, removed=True, operations=[],
                               effects={}, tools=[], suspended=[], protocol_revision='', sign_in={})
        revoked_late = revoke_moved_grants(current, removed)
    # Notify extensions when a connector is removed so they can retire any associated state. A tree with extensions
    # that lacks its hook does not start (tenancy.apps) and refuses here (audit 17 P2H-13).
    required_run('connector.removed', organization_id=organization.pk, label=current.label)
    return removed, len(grants) + revoked_late


@transaction.atomic
def set_connector_operations(member, record, operations, effects=None, *, shown=None, names=None):
    """ADR 0077 step two: enable exactly these discovered operations, each
    with its effect class, on a new revision; enabling ends a suspension.
    `shown` is the revision the administrator's list was loaded
    from; a save over a newer revision is refused, so it cannot undo it.
    `names` replaces the name rules of the Write tools; None keeps the valid ones."""
    _administrator(member)
    organization, current = _current_mcp(member, record)
    if shown is not None and shown != current.revision:
        raise ValidationError('This server changed after the page loaded, so nothing was saved. '
                              'Reload Connectors and save again.')
    if not current.tools:
        raise ValidationError('Discover the server\'s tools before enabling operations.')
    # A class the administrator saves for a tool is an explicit
    # choice, and ends that tool's changed-to-write mark.
    chosen = set(effects) if isinstance(effects, dict) else set()
    operations, effects, tools, suspended = _mcp_operations(current, operations if operations is not None else [],
                                                            effects, current.label)
    rules = {}
    if names is not None:
        try:
            rules = {'name_rules': rules_checked(names, effects)}
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
    return _revision_of(member, organization, current, operations=operations, effects=effects, suspended=suspended,
                        changed_to_write=carried_marks(current, operations, effects, chosen), **rules)


@transaction.atomic
def set_connector_enabled(member, record, enabled):
    """A revision that only flips the enabled flag of a current connector."""
    _administrator(member)
    if not isinstance(record, Connector) or record.organization_id != member.organization_id:
        raise ValidationError('Choose one of the listed connectors.')
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    _administrator(member)
    current = current_connector(organization, record.label)
    if current is None or current.pk != record.pk:
        raise ValidationError('Only the current revision can be enabled or disabled.')
    return _revision_of(member, organization, current, enabled=enabled is True)


@transaction.atomic
def set_connector_access(member, record, *, enabled, audience):
    """A revision of a current connector with a changed enabled flag or
    audience (ADR 0155); everything else, its discovery included, is kept. A
    removed group stays only when the current audience already names it."""
    _administrator(member)
    if not isinstance(record, Connector) or record.organization_id != member.organization_id:
        raise ValidationError('Choose one of the listed connectors.')
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    _administrator(member)
    current = current_connector(organization, record.label)
    if current is None or current.pk != record.pk:
        raise ValidationError('Only the current revision can be changed.')
    if audience != EVERYONE:
        from .teams import audience_team_ids
        carried = current.audience if isinstance(current.audience, list) else ()
        audience = audience_team_ids(organization.pk, audience, carried=carried)
    return _revision_of(member, organization, current, enabled=enabled is True, audience=audience)


CONNECTOR_OUTCOME_TEXT = {
    'reachable': 'Reachable: the API answered a version request.',
    'unreachable': 'Unreachable: the origin did not answer, or resolves to an address the connector refuses.',
    'tls-refused': 'TLS refused: the certificate did not verify against the chosen trust store.',
    'unsupported': 'Not testable: the effective configuration is not usable by the connector.',
    'refused': ('Refused: the server answered at this origin but refused the endpoint path. '
                'Check the path the server documents for MCP, such as /mcp or /api/mcp.'),
    'protocol': ('The server answered but proved none of the protocol revisions this connector speaks '
                 f'({", ".join(PROTOCOL_REVISIONS)}).'),
}


def last_connector_test(organization, label):
    from .models import ConnectorEndpointTest
    return ConnectorEndpointTest.objects.filter(organization=organization, provider=label).select_related(
        'tested_by__user', 'connector').order_by('-tested_at').first()


def describe_connector_test(test):
    if test is None:
        return 'Never tested.'
    text = CONNECTOR_OUTCOME_TEXT.get(test.outcome, test.get_outcome_display())
    if test.outcome == 'reachable' and test.connector is not None and test.connector.kind == MCP:
        revision = test.connector.protocol_revision
        text = (f'Reachable: the server opened a session at protocol revision {revision}.' if revision
                else 'Reachable: the server opened a session; discover its tools to record a protocol revision.')
    return text + (f' (server {test.server_version})' if test.server_version else '')


def test_connector_endpoint(member, *, provider):
    """ADR 0076: reach the connector's origin as the service would, without
    any member's token, and record the fixed outcome for the tab. `provider`
    is the catalog label."""
    from .models import ConnectorEndpointTest
    _administrator(member)
    try:
        label = normalized_label(provider)
    except EndpointInvalid:
        raise ValidationError('Choose one of the listed connectors.') from None
    record = current_connector(member.organization, label)
    if record is None or record.kind != MCP:
        raise ValidationError('Choose one of the listed connectors.')
    resolved = effective_configuration(member.organization, label)
    transport = resolved['transport']
    if transport is None:
        if refusal := route_refusal(resolved['source']):
            raise ValidationError(refusal)
        if resolved['source'] == 'disabled':
            raise ValidationError('The connector is disabled; enable it before testing.')
        raise ValidationError('The connector reaches no origin: nothing to test.')
    from workspaces.mcp_transport import probe_origin
    outcome, version = probe_origin(transport)
    return ConnectorEndpointTest.objects.create(
        organization=member.organization, provider=label,
        connector=record if resolved['source'] == 'registered' else None,
        origin=transport['api_base'], outcome=outcome, server_version=version, tested_by=member)


def offered_to(record, teams):
    """Whether this current connector revision is offered to a member of these
    active policy teams (ADR 0077): an enabled MCP connector, available on its
    route, whose audience includes them."""
    from .teams import audience_admits
    if record.kind != MCP or not record.enabled:
        return False
    if record.route != Connector.Route.DIRECT_HOST:
        from workspaces.extensions import around
        if not around('connector.route', lambda record=None: False)():
            return False
    return audience_admits(record.audience, teams)


def member_mcp_connectors(member):
    """The current, enabled `mcp` connectors offered to this member (ADR
    0077's audience) for the Connections drawer, each with whether it needs the
    member's own token and the member's active grant for it, if any."""
    from .models import ConnectorGrant
    if not isinstance(member, Membership):
        return []
    teams = None
    rows = []
    for record in current_connectors(member.organization):
        if record.audience != EVERYONE and teams is None and record.kind == MCP and record.enabled:
            teams = active_team_ids(member)
        if not offered_to(record, teams or ()):
            continue
        from .company_control_guards import mcp_connection_block_reason
        block_reason = mcp_connection_block_reason(record)
        served = not block_reason
        connect_reason = ''
        if served and record.route != Connector.Route.DIRECT_HOST:
            from workspaces.extensions import NOT_OFFERED, around
            connect_reason = around('connector.verifying', lambda member, require=False: NOT_OFFERED)(member)
        mode, refusal = connecting(record)
        if served and refusal:
            connect_reason = refusal
        # ADR 0082: every active connection to this server, oldest first;
        # ``grant`` stays the newest for callers that name one.
        grants = list(ConnectorGrant.objects.filter(subject=member, provider=record.label,
                                                    status=ConnectorGrant.Status.ACTIVE).order_by('grant_version'))
        rows.append({'label': record.label, 'origin': record.origin, 'credential_mode': record.credential_mode,
                     'route': record.route, 'revision': record.revision, 'enabled': served, 'sign_in': mode,
                     'unavailable_reason': block_reason, 'connect_unavailable_reason': connect_reason,
                     'per_user': record.credential_mode == Connector.CredentialMode.PER_USER,
                     'operations': list(record.operations), 'grant': grants[-1] if grants else None,
                     'grants': grants})
    return rows


def verify_mcp_token(organization, label, token):
    """Check a member's bearer token against the tenant's MCP server before
    custody keeps it: the server must open a session with it at the
    recorded revision. The denial text is fixed and names no server output."""
    record = current_connector(organization, label)
    if record is None or record.kind != MCP or record.credential_mode != Connector.CredentialMode.PER_USER:
        raise ProviderDenied('That connector takes no personal token.')
    resolved = resolve_endpoint(None, registration_answer(record),
                                ca_choices=settings.CONNECTOR_CA_CHOICES,
                                private_allowed=settings.CONNECTOR_PRIVATE_ALLOWED)
    if resolved['transport'] is None:
        if refusal := route_refusal(resolved['source']):
            raise ProviderDenied(refusal)
        raise ProviderDenied('The connector is disabled or reaches no origin.')
    try:
        discover(resolved['transport'], token)
    except GrantRevoked:
        raise ProviderDenied('The server did not accept that token.') from None
    except TransportFailed as exc:
        raise ProviderDenied(DISCOVERY_FAILURES.get(str(exc), 'The server could not be reached to verify the token.')
                             .replace('; nothing was recorded', '').replace(' Nothing was recorded.', '')) from None
    return record


def check_verified_mcp_connector(locked, verified):
    """Refuse to reserve or publish a token if the connector changed since verification."""
    current = current_connector(locked.organization, verified.label)
    teams = active_team_ids(locked) if current is not None and current.audience != EVERYONE else ()
    if (current is None or current.pk != verified.pk or current.removed or current.kind != MCP
            or current.route != Connector.Route.DIRECT_HOST
            or current.credential_mode != Connector.CredentialMode.PER_USER
            or connecting(current)[0] != 'token'
            or not offered_to(current, teams)):
        raise ValidationError('This connector changed while your token was being checked. Nothing was stored.')
