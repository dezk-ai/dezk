"""Closed inbound workspace app shapes from ADR 0138.

Three seams meet here.

The record seam carries an approved app from the control plane to the edge in the
platform's web process. A record names the app, its owner, the digest of its app
id, the guest port, and the approved start command. The edge never holds an app id.

The relay seam joins the edge to the guest relay over the current generation's
vsock socket. The edge sends one JSON line naming the port and the approved command
and reads one JSON line back; after `connected` the same stream carries one HTTP/1.1
exchange or WebSocket. The guest is untrusted, so every reply is validated here.

The header functions are the response sandbox: an app shares the platform's origin,
so its responses run in an opaque origin and never carry or set platform cookies.

These are application guards at trusted seams and in the browser. They do not
confine a guest or replace host packet policy.
"""

import hashlib
import json
import re
import secrets
import shlex
from typing import Protocol
from urllib.parse import quote, urljoin, urlsplit

from .errors import ProviderDenied
from .identifiers import canonical_uuid

SCHEMA = 1
RELAY_PORT = 5300
RELAY_LINE_LIMIT = 4096
PORT_MIN, PORT_MAX = 1024, 65535
APP_ID = re.compile(r'[A-Za-z0-9_-]{22}\Z')
DIGEST = re.compile(r'[0-9a-f]{64}\Z')
NAME_LIMIT = 64
CWD_LIMIT = 512
# An approved start command: one program and its arguments, started without a shell.
ARGV_LIMIT = 64
ARGUMENT_LIMIT = 1024
ARGV_TEXT_LIMIT = 2000
# Owner, 2026-11-13: the most active apps a member holds follows their computer size (ADR 0138 amendment).
# Measured in a live run, a skill's app takes 13 to 16 MB idle; the budget allows about 128 MB for each app after
# about 1.5 GB for the desktop, the browser and the agent, and room for the agent's own work.
ACTIVE_APPS_BY_SIZE = {'small': 10, 'medium': 25, 'large': 50}
# A paused app serves nothing and may become active again; a stopped app stays stopped.
STATES = ('active', 'paused', 'stopped')
OWNER_FIELDS = frozenset({'tenant', 'subject', 'workspace'})
# ADR 0138 members-only amendment: schema 2 adds `visibility`; a schema 1 record is public.
# Schema 3 adds `access`; a schema 1 or 2 record has `edit`.
RECORD_SCHEMA = 4
# ADR 0138 amendment 2026-11-06: `private` is a running app that only its owner can open.
VISIBILITIES = ('private', 'company', 'public')
VISIT_VISIBILITIES = ('private', 'company')
RECORD_FIELDS_1 = frozenset({'schema', 'app', 'revision', 'state', 'owner', 'id_digest', 'port',
                             'command', 'cwd', 'name'})
RECORD_FIELDS_2 = RECORD_FIELDS_1 | {'visibility'}
RECORD_FIELDS_3 = RECORD_FIELDS_2 | {'access'}
# `wake` is an extension's digest for an active public app, or empty; it is never sent to the guest.
RECORD_FIELDS = RECORD_FIELDS_3 | {'wake'}
ACCESS = ('view', 'edit')
# A `view` request carries only these methods; the edge refuses the rest and WebSocket upgrades.
VIEW_METHODS = frozenset({'GET', 'HEAD'})
# A visit: the control plane issues it to a signed-in member of the owner's company and
# publishes it here; the edge holds only the digest of its code.
VISIT_CODE = re.compile(r'[A-Za-z0-9_-]{22}\Z')
VISIT_SEGMENT = re.compile(r'~([A-Za-z0-9_-]{22})(?=/|\Z)')
VISIT_SECONDS = 3600
VISIT_FIELDS = frozenset({'schema', 'visit_digest', 'app', 'member', 'name', 'email', 'owner', 'wake', 'access',
                          'session_digest', 'expires_at'})
