"""The host service RPC framework: the client call, the line server and the service stop.

Every host service uses it: a Unix socket, one canonical JSON line each way, and the
peer uid of the caller. It is its own module (docs/editions.md decision 6), so the core imports no key
service to talk to its own services.
The peer uid check is an application guard on a socket whose mode and owner the
operating system enforces.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import socketserver
import stat
import sys
import threading
import time

from .desktop_authority import decode_envelope
from .errors import FreshnessUnavailable, ProviderDenied
from .model_protocol import MAX_FRAME_BYTES
from .node_authority import MAX_DOCUMENT_BYTES
from .retention import maintain_all
from .unix_peer import peer_uid


RPC_RESPONSE_LIMIT = 64 * 1024
RPC_RESPONSE_ENVELOPE_OVERHEAD = len(b'{"ok":true,"result":') + len(b'}\n')
RPC_MAX_RESPONSE_LIMIT = MAX_FRAME_BYTES + RPC_RESPONSE_ENVELOPE_OVERHEAD
# A conversation read, so one 128 KiB answer (MAX_ANSWER_BYTES) shows whole after a reload.
RPC_HISTORY_RESPONSE_LIMIT = 256 * 1024
RPC_NODE_AUTHORITY_RESPONSE_LIMIT = 2 * MAX_DOCUMENT_BYTES + RPC_RESPONSE_ENVELOPE_OVERHEAD + 2
# ADR 0296: a browser_vision reply holds one PNG of at most 1 MiB as base64 and its 16 KiB result.
RPC_BROWSER_VISION_RESPONSE_LIMIT = 2 * 1024 * 1024
# ADR 0305 slice 2: a `speak` reply of the model-selection registry holds the MP3 audio of one part of speech text,
# at most 2 MiB (speech_output.MAX_AUDIO_BYTES), as base64.
RPC_SPEECH_OUTPUT_RESPONSE_LIMIT = 3 * 1024 * 1024
# The request line a host service reads, newline included. A caller whose
# request can grow (the administrative round's context) budgets against it.
REQUEST_LINE_LIMIT = 65536
_MUX_OVERHEAD = 128
MAX_SERIAL_QUEUE = 128
MAX_MUX_READER_INFLIGHT = 64
MUX_READ_TIMEOUT = 1.0
_ROUTE_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')


def split_endpoint(target):
    """Split ``"<socket_path>#<route>"`` into ``(socket_path, route)``, or ``(target, None)``."""
    text = str(target)
    if '#' not in text:
        return text, None
    path, route = text.split('#', 1)
    if not path or '#' in route or _ROUTE_RE.fullmatch(route) is None:
        raise ProviderDenied('Invalid host RPC endpoint.')
    return path, route


def socket_file(target):
    """Return the filesystem socket path of a plain or multiplexed endpoint."""
    return Path(split_endpoint(target)[0])


def endpoint_ready(target, *, expected_uid=None, wait=2):
    """Return whether a plain socket or multiplexed route is accepting requests."""
    path, route = split_endpoint(target)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISSOCK(info.st_mode):
        raise ProviderDenied('Unexpected host socket path.')
    if route is None:
        if expected_uid is not None and info.st_uid != expected_uid:
            raise ProviderDenied('Unexpected host service identity.')
        return True
    try:
        reply = rpc(path, {'$route': route, '$ready': True}, expected_uid=expected_uid, wait=wait)
    except ProviderDenied as exc:
        if getattr(exc, 'rpc_phase', None) == 'peer':
            raise
        if str(exc) == 'Host service unavailable.':
            return False
        raise
    return type(reply) is dict and reply.get('ready') is True


def require_endpoint_ready(target, *, expected_uid=None, wait=2):
    """Verify that ``endpoint_ready`` is true, raising ``ProviderDenied`` until ready."""
    if not endpoint_ready(target, expected_uid=expected_uid, wait=wait):
        raise ProviderDenied('Host service not ready.')
    return True


class RequestTooLarge(ValueError):
    """A request line past the service's bound. The journal names this closed
    reason and the bound, never the request (live run, 2026-10-23:
    a bare "ValueError frames=handle:1975" did not say which check refused)."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def response_maximum(profile):
    """The most bytes of a reply with the response profile ``profile``: a profile of the core, or one that a tool
    kind names (``rpc_profiles``, workspaces/extensions.py). Another profile refuses."""
    if type(profile) is not str:
        raise ProviderDenied("Invalid host RPC response profile.")
    maximum = {"default": RPC_MAX_RESPONSE_LIMIT, "node-authority": RPC_NODE_AUTHORITY_RESPONSE_LIMIT,
               "browser-vision": RPC_BROWSER_VISION_RESPONSE_LIMIT,
               "speech-output": RPC_SPEECH_OUTPUT_RESPONSE_LIMIT}.get(profile)
    if maximum is None:
        from .extensions import registry
        found = [kind['rpc_profiles'][profile] for kind in registry('tools').entries()
                 if profile in kind.get('rpc_profiles', {})]
        if len(found) != 1 or type(found[0]) is not int or found[0] < 1:
            raise ProviderDenied("Invalid host RPC response profile.")
        maximum = found[0]
    return maximum


