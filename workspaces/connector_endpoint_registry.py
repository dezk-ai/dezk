"""The tenant's current connector registration, answered from the control plane.

ADR 0075 lets a security administrator register, from the Company drawer's
Connectors tab, where a host-managed connector reaches its provider: the
origin, which trust store verifies it, the addresses the transport may
connect to, and whether the connector is enabled for the tenant. ADR 0077
makes that a catalog entry with a label, a kind, the enabled operations and
an audience (everyone, or the members of named policy teams). Django holds
the registration as immutable revisions; this module lets the runtime follow
it. The route proxy asks before each MCP request which registration is
current and builds that request's transport from the answer, and asks which
policy teams the calling subject belongs to now, so a connector assigned to
teams is refused for a subject outside them (ADR 0230; the host MCP
connector service ran these calls until slice 5e-4).

An answer names an origin, a trust store choice, addresses, operations,
team ids and flags only; it carries no secret and no file path. Which CA
bundle a trust store choice means, and whether a private origin without
pinned addresses is allowed at all, is the launcher's knowledge
(`endpoint_options`), never the registry's.

ADR 0120: the registry also takes one workflow write, `egress_propose`, which
records a bot's request for network access as an application guard and never
changes a policy; `egress_list` reads the subject's own requests back.
"""
from dataclasses import asdict, fields
import ipaddress
import re
from urllib.parse import urlsplit
from uuid import UUID
import threading

from .service_rpc import RPC_MAX_RESPONSE_LIMIT, rpc

# ADR 0280: a following share takes a new version in bounded parts, under the 64 KiB request line;
# a version is at most the size of a shared file (tenancy.published_pages.FILE_LIMIT).
SHARE_PART_BYTES = 32 * 1024
SHARE_FILE_LIMIT = 20 * 1024 * 1024
SHARE_UPLOADS = 16
SHARE_UPLOAD_SECONDS = 60
from .firecracker import ProviderDenied
from .web_search_contract import KEYED_PROVIDERS, PROVIDERS
from .mcp_tools import EFFECT_CLASSES, TOOL_NAME, tool_checked

# A provider the runtime serves is the catalog label of a remote MCP server's
# registration (ADR 0077 step two). The built-in GitLab adapter's kind is
# retired (ADR 0128): its stored rows are never answered.
KINDS = ('mcp',)
CREDENTIAL_MODES = ('per-user', 'team', 'none')
TRUST_STORES = ('system', 'launcher')
SYSTEM_CA = '/etc/ssl/certs/ca-certificates.crt'
EVERYONE = 'everyone'
ACTIONS = ('current', 'memberships', 'catalog', 'company_skills', 'company_skill', 'catalog_skill', 'company_plugins', 'company_plugin',
           'egress_propose', 'egress_list')
ANSWER_FIELDS = {'tenant', 'provider', 'label', 'kind', 'revision', 'origin', 'path', 'ca', 'addresses', 'allow_private',
                 'operations', 'effects', 'tools', 'protocol_revision', 'audience', 'credential_mode', 'enabled'}
ROUTE_FIELDS = {'schema', 'route'}
# Present only when an administrator saved name rules for a Write tool.
NAME_FIELDS = {'name_rules'}
# The core registration route. A route transport of the MCP kind adds another (docs/editions.md).
HOST_ROUTE = 'direct_host'
CATALOG_LIMIT = 256
ADDRESS_LIMIT = 16
ORIGIN_LIMIT = 253
LABEL_LIMIT = 32
TEAM_LIMIT = 256
TIMEOUT = 15
# ADR 0120 egress access requests: the request text bounds and the closed
# refusal codes the control plane's service answers with.
EGRESS_DESTINATION_LIMIT = 300
EGRESS_REASON_LIMIT = 512
EGRESS_LIST_LIMIT = 32
EGRESS_STATES = frozenset({'pending', 'approved', 'rejected', 'expired'})
EGRESS_REFUSALS = frozenset({
    'invalid-destination', 'wildcard', 'loopback-or-metadata', 'platform-denied', 'mandatory-mediation',
    'hostname-port-unsupported', 'no-network-policy', 'no-group', 'subject-limit', 'tenant-limit', 'unavailable',
    'invalid-arguments'})
LABEL = re.compile(r'[a-z][a-z0-9_-]{0,31}')


class EndpointInvalid(ValueError):
    """An origin or address list the registration rules refuse; the text names the rule."""


def normalized_label(value):
    """A short lowercase identifier: the tool-name prefix `connector.<label>.`."""
    if not isinstance(value, str) or not value.strip():
        raise EndpointInvalid('Enter a label: a short lowercase name such as docs.')
    value = value.strip()
    if not LABEL.fullmatch(value):
        raise EndpointInvalid('A label is up to 32 lowercase letters, digits, hyphens or underscores, starting with a letter.')
    return value


def normalized_origin(value, *, allow_http=False):
    """One https origin: scheme, a DNS host name and an optional port. No
    path, query, fragment or userinfo, and no IP literal (the transport pins
    addresses separately and verifies the certificate against the name)."""
    if not isinstance(value, str) or not value.strip():
        raise EndpointInvalid('Enter the connector origin as an https URL, such as https://git.example.com.')
    value = value.strip()
    if len(value) > ORIGIN_LIMIT:
        raise EndpointInvalid('The origin is too long.')
    try:
        parts = urlsplit(value)
        hostname, port = parts.hostname, parts.port
    except ValueError:
        raise EndpointInvalid('The origin is not a valid URL.') from None
    # ADR 0126: plain http only where the caller allows it (an MCP server on
    # pinned private addresses); every other origin is https.
    if parts.scheme != 'https' and not (allow_http and parts.scheme == 'http'):
        raise EndpointInvalid('The origin must use https.')
    if parts.username is not None or parts.password is not None:
        raise EndpointInvalid('The origin must not carry a user name or password.')
    if parts.path not in ('', '/') or parts.query or parts.fragment:
        raise EndpointInvalid('The origin is the scheme, host and port only: no path, query or fragment.')
    if not hostname:
        raise EndpointInvalid('The origin needs a host name.')
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise EndpointInvalid('The origin must be a host name, not an IP address; pin the address separately.')
    labels = hostname.split('.')
    if any(not label or len(label) > 63 or label.startswith('-') or label.endswith('-')
           or not all(c.isalnum() or c == '-' for c in label) for label in labels):
        raise EndpointInvalid('The origin host name is not a valid DNS name.')
    if not hostname.isascii():
        raise EndpointInvalid('The origin host name must be ASCII.')
    default = 443 if parts.scheme == 'https' else 80
    return f'{parts.scheme}://{hostname}' + (f':{port}' if port and port != default else '')


def normalized_addresses(values):
    """Pinned IP literals, at most sixteen, each a global or private unicast
    address: loopback, link-local (the metadata range), multicast, reserved
    and unspecified addresses are refused whoever asks."""
    if isinstance(values, str):
        values = [v for v in values.replace('\n', ',').replace(' ', ',').split(',')]
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise EndpointInvalid('Pinned addresses must be a list of IP addresses.')
    addresses = []
    for value in values:
        value = value.strip()
        if not value:
            continue
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            raise EndpointInvalid(f'{value!r} is not an IP address.') from None
        if (address.is_loopback or address.is_link_local or address.is_multicast
                or address.is_reserved or address.is_unspecified):
            raise EndpointInvalid(f'{value} is a loopback, link-local, multicast or reserved address and cannot be pinned.')
        text = str(address)
        if text not in addresses:
            addresses.append(text)
    if len(addresses) > ADDRESS_LIMIT:
        raise EndpointInvalid(f'Pin at most {ADDRESS_LIMIT} addresses.')
    return addresses