VISIT_END_BY = ('member', 'session', 'visit', 'app')
MEMBER_NAME_LIMIT, MEMBER_EMAIL_LIMIT = 200, 254
IDENTITY_NAME, IDENTITY_EMAIL = 'X-Dezk-Member-Name', 'X-Dezk-Member-Email'
# Set only on a request from the member who published the app, so an app can keep itself private.
IDENTITY_OWNER = 'X-Dezk-App-Owner'
# `view` or `edit`, on every request, so an app can hide its edit controls.
IDENTITY_ACCESS = 'X-Dezk-App-Access'
RELAY_REQUEST_FIELDS = frozenset({'schema', 'port', 'command', 'cwd'})
RELAY_STATES = ('connected', 'started', 'refused')
RELAY_REASONS = ('port', 'start', 'timeout')
RELAY_DETAIL_LIMIT = 1024
# The owner's or an administrator's stop also ends the program that serves the port.
# The control plane names only the stopped app; the edge takes the owner and port from its record.
# The relay answers `stopped` when it ended a program, or `idle` when none listened.
HALT_FIELDS = frozenset({'schema', 'app'})
RELAY_STOP_STATES = ('stopped', 'idle')
# `asleep`: the computer is not running, so nothing runs; `unavailable`: the relay did not confirm.
HALT_RESULTS = (*RELAY_STOP_STATES, 'asleep', 'unavailable')

# First-slice edge limits (ADR 0138).
REQUEST_BODY_LIMIT = 1024 * 1024
RESPONSE_BODY_LIMIT = 10 * 1024 * 1024
RESPONSE_HEAD_LIMIT = 16 * 1024
REQUEST_SECONDS = 30
WEBSOCKET_SECONDS = 300
APP_RATE, APP_BURST = 10, 20
CLIENT_RATE, CLIENT_BURST = 5, 5
APP_CONNECTIONS = 20
WAKE_SECONDS = 30
# A visit's whole answer, the computer's start and the app's answer together, stays inside this
# bound, below a 60 s proxy read timeout.
FRONT_SECONDS = 55
WAKE_HELD_REQUESTS = 20
UNAVAILABLE = ('asleep', 'busy', 'audit', 'guest', 'limit', 'start')

SANDBOX = 'sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads'
# Only the platform's own pages may frame an app (ADR 0201); an app that refuses framing gets 'none'.
FRAME_PLATFORM = "frame-ancestors 'self'"
FRAME_NONE = "frame-ancestors 'none'"
FRAMED_DESTINATIONS = ('iframe', 'frame')
# Response headers an app may not send; the edge sets its own for the sandbox.
REMOVED_RESPONSE = frozenset({'set-cookie', 'set-cookie2', 'clear-site-data', 'service-worker-allowed',
                              'refresh', 'link', 'content-security-policy', 'x-frame-options',
                              'content-security-policy-report-only', 'cache-control', 'expires',
                              'x-content-type-options', 'referrer-policy', 'access-control-allow-origin',
                              'access-control-allow-credentials', 'cross-origin-resource-policy',
                              'strict-transport-security', 'alt-svc', 'connection', 'keep-alive',
                              'proxy-connection', 'transfer-encoding', 'upgrade', 'trailer', 'te'})
# The sandbox gives an app page an opaque origin, so its request for its own stylesheet, script
# or image is cross-site. `same-site` made the browser block every one of them (live check, 2026-11-12).
_FORCED_REST = (('Cache-Control', 'no-store'), ('X-Content-Type-Options', 'nosniff'),
                ('Referrer-Policy', 'no-referrer'), ('Cross-Origin-Resource-Policy', 'cross-origin'))
FORCED_RESPONSE = (('Content-Security-Policy', f'{SANDBOX}; {FRAME_PLATFORM}'), *_FORCED_REST)
# ADR 0288: a frame's script sends requests only to its own server. Each source is the app's
# own path, never 'self': apps share the platform origin, so 'self' would admit every platform path.
# The policy keeps a report address, and the edge answers reports itself.
REPORT_PATH = '/.dezk/csp-report'
REPORT_BODY_LIMIT = 8192
REPORT_ENTRIES = 512
_REPORT_HOST = re.compile(r'[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?\Z')
_REPORT_DIRECTIVE = re.compile(r'[a-z-]{1,40}\Z')
_REPORT_KEYWORDS = frozenset({'inline', 'eval', 'wasm-eval', 'data', 'blob', 'self', 'trusted-types-policy',
                              'trusted-types-sink'})