def rpc(path, request, *, expected_uid=None, deadline=None,
        response_limit=RPC_RESPONSE_LIMIT, wait=8, response_profile="default"):
    """``wait`` bounds each socket operation (a host service answers within
    seconds); a caller whose reply is a provider round trip names a longer one."""
    socket_path, route = split_endpoint(path)
    maximum = response_maximum(response_profile)
    if (type(response_limit) is not int or not 1 <= response_limit <= maximum):
        raise ProviderDenied('Invalid host RPC response limit.')
    if type(wait) not in (int, float) or not 0 < wait <= 120:
        raise ProviderDenied('Invalid host RPC wait.')
    read_limit = response_limit + 1

    def timeout():
        if deadline is None:
            return wait
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Host RPC deadline expired.")
        return min(wait, remaining)
    phase = 'connect'
    service_label = (f'{Path(socket_path).name}#{route}' if route is not None else Path(socket_path).name)[:64]
    payload = {'$route': route, 'request': request} if route is not None else request
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(timeout())
            connection.connect(socket_path)
            phase = 'peer'
            if expected_uid is not None:
                peer = peer_uid(connection)
                if peer != expected_uid:
                    raise ProviderDenied('Unexpected host service identity.')
            phase = 'send'
            connection.settimeout(timeout())
            connection.sendall(canonical(payload).encode() + b"\n")
            phase = 'receive'
            if deadline is None:
                with connection.makefile("rb") as source:
                    line = source.readline(read_limit)
            else:
                # Recompute the remaining budget for every receive so a
                # partial reply cannot keep an expired readiness probe alive.
                line = bytearray()
                while len(line) < read_limit:
                    connection.settimeout(timeout())
                    chunk = connection.recv(min(4096, read_limit-len(line)))
                    if not chunk:
                        break
                    line.extend(chunk)
                    newline = line.find(b"\n")
                    if newline >= 0:
                        line = line[:newline+1]
                        break
            phase = 'decode'
            if len(line) > response_limit or not line.endswith(b"\n"):
                raise ValueError
            reply = json.loads(line)
            phase = 'response'
            if not reply["ok"]:
                # One bit from the service: this denial is a lapse of published
                # freshness, not a judgement on the request; a bounded wait may
                # follow. Anything else is final. The lapse keeps its class
                # across the hop: a service that relays another service's hold
                # (the content service reading the node dispatch, 2026-09-19)
                # takes the same branches it takes for its own.
                transient = reply.get("retry") is True
                denied = (FreshnessUnavailable if transient else ProviderDenied)("Host service denied the operation.")
                from .denials import checked
                if "diagnostic" in reply:
                    denied.diagnostic = checked(reply["diagnostic"])
                denied.retryable = transient
                # Which service and action refused, for a private run report;
                # the reply's own reason is not exposed (2026-10-05: three
                # turns failed on this sentence with nothing naming its source).
                denied.rpc_service = service_label
                action = request.get('action') if isinstance(request, dict) else None
                denied.rpc_action = action[:64] if isinstance(action, str) else None
                raise denied
            return reply["result"]
    except (ProviderDenied, OSError, ValueError, KeyError, TypeError) as exc:
        denied = exc if isinstance(exc, ProviderDenied) else ProviderDenied("Host service unavailable.")
        denied.rpc_service = service_label
        action = request.get('action') if isinstance(request, dict) else None
        denied.rpc_action = action[:64] if isinstance(action, str) else None
        denied.rpc_phase = phase
        denied.rpc_error_class = next((kind.__name__ for kind in (
            TimeoutError, ConnectionRefusedError, ConnectionResetError,
            BrokenPipeError, FileNotFoundError, PermissionError, OSError,
            ProviderDenied, ValueError, KeyError, TypeError) if isinstance(exc, kind)), 'Exception')
        if denied is exc:
            raise
        raise denied from exc


_ACTION_LABEL = re.compile(r'[a-z][a-z0-9._-]{0,39}')


def _label_queries(core, request):
    """Label the control-plane queries of one host service call
    with the service and its action name, in Django processes only."""
    query_volume = sys.modules.get('control_plane.query_volume')
    if query_volume is None:
        return
    action = request.get('action') if isinstance(request, dict) else None
    action = action if isinstance(action, str) and _ACTION_LABEL.fullmatch(action) else 'other'
    query_volume.labelled(f'{type(core).__name__}:{action}')


# A lookup whose "no" is an expected answer, not a fault: node.resolve says a login
# cookie is no longer current (signed out, expired, or not yet published). A page or
# app still holding one asks many times a second, which buried real denials in the
# journal (2026-10-08). The first is logged; repeats within the window are counted.
QUIET_DENIAL_ACTIONS = frozenset({'node.resolve'})
QUIET_DENIAL_SECONDS = 60
_quiet_denials = {}
_quiet_lock = __import__('threading').Lock()


def _denial_line(core, uid, action, detail, message, now=None):
    """The journal line for one denial, or None while an expected one repeats."""
    now = time.monotonic() if now is None else now
    stamp = time.strftime('%H:%M:%S')
    named = f" action={str(action)[:32]}" if isinstance(action, str) else ""
    line = f"{stamp} {core} denied uid={uid}{named}: {detail['stage']}:{detail['code']} {message}"
    if action not in QUIET_DENIAL_ACTIONS:
        return line
    key = (core, uid, action, detail['stage'], detail['code'], message)
    with _quiet_lock:
        first, count = _quiet_denials.get(key, (None, 0))
        if first is not None and now - first < QUIET_DENIAL_SECONDS:
            _quiet_denials[key] = (first, count + 1)
            return None
        _quiet_denials[key] = (now, 0)
        if len(_quiet_denials) > 256:
            _quiet_denials.pop(next(iter(_quiet_denials)))
    return line + (f" (and {count} more in the previous {QUIET_DENIAL_SECONDS} s)" if count else "")


def caller_denied(message, expected):
    """A refused caller check: its fixed text, and the uid that the service expected, for the
    service's private refusal log only. The caller still sees only ok=false."""
    denied = ProviderDenied(message)
    denied.expected_uid = expected if type(expected) is int else None
    return denied