def endpoint_options(environment):
    """What this launcher offers a registration beyond the page's own fields:
    the CA bundle each trust store choice means (the launcher's pinned bundle
    only when the environment names one) and whether a private origin without
    pinned addresses is allowed (a loopback fixture says so; an install never)."""
    choices = {'system': SYSTEM_CA}
    pinned = environment.get('CONNECTOR_CA', '').strip()
    if pinned and pinned != SYSTEM_CA:
        choices['launcher'] = pinned
    return {'ca_choices': choices,
            'private_allowed': environment.get('CONNECTOR_ALLOW_PRIVATE') == '1'}


def _tenant(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied('Invalid connector-endpoint registry tenant.') from None
    return value


def _provider(value):
    """A catalog label: the built-in provider's, or a remote MCP connector's."""
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise ProviderDenied('Invalid connector-endpoint registry provider.')
    return value


def _uuid_list(values, limit):
    if type(values) is not list or len(values) > limit or len(set(values)) != len(values):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    return [_tenant(value) for value in values]


def endpoint_checked(value, tenant, provider):
    """A registry answer: None, or the tenant's current registration for the provider."""
    if value is None:
        return None
    if type(value) is not dict or set(value) - NAME_FIELDS not in (ANSWER_FIELDS, ANSWER_FIELDS | ROUTE_FIELDS):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if value['tenant'] != tenant:
        raise ProviderDenied('Connector-endpoint registry answer names another tenant.')
    if value['provider'] != provider or value['label'] != provider:
        raise ProviderDenied('Connector-endpoint registry answer names another provider.')
    if value['kind'] not in KINDS:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if type(value['revision']) is not int or value['revision'] < 1:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if value['ca'] not in TRUST_STORES:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if type(value['allow_private']) is not bool or type(value['enabled']) is not bool:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if value['credential_mode'] not in CREDENTIAL_MODES:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    route = registration_route(value)
    mcp = value['kind'] == 'mcp'
    if route != HOST_ROUTE:
        _route_transport(route).registered(value)
    try:
        origin = normalized_origin(value['origin'], allow_http=mcp)
        addresses = normalized_addresses(value['addresses'])
    except EndpointInvalid:
        raise ProviderDenied('Invalid connector-endpoint registry answer.') from None
    if origin != value['origin'] or addresses != value['addresses']:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    # ADR 0126: only a private MCP server at pinned addresses may be plain http.
    if origin.startswith('http://') and not (value['allow_private'] and addresses):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    path = value['path']
    if not isinstance(path, str) or (path and not mcp) or len(path) > ORIGIN_LIMIT:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if mcp:
        from .mcp_transport import PROTOCOL_REVISIONS, normalized_path
        normalized_path(path)
    # ADR 0095: blank until discovery proves one of the listed revisions.
    revision = value['protocol_revision']
    if revision != '' and (not mcp or revision not in PROTOCOL_REVISIONS):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    tools = value['tools']
    if type(tools) is not list or len(tools) > CATALOG_LIMIT or (tools and not mcp):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    tools = [tool_checked(tool) for tool in tools]
    if len({tool['name'] for tool in tools}) != len(tools):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    operations = value['operations']
    pattern = TOOL_NAME
    # An MCP server enables up to its discovered tools (the page's budget is
    # 256); 64 refused every answer once GitLab's server passed it, and every
    # turn of the company failed before a round (iteration 565).
    if (type(operations) is not list or len(operations) > CATALOG_LIMIT
            or any(type(op) is not str or not pattern.fullmatch(op) for op in operations)
            or len(set(operations)) != len(operations)):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if mcp:
        # An enabled operation is a discovered, offerable tool of this revision;
        # a suspended or unknown one is not offered whatever the row says.
        offerable = {tool['name'] for tool in tools if tool['offerable']}
        if any(op not in offerable for op in operations):
            raise ProviderDenied('Invalid connector-endpoint registry answer.')
    effects = value['effects']
    if (type(effects) is not dict or set(effects) - set(operations)
            or any(effect not in EFFECT_CLASSES for effect in effects.values())):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    if mcp and set(effects) != set(operations):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    audience = value['audience']
    if audience != EVERYONE:
        if type(audience) is not list or not audience:
            raise ProviderDenied('Invalid connector-endpoint registry answer.')
        audience = _uuid_list(audience, TEAM_LIMIT)
    result = {'tenant': tenant, 'provider': provider, 'label': provider, 'kind': value['kind'],
            'revision': value['revision'], 'origin': origin, 'path': path, 'ca': value['ca'], 'addresses': addresses,
            'allow_private': value['allow_private'], 'operations': list(operations), 'effects': dict(effects),
            'tools': tools, 'protocol_revision': revision, 'audience': audience,
            'credential_mode': value['credential_mode'],
            'enabled': value['enabled']}
    if 'schema' in value:
        result.update(schema=2, route=route)
    if 'name_rules' in value:
        from .mcp_names import rules_checked
        try:
            rules = rules_checked(value['name_rules'], effects)
        except ValueError:
            raise ProviderDenied('Invalid connector-endpoint registry answer.') from None
        if not rules:
            raise ProviderDenied('Invalid connector-endpoint registry answer.')
        result['name_rules'] = rules
    return result


def registration_route(registration):
    """Closed route extension; the legacy shape means direct-host only. A route other than the host route must be
    one that a route transport of the MCP kind registers (docs/editions.md); the open edition has none."""
    present = ROUTE_FIELDS & set(registration)
    if not present:
        return HOST_ROUTE
    if (present != ROUTE_FIELDS or type(registration['schema']) is not int or registration['schema'] != 2
            or type(registration['route']) is not str
            or registration['route'] != HOST_ROUTE and registration['route'] not in _registered_routes()):
        raise ProviderDenied('Invalid connector route publication.')
    return registration['route']


def _registered_routes():
    from .connector_manifest import route_names
    return route_names()


def _route_transport(route):
    """The route transport of a registration route other than the host route. It has ``registered(registration)``,
    which checks the registration on its route and gives its registered identity, ``unavailable_source``, the
    resolution source of an enabled registration that no host transport serves, and ``unavailable``, its refusal
    text."""
    from .connector_manifest import route_transport
    return route_transport(route)


def catalog_checked(value, tenant):
    """A registry answer to `catalog`: the tenant's current remote MCP
    connectors, one answer each, labels distinct."""
    if type(value) is not list or len(value) > CATALOG_LIMIT:
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    answers = []
    for entry in value:
        if type(entry) is not dict or not isinstance(entry.get('label'), str):
            raise ProviderDenied('Invalid connector-endpoint registry answer.')
        checked = endpoint_checked(entry, tenant, _provider(entry['label']))
        if checked['kind'] != 'mcp':
            raise ProviderDenied('Invalid connector-endpoint registry answer.')
        answers.append(checked)
    if len({answer['label'] for answer in answers}) != len(answers):
        raise ProviderDenied('Invalid connector-endpoint registry answer.')
    return answers


# The retired company_skills and company_skill wire actions (ADR 0125) keep these
# validators only for a rolling service upgrade; django_company_skills answers empty,
# and nothing produces the full answer shape. Remove the actions and the validators
# once no deployed runtime sends either action.
SKILL_META = {'name': 64, 'description': 1024, 'identifier': 256, 'source': 32, 'trust_level': 32,
              'scan_verdict': 32, 'digest': 64}


def skill_checked(value, tenant, files=False):
    """One company skill answer (ADR 0092) in the closed shape the runtime
    keeps; with ``files`` the bundle's text files, in the store's bounds."""
    from .skill_store import checked_bundle
    expected = {'tenant', 'revision', 'enabled', *SKILL_META, *(('files',) if files else ())}
    if not isinstance(value, dict) or set(value) != expected or value['tenant'] != tenant:
        raise ProviderDenied('Invalid company skill answer.')
    if type(value['revision']) is not int or value['revision'] < 1 or type(value['enabled']) is not bool:
        raise ProviderDenied('Invalid company skill answer.')
    for key, limit in SKILL_META.items():
        if type(value[key]) is not str or not value[key] or len(value[key].encode('utf-8')) > limit:
            raise ProviderDenied('Invalid company skill answer.')
    if files:
        checked_bundle({key: value[key] for key in ('name', 'description', 'identifier', 'source', 'trust_level',
                                                     'scan_verdict', 'files')})
    return dict(value)


def skills_checked(values, tenant):
    if not isinstance(values, list) or len(values) > 64:
        raise ProviderDenied('Invalid company skill answer.')
    checked = [skill_checked(value, tenant) for value in values]
    if len({item['name'] for item in checked}) != len(checked):
        raise ProviderDenied('Invalid company skill answer.')
    return checked


def catalog_skill_checked(value, tenant, subject, scope, catalog_id, revision, profile):
    """Closed authoring answer; IDs and content never substitute for owner checks."""
    from .skill_catalog_contract import PublishedSkillRevision
    from .skill_catalog_snapshot import SkillCatalogSnapshot
    if (type(value) is not dict or set(value) != {'tenant', 'subject', 'teams', 'revision'}
            or value['tenant'] != tenant or value['subject'] != subject
            or type(value['teams']) not in (list, tuple) or len(value['teams']) > 64
            or any(type(team) is not str or _tenant(team) != team for team in value['teams'])
            or type(value['revision']) is not dict):
        raise ProviderDenied('Skill not available.')
    raw = value['revision']
    if set(raw) != {field.name for field in fields(PublishedSkillRevision)}:
        raise ProviderDenied('Skill not available.')
    if any(type(raw[key]) not in (tuple, list) for key in
           ('audience', 'required_capabilities', 'verified_profiles', 'assistants')):
        raise ProviderDenied('Skill not available.')
    item = PublishedSkillRevision(**{**raw, **{key: tuple(raw[key]) for key in
        ('audience', 'required_capabilities', 'verified_profiles', 'assistants')}})
    SkillCatalogSnapshot._revision(item)
    if ((item.scope, item.catalog_id, item.revision) != (scope, catalog_id, revision)
            or profile not in item.verified_profiles
            or item.state != 'published'
            or (item.audience and not set(item.audience).intersection(value['teams']))):
        raise ProviderDenied('Skill not available.')
    return {'tenant': tenant, 'subject': subject, 'teams': list(value['teams']),
            'revision': asdict(item)}


def plugin_checked(value, tenant, files=False):
    """One company plugin answer (ADR 0096): its loadable identity and the
    declared surface the broker admits; with ``files`` the plugin's text files,
    in the library's bounds and matching the digest."""
    from .skill_store import bundle_digest
    expected = {'tenant', 'name', 'revision', 'digest', 'scan_verdict', 'tools', 'hooks', *(('files',) if files else ())}
    if not isinstance(value, dict) or set(value) != expected or value['tenant'] != tenant:
        raise ProviderDenied('Invalid company plugin answer.')
    if (type(value['name']) is not str or not 1 <= len(value['name']) <= 64
            or type(value['revision']) is not int or value['revision'] < 1
            or type(value['digest']) is not str or len(value['digest']) != 64
            or value['scan_verdict'] not in ('safe', 'caution')
            or not isinstance(value['hooks'], list) or not isinstance(value['tools'], list) or len(value['tools']) > 8):
        raise ProviderDenied('Invalid company plugin answer.')
    for tool in value['tools']:
        if (not isinstance(tool, dict) or set(tool) != {'name', 'description', 'parameters', 'action_class'}
                or tool['action_class'] not in ('guest-local', 'shell') or not isinstance(tool['parameters'], dict)
                or type(tool['name']) is not str or type(tool['description']) is not str):
            raise ProviderDenied('Invalid company plugin answer.')
    if any(hook not in ('post_tool_call', 'pre_tool_call', 'transform_terminal_output', 'transform_tool_result')
           for hook in value['hooks']):
        raise ProviderDenied('Invalid company plugin answer.')
    if files:
        plugin_files = value['files']
        if (not isinstance(plugin_files, dict) or not 1 <= len(plugin_files) <= 64
                or any(type(k) is not str or type(v) is not str for k, v in plugin_files.items())
                or sum(len(v.encode('utf-8')) for v in plugin_files.values()) > 256 * 1024
                or bundle_digest(plugin_files) != value['digest']):
            raise ProviderDenied('Invalid company plugin answer.')
    return dict(value)


def plugins_checked(values, tenant):
    if not isinstance(values, list) or len(values) > 16:
        raise ProviderDenied('Invalid company plugin answer.')
    checked = [plugin_checked(value, tenant) for value in values]
    names = [tool['name'] for item in checked for tool in item['tools']]
    if len({item['name'] for item in checked}) != len(checked) or len(set(names)) != len(names):
        raise ProviderDenied('Invalid company plugin answer.')
    return checked


WEB_SEARCH_PROVIDERS = tuple(PROVIDERS)
WEB_SEARCH_FIELDS = {'provider', 'handle', 'key_version', 'key_id', 'daily_cap'}
WEB_SEARCH_CAP_MAX = 10000


def web_search_checked(value, tenant):
    """ADR 0080 amendment 2026-10-24: a registry answer to `web_search`: None
    when the subject is not offered web search now, or the company entry's
    provider, current key handle, key id and version, and daily cap. Never a
    key byte. A keyless provider (SearXNG) names no key: those three are None."""
    _tenant(tenant)
    if value is None:
        return None
    if (type(value) is not dict or set(value) != WEB_SEARCH_FIELDS
            or value['provider'] not in WEB_SEARCH_PROVIDERS
            or type(value['daily_cap']) is not int or not 1 <= value['daily_cap'] <= WEB_SEARCH_CAP_MAX):
        raise ProviderDenied('Invalid web search answer.')
    if value['provider'] not in KEYED_PROVIDERS:
        if any(value[name] is not None for name in ('handle', 'key_id', 'key_version')):
            raise ProviderDenied('Invalid web search answer.')
        return {name: value[name] for name in ('provider', 'handle', 'key_version', 'key_id', 'daily_cap')}
    if type(value['key_version']) is not int or not 1 <= value['key_version'] < 2 ** 53:
        raise ProviderDenied('Invalid web search answer.')
    return {'provider': value['provider'], 'handle': _tenant(value['handle']),
            'key_version': value['key_version'], 'key_id': _tenant(value['key_id']),
            'daily_cap': value['daily_cap']}


def memberships_checked(value):
    """A registry answer to `memberships`: the subject's active team ids."""
    return _uuid_list(value, TEAM_LIMIT)


def egress_text(value, limit):
    """Bounded request text: a non-empty string of at most `limit` bytes without control characters."""
    if (type(value) is not str or not value.strip() or len(value.encode('utf-8')) > limit
            or any(ord(character) < 32 or ord(character) == 127 for character in value)):
        raise ProviderDenied('Invalid egress request text.')
    return value


def egress_answer_checked(value):
    """A registry answer to `egress_propose`: the request `{id, state, destination}`
    with state `pending`, or `{'refused': code}` with a closed code."""
    if type(value) is not dict:
        raise ProviderDenied('Invalid egress request answer.')
    if set(value) == {'refused'}:
        if value['refused'] not in EGRESS_REFUSALS:
            raise ProviderDenied('Invalid egress request answer.')
        return {'refused': value['refused']}
    if (set(value) != {'id', 'state', 'destination'} or value['state'] != 'pending'
            or type(value['destination']) is not str
            or len(value['destination'].encode('utf-8')) > EGRESS_DESTINATION_LIMIT):
        raise ProviderDenied('Invalid egress request answer.')
    return {'id': _tenant(value['id']), 'state': 'pending', 'destination': value['destination']}


def egress_list_checked(values):
    """A registry answer to `egress_list`: at most 32 of `{id, state, destination, note}`."""
    if type(values) is not list or len(values) > EGRESS_LIST_LIMIT:
        raise ProviderDenied('Invalid egress request list.')
    checked = []
    for item in values:
        if (type(item) is not dict or set(item) != {'id', 'state', 'destination', 'note'}
                or item['state'] not in EGRESS_STATES or type(item['destination']) is not str
                or len(item['destination'].encode('utf-8')) > EGRESS_DESTINATION_LIMIT
                or type(item['note']) is not str or len(item['note']) > 200
                or any(ord(character) < 32 or ord(character) == 127 for character in item['note'])):
            raise ProviderDenied('Invalid egress request list.')
        checked.append({'id': _tenant(item['id']), 'state': item['state'],
                        'destination': item['destination'], 'note': item['note']})
    if len({item['id'] for item in checked}) != len(checked):
        raise ProviderDenied('Invalid egress request list.')
    return checked


class ConnectorEndpointRegistry:
    """Answer `current`, `memberships` and `catalog` for the admitted caller
    identities from trusted lookups: `current(tenant, provider)` is the
    tenant's newest registration or None; `memberships(tenant, subject)` the
    ids of the active policy teams the subject belongs to now (none without
    a lookup); `catalog(tenant)` the tenant's current remote MCP connectors
    (none without a lookup)."""

    def __init__(self, current, *, allowed_uids, memberships=None, catalog=None, company_skills=None, company_skill=None,
                 catalog_skill=None, company_plugins=None, company_plugin=None, egress_propose=None, egress_list=None,
                 app_propose=None, app_list=None, app_run=None, computer_size=None, web_search=None,
                 web_search_test=None, shares=None):
        try:
            uids = frozenset(allowed_uids)
        except TypeError:
            raise ProviderDenied('Invalid connector-endpoint registry configuration.') from None
        if (not callable(current) or not uids
                or any(type(uid) is not int or uid < 0 for uid in uids)
                or (memberships is not None and not callable(memberships))
                or (catalog is not None and not callable(catalog))
                or (company_skills is not None and not callable(company_skills))
                or (company_skill is not None and not callable(company_skill))
                or (catalog_skill is not None and not callable(catalog_skill))
                or (company_plugins is not None and not callable(company_plugins))
                or (company_plugin is not None and not callable(company_plugin))
                or (egress_propose is not None and not callable(egress_propose))
                or (egress_list is not None and not callable(egress_list))
                or (app_propose is not None and not callable(app_propose))
                or (app_run is not None and not callable(app_run))
                or (app_list is not None and not callable(app_list))
                or (computer_size is not None and not callable(computer_size))
                or (web_search is not None and not callable(web_search))
                or (web_search_test is not None and not callable(web_search_test))
                or (shares is not None and (type(shares) is not tuple or len(shares) != 2
                                            or not all(callable(item) for item in shares)))):
            raise ProviderDenied('Invalid connector-endpoint registry configuration.')
        self.current, self.allowed_uids, self.memberships = current, uids, memberships
        self.catalog = catalog
        # ADR 0092: the tenant's skill library for a subject, and one skill's files.
        self.company_skills, self.company_skill = company_skills, company_skill
        self.catalog_skill = catalog_skill
        # ADR 0096: the tenant's plugin library for a subject, and one plugin's files.
        self.company_plugins, self.company_plugin = company_plugins, company_plugin
        # ADR 0120: a bot's egress access request, and the subject's own requests.
        self.egress_propose, self.egress_list = egress_propose, egress_list
        # ADR 0138: a bot's request to publish an app, and the subject's own apps.
        self.app_propose, self.app_list, self.app_run = app_propose, app_list, app_run
        # ADR 0139: the size the host boots a member's computer at.
        self.computer_size = computer_size
        # ADR 0080 amendment 2026-10-24: whether a subject is offered web search now, and with which key.
        self.web_search = web_search
        self.web_search_test = web_search_test
        # ADR 0280: whether a shown file is shared, and the new version a following share takes.
        self.shares = shares
        self.share_uploads, self.share_lock = {}, threading.Lock()

    def share_part(self, request):
        """ADR 0280: one bounded part of a new version; the last part applies it once its digest matches."""
        import base64
        import hashlib
        import time
        tenant, subject, conversation = (_tenant(request[key]) for key in ('tenant', 'subject', 'conversation'))
        path, name, size, digest, part, parts, data = (request[key] for key in
            ('path', 'name', 'size', 'sha256', 'part', 'parts', 'data'))
        if (type(path) is not str or not 1 <= len(path) <= 512 or type(name) is not str or not 1 <= len(name) <= 255
                or type(size) is not int or not 1 <= size <= SHARE_FILE_LIMIT
                or type(digest) is not str or not re.fullmatch('[0-9a-f]{64}', digest)
                or type(parts) is not int or parts != -(-size // SHARE_PART_BYTES)
                or type(part) is not int or not 0 <= part < parts or type(data) is not str):
            raise ProviderDenied('Invalid connector-endpoint registry request.')
        try:
            piece = base64.b64decode(data, validate=True)
        except ValueError:
            raise ProviderDenied('Invalid connector-endpoint registry request.') from None
        key = (tenant, subject, conversation, path, digest)
        now = time.monotonic()
        with self.share_lock:
            for stale in [item for item, value in self.share_uploads.items() if value['expires'] <= now]:
                del self.share_uploads[stale]
            upload = self.share_uploads.get(key) if part else None
            if part == 0:
                if len(self.share_uploads) >= SHARE_UPLOADS:
                    raise ProviderDenied('Too many share updates.')
                upload = self.share_uploads[key] = {'data': bytearray(), 'next': 0}
            if upload is None or upload['next'] != part or len(upload['data']) + len(piece) > size:
                self.share_uploads.pop(key, None)
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            upload['data'] += piece
            upload['next'], upload['expires'] = part + 1, now + SHARE_UPLOAD_SECONDS
            if part + 1 < parts:
                return {'received': part}
            del self.share_uploads[key]
        body = bytes(upload['data'])
        if len(body) != size or hashlib.sha256(body).hexdigest() != digest:
            raise ProviderDenied('Invalid connector-endpoint registry request.')
        answer = self.shares[1](tenant, subject, conversation, path, name, body)
        if (type(answer) is not dict or set(answer) != {'updated', 'kept'}
                or not all(type(answer[key]) is int and answer[key] >= 0 for key in answer)):
            raise ProviderDenied('Invalid share update answer.')
        return answer

    def handle(self, request, uid):
        if uid not in self.allowed_uids or type(request) is not dict:
            raise ProviderDenied('Connector-endpoint registry caller denied.')
        action = request.get('action')
        if action == 'web_search_test':
            from .web_search_contract import key_test_request_checked
            value = key_test_request_checked({**request, 'action': 'test'})
            if self.web_search_test is None:
                return None
            return self.web_search_test(value)
        if action == 'web_search':
            if set(request) != {'action', 'tenant', 'subject'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            if self.web_search is None:
                return None
            return web_search_checked(self.web_search(tenant, subject), tenant)
        if action == 'memberships':
            if set(request) != {'action', 'tenant', 'subject'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            if self.memberships is None:
                return []
            return memberships_checked(self.memberships(tenant, subject))
        if action == 'catalog':
            if set(request) != {'action', 'tenant'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant = _tenant(request['tenant'])
            if self.catalog is None:
                return []
            return catalog_checked(self.catalog(tenant), tenant)
        if action == 'company_skills':
            if set(request) != {'action', 'tenant', 'subject'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            if self.company_skills is None:
                return []
            return skills_checked(self.company_skills(tenant, subject), tenant)
        if action == 'company_skill':
            if (set(request) != {'action', 'tenant', 'name', 'revision'} or type(request['name']) is not str
                    or not 1 <= len(request['name']) <= 64 or type(request['revision']) is not int
                    or not 1 <= request['revision'] < 2**53):
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant = _tenant(request['tenant'])
            answer = self.company_skill(tenant, request['name'], request['revision']) if self.company_skill is not None else None
            if answer is None:
                raise ProviderDenied('Company skill not found.')
            return skill_checked(answer, tenant, files=True)
        if action == 'catalog_skill':
            if set(request) != {'action', 'tenant', 'subject', 'scope', 'catalog_id', 'revision', 'profile'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            scope, catalog_id, revision, profile = (request[key] for key in
                ('scope', 'catalog_id', 'revision', 'profile'))
            from .skill_catalog_snapshot import PROFILE
            if (scope not in ('platform', 'company') or _tenant(catalog_id) != catalog_id
                    or type(revision) is not int or revision < 1
                    or type(profile) is not str or not PROFILE.fullmatch(profile)
                    or self.catalog_skill is None):
                raise ProviderDenied('Skill not available.')
            answer = self.catalog_skill(tenant, subject, scope, catalog_id, revision, profile)
            return catalog_skill_checked(answer, tenant, subject, scope, catalog_id, revision, profile)
        if action == 'company_plugins':
            if set(request) != {'action', 'tenant', 'subject'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            if self.company_plugins is None:
                return []
            return plugins_checked(self.company_plugins(tenant, subject), tenant)
        if action == 'company_plugin':
            if (set(request) != {'action', 'tenant', 'name', 'revision'} or type(request['name']) is not str
                    or not 1 <= len(request['name']) <= 64 or type(request['revision']) is not int
                    or not 1 <= request['revision'] < 2**53):
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant = _tenant(request['tenant'])
            answer = self.company_plugin(tenant, request['name'], request['revision']) if self.company_plugin is not None else None
            if answer is None:
                raise ProviderDenied('Company plugin not found.')
            return plugin_checked(answer, tenant, files=True)
        if action == 'egress_propose':
            if set(request) != {'action', 'tenant', 'subject', 'bot', 'run', 'destination', 'reason'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            bot, run = _tenant(request['bot']), _tenant(request['run'])
            destination = egress_text(request['destination'], EGRESS_DESTINATION_LIMIT)
            reason = egress_text(request['reason'], EGRESS_REASON_LIMIT)
            if self.egress_propose is None:
                return {'refused': 'unavailable'}
            return egress_answer_checked(self.egress_propose(
                tenant, subject, bot=bot, run=run, destination=destination, reason=reason))
        if action == 'app_propose':
            from .app_contract import bot_answer_checked, bot_request_checked
            if set(request) != {'action', 'tenant', 'subject', 'bot', 'run', 'name', 'port', 'command', 'cwd'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            bot, run = _tenant(request['bot']), _tenant(request['run'])
            name, port, command, cwd = bot_request_checked(request['name'], request['port'], request['command'],
                                                           request['cwd'])
            if self.app_propose is None:
                return {'refused': 'unavailable'}
            return bot_answer_checked(self.app_propose(tenant, subject, bot=bot, run=run, name=name, port=port,
                                                       command=command, cwd=cwd))
        if action == 'app_run':
            from .app_contract import bot_request_checked, bot_run_checked, checked_owner_only
            if set(request) != {'action', 'tenant', 'subject', 'bot', 'run', 'name', 'port', 'command', 'cwd',
                                'owner_only'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            bot, run = _tenant(request['bot']), _tenant(request['run'])
            name, port, command, cwd = bot_request_checked(request['name'], request['port'], request['command'],
                                                           request['cwd'])
            owner_only = checked_owner_only(request['owner_only'])
            if self.app_run is None:
                return {'refused': 'unavailable'}
            return bot_run_checked(self.app_run(tenant, subject, bot=bot, name=name, port=port, command=command, cwd=cwd,
                                                owner_only=owner_only))
        if action == 'computer_size':
            if set(request) != {'action', 'tenant', 'subject'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            if self.computer_size is None:
                raise ProviderDenied('Computer size unavailable.')
            return computer_size_checked(self.computer_size(tenant, subject))
        if action == 'app_list':
            from .app_contract import bot_list_checked
            if set(request) != {'action', 'tenant', 'subject'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            if self.app_list is None:
                return []
            return bot_list_checked(self.app_list(tenant, subject))
        if action == 'share_follows':
            if set(request) != {'action', 'tenant', 'subject', 'conversation', 'path'} or type(request['path']) is not str:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject, conversation = (_tenant(request[key]) for key in ('tenant', 'subject', 'conversation'))
            return {'follows': bool(self.shares is not None and self.shares[0](tenant, subject, conversation, request['path']) is True)}
        if action == 'share_part':
            if set(request) != {'action', 'tenant', 'subject', 'conversation', 'path', 'name', 'size', 'sha256',
                                'part', 'parts', 'data'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            if self.shares is None:
                return {'updated': 0, 'kept': 0}
            return self.share_part(request)
        if action == 'egress_list':
            if set(request) != {'action', 'tenant', 'subject'}:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            tenant, subject = _tenant(request['tenant']), _tenant(request['subject'])
            if self.egress_list is None:
                return []
            return egress_list_checked(self.egress_list(tenant, subject))
        if action != 'current':
            # docs/editions.md (R4-W4): a tool kind may serve further actions (its ``registry_actions``); the core
            # refuses every other action as an invalid request.
            from .extensions import part
            actions = part('tools', 'registry_actions')
            handler = None if actions is None or type(action) is not str else actions.get(action)
            if handler is None:
                raise ProviderDenied('Invalid connector-endpoint registry request.')
            return handler(self, request)
        if set(request) != {'action', 'tenant', 'provider'}:
            raise ProviderDenied('Invalid connector-endpoint registry request.')
        tenant, provider = _tenant(request['tenant']), _provider(request['provider'])
        return endpoint_checked(self.current(tenant, provider), tenant, provider)


class RegistryClient:
    """The registry over its socket: callable as `current(tenant, provider)`,
    with `memberships(tenant, subject)`; both validated on the way back."""

    def __init__(self, socket_path, expected_uid):
        if not isinstance(socket_path, str) or not socket_path:
            raise ProviderDenied('Invalid connector-endpoint registry socket.')
        if type(expected_uid) is not int or expected_uid < 0:
            raise ProviderDenied('Invalid connector-endpoint registry identity.')
        self.socket_path, self.expected_uid = socket_path, expected_uid

    def __call__(self, tenant, provider):
        tenant, provider = _tenant(tenant), _provider(provider)
        # An MCP registration carries every discovered tool's schema: GitLab's
        # MCP server answered past the 64 KiB default and every turn of the
        # member ended invalid-service-response (iteration 551, 2026-10-03).
        return endpoint_checked(
            rpc(self.socket_path, {'action': 'current', 'tenant': tenant, 'provider': provider},
                expected_uid=self.expected_uid, response_limit=RPC_MAX_RESPONSE_LIMIT),
            tenant, provider)

    def web_search(self, tenant, subject):
        """ADR 0080: the subject's web search entry now, or None."""
        tenant, subject = _tenant(tenant), _tenant(subject)
        return web_search_checked(
            rpc(self.socket_path, {'action': 'web_search', 'tenant': tenant, 'subject': subject},
                expected_uid=self.expected_uid), tenant)

    def web_search_test(self, request):
        from .web_search_contract import key_test_request_checked
        value = key_test_request_checked(request)
        return rpc(self.socket_path, {**value, 'action': 'web_search_test'}, expected_uid=self.expected_uid)

    def memberships(self, tenant, subject):
        tenant, subject = _tenant(tenant), _tenant(subject)
        return memberships_checked(
            rpc(self.socket_path, {'action': 'memberships', 'tenant': tenant, 'subject': subject},
                expected_uid=self.expected_uid))

    def company_skills(self, tenant, subject):
        return skills_checked(
            rpc(self.socket_path, {'action': 'company_skills', 'tenant': tenant, 'subject': subject},
                expected_uid=self.expected_uid), tenant)

    def company_skill(self, tenant, name, revision):
        return skill_checked(
            rpc(self.socket_path, {'action': 'company_skill', 'tenant': tenant, 'name': name, 'revision': revision},
                expected_uid=self.expected_uid), tenant, files=True)

    def catalog_skill(self, tenant, subject, scope, catalog_id, revision, profile):
        tenant, subject, catalog_id = _tenant(tenant), _tenant(subject), _tenant(catalog_id)
        from .skill_catalog_snapshot import PROFILE
        if (scope not in ('platform', 'company') or type(revision) is not int or revision < 1
                or type(profile) is not str or not PROFILE.fullmatch(profile)):
            raise ProviderDenied('Skill not available.')
        answer = rpc(self.socket_path, {'action': 'catalog_skill', 'tenant': tenant, 'subject': subject,
            'scope': scope, 'catalog_id': catalog_id, 'revision': revision, 'profile': profile},
            expected_uid=self.expected_uid, response_limit=RPC_MAX_RESPONSE_LIMIT)
        checked = catalog_skill_checked(answer, tenant, subject, scope, catalog_id, revision, profile)
        raw = checked['revision']
        from .skill_catalog_contract import PublishedSkillRevision
        return tuple(checked['teams']), PublishedSkillRevision(**raw)

    def company_plugins(self, tenant, subject):
        return plugins_checked(
            rpc(self.socket_path, {'action': 'company_plugins', 'tenant': tenant, 'subject': subject},
                expected_uid=self.expected_uid), tenant)

    def company_plugin(self, tenant, name, revision):
        return plugin_checked(
            rpc(self.socket_path, {'action': 'company_plugin', 'tenant': tenant, 'name': name, 'revision': revision},
                expected_uid=self.expected_uid), tenant, files=True)

    def catalog(self, tenant):
        tenant = _tenant(tenant)
        return catalog_checked(
            rpc(self.socket_path, {'action': 'catalog', 'tenant': tenant}, expected_uid=self.expected_uid,
                response_limit=RPC_MAX_RESPONSE_LIMIT), tenant)

    def egress_propose(self, tenant, subject, *, bot, run, destination, reason):
        """ADR 0120: record the subject's request for one destination; the
        identities come from the dispatch grant the caller holds, never from a guest."""
        tenant, subject, bot, run = _tenant(tenant), _tenant(subject), _tenant(bot), _tenant(run)
        destination = egress_text(destination, EGRESS_DESTINATION_LIMIT)
        reason = egress_text(reason, EGRESS_REASON_LIMIT)
        return egress_answer_checked(
            rpc(self.socket_path, {'action': 'egress_propose', 'tenant': tenant, 'subject': subject, 'bot': bot,
                                   'run': run, 'destination': destination, 'reason': reason},
                expected_uid=self.expected_uid))

    def share_update(self, tenant, subject, conversation, path, name, data):
        """ADR 0280: hand a new version of a shown file to the member's shares that follow it.
        One question first; the bytes travel only when a share follows the file."""
        import base64
        import hashlib
        tenant, subject, conversation = _tenant(tenant), _tenant(subject), _tenant(conversation)
        identity = {'tenant': tenant, 'subject': subject, 'conversation': conversation, 'path': path}
        answer = rpc(self.socket_path, {'action': 'share_follows', **identity}, expected_uid=self.expected_uid)
        if type(answer) is not dict or answer.get('follows') is not True or not 1 <= len(data) <= SHARE_FILE_LIMIT:
            return {'updated': 0, 'kept': 0}
        parts, digest = -(-len(data) // SHARE_PART_BYTES), hashlib.sha256(data).hexdigest()
        for part in range(parts):
            piece = data[part * SHARE_PART_BYTES:(part + 1) * SHARE_PART_BYTES]
            answer = rpc(self.socket_path, {'action': 'share_part', **identity, 'name': name, 'size': len(data),
                                            'sha256': digest, 'part': part, 'parts': parts,
                                            'data': base64.b64encode(piece).decode('ascii')},
                         expected_uid=self.expected_uid)
        if (type(answer) is not dict or set(answer) != {'updated', 'kept'}
                or not all(type(answer[key]) is int and answer[key] >= 0 for key in answer)):
            raise ProviderDenied('Invalid share update answer.')
        return answer

    def egress_list(self, tenant, subject):
        tenant, subject = _tenant(tenant), _tenant(subject)
        return egress_list_checked(
            rpc(self.socket_path, {'action': 'egress_list', 'tenant': tenant, 'subject': subject},
                expected_uid=self.expected_uid))

    def app_propose(self, tenant, subject, *, bot, run, name, port, command, cwd):
        """ADR 0138: record the subject's app request; identities come from the dispatch grant."""
        from .app_contract import bot_answer_checked, bot_request_checked
        tenant, subject, bot, run = _tenant(tenant), _tenant(subject), _tenant(bot), _tenant(run)
        name, port, command, cwd = bot_request_checked(name, port, command, cwd)
        return bot_answer_checked(
            rpc(self.socket_path, {'action': 'app_propose', 'tenant': tenant, 'subject': subject, 'bot': bot,
                                   'run': run, 'name': name, 'port': port, 'command': command, 'cwd': cwd},
                expected_uid=self.expected_uid))

    def app_run(self, tenant, subject, *, bot, run, name, port, command, cwd, owner_only=False):
        """ADR 0138 amendment 2026-11-06: run an app for the subject alone; identities come from the grant.
        `owner_only` keeps the app from ever being shared."""
        from .app_contract import bot_request_checked, bot_run_checked, checked_owner_only
        tenant, subject, bot, run = _tenant(tenant), _tenant(subject), _tenant(bot), _tenant(run)
        name, port, command, cwd = bot_request_checked(name, port, command, cwd)
        return bot_run_checked(
            rpc(self.socket_path, {'action': 'app_run', 'tenant': tenant, 'subject': subject, 'bot': bot,
                                   'run': run, 'name': name, 'port': port, 'command': command, 'cwd': cwd,
                                   'owner_only': checked_owner_only(owner_only)},
                expected_uid=self.expected_uid))

    def computer_size(self, tenant, subject):
        """ADR 0139: the size to boot this member's computer at; any failure refuses the boot."""
        tenant, subject = _tenant(tenant), _tenant(subject)
        return computer_size_checked(
            rpc(self.socket_path, {'action': 'computer_size', 'tenant': tenant, 'subject': subject},
                expected_uid=self.expected_uid))['size']

    def app_list(self, tenant, subject):
        from .app_contract import bot_list_checked
        tenant, subject = _tenant(tenant), _tenant(subject)
        return bot_list_checked(rpc(self.socket_path, {'action': 'app_list', 'tenant': tenant, 'subject': subject},
                                    expected_uid=self.expected_uid))


def registry_client(socket_path, expected_uid):
    """`current(tenant, provider)` over the registry socket, with
    `.memberships(tenant, subject)`, validated on the way back."""
    return RegistryClient(socket_path, expected_uid)


def django_current_connector_endpoint():
    """The control plane's answer, imported lazily so runtime processes never load Django."""
    def current(tenant, provider):
        from tenancy.connector_endpoints import current_connector, served_answer
        from tenancy.models import Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        return served_answer(organization, current_connector(organization, provider), tenant)
    return current


def django_connector_catalog():
    """The control plane's answer to `catalog`: the tenant's current remote
    MCP connectors, one answer per label, enabled or not."""
    def catalog(tenant):
        from tenancy.connector_endpoints import current_connectors, served_answer
        from tenancy.models import Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return []
        # docs/editions.md (amendment of 2026-11-26): a connector on a route that no transport takes is not listed.
        from .connector_manifest import route_transports
        routes = route_transports()
        return [served_answer(organization, record, tenant) for record in current_connectors(organization)
                if record.kind == 'mcp' and record.route in routes]
    return catalog


def django_company_skills():
    """Retired wire actions answer empty during a rolling service upgrade."""
    def skills(tenant, subject):
        return []

    def skill(tenant, name, revision):
        return None
    return skills, skill


def django_catalog_skill():
    """One current exact curated revision for a signed-in bot authoring action."""
    def answer(tenant, subject, scope, catalog_id, revision, profile):
        from publication.skill_catalog import exact_for_subject
        from tenancy.models import Membership
        member = Membership.objects.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
        teams, item = exact_for_subject(member, scope=scope, catalog_id=catalog_id,
                                        revision=revision, profile=profile)
        return {'tenant': tenant, 'subject': subject, 'teams': list(teams), 'revision': asdict(item)}
    return answer


def django_company_plugins():
    """The control plane's answers to `company_plugins` and `company_plugin`
    (ADR 0096): the enabled current plugins a subject receives, and one
    plugin's files by name and revision."""
    def plugins(tenant, subject):
        from tenancy.company_plugins import plugin_answer, plugins_for_subject
        from tenancy.models import Membership, Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        member = Membership.objects.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
        if organization is None or member is None or member.status != Membership.Status.ACTIVE:
            return []
        return [plugin_answer(record, tenant) for record in plugins_for_subject(organization, member)]

    def plugin(tenant, name, revision):
        from tenancy.company_plugins import plugin_answer
        from tenancy.models import CompanyPlugin
        record = CompanyPlugin.objects.filter(organization_id=UUID(tenant), name=name, revision=revision).first()
        # ADR 0157 item 4: a caution revision's files are not served under the company control that refuses them.
        from tenancy.company_controls import settings_for
        if record is not None and record.scan_verdict != 'safe' and settings_for(UUID(tenant))['safe_plugins_only']:
            return None
        return plugin_answer(record, tenant, files=True) if record is not None else None
    return plugins, plugin


def django_egress_requests():
    """The control plane's answers to `egress_propose` and `egress_list`
    (ADR 0120): the organization and the active membership are re-derived
    from the identifiers the content service took from the dispatch grant,
    and the service's closed refusals become `{'refused': code}` answers."""
    def _subject(tenant, subject):
        from tenancy.models import Membership, Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        member = Membership.objects.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
        if organization is None or member is None or member.status != Membership.Status.ACTIVE:
            return None, None
        return organization, member

    def propose(tenant, subject, *, bot, run, destination, reason):
        from django.core.exceptions import ValidationError
        from tenancy.egress_requests import EgressRefused, propose as service_propose
        organization, member = _subject(tenant, subject)
        if organization is None:
            return {'refused': 'unavailable'}
        try:
            return service_propose(organization, member, bot=bot, run=run, destination=destination, reason=reason)
        except EgressRefused as exc:
            return {'refused': exc.code}
        except ValidationError:
            return {'refused': 'invalid-arguments'}

    def listing(tenant, subject):
        from tenancy.egress_requests import list_for_subject
        organization, member = _subject(tenant, subject)
        if organization is None:
            return []
        return list_for_subject(organization, member)
    return propose, listing


def django_inbound_apps():
    """The control plane's answers to `app_propose` and `app_list` (ADR 0138), for an
    active member of the tenant re-derived from the dispatch grant's identifiers."""
    def _member(tenant, subject):
        from tenancy.models import Membership
        member = Membership.objects.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
        return member if member is not None and member.status == Membership.Status.ACTIVE else None

    def propose(tenant, subject, *, bot, run, name, port, command, cwd):
        from tenancy.inbound_apps import AppRefused, bot_propose
        member = _member(tenant, subject)
        if member is None:
            return {'refused': 'unavailable'}
        try:
            return bot_propose(member, bot=bot, name=name, port=port, command=command, cwd=cwd)
        except AppRefused as exc:
            return {'refused': exc.code}

    def listing(tenant, subject):
        from tenancy.inbound_apps import bot_list
        member = _member(tenant, subject)
        return [] if member is None else bot_list(member)

    def run(tenant, subject, *, bot, name, port, command, cwd, owner_only=False):
        from tenancy.inbound_apps import AppRefused, bot_run
        member = _member(tenant, subject)
        if member is None:
            return {'refused': 'unavailable'}
        try:
            return bot_run(member, bot=bot, name=name, port=port, command=command, cwd=cwd, owner_only=owner_only)
        except AppRefused as exc:
            return {'refused': exc.code}
    return propose, listing, run


def django_shared_files():
    """ADR 0280: whether an active member's share follows a shown file, and its update."""
    def _member(tenant, subject):
        from tenancy.models import Membership
        member = Membership.objects.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
        return member if member is not None and member.status == Membership.Status.ACTIVE else None

    def follows(tenant, subject, conversation, path):
        from tenancy.published_pages import follows as share_follows
        member = _member(tenant, subject)
        return member is not None and share_follows(member, conversation, path)

    def update(tenant, subject, conversation, path, name, data):
        from tenancy.published_pages import PageRefused, update_shares
        member = _member(tenant, subject)
        if member is None:
            return {'updated': 0, 'kept': 0}
        try:
            return update_shares(member, conversation, path, name, data)
        except PageRefused:
            return {'updated': 0, 'kept': 0}
    return follows, update


COMPUTER_SIZES = ('small', 'medium', 'large')


def computer_size_checked(answer):
    """`{'size': name}` from the closed ADR 0139 catalog, or a refusal."""
    if type(answer) is not dict or set(answer) != {'size'} or answer['size'] not in COMPUTER_SIZES:
        raise ProviderDenied('Computer size unavailable.')
    return answer


def django_computer_size():
    """The control plane's answer to `computer_size` for an active member re-derived
    from the owner's identifiers; another tenant's or an inactive member is refused."""
    def size(tenant, subject):
        from tenancy.computer_sizes import answer
        from tenancy.models import Membership
        member = Membership.objects.select_related('organization').filter(
            pk=UUID(subject), organization_id=UUID(tenant)).first()
        if member is None or member.status != Membership.Status.ACTIVE:
            raise ProviderDenied('Computer size unavailable.')
        return answer(member)
    return size


def django_web_search_test():
    def key_test(request):
        from tenancy.web_search import key_test_entry
        return key_test_entry(request)
    return key_test


def django_web_search():
    """The control plane's answer to `web_search` (ADR 0080 amendment
    2026-10-24): the Security control is on, the network mode is not `none`,
    the company entry is on with a current key, and the subject is an active
    member in its audience; otherwise None."""
    def web_search(tenant, subject):
        from tenancy.web_search import offered
        return offered(UUID(tenant), UUID(subject))
    return web_search


def django_team_memberships():
    """The control plane's answer to `memberships`: the query the hostname
    policy uses for a subject's applicable teams (active team, started, not
    expired), for an active member of the tenant only."""
    def memberships(tenant, subject):
        from tenancy.connector_endpoints import active_team_ids
        from tenancy.models import Membership
        member = Membership.objects.filter(pk=UUID(subject), organization_id=UUID(tenant)).first()
        if member is None or member.status != Membership.Status.ACTIVE:
            return []
        return active_team_ids(member)
    return memberships


def resolve_endpoint(launch, registration, *, ca_choices, private_allowed):
    """The transport configuration one call runs with.

    The tenant's registration wins whenever one exists: enabled, it is the
    transport; disabled, the call is refused (`source` is `disabled`) even if
    the launcher's environment names an origin. Without a registration the
    launcher's configuration applies, or nothing (`none`) when there is none.
    A registration's trust store choice becomes the bundle this launcher maps
    it to, and its private flag is honoured only when this launcher allows
    private origins; pinned addresses are the registration's own.
    """
    if registration is None:
        if launch is None:
            return {'source': 'none', 'transport': None, 'revision': None}
        return {'source': 'launch', 'transport': dict(launch), 'revision': None}
    route = registration_route(registration)
    transport = None if route == HOST_ROUTE else _route_transport(route)
    if transport is not None:
        transport.registered(registration)
    if not registration['enabled']:
        return {'source': 'disabled', 'transport': None, 'revision': registration['revision']}
    if transport is not None:
        # The route transport serves its route; never construct an ordinary host transport for it.
        return {'source': transport.unavailable_source, 'transport': None, 'revision': registration['revision']}
    ca = ca_choices.get(registration['ca'])
    if ca is None:
        # The page offered the launcher's bundle when the launcher had one; this
        # launcher has none, so the registration cannot be served as written.
        return {'source': 'unavailable', 'transport': None, 'revision': registration['revision']}
    transport = {'api_base': registration['origin'], 'ca': ca, 'timeout': TIMEOUT,
                 'addresses': list(registration['addresses'])}
    if registration['allow_private'] and private_allowed:
        transport['allow_private'] = True
    if registration.get('kind') == 'mcp':
        transport['path'] = registration.get('path') or '/mcp'
        if registration.get('protocol_revision'):
            transport['protocol_revision'] = registration['protocol_revision']
    return {'source': 'registered', 'transport': transport, 'revision': registration['revision']}


class MCPEndpoints:
    """The remote MCP connectors of a tenant, following the registry per call
    (ADR 0077 step two).

    `current(tenant, label)` is the registry client (or a fake) with
    `.catalog(tenant)` and `.memberships(tenant, subject)`; a connector
    call names `<label>.<tool>` as its operation. The route proxy builds the
    transports since ADR 0230 slice 5e-4.
    """
    DENIALS = {'none': 'MCP connector is not registered for this tenant.',
               'disabled': 'MCP connector is disabled for this tenant.',
               'unavailable': 'MCP connector registration names a trust store this deployment does not offer.',
               'audience': 'MCP connector is not offered to this member.',
               'operation': 'MCP connector operation is not enabled for this tenant.',
               'unproven': 'MCP connector has no proven protocol revision; discover its tools again.'}

    def __init__(self, current, *, ca_choices=None, private_allowed=False, memberships=None,
                 catalog=None, routes=()):
        if not callable(current):
            raise ProviderDenied('Invalid connector-endpoint resolver.')
        if ca_choices is None:
            ca_choices = {'system': SYSTEM_CA}
        if (type(ca_choices) is not dict or not set(ca_choices) <= set(TRUST_STORES)
                or not all(isinstance(v, str) and v for v in ca_choices.values())):
            raise ProviderDenied('Invalid connector trust store choices.')
        if memberships is None:
            memberships = getattr(current, 'memberships', None)
        if catalog is None:
            catalog = getattr(current, 'catalog', None)
        if (memberships is not None and not callable(memberships)) or (catalog is not None and not callable(catalog)):
            raise ProviderDenied('Invalid connector membership resolver.')
        self.current = current
        self.ca_choices, self.private_allowed = dict(ca_choices), private_allowed is True
        self.memberships, self.catalog = memberships, catalog
        # The registration routes whose route service the operator deployment policy started.
        if (not isinstance(routes, (tuple, list, set, frozenset))
                or any(type(route) is not str or route == HOST_ROUTE for route in routes)):
            raise ProviderDenied('Invalid connector route selection.')
        self.routes = frozenset(routes)

    @staticmethod
    def split(operation):
        """`<label>.<tool>` into its parts, or a denial."""
        if not isinstance(operation, str) or '.' not in operation:
            raise ProviderDenied('Undeclared connector operation.')
        label, tool = operation.split('.', 1)
        if not LABEL.fullmatch(label) or not TOOL_NAME.fullmatch(tool):
            raise ProviderDenied('Undeclared connector operation.')
        return label, tool

    def registration(self, tenant, label):
        answer = self.current(tenant, label)
        if answer is not None and answer['kind'] != 'mcp':
            return None
        return answer

    def resolution(self, registration):
        return resolve_endpoint(None, registration, ca_choices=self.ca_choices, private_allowed=self.private_allowed)

    def _teams(self, tenant, subject):
        if self.memberships is None:
            return []
        return memberships_checked(self.memberships(tenant, subject))

    def offered_by(self, registration, tenant, subject, teams=None):
        """The operations this registration offers the subject, or None."""
        if registration is None:
            return None
        route = registration_route(registration)
        if route in self.routes:
            endpoint = _route_transport(route).registered(registration)
            if endpoint.trust_store not in self.ca_choices or not registration['enabled']:
                return None
        elif self.resolution(registration)['transport'] is None:
            return None
        if not registration['protocol_revision']:
            return None  # ADR 0095: no call goes out at an unproven revision
        if registration['audience'] != EVERYONE:
            teams = self._teams(tenant, subject) if teams is None else teams
            if not set(registration['audience']) & set(teams):
                return None
        offerable = {tool['name'] for tool in registration['tools'] if tool['offerable']}
        # Owner, 2026-10-31: each route offers every enabled tool, as the
        # host route does. A tool marked Write is staged for the member's approval by the
        # route proxy (ADR 0230); the admin's mark is an application guard (ADR 0156).
        return [op for op in registration['operations'] if op in offerable]

    def offered(self, tenant, subject, label):
        return self.offered_by(self.registration(tenant, label), tenant, subject)

    def catalog_offered(self, tenant, subject):
        """Per label, the tenant's MCP connectors offered to this subject now,
        each with its offered operations, tools, effects and credential mode:
        what a turn's grant declares (ADR 0077)."""
        if self.catalog is None:
            return {}
        teams = None
        offered = {}
        for registration in catalog_checked(self.catalog(tenant), tenant):
            if registration['audience'] != EVERYONE and teams is None:
                teams = self._teams(tenant, subject)
            operations = self.offered_by(registration, tenant, subject, teams)
            if not operations:
                continue
            names = set(operations)
            offered[registration['label']] = {
                'label': registration['label'], 'revision': registration['revision'],
                'operations': operations,
                'effects': {op: registration['effects'][op] for op in operations},
                'tools': [tool for tool in registration['tools'] if tool['name'] in names],
                'credential_mode': registration['credential_mode'],
                # ADR 0230: the route proxy serves direct-host and, beside a route runtime, that route.
                'route': registration_route(registration)}
        return offered

    def admit(self, tenant, subject, operation):
        """Refuse a call naming a connector or operation the subject is not
        offered; return the label, the tool name and the registration."""
        label, tool = self.split(operation)
        registration = self.registration(tenant, label)
        operations = self.offered_by(registration, tenant, subject)
        if operations is None:
            resolved = self.resolution(registration)
            if resolved['transport'] is None:
                source = resolved['source']
                # The refusal text of a route that its route transport serves is that transport's own.
                raise ProviderDenied(self.DENIALS[source] if source in self.DENIALS
                                     else _route_transport(registration_route(registration)).unavailable)
            raise ProviderDenied(self.DENIALS['audience' if registration['protocol_revision'] else 'unproven'])
        if tool not in operations:
            raise ProviderDenied(self.DENIALS['operation'])
        return label, tool, registration