# An unexpected host gets a policy that admits nothing, so a bad host never widens what loads.
CLOSED_POLICY = "default-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'"


def checked_argv(value):
    """One program and its arguments, started without a shell. Returns the quoted
    text; a list whose text exceeds ARGV_TEXT_LIMIT is refused."""
    if (type(value) is not list or not 1 <= len(value) <= ARGV_LIMIT
            or any(type(item) is not str or not item.isprintable() or len(item) > ARGUMENT_LIMIT
                   for item in value) or not value[0].strip()):
        raise ProviderDenied('Invalid device command arguments.')
    text = shlex.join(value)
    if len(text) > ARGV_TEXT_LIMIT:
        raise ProviderDenied('Invalid device command arguments.')
    return text


def app_policy(host, base, prefix):
    """The ADR 0288 app policy for `https://<host><base>/`, with reports to `<prefix>/.dezk/csp-report`.
    `base` is `/<tenant>/<app id>`; `prefix` adds a visit segment. CLOSED_POLICY for an unexpected host."""
    if not isinstance(host, str) or not _REPORT_HOST.match(host):
        return CLOSED_POLICY
    own = f'https://{host}{base}/'
    return '; '.join((
        "default-src 'none'", f"script-src {own} 'unsafe-inline'", f"style-src {own} 'unsafe-inline'",
        f'img-src {own} data: blob:', f'font-src {own} data:', f'media-src {own} blob:',
        f'connect-src {own} wss://{host}{base}/', f'worker-src {own} blob:', "frame-src 'none'",
        f'form-action {own}', "base-uri 'none'", f'report-uri {prefix}{REPORT_PATH}'))


def report_facts(body):
    """(directive, origin) from one `report-uri` body, or None. Only the scheme and host of a
    blocked address are kept, because its path or query can carry the page's data."""
    try:
        report = json.loads(body).get('csp-report')
        directive = report.get('effective-directive') or str(report.get('violated-directive', '')).split(' ')[0]
        blocked = report.get('blocked-uri', '')
    except (ValueError, TypeError, AttributeError, UnicodeError):
        return None
    if not isinstance(directive, str) or not _REPORT_DIRECTIVE.match(directive) or not isinstance(blocked, str):
        return None
    if blocked in _REPORT_KEYWORDS:
        return directive, blocked
    try:
        parts = urlsplit(blocked)
        host = f'{parts.hostname}:{parts.port}' if parts.port else parts.hostname
    except ValueError:
        return directive, 'other'
    if parts.scheme in ('http', 'https', 'ws', 'wss') and host and _REPORT_HOST.match(host):
        return directive, f'{parts.scheme}://{host}'
    return directive, 'other'


# Request headers that never reach a guest: platform credentials and front-supplied identity.
REMOVED_REQUEST = frozenset({'cookie', 'cookie2', 'forwarded', 'x-csrftoken', 'host', 'connection',
                             'keep-alive', 'proxy-connection', 'proxy-authorization', 'te', 'trailer',
                             'transfer-encoding', 'upgrade', 'via'})
# `x-dezk-`: only the edge writes a visitor's identity, for a members-only app.
REMOVED_REQUEST_PREFIXES = ('x-forwarded-', 'cf-', 'x-real-ip', 'x-dezk-')

__all__ = ('AppGuest', 'AppUnavailable', 'AppWake', 'app_id_digest', 'checked_app_id', 'checked_record',
           'checked_halt', 'checked_relay_reply', 'checked_relay_request', 'checked_relay_stop_reply', 'checked_visit', 'checked_visit_end',
           'forwarded_request_headers', 'identity_headers', 'request_access', 'new_app_id', 'new_visit_code', 'refuses_framing',
           'RedirectRefused', 'relay_request', 'relay_stop_request', 'report_facts', 'app_policy', 'sandboxed_response_headers',
           'visit_digest')