class RefusalLog:
    """A service's private, append-only log of the requests that it refused.

    Each line has the UTC time, the action name, the caller's kernel peer uid, the uid that a
    refused caller check expected, the refusal class, its closed code and its fixed host text.
    It never holds a request body, an argument, a token or an upstream payload. The file belongs
    to the service's own uid, with mode 0600. At ``limit`` bytes it moves to ``<name>.1``, so the
    two files hold at most about twice the limit. An application guard over file modes, not a boundary.
    """

    LIMIT = 1024 * 1024

    def __init__(self, path, *, limit=LIMIT):
        import threading
        self.path, self.limit, self._lock = Path(path), limit, threading.Lock()
        self._file = self._open()

    def _open(self):
        descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        if os.fstat(descriptor).st_uid != os.geteuid():
            os.close(descriptor)
            raise ProviderDenied('Unexpected service log owner.')
        os.fchmod(descriptor, 0o600)
        return os.fdopen(descriptor, 'a', encoding='utf-8')

    @staticmethod
    def _plain(value):
        return ''.join(char if char.isprintable() and char != '"' else '?' for char in str(value)[:120])

    def write(self, event, **fields):
        named = ' '.join(f'{key}={value}' if type(value) is int else f'{key}="{self._plain(value)}"'
                         for key, value in fields.items() if value is not None)
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {event} {named}\n"
        with self._lock:
            try:
                if self._file.tell() + len(line) > self.limit:
                    self._file.close()
                    os.replace(self.path, self.path.with_name(self.path.name + '.1'))
                    self._file = self._open()
                self._file.write(line)
                self._file.flush()
            except (OSError, ValueError, ProviderDenied):
                pass  # An aid only: a full disk does not change the service's answer.

    def refused(self, uid, request, exc, detail=None):
        """One refused request. A denial keeps its fixed host text; any other error only its class."""
        action = request.get('action') if isinstance(request, dict) else None
        self.write('refused', action=action if isinstance(action, str) and _ACTION_LABEL.fullmatch(action) else 'other',
                   uid=uid, expected_uid=getattr(exc, 'expected_uid', None), error=type(exc).__name__,
                   code=f"{detail['stage']}:{detail['code']}" if detail else None,
                   reason=str(exc) if isinstance(exc, ProviderDenied) else None)

    def close(self):
        with self._lock:
            self._file.close()


def _core_request_limit(core, uid):
    """Return the byte limit for a request line handled by ``core`` for caller ``uid``."""
    cls_limit = getattr(type(core), 'request_limit', None)
    own = getattr(core, 'request_limit', None)
    limit = (cls_limit if type(cls_limit) is int and cls_limit > 0
             else own if type(own) is int and own > 0 else REQUEST_LINE_LIMIT)
    peer = getattr(type(core), 'peer_request_limit', None)
    longer = peer(core, uid) if peer is not None else None
    if type(longer) is int:
        limit = max(limit, longer)
    return limit


def _format_exception_reply(target_core, uid, request, exc, limit, refusals):
    if isinstance(exc, ProviderDenied):
        # A denial's text is a fixed host string naming the rule; the caller
        # only ever sees ok=false, so the service journal is where it lives.
        # Never log request bodies, key bytes, or upstream exception payloads.
        from .denials import from_exception
        detail = from_exception(exc)
        # The closed code for the caller, and the fixed rule text for the
        # operator: a final denial after a freshness lapse could not be
        # named from the code alone (2026-09-18).
        line = _denial_line(type(target_core).__name__, uid,
                            request.get("action") if isinstance(request, dict) else None,
                            detail, str(exc)[:120])
        if line is not None:
            print(line, file=sys.stderr, flush=True)
        if refusals is not None:
            refusals.refused(uid, request, exc, detail)
        # A freshness lapse raised here, or relayed from a service this one
        # called, stays retryable across the hop.
        transient = isinstance(exc, FreshnessUnavailable) or getattr(exc, 'retryable', False) is True
        reply = {"ok": False, "retry": True} if transient else {"ok": False}
        reply["diagnostic"] = detail
        return reply
    # A store's own error text ("database is locked", a schema
    # mismatch) names the host's condition, never a payload; every
    # other exception stays a class name (2026-09-14: a reopened
    # world's concurrent content calls failed with nothing but
    # "OperationalError" to go on).
    detail = ''
    if type(exc).__module__ == 'sqlite3':
        detail = ': ' + str(exc)[:120]
    elif isinstance(exc, RequestTooLarge):
        detail = f': request-too-large limit={limit}'
    # The raise site, function names and lines only (as the worker's
    # own report keeps them): a bare "TypeError" on a content append
    # could not be placed (seed 30 on iteration 48, 2026-09-19).
    import traceback
    frames = ' '.join(f'{frame.name}:{frame.lineno}' for frame in traceback.extract_tb(exc.__traceback__)[-6:])
    action = request.get("action") if isinstance(request, dict) else None
    print(f"{time.strftime('%H:%M:%S')} {type(target_core).__name__} failed uid={uid} action={str(action)[:32]}: "
          f"{type(exc).__name__}{detail} frames={frames}", file=sys.stderr, flush=True)
    if refusals is not None:
        refusals.refused(uid, request, exc)
    return {"ok": False}


def _run_core_call(target_core, request, uid, limit, refusals):
    try:
        started = time.monotonic()
        _label_queries(target_core, request)
        result = target_core.handle(request, uid)
        elapsed = time.monotonic() - started
        if elapsed >= 1:
            # A serial server answers one caller at a time, so a slow operation
            # is the wait every other caller sees; a pooled one holds a worker.
            # Action name only, never bodies.
            action = request.get("action") if isinstance(request, dict) else None
            print(f"{time.strftime('%H:%M:%S')} {type(target_core).__name__} slow uid={uid} action={str(action)[:32]}: {elapsed:.1f}s",
                  file=sys.stderr, flush=True)
        return {"ok": True, "result": result}
    except Exception as exc:
        return _format_exception_reply(target_core, uid, request, exc, limit, refusals)


class _RouteEntry:
    def __init__(self, core, *, threads=None):
        if threads is not None and (type(threads) is not int or threads < 1):
            raise ProviderDenied('A positive thread count is required.')
        self.core = core
        self.serial = threads is None
        self.refusal_log = None
        self._state_lock = threading.Lock()
        self._cond = threading.Condition(self._state_lock)
        self._stopped = False
        self._maintaining = False
        self._maintain_pending = False
        self._queue = None
        self._worker = None
        self._pool = None
        if self.serial:
            self._queue = deque()
            self._worker = threading.Thread(target=self._run_serial, daemon=True, name='rpc-serial')
            self._worker.start()
        else:
            self._pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix='rpc-route')

    def _run_serial(self):
        while True:
            fn = on_cancel = None
            do_maintain = False
            with self._cond:
                while not self._stopped and not self._queue and not self._maintain_pending:
                    self._cond.wait()
                if self._stopped and not self._queue:
                    return
                if self._queue:
                    fn, on_cancel = self._queue.popleft()
                    stopped = self._stopped
                else:
                    self._maintain_pending = False
                    do_maintain = True
                    stopped = self._stopped
            if do_maintain:
                try:
                    maintain_all((self.core,), type(self.core).__name__)
                finally:
                    with self._state_lock:
                        self._maintaining = False
            elif fn is not None:
                if stopped:
                    if on_cancel is not None:
                        on_cancel()
                else:
                    fn()

    def submit(self, fn, on_cancel=None):
        with self._state_lock:
            if self._stopped:
                raise ProviderDenied('Unknown service route.')
            if self.serial:
                if len(self._queue) >= MAX_SERIAL_QUEUE:
                    raise ProviderDenied('Host service busy.')
                self._queue.append((fn, on_cancel))
                self._cond.notify()
            else:
                def run_pooled():
                    with self._state_lock:
                        stopped = self._stopped
                    if stopped:
                        if on_cancel is not None:
                            on_cancel()
                    else:
                        fn()
                self._pool.submit(run_pooled)

    def call(self, request, uid):
        done = threading.Event()
        result_box = []

        def invoke():
            try:
                result_box.append((True, self.core.handle(request, uid)))
            except BaseException as exc:
                result_box.append((False, exc))
            finally:
                done.set()

        self.submit(invoke)
        done.wait()
        ok, value = result_box[0]
        if ok:
            return value
        raise value

    def trigger_maintain(self):
        with self._state_lock:
            if self._stopped or self._maintaining:
                return
            self._maintaining = True
            if self.serial:
                self._maintain_pending = True
                self._cond.notify()
                return

            def run():
                try:
                    maintain_all((self.core,), type(self.core).__name__)
                finally:
                    with self._state_lock:
                        self._maintaining = False

            self._pool.submit(run)

    def stop(self):
        with self._state_lock:
            if self._stopped:
                return
            self._stopped = True
            if self.serial:
                self._cond.notify_all()
        if self.serial:
            if self._worker is not None and threading.current_thread() is not self._worker:
                self._worker.join(timeout=5)
        elif self._pool is not None:
            # Drain queued wrappers so cancelled tasks refuse and close client connections cleanly.
            self._pool.shutdown(wait=True, cancel_futures=False)