class AppUnavailable(Exception):
    """The edge cannot carry this request now; the visitor gets 503 and nothing reaches the guest."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason if reason in UNAVAILABLE else 'guest'


class AppGuest(Protocol):
    async def open(self, owner: dict, generation: int, port: int, command: list, cwd: str):
        """Connect to the guest relay of exactly this generation and return (reader, writer)
        after a `connected` or `started` reply; raise AppUnavailable otherwise."""

    async def halt(self, owner: dict, port: int) -> str:
        """End the program on `port` in the owner's running computer, never waking it;
        return one of HALT_RESULTS and never raise."""


class AppWake(Protocol):
    async def ensure_running(self, owner: dict, app: str) -> int:
        """Return the running generation, waking the workspace and waiting at most
        WAKE_SECONDS; the wake is attributed to the owner. Raise AppUnavailable."""


def _deny(message='Invalid inbound app message.'):
    raise ProviderDenied(message)


def _exact(value, fields):
    if type(value) is not dict or set(value) != fields:
        _deny()
    return value


def _uuid(value):
    try:
        if type(value) is not str or canonical_uuid(value) != value:
            _deny()
    except ValueError:
        _deny()
    return value


def new_app_id():
    """128 random bits as 22 URL-safe characters."""
    return secrets.token_urlsafe(16)


def checked_app_id(value):
    if type(value) is not str or not APP_ID.match(value):
        _deny('Invalid app id.')
    return value


def app_id_digest(value):
    return hashlib.sha256(checked_app_id(value).encode('ascii')).hexdigest()


def checked_port(value):
    if type(value) is not int or not PORT_MIN <= value <= PORT_MAX:
        _deny('An app port is from 1024 to 65535.')
    return value


def checked_cwd(value):
    """A relative folder in the workspace home; empty for the home itself."""
    if (type(value) is not str or len(value) > CWD_LIMIT or not value.isprintable() or '\\' in value
            or any(part in ('', '.', '..') for part in (value.split('/') if value else []))):
        _deny('Invalid app folder.')
    return value


def checked_name(value):
    if type(value) is not str or not 1 <= len(value) <= NAME_LIMIT or not value.isprintable() or not value.strip():
        _deny('Invalid app name.')
    return value


def checked_record(value):
    """A closed app record, returned at schema 4; a schema 1 record is public, a schema 1
    or 2 record has `edit` access, and an older record has no standing wake."""
    if type(value) is dict and value.get('schema') == 1 and set(value) == RECORD_FIELDS_1:
        value = {**value, 'schema': 2, 'visibility': 'public'}
    if type(value) is dict and value.get('schema') == 2 and set(value) == RECORD_FIELDS_2:
        value = {**value, 'schema': 3, 'access': 'edit'}
    if type(value) is dict and value.get('schema') == 3 and set(value) == RECORD_FIELDS_3:
        value = {**value, 'schema': RECORD_SCHEMA, 'wake': ''}
    record = _exact(value, RECORD_FIELDS)
    # Only an active public app carries a standing wake; it is never sent to the guest.
    if (type(record['wake']) is not str or record['wake'] and (
            not DIGEST.match(record['wake']) or record['visibility'] != 'public' or record['state'] != 'active')):
        _deny()
    if (type(record['schema']) is not int or record['schema'] != RECORD_SCHEMA or record['visibility'] not in VISIBILITIES
            or record['access'] not in ACCESS):
        _deny()
    _uuid(record['app'])
    owner = _exact(record['owner'], OWNER_FIELDS)
    for key in OWNER_FIELDS:
        _uuid(owner[key])
    if type(record['revision']) is not int or record['revision'] < 1 or record['state'] not in STATES:
        _deny()
    if type(record['id_digest']) is not str or not DIGEST.match(record['id_digest']):
        _deny()
    checked_port(record['port'])
    checked_argv(record['command'])
    checked_cwd(record['cwd'])
    checked_name(record['name'])
    return record


def checked_visit_code(value):
    if type(value) is not str or not VISIT_CODE.match(value):
        _deny('Invalid visit.')
    return value


def visit_digest(code):
    return hashlib.sha256(checked_visit_code(code).encode('ascii')).hexdigest()


def new_visit_code():
    """128 random bits as 22 URL-safe characters."""
    return secrets.token_urlsafe(16)


def checked_visit(value):
    """A published visit: who may reach which members-only app until when."""
    # A visit from a publisher without this field is not the owner's.
    # `wake` is the digest of the app's standing wake eligibility, or empty. It lets a
    # colleague's request start the owner's computer while the owner is signed out; it is
    # never sent to the guest.
    # `access` is the visitor's own access, from the shares that include the visitor; an
    # empty one, from a publisher without the field, leaves the record's access.
    visit = _exact({'owner': False, 'wake': '', 'access': '', **value} if type(value) is dict else value, VISIT_FIELDS)
    if visit['access'] not in ('', 'view', 'edit'):
        _deny()
    if type(visit['schema']) is not int or visit['schema'] != 1 or type(visit['owner']) is not bool:
        _deny()
    if type(visit['wake']) is not str or visit['wake'] and not DIGEST.match(visit['wake']):
        _deny()
    for key in ('visit_digest', 'session_digest'):
        if type(visit[key]) is not str or not DIGEST.match(visit[key]):
            _deny()
    _uuid(visit['app'])
    _uuid(visit['member'])
    if (type(visit['name']) is not str or not 1 <= len(visit['name']) <= MEMBER_NAME_LIMIT
            or not visit['name'].isprintable() or type(visit['email']) is not str
            or (visit['email'] and (not 3 <= len(visit['email']) <= MEMBER_EMAIL_LIMIT
                                    or not visit['email'].isprintable() or '@' not in visit['email']))
            or type(visit['expires_at']) is not int or visit['expires_at'] < 1):
        _deny()
    return dict(visit)


def checked_visit_end(value):
    """`{by, value}`: end every visit of a member, of a session, of an app, or one visit."""
    end = _exact(value, frozenset({'by', 'value'}))
    if end['by'] not in VISIT_END_BY:
        _deny()
    if end['by'] in ('member', 'app'):
        _uuid(end['value'])
    elif type(end['value']) is not str or not DIGEST.match(end['value']):
        _deny()
    return dict(end)


def identity_headers(visit):
    """The visitor's name and email for a members-only app, percent-encoded UTF-8; an account
    without an email sends no email header. The app's own publisher also gets the owner mark."""
    headers = [(IDENTITY_NAME, quote(visit['name'], safe=" @.-_+'"))]
    if visit['email']:
        headers.append((IDENTITY_EMAIL, quote(visit['email'], safe='@.-_+')))
    if visit.get('owner'):
        headers.append((IDENTITY_OWNER, '1'))
    return headers