class MuxCore:
    """Multiplex same-UID/GID service cores on one shared Unix socket by ``$route``."""

    def __init__(self):
        self._lock = threading.Lock()
        self._routes = {}

    def register(self, route, core, *, threads=None):
        with self._lock:
            if route in self._routes:
                raise ProviderDenied('Duplicate host RPC route.')
            self._routes[route] = _RouteEntry(core, threads=threads)

    def pop_route(self, route):
        with self._lock:
            return self._routes.pop(route, None), not self._routes

    def unregister(self, route):
        entry, empty = self.pop_route(route)
        if entry is not None:
            entry.stop()
        return empty

    def set_refusal_log(self, route, log):
        with self._lock:
            entry = self._routes.get(route)
            if entry is not None:
                entry.refusal_log = log

    def get_refusal_log(self, route):
        with self._lock:
            entry = self._routes.get(route)
            return None if entry is None else entry.refusal_log

    def route_entry(self, route):
        with self._lock:
            entry = self._routes.get(route)
        if entry is None:
            raise ProviderDenied('Unknown service route.')
        return entry

    def probe_ready(self, envelope, uid):
        if uid not in (0, os.geteuid()):
            raise ProviderDenied('Unexpected readiness caller.')
        if (type(envelope) is not dict or set(envelope) != {'$route', '$ready'}
                or type(envelope.get('$route')) is not str
                or _ROUTE_RE.fullmatch(envelope['$route']) is None
                or envelope.get('$ready') is not True):
            raise ProviderDenied('Invalid host RPC readiness probe.')
        with self._lock:
            ready = envelope['$route'] in self._routes
        return {'ready': ready}

    def resolve(self, envelope):
        if (type(envelope) is not dict or set(envelope) != {'$route', 'request'}
                or type(envelope.get('$route')) is not str
                or _ROUTE_RE.fullmatch(envelope['$route']) is None
                or type(envelope.get('request')) is not dict):
            raise ProviderDenied('Invalid host RPC route envelope.')
        return self.route_entry(envelope['$route']), envelope['request']

    @property
    def request_limit(self):
        with self._lock:
            cores = [entry.core for entry in self._routes.values()]
        maximum = REQUEST_LINE_LIMIT
        for core in cores:
            cls_limit = getattr(type(core), 'request_limit', None)
            own = getattr(core, 'request_limit', None)
            limit = (cls_limit if type(cls_limit) is int and cls_limit > 0
                     else own if type(own) is int and own > 0 else REQUEST_LINE_LIMIT)
            maximum = max(maximum, limit)
        return maximum + _MUX_OVERHEAD

    def peer_request_limit(self, uid):
        with self._lock:
            cores = [entry.core for entry in self._routes.values()]
        maximum = REQUEST_LINE_LIMIT
        for core in cores:
            maximum = max(maximum, _core_request_limit(core, uid))
        return maximum + _MUX_OVERHEAD

    def maintain(self):
        with self._lock:
            entries = list(self._routes.values())
        for entry in entries:
            entry.trigger_maintain()


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(3)
        uid = peer_uid(self.connection)
        request = None
        target_core = self.server.core
        refusals = getattr(self.server, 'refusal_log', None)
        limit = REQUEST_LINE_LIMIT
        try:
            # A service class can give its own limit, and so can one service (a key service, for its key class).
            limit = _core_request_limit(target_core, uid)
            line = self.rfile.readline(limit + 1)
            if len(line) > limit:
                raise RequestTooLarge
            if limit > REQUEST_LINE_LIMIT:
                from .desktop_authority import strict_loads
                request = strict_loads(line)
            else:
                request = decode_envelope(line)
            started = time.monotonic()
            if isinstance(target_core, MuxCore):
                if type(request) is dict and '$ready' in request:
                    result = target_core.probe_ready(request, uid)
                else:
                    entry, inner = target_core.resolve(request)
                    target_core = entry.core
                    refusals = entry.refusal_log
                    request = inner
                    route_limit = _core_request_limit(target_core, uid)
                    if len(line) > route_limit + _MUX_OVERHEAD or len(canonical(request).encode()) + 1 > route_limit:
                        limit = route_limit
                        raise RequestTooLarge
                    _label_queries(target_core, request)
                    result = entry.call(request, uid)
            else:
                _label_queries(target_core, request)
                result = target_core.handle(request, uid)
            elapsed = time.monotonic() - started
            if elapsed >= 1:
                # A serial server answers one caller at a time, so a slow operation
                # is the wait every other caller sees; a pooled one holds a worker.
                # Action name only, never bodies.
                action = request.get("action") if isinstance(request, dict) else None
                print(f"{time.strftime('%H:%M:%S')} {type(target_core).__name__} slow uid={uid} action={str(action)[:32]}: {elapsed:.1f}s",
                      file=sys.stderr, flush=True)
            reply = {"ok": True, "result": result}
        except ProviderDenied as exc:
            # A denial's text is a fixed host string naming the rule; the caller
            # only ever sees ok=false, so the service journal is where it lives.
            # Never log request bodies, key bytes, or upstream exception payloads.
            from .denials import from_exception
            detail = from_exception(exc)
            # The closed code for the caller, and the fixed rule text for the
            # operator: a final denial after a freshness lapse could not be
            # named from the code alone (2026-09-18).
            line = _denial_line(type(target_core).__name__, uid,
                                request.get("action") if isinstance(request, dict) else None,
                                detail, str(exc)[:120])
            if line is not None:
                print(line, file=sys.stderr, flush=True)
            if refusals is not None:
                refusals.refused(uid, request, exc, detail)
            # A freshness lapse raised here, or relayed from a service this one
            # called, stays retryable across the hop.
            transient = isinstance(exc, FreshnessUnavailable) or getattr(exc, 'retryable', False) is True
            reply = {"ok": False, "retry": True} if transient else {"ok": False}
            reply["diagnostic"] = detail
        except Exception as exc:
            # A store's own error text ("database is locked", a schema
            # mismatch) names the host's condition, never a payload; every
            # other exception stays a class name (2026-09-14: a reopened
            # world's concurrent content calls failed with nothing but
            # "OperationalError" to go on).
            detail = ''
            if type(exc).__module__ == 'sqlite3':
                detail = ': ' + str(exc)[:120]
            elif isinstance(exc, RequestTooLarge):
                detail = f': request-too-large limit={limit}'
            # The raise site, function names and lines only (as the worker's
            # own report keeps them): a bare "TypeError" on a content append
            # could not be placed (seed 30 on iteration 48, 2026-09-19).
            import traceback
            frames = ' '.join(f'{frame.name}:{frame.lineno}' for frame in traceback.extract_tb(exc.__traceback__)[-6:])
            action = request.get("action") if isinstance(request, dict) else None
            print(f"{time.strftime('%H:%M:%S')} {type(target_core).__name__} failed uid={uid} action={str(action)[:32]}: "
                  f"{type(exc).__name__}{detail} frames={frames}", file=sys.stderr, flush=True)
            if refusals is not None:
                refusals.refused(uid, request, exc)
            reply = {"ok": False}
        try:
            self.wfile.write(canonical(reply).encode() + b"\n")
        except OSError:
            pass  # Unwrap outcome is not a claim of caller receipt.


class PooledServer(socketserver.UnixStreamServer):
    """A server that answers callers on a bounded pool of threads (ADR 0056):
    the content service, whose reads each take a conversation key resolve and whose
    callers are every page and chat host of the world. Connections past the
    pool wait in the listen backlog, bounded by the caller's own timeout. The
    core it serves must be safe for that: its stores lock their connections."""
    request_queue_size = 128
    daemon_threads = True

    def __init__(self, path, handler, *, threads, bind_and_activate=True):
        if type(threads) is not int or threads < 1:
            raise ProviderDenied('A positive thread count is required.')
        # The pool exists before the bind, so that a bind failure, which
        # calls server_close, raises its own error and not a missing pool.
        self.pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix='service')
        super().__init__(path, handler, bind_and_activate=bind_and_activate)

    def process_request(self, request, client_address):
        def serve_one():
            try:
                self.finish_request(request, client_address)
            finally:
                self.shutdown_request(request)
        self.pool.submit(serve_one)

    def handle_error(self, request, client_address):
        pass

    def service_actions(self):
        maintain_core(self)

    def server_close(self):
        super().server_close()
        self.pool.shutdown(wait=True, cancel_futures=True)


class Server(socketserver.UnixStreamServer):
    # One caller at a time, and a queue for the rest: socketserver's default
    # backlog of five turned the sixth simultaneous connect into an immediate
    # EAGAIN ("Host service unavailable") once twenty owners' pages and chat
    # hosts called the content service on one instant (exit audit row 20,
    # 2026-09-14). Callers now wait their turn, bounded by their own timeout.
    request_queue_size = 128

    def handle_error(self, request, client_address):
        pass

    def service_actions(self):
        maintain_core(self)


def maintain_core(server):
    """``serve_forever`` calls this every poll; a core with a ``maintain``
    purges its bookkeeping ledger at most hourly (ADR 0078). A loop that
    drives ``handle_request`` itself calls ``server.service_actions()``."""
    core = getattr(server, "core", None)
    if core is not None:
        maintain_all((core,), type(core).__name__)


_MUX_LOCK = threading.Lock()
_MUX_REGISTRY = {}
_MUX_CLOSING = {}


def _read_request_line(connection, limit):
    data = bytearray()
    while len(data) <= limit:
        chunk = connection.recv(min(4096, limit + 1 - len(data)))
        if not chunk:
            break
        nl = chunk.find(b"\n")
        if nl >= 0:
            data.extend(chunk[:nl + 1])
            break
        data.extend(chunk)
    return bytes(data)


def _write_reply(connection, reply):
    try:
        connection.sendall(canonical(reply).encode() + b"\n")
    except OSError:
        pass  # Unwrap outcome is not a claim of caller receipt.


def _serve_mux_connection(server, connection):
    uid = None
    request = None
    target_core = server.core
    refusals = None
    limit = REQUEST_LINE_LIMIT
    reply = {"ok": False}
    handed_off = False
    try:
        connection.settimeout(MUX_READ_TIMEOUT)
        uid = peer_uid(connection)
        limit = _core_request_limit(target_core, uid)
        line = _read_request_line(connection, limit)
        if len(line) > limit:
            raise RequestTooLarge
        from .desktop_authority import strict_loads
        try:
            request = strict_loads(line)
        except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
            if limit <= REQUEST_LINE_LIMIT + _MUX_OVERHEAD:
                raise ProviderDenied('Invalid authority envelope.') from exc
            raise
        if type(request) is dict and '$ready' in request:
            reply = {"ok": True, "result": target_core.probe_ready(request, uid)}
        else:
            entry, inner = target_core.resolve(request)
            target_core = entry.core
            refusals = entry.refusal_log
            request = inner
            route_limit = _core_request_limit(target_core, uid)
            inner_bytes = canonical(request).encode() + b"\n"
            if len(line) > route_limit + _MUX_OVERHEAD or len(inner_bytes) > route_limit:
                limit = route_limit
                raise RequestTooLarge
            if route_limit <= REQUEST_LINE_LIMIT:
                request = decode_envelope(inner_bytes)

            def finish_route():
                try:
                    _write_reply(connection, _run_core_call(target_core, request, uid, route_limit, refusals))
                finally:
                    server.shutdown_request(connection)

            def cancel_route():
                try:
                    _write_reply(connection, {"ok": False, "error": "Host service denied the operation."})
                finally:
                    server.shutdown_request(connection)

            entry.submit(finish_route, on_cancel=cancel_route)
            handed_off = True
            return
    except Exception as exc:
        reply = _format_exception_reply(target_core, uid, request, exc, limit, refusals)
    finally:
        if not handed_off:
            try:
                _write_reply(connection, reply)
            finally:
                server.shutdown_request(connection)


class _MuxPooledServer(PooledServer):
    """Fast reader pool that bounds accepted connections and hands routes off cleanly."""

    def __init__(self, path, handler, *, threads, bind_and_activate=True):
        self._closing = False
        self._reader_slots = threading.BoundedSemaphore(MAX_MUX_READER_INFLIGHT)
        super().__init__(path, handler, threads=threads, bind_and_activate=bind_and_activate)

    def process_request(self, request, client_address):
        if self._closing or not self._reader_slots.acquire(blocking=False):
            try:
                _write_reply(request, {"ok": False})
            finally:
                self.shutdown_request(request)
            return

        def serve_and_release():
            try:
                if self._closing:
                    try:
                        _write_reply(request, {"ok": False})
                    finally:
                        self.shutdown_request(request)
                else:
                    _serve_mux_connection(self, request)
            finally:
                self._reader_slots.release()

        try:
            self.pool.submit(serve_and_release)
        except RuntimeError:
            self._reader_slots.release()
            self.shutdown_request(request)

    def server_close(self):
        self._closing = True
        socketserver.UnixStreamServer.server_close(self)
        self.pool.shutdown(wait=True, cancel_futures=False)


def _bind_server(socket_path, core, *, group=None, threads=None, server_cls=None):
    path = Path(socket_path)
    if os.path.lexists(path):
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
            raise ProviderDenied("Unexpected host socket path.")
    tmp = path.parent / f'.{secrets.token_hex(4)}'
    if server_cls is not None:
        server = server_cls(str(tmp), Handler, threads=threads, bind_and_activate=False)
    else:
        server = (
            Server(str(tmp), Handler, bind_and_activate=False)
            if threads is None
            else PooledServer(str(tmp), Handler, threads=threads, bind_and_activate=False)
        )
    bound = False
    try:
        # Check the caller's target path length before binding the temp name.
        if len(os.fsencode(str(path))) >= 108:
            raise OSError('AF_UNIX path too long')
        server.server_bind()
        bound = True
        if group is not None:
            os.chown(tmp, -1, group)
            tmp.chmod(0o660)
        else:
            tmp.chmod(0o600)
        server.server_activate()
        os.replace(tmp, path)
    except BaseException:
        server.server_close()
        if bound:
            tmp.unlink(missing_ok=True)
        raise
    server.server_address = str(path)
    server.core = core
    return server