def checked_relay_request(value):
    request = _exact(value, RELAY_REQUEST_FIELDS)
    if type(request['schema']) is not int or request['schema'] != SCHEMA:
        _deny()
    checked_port(request['port'])
    checked_argv(request['command'])
    checked_cwd(request['cwd'])
    return request


def relay_request(port, command, cwd):
    line = json.dumps(checked_relay_request({'schema': SCHEMA, 'port': port, 'command': command, 'cwd': cwd}),
                      separators=(',', ':')).encode() + b'\n'
    if len(line) > RELAY_LINE_LIMIT:
        _deny()
    return line


def checked_halt(value):
    """`{schema, app}`: end the program of one stopped app."""
    halt = _exact(value, HALT_FIELDS)
    if type(halt['schema']) is not int or halt['schema'] != SCHEMA:
        _deny()
    _uuid(halt['app'])
    return dict(halt)


def relay_stop_request(port):
    """One line that asks the relay to end the program on `port`."""
    return json.dumps({'schema': SCHEMA, 'stop': checked_port(port)}, separators=(',', ':')).encode() + b'\n'


def checked_relay_stop_reply(line):
    """The relay's answer to a stop line; a relay that does not know the line closes the
    stream, and that, like anything else, is `unavailable`."""
    if type(line) is not bytes or len(line) > RELAY_LINE_LIMIT or not line.endswith(b'\n'):
        return 'unavailable'
    try:
        value = json.loads(line)
    except (UnicodeDecodeError, ValueError):
        return 'unavailable'
    if (type(value) is not dict or set(value) != {'schema', 'state'} or value['schema'] != SCHEMA
            or value['state'] not in RELAY_STOP_STATES):
        return 'unavailable'
    return value['state']