def _ensure_mux_socket_unused(socket_path):
    """Fail closed when another live process is already listening on ``socket_path``."""
    path = Path(socket_path)
    if not os.path.lexists(path):
        return
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        raise ProviderDenied('Unexpected host socket path.')
    probe = socket.socket(socket.AF_UNIX)
    try:
        probe.setblocking(False)
        try:
            probe.connect(str(path))
        except (ConnectionRefusedError, FileNotFoundError):
            return
        except OSError as exc:
            if exc.errno in (errno.ECONNREFUSED, errno.ENOENT):
                return
            raise ProviderDenied('Host mux socket already in use.') from exc
        raise ProviderDenied('Host mux socket already in use.')
    finally:
        probe.close()


class _SharedMuxServer:
    """Process-local multiplexed Unix socket server keyed by normalized path."""

    def __init__(self, socket_path, *, group, threads):
        self.socket_path = str(socket_path)
        _ensure_mux_socket_unused(self.socket_path)
        self.group = group
        self.mux = MuxCore()
        self.server = _bind_server(self.socket_path, self.mux, group=group, threads=max(threads or 1, 24),
                                   server_cls=_MuxPooledServer)
        try:
            self.bound = os.stat(self.socket_path)
        except OSError:
            self.bound = None
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={'poll_interval': 0.1},
            daemon=True, name=f'mux:{Path(self.socket_path).name}')
        self.thread.start()

    def close(self):
        try:
            self.server.shutdown()
            self.thread.join(timeout=5)
        finally:
            try:
                self.server.server_close()
            finally:
                ServiceStop._unlink(self.socket_path, self.bound)


class MuxRouteServer:
    """Server handle returned by ``serve()`` for one multiplexed ``path#route``."""

    _shared_mux = True

    def __init__(self, shared, route, core):
        self._shared = shared
        self._route = route
        self.core = core
        self.server_address = shared.socket_path
        self.timeout = 0.1
        self._stop_event = threading.Event()
        self._closed = False

    @property
    def refusal_log(self):
        return self._shared.mux.get_refusal_log(self._route)

    @refusal_log.setter
    def refusal_log(self, log):
        self._shared.mux.set_refusal_log(self._route, log)

    def serve_forever(self, poll_interval=0.1):
        while not self._stop_event.wait(poll_interval):
            pass

    def handle_request(self):
        self._stop_event.wait(self.timeout if self.timeout is not None else 0.1)

    def shutdown(self):
        self._stop_event.set()

    def server_close(self):
        self._stop_event.set()
        shared_to_close = None
        closing_event = None
        with _MUX_LOCK:
            if self._closed:
                return
            self._closed = True
            entry, empty = self._shared.mux.pop_route(self._route)
            if empty and _MUX_REGISTRY.get(self._shared.socket_path) is self._shared:
                _MUX_REGISTRY.pop(self._shared.socket_path, None)
                shared_to_close = self._shared
                closing_event = threading.Event()
                _MUX_CLOSING[self._shared.socket_path] = closing_event
        try:
            if entry is not None:
                entry.stop()
            if shared_to_close is not None:
                shared_to_close.close()
        finally:
            if closing_event is not None:
                with _MUX_LOCK:
                    if _MUX_CLOSING.get(self._shared.socket_path) is closing_event:
                        _MUX_CLOSING.pop(self._shared.socket_path, None)
                closing_event.set()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.server_close()
        return False


def serve(path, core, group=None, threads=None):
    """``threads`` None: one caller at a time (dispatch, authority: ordered
    operations). A count: a pooled server for a core whose stores are locked
    (the content service, ADR 0056; the conversation key service, ADR 0057; a
    service whose appends serialize on one writer, ADR 0103)."""
    socket_path, route = split_endpoint(path)
    if route is None:
        return _bind_server(socket_path, core, group=group, threads=threads)
    resolved = os.path.abspath(socket_path)
    while True:
        with _MUX_LOCK:
            closing_event = _MUX_CLOSING.get(resolved)
            if closing_event is None:
                shared = _MUX_REGISTRY.get(resolved)
                if shared is None:
                    shared = _SharedMuxServer(resolved, group=group, threads=threads)
                    try:
                        shared.mux.register(route, core, threads=threads)
                    except BaseException:
                        shared.close()
                        raise
                    _MUX_REGISTRY[resolved] = shared
                else:
                    if shared.group != group:
                        raise ProviderDenied('Conflicting mux socket group.')
                    shared.mux.register(route, core, threads=threads)
                return MuxRouteServer(shared, route, core)
        closing_event.wait(timeout=5)