def checked_relay_reply(line):
    """The guest's one-line answer, bounded and closed; anything else fails the request."""
    if type(line) is not bytes or len(line) > RELAY_LINE_LIMIT or not line.endswith(b'\n'):
        raise AppUnavailable('guest')
    try:
        value = json.loads(line)
    except (UnicodeDecodeError, ValueError):
        raise AppUnavailable('guest') from None
    if type(value) is not dict or value.get('schema') != SCHEMA or value.get('state') not in RELAY_STATES:
        raise AppUnavailable('guest')
    if value['state'] == 'refused':
        keys = set(value)
        required = {'schema', 'state', 'reason'}
        optional = {'detail', 'exit_code'}
        if not required <= keys <= (required | optional) or value['reason'] not in RELAY_REASONS:
            raise AppUnavailable('guest')
        if 'detail' in value:
            detail = value['detail']
            if (type(detail) is not str or len(detail.encode('utf-8')) > RELAY_DETAIL_LIMIT
                    or any(not (ch.isprintable() or ch in '\n\t') for ch in detail)):
                raise AppUnavailable('guest')
        if 'exit_code' in value:
            exit_code = value['exit_code']
            if type(exit_code) is not int or not -255 <= exit_code <= 255:
                raise AppUnavailable('guest')
    elif set(value) != {'schema', 'state'}:
        raise AppUnavailable('guest')
    return value


def _header_text(value, limit=8192):
    return type(value) is str and len(value) <= limit and '\r' not in value and '\n' not in value


def request_access(record, visit):
    """`edit` for the owner's own visit; A visitor's own access when the visit has
    one; otherwise the app's access."""
    if visit is not None and visit.get('owner'):
        return 'edit'
    if visit is not None and visit.get('access') in ('view', 'edit'):
        return visit['access']
    return 'edit' if record['access'] == 'edit' else 'view'


def forwarded_request_headers(headers, *, client, prefix, host, visit=None, access='edit'):
    """The headers a guest receives: no platform credential and no client-supplied
    forwarding identity; the edge writes the client address and the app's prefix, and
    a members-only app's visitor name and email."""
    kept = []
    for name, value in headers:
        lower = name.lower()
        if lower in REMOVED_REQUEST or lower.startswith(REMOVED_REQUEST_PREFIXES) or not _header_text(value):
            continue
        kept.append((name, value))
    kept += [('Host', host), ('X-Forwarded-For', client), ('X-Forwarded-Proto', 'https'),
             ('X-Forwarded-Prefix', prefix), (IDENTITY_ACCESS, access)]
    if visit is not None:
        kept += identity_headers(visit)
    return kept


class RedirectRefused(ValueError):
    """ADR 0288: the app redirected to a platform path outside its own; a browser checks only the host
    of a redirect against the policy, so the edge refuses it."""


def _location(value, prefix, *, host, base, here):
    # A root-relative redirect stays under the app; an absolute or scheme-relative one is unchanged.
    if value.startswith('/') and not value.startswith('//') and not value.startswith('/\\'):
        value = prefix + value
    if host is None:
        return value
    # The browser reads `\\` as `/` and `%2e` as a dot, so the check does too.
    seen = re.sub('%2e', '.', value.replace('\\', '/'), flags=re.IGNORECASE)
    try:
        target = urlsplit(urljoin(here, seen))
        same = (target.hostname or '').rstrip('.') == host.split(':')[0].lower()
    except ValueError:
        raise RedirectRefused('bad redirect') from None
    if same and (not target.path.startswith(base + '/') or re.search('%2f|%5c', target.path, re.IGNORECASE)):
        raise RedirectRefused('redirect leaves the app')
    return value


def refuses_framing(headers):
    """True when the app asks not to be framed: any X-Frame-Options, or an enforced
    frame-ancestors other than `*`. The edge drops the app's own policy, so it keeps
    this wish with `frame-ancestors 'none'` instead of silently allowing a pane."""
    for name, value in headers:
        lower = name.lower()
        if lower == 'x-frame-options':
            return True
        if lower == 'content-security-policy':
            for directive in re.split(r'[;,]', value):
                parts = directive.split()
                if parts and parts[0].lower() == 'frame-ancestors' and parts[1:] != ['*']:
                    return True
    return False


def sandboxed_response_headers(headers, *, prefix, null_origin, host=None, base=None, here=None):
    """The headers a browser receives from an app: the sandbox, framing, cache and ADR 0288 network
    rules are the edge's own, and nothing the app sends can set a cookie or widen the origin.
    With `host` and `base` the policy names the app's own path, and a redirect to another platform
    path raises RedirectRefused; `here` is the requested address, for a relative redirect."""
    policy = '' if host is None else '; ' + app_policy(host, base, prefix)
    frame = FRAME_NONE if refuses_framing(headers) else FRAME_PLATFORM
    kept = []
    for name, value in headers:
        lower = name.lower()
        if lower in REMOVED_RESPONSE or not _header_text(value):
            continue
        kept.append((name, _location(value, prefix, host=host, base=base, here=here) if lower == 'location' else value))
    kept += [('Content-Security-Policy', f'{SANDBOX}; {frame}{policy}'), *_FORCED_REST]
    if null_origin:
        kept.append(('Access-Control-Allow-Origin', 'null'))
    return kept


# The bot request seam (ADR 0138 step 3): a run-bound bot asks; only the member approves.
BOT_REFUSALS = ('not-allowed', 'too-many', 'invalid-arguments', 'unavailable')
BOT_LIST_LIMIT = 32
BOT_LIST_STATES = ('pending', 'active', 'paused', 'stopped')
APPROVE_URL_LIMIT = 512
# The public link of an active app, `https://<platform host>/<tenant id>/<app id>/` (ADR 0138).
PUBLIC_APP_LINK = re.compile(r'https://[A-Za-z0-9.:-]{1,253}/[A-Za-z0-9-]{1,64}/[A-Za-z0-9_-]{22}/\Z')


def bot_request_checked(name, port, command, cwd):
    """The bot's arguments, closed and bounded before anything is recorded."""
    checked_argv(command)
    return checked_name(name), checked_port(port), list(command), checked_cwd(cwd)


def checked_owner_only(value):
    """Whether an `app.run` app opens only for its owner; it is then never shared."""
    if type(value) is not bool:
        _deny()
    return value


def bot_answer_checked(value):
    """`{id, state: pending, approve_url}` or `{refused: code}`; the app id is never in an answer."""
    if type(value) is not dict:
        _deny()
    if set(value) == {'refused'}:
        if value['refused'] not in BOT_REFUSALS:
            _deny()
        return {'refused': value['refused']}
    if (set(value) != {'id', 'state', 'approve_url'} or value['state'] != 'pending'
            or type(value['approve_url']) is not str or len(value['approve_url']) > APPROVE_URL_LIMIT
            or not value['approve_url'].startswith('https://')
            or not value['approve_url'].endswith('/apps/approve/' + _uuid(value['id']))):
        _deny()
    return {'id': value['id'], 'state': 'pending', 'approve_url': value['approve_url']}


def bot_run_checked(value):
    """`{id, state: ready or running}` or `{refused: code}`; the app id is never in an answer."""
    if type(value) is not dict:
        _deny()
    if set(value) == {'refused'}:
        if value['refused'] not in BOT_REFUSALS:
            _deny()
        return {'refused': value['refused']}
    if set(value) != {'id', 'state'} or value['state'] not in ('ready', 'running'):
        _deny()
    return {'id': _uuid(value['id']), 'state': value['state']}


def bot_list_checked(values):
    if type(values) is not list or len(values) > BOT_LIST_LIMIT:
        _deny()
    checked = []
    for item in values:
        if type(item) is not dict or item.get('state') not in BOT_LIST_STATES:
            _deny()
        # Only an active app has a link, and only its public link.
        keys = {'id', 'name', 'port', 'state'} | ({'link'} if 'link' in item and item['state'] == 'active' else set())
        if set(item) != keys or ('link' in item and (type(item['link']) is not str
                                                     or not PUBLIC_APP_LINK.match(item['link']))):
            _deny()
        checked.append({'id': _uuid(item['id']), 'name': checked_name(item['name']),
                        'port': checked_port(item['port']), 'state': item['state']}
                       | ({'link': item['link']} if 'link' in item else {}))
    return checked