class ServiceStop:
    """A stop request for a service process that closes its stores.

    With the default SIGTERM action the process ended at once. The caller's
    ``finally`` then never closed its SQLite store, and ``-wal`` and ``-shm``
    stayed beside the database. A process entry point enters this first, on
    its main thread, before it opens its stores (``with ServiceStop() as
    stop`` or ``closing.enter_context``), and opens the stores inside an
    ``ExitStack`` or a ``try`` that closes each one that exists. It replaces
    any handler that its launcher set, and its exit sets the previous handlers
    back when no request came.

    For SIGTERM and a first signal of any kind, the handler only records the
    request and, once ``serve`` runs, writes one byte to a pipe: it takes no
    lock, starts no thread and raises nothing, so it never stops a store
    constructor or a close partway. The one exception is the forced repeat
    described below. Entry points skip
    optional startup work (a relay, recovery) when ``requested`` is set, and
    ``run`` does not bind the socket after a request, and unlinks the socket
    it bound when the service ends, however it ends: the stores then close.
    A caller may name signals in ``force_on_repeat`` (the interactive
    network observation service names SIGINT), but never SIGTERM: a normal
    stop sends SIGTERM twice. A first such signal records
    like SIGTERM. A second one, in any phase, sets the previous action back
    and raises it: a forced stop that, like SIGKILL, can interrupt a close
    and leave the sidecars. The force needs a previous action that Python can
    see and that is not ``SIG_IGN``: a previous ``SIG_IGN`` is set back and
    raised, so the forced signal and every later one are ignored. A previous
    action that was not set from Python cannot be set back at all: that
    signal then only records, every time, and the recording handlers stay
    after the context exit, so a later TERM in that process is ignored until
    SIGKILL.
    Trade-off: a startup step that blocks (a key or audit RPC, a long
    migration) is not interrupted. Before an internal change a TERM ended it at once and
    left the sidecars; now the stop waits for that step or for the parent's
    SIGKILL (5 s in the launcher's stop, ``TimeoutStopSec`` under systemd).

    From ``serve`` on, a watcher thread reads the pipe and calls
    ``server.shutdown()``, which must not run on the serving thread.
    ``serve_forever`` returns, ``server_close`` waits for a pooled server's
    requests in progress, and the stores close.

    After the first request, a repeated SIGTERM does nothing. A systemd stop
    and the parent's ``terminate()`` both send SIGTERM, and the second must
    not end the process during the close. The SIGKILL timeout bounds a stop
    that does not finish.
    This is an application guard for an orderly stop, not a boundary."""

    def __init__(self, signals=(signal.SIGTERM,), force_on_repeat=()):
        import threading
        if threading.current_thread() is not threading.main_thread():
            raise ProviderDenied('A service stop handler requires the main thread.')
        self.requested = False
        self.requested_at = None
        self._write = None
        # A programming error, not a refused operation.
        if signal.SIGTERM in set(force_on_repeat) or not set(force_on_repeat) <= set(signals):
            raise ValueError('A forced signal must be a recorded signal other than SIGTERM.')
        self._force = frozenset(force_on_repeat)
        self._forcing = set()
        self._previous = {}
        for signum in signals:
            self._previous[signum] = signal.signal(signum, self._request)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.release()
        return False

    def release(self):
        """Set the previous handlers back unless a stop was requested. Only the
        context exit calls it, after the last close."""
        # A stopping process keeps the handler, so a repeated TERM cannot end the close.
        if not self.requested:
            for signum, previous in self._previous.items():
                # None: a handler not set from Python cannot be set back, so
                # the recording handler stays rather than the default action.
                if previous is not None:
                    signal.signal(signum, previous)

    def _request(self, signum, _frame):
        if signum in self._force:
            previous = self._previous.get(signum)
            if signum in self._forcing and previous is not None:
                # Interactive: a second forced signal (Ctrl-C for the observation
                # service) forces the stop with the previous action, in any
                # phase, as a user who presses it twice means.
                signal.signal(signum, previous)
                signal.raise_signal(signum)
                return
            self._forcing.add(signum)
        if self.requested:
            return
        # Read by a caller that bounds its stop from the request.
        self.requested_at = time.monotonic()
        self.requested = True
        if self._write is not None:
            os.write(self._write, b'\0')

    def run(self, bind, poll_interval=0.1, before_close=None):
        """Bind with ``bind()`` and serve, unless a stop came during startup.
        When serving ends, however it ends, ``before_close()`` runs before the
        server closes and waits for its requests in progress: a service
        interrupts its reads there."""
        if self.requested:
            return
        with bind() as server:
            path = server.server_address
            try:
                bound = os.stat(path) if isinstance(path, str) else None
            except OSError as error:
                bound = None
                print(f'{time.strftime("%H:%M:%S")} service socket {path} could not be checked after bind '
                      f'({error.strerror or type(error).__name__}); it is not unlinked at the end.',
                      file=sys.stderr, flush=True)
            try:
                self.serve(server, poll_interval=poll_interval)
            finally:
                try:
                    if before_close is not None:
                        before_close()
                finally:
                    if getattr(server, '_shared_mux', False) is not True:
                        self._unlink(path, bound)

    @staticmethod
    def _unlink(path, bound):
        # No socket stays after the service ends, however it ends.
        # A successor that bound the same path keeps its own socket.
        # Known window: a successor may start before this process exits
        # (serve() unlinks a stale socket), and one that unlinks and
        # binds between this stat and the unlink loses its socket.
        if bound is not None:
            try:
                current = os.stat(path)
                if (current.st_dev, current.st_ino) == (bound.st_dev, bound.st_ino):
                    os.unlink(path)
            except OSError:
                pass

    def serve(self, server, poll_interval=0.1):
        import threading
        if self.requested:
            return
        read, self._write = os.pipe()

        def watch():
            os.read(read, 1)
            if self.requested:
                server.shutdown()

        watcher = threading.Thread(target=watch, name='service-stop', daemon=True)
        try:
            # A request between the first check and the pipe wrote nothing.
            if self.requested:
                return
            watcher.start()
            # Known window: a request here, then a forced repeat before
            # serve_forever runs, leaves the watcher waiting in shutdown(); the
            # 2 s join below then times out, the fds stay, and the process ends.
            server.serve_forever(poll_interval=poll_interval)
        finally:
            if watcher.ident is not None:
                # Ends the watcher on a normal return; a request already wrote.
                os.write(self._write, b'\0')
                watcher.join(2)
            if not watcher.is_alive():
                # The handler stays until the context exit: it must not write to
                # a closed or reused fd, so it sees no pipe from here on.
                write, self._write = self._write, None
                os.close(read)
                os.close(write)
