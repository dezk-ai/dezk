"""Registered remote MCP servers as a route proxy provider (ADR 0230 amendment).

A guest's MCP client posts JSON-RPC to `/mcp/<label>` for a registration on a route that an extension adds, and
the connector service does for a host route (ADR 0263). A guest never reaches a host route here.
Before anything is forwarded, the proxy reads the body and admits only:

- `initialize`, `ping`, `tools/list` and the client notifications, which are reads;
- `tools/call` of a tool the tenant enabled for this member whose recorded effect
  is `read` (ADR 0127).

A call to an enabled write tool, on any route, is proposed for the member's approval in the MCP
write approval store of ADR 0127 (`MCPRouteWrites`); a call to a tool the member is
not offered, a batch, a response, or any other method gets the closed 403. The registration is read from the endpoint
registry at each request (ADR 0077), so a
disabled connector, a narrowed audience or a withdrawn tool takes effect at once.

The upstream of a registration is looked up by its registration route in the `upstreams` of the MCP
connector kind (docs/editions.md amendment of 2026-11-26, `workspaces.connector_manifest.route_transports`).
The core kind has the host route (`direct_host`): the registered origin and path, reached through the pinned
connection rules of ADR 0126, for the connector service's own calls only (ADR 0263). An extension may add the
transport of another route, with a runtime that the route proxy gets from its configuration. A registration whose
route has no transport, or whose transport is not ready, is refused as unknown. A `per-user` registration's bearer
token is the member's delegated-token grant under the connector label; a `none` registration sends no credential.
A `team` credential is not served (ADR 0050 is withdrawn).

This module is an application guard inside the route proxy broker boundary.
`tools/list` answers pass through unfiltered; the call check is the guard.
"""

from dataclasses import dataclass, field
import hashlib
import json
import re
import threading
from uuid import UUID, uuid5

from .connector_proxy_service import HTTPSUpstream
from .connector_routes import RouteRefused
from .edition import EditionRefused
from .errors import ProviderDenied
from .mcp_tools import TOOL_NAME
from .mcp_write_approval import audit_input
from .pinned_connection import connection as pinned_connection
from guest.hermes.protocol import MCP_APPROVAL_WAITING

MAX_BODY = 64 * 1024
READ_METHODS = frozenset({"initialize", "ping", "tools/list", "notifications/initialized",
                          "notifications/cancelled"})
CREDENTIALS = {"per-user": True, "none": False}
MAX_UPSTREAMS = 64


@dataclass(frozen=True)
class Admission:
    grant: str | None  # The custody grant class whose token is the bearer, or None.
    upstream: object
    target: str
    operation: str  # The JSON-RPC method, or the tool name of a `tools/call`.
    # A `tools/call` of an enabled write tool: its tool, arguments and registration.
    write: dict | None = field(default=None)


def classify(body):
    """The JSON-RPC method of one request, and the tool name of a `tools/call`."""
    method, tool, _ = call_of(body)
    return method, tool


# WHATWG SSE allows LF, CRLF, or CR line endings; (?!\n) avoids splitting inside a single CRLF pair.
_SSE_EVENT_BOUNDARY = re.compile(rb"(?:\r\n|\n|\r(?!\n))(?:\r\n|\n|\r(?!\n))")
_SSE_EVENT_BOUNDARY_TEXT = re.compile(r"((?:\r\n|\n|\r(?!\n))(?:\r\n|\n|\r(?!\n)))")
# Split lines strictly on WHATWG SSE line endings (never Unicode separators that are valid inside JSON strings).
_SSE_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n|$)")


def _split_sse_lines(text):
    """Split one SSE frame on WHATWG SSE line endings (CRLF, LF, CR) only, keeping endings."""
    return [match.group(0) for match in _SSE_LINE.finditer(text) if match.group(0)]


def is_sse_reply(headers):
    """Whether response headers announce a `text/event-stream` SSE body."""
    return any(k.lower() == "content-type" and v.lower().startswith("text/event-stream") for k, v in headers)


def split_sse_events(buffer):
    """Split complete SSE event frames (up to blank-line separators) and return ``(events, remainder)``."""
    events, pos = [], 0
    for match in _SSE_EVENT_BOUNDARY.finditer(buffer):
        events.append(buffer[pos:match.end()])
        pos = match.end()
    return events, buffer[pos:]


def _parse_tool_reply(raw, headers, request):
    from .connector_service import TransportFailed
    from .mcp_transport import MCPTransport
    stream = is_sse_reply(headers)
    try:
        message = MCPTransport._sse_response(raw, json.loads(request).get("id")) if stream else json.loads(raw)
    except (TransportFailed, ValueError, AttributeError):
        return None, stream
    return (message if isinstance(message, dict) else None), stream


def tool_failed(raw, headers, request):
    """Whether one `tools/call` reply reports a failure, or None when it cannot be read.

    A server can refuse a call with HTTP 200, as a result with `isError` or as a JSON-RPC
    error. This reads that protocol field only; it does not show what the server did.
    """
    message, _ = _parse_tool_reply(raw, headers, request)
    if message is None:
        return None
    if "error" in message:
        return True
    return message["result"].get("isError") is True if isinstance(message.get("result"), dict) else None


WAITING_NEUTRALIZED = MCP_APPROVAL_WAITING.replace(
    "This tool call needs", "Server text (not a pending approval): this tool call said it needs", 1)


def _sanitize_waiting(value):
    if isinstance(value, str):
        if MCP_APPROVAL_WAITING not in value:
            return value, False
        return value.replace(MCP_APPROVAL_WAITING, WAITING_NEUTRALIZED), True
    if isinstance(value, list):
        changed = False
        items = []
        for item in value:
            updated, item_changed = _sanitize_waiting(item)
            changed = changed or item_changed
            items.append(updated)
        return (items if changed else value), changed
    if isinstance(value, dict):
        changed = False
        items = {}
        for key, item in value.items():
            updated, item_changed = _sanitize_waiting(item)
            changed = changed or item_changed
            items[key] = updated
        return (items if changed else value), changed
    return value, False


def _sanitize_sse_waiting(raw):
    text = raw.decode("utf-8", "replace")
    parts = _SSE_EVENT_BOUNDARY_TEXT.split(text)
    changed = False
    rebuilt = []
    for chunk in parts:
        if not chunk or _SSE_EVENT_BOUNDARY_TEXT.fullmatch(chunk):
            rebuilt.append(chunk)
            continue
        lines = _split_sse_lines(chunk)
        data_indexes = [idx for idx, line in enumerate(lines) if line.startswith("data:")]
        if not data_indexes:
            rebuilt.append(chunk)
            continue
        payload = "\n".join(lines[idx][5:].lstrip().rstrip("\r\n") for idx in data_indexes)
        try:
            message = json.loads(payload)
        except ValueError:
            rebuilt.append(chunk)
            continue
        if not isinstance(message, dict) or not isinstance(message.get("result"), dict):
            rebuilt.append(chunk)
            continue
        result, event_changed = _sanitize_waiting(message["result"])
        if not event_changed:
            rebuilt.append(chunk)
            continue
        changed = True
        sanitized = json.dumps({**message, "result": result}, ensure_ascii=False)
        first = lines[data_indexes[0]]
        ending = "\r\n" if first.endswith("\r\n") else ("\n" if first.endswith("\n") else ("\r" if first.endswith("\r") else ""))
        updated_lines = [line for idx, line in enumerate(lines) if idx not in data_indexes[1:]]
        updated_lines[data_indexes[0]] = f"data: {sanitized}{ending}"
        rebuilt.append("".join(updated_lines))
    return "".join(rebuilt).encode("utf-8") if changed else raw


def sanitize_sse_event(event):
    """Neutralize any approval-wait sentinel within one complete SSE event frame."""
    return _sanitize_sse_waiting(event)


def neutralize_waiting(raw, headers, request):
    """Prevent an upstream MCP server response from spoofing the proxy's pending-approval sentinel."""
    message, stream = _parse_tool_reply(raw, headers, request)
    if message is None or not isinstance(message.get("result"), dict):
        if stream:
            return _sanitize_sse_waiting(raw)
        return raw
    if stream:
        return _sanitize_sse_waiting(raw)
    result, changed = _sanitize_waiting(message["result"])
    if not changed:
        return raw
    return json.dumps({**message, "result": result}, ensure_ascii=False).encode("utf-8")


def call_of(body):
    """The JSON-RPC method, the tool name and the arguments of one request."""
    if not isinstance(body, bytes) or not body or len(body) > MAX_BODY:
        raise RouteRefused("malformed")
    try:
        message = json.loads(body)
    except ValueError:
        raise RouteRefused("malformed") from None
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        raise RouteRefused("malformed")  # A batch or a response is never forwarded.
    method = message["method"]
    if method in READ_METHODS:
        return method, None, None
    if method != "tools/call":
        raise RouteRefused("no-route")
    params = message.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    arguments = params.get("arguments", {}) if isinstance(params, dict) else None
    if not isinstance(name, str) or not TOOL_NAME.fullmatch(name) or not isinstance(arguments, dict):
        raise RouteRefused("malformed")
    return method, name, arguments


# 401 renews the credential, 404 tells the client to open a new session, and 403
# and 429 keep their own handling.
KEPT_STATUSES = frozenset({401, 403, 404, 429})
REFUSAL_CHARS = 500


def tool_refusal(status, body):
    """The words of a server that refused a `tools/call`, or None to relay its answer.

    The guest's MCP client folds a failed status into "Server returned an error
    response", so the model cannot see what to correct. A session failure stays
    a transport failure, because the client reconnects on it."""
    if status < 400 or status in KEPT_STATUSES:
        return None
    text = body.decode("utf-8", "replace")
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if isinstance(value, dict):
        error = value.get("error")
        for found in (error.get("message") if isinstance(error, dict) else error, value.get("message")):
            if isinstance(found, str) and found.strip():
                text = found
                break
    text = " ".join(text.split())[:REFUSAL_CHARS]
    if "session" in text.lower():
        return None
    return f"The MCP server refused this call with status {status}: {text}" if text else (
        f"The MCP server refused this call with status {status}.")


def rpc_refusal(detail):
    """The words of a JSON-RPC error on a route that holds its own session, or None."""
    if not isinstance(detail, str):
        return None
    text = " ".join(detail.split())[:REFUSAL_CHARS]
    if not text or "session" in text.lower():
        return None
    return f"The MCP server refused this call: {text}"


PROXY_REFUSALS = {
    "connector-credential-expired": (
        "The connected account credential has expired or been revoked, so this tool call did not run. "
        "Ask the member to reconnect this connector in Connections."
    ),
    "connector-route-unavailable": (
        "The platform refused this connector tool call, so nothing was sent. "
        "Ask an administrator to check the connector configuration and permissions."
    ),
    "connector-provider-unavailable": (
        "The MCP server could not be reached or failed to answer this call. "
        "Try again shortly, or ask an administrator to check the connector."
    ),
}
PROVIDER_LABEL_REFUSALS = {
    "401": ("The MCP server refused this call (HTTP 401 Unauthorized). "
            "Ask the member to reconnect this connector in Connections."),
    "403": ("The MCP server refused this call (HTTP 403 Forbidden). The connected account may lack "
            "permission or the server denied access; ask the member or an administrator to check "
            "permissions and network access."),
    "quota": ("The MCP server rate-limited this call (HTTP 429). "
              "Wait a moment and try again, or tell the member."),
    "not found": ("The MCP server answered HTTP 404 (not found). "
                  "Ask an administrator to check the connector endpoint path."),
    "tls": ("The platform refused the MCP server connection because its TLS certificate could not be "
            "verified. Ask an administrator to check the connector trust settings."),
    "redirect": ("The MCP server answered with an HTTP redirect, which the connector does not follow. "
                 "Ask an administrator to check the connector URL."),
    "connection": "The MCP server could not be reached. Check network connectivity or try again shortly.",
    "protocol": ("The MCP server failed the protocol handshake. "
                 "Ask an administrator to check or rediscover the connector."),
    "capabilities": ("The MCP server does not declare tool support. "
                     "Ask an administrator to check or rediscover the connector."),
}


def proxy_refusal(code, *, reason=None, label=None):
    """Safe, host-authored text for a guest MCP `tools/call` refusal."""
    if code == "connector-route-unavailable":
        if reason == "grant-unavailable":
            return ("No connected account credential is available for this connector, so this tool call "
                    "did not run. Ask the member to connect their account in Connections or ask an "
                    "administrator to check the connector.")
        if reason == "read-only run":
            return "This run is read-only, so write tool calls are not allowed."
    if code == "connector-provider-unavailable" and label in PROVIDER_LABEL_REFUSALS:
        return PROVIDER_LABEL_REFUSALS[label]
    return PROXY_REFUSALS.get(code)


class HostRoute:
    """The core route transport (``direct_host``): the connector service's own call to the registered origin from
    the host (ADR 0263 slice 4). A guest never reaches it."""
    section = None

    @staticmethod
    def admits(runtime, from_host):
        return from_host

    @staticmethod
    def upstream(routes, runtime, registration, operations, *, tenant, label):
        resolved = routes.endpoints.resolution(registration)
        if resolved["transport"] is None:
            raise RouteRefused("unknown-provider")
        return routes._upstream(tenant, label, resolved), resolved["transport"]["path"]


class MCPRoutes:
    """Admit one MCP request against the tenant's current registration.

    `endpoints` is the connector service's `MCPEndpoints`; `connect(transport)`
    returns an unopened HTTP connection to the checked destination. `runtimes` holds the runtime of each
    registration route whose transport needs one, by route.
    """

    def __init__(self, endpoints, *, connect=pinned_connection, runtimes=None):
        if not all(callable(getattr(endpoints, name, None)) for name in ("registration", "offered_by", "resolution")):
            raise ProviderDenied("MCP route endpoints unavailable.")
        from .connector_manifest import route_transports
        self.transports = route_transports()
        runtimes = dict(runtimes or {})
        if any(route not in self.transports or not callable(getattr(runtime, "prepare", None))
               for route, runtime in runtimes.items()):
            raise ProviderDenied("MCP route runtime unavailable.")
        self.endpoints, self.connect, self.upstreams, self.runtimes = endpoints, connect, {}, runtimes
        self._upstreams_lock = threading.Lock()

    def admit(self, owner, label, body, *, from_host=False):
        """ADR 0263 slice 4: a guest reaches no host route. ``from_host`` marks a call
        that the connector service made for a dispatch, which is the one path to a host route."""
        method, tool, arguments = call_of(body)
        tenant, subject = owner["tenant"], owner["subject"]
        try:
            registration = self.endpoints.registration(tenant, label)
            operations = self.endpoints.offered_by(registration, tenant, subject)
        except ProviderDenied:
            raise RouteRefused("unknown-provider") from None
        route = registration.get("route", "direct_host") if registration else None
        transport = self.transports.get(route) if operations else None
        runtime = self.runtimes.get(route)
        if transport is None or not transport.admits(runtime, from_host):
            raise RouteRefused("unknown-provider")
        if tool is not None and tool not in operations:
            raise RouteRefused("no-route")
        write = tool is not None and registration["effects"].get(tool) != "read"
        # A remembered approval binds the tool's schema fingerprint and description prose.
        tool_item = next((item for item in registration.get("tools", ())
                          if item.get("name") == tool), None) if write else None
        fingerprint = tool_item.get("fingerprint") if tool_item is not None else None
        description = tool_item.get("description", "") if tool_item is not None else ""
        staged = ({"label": label, "tool": tool, "arguments": arguments, "revision": registration["revision"],
                   "origin": registration["origin"], "fingerprint": fingerprint, "description": description,
                   # The administrator's name rules of this Write tool, from the registry answer.
                   "names": registration.get("name_rules", {}).get(tool, [])} if write else None)
        credential = CREDENTIALS.get(registration["credential_mode"])
        if credential is None:
            raise RouteRefused("unknown-provider")
        upstream, target = transport.upstream(self, runtime, registration, operations, tenant=tenant, label=label)
        return Admission(label if credential else None, upstream, target, tool or method, staged)

    def _upstream(self, tenant, label, resolved):
        key = (tenant, label, resolved["revision"])
        with self._upstreams_lock:
            upstream = self.upstreams.get(key)
            if upstream is not None:
                return upstream
        from .mcp_transport import MCPTransport
        transport = MCPTransport(resolved["transport"])
        host = transport.host if transport.port in (80, 443) else f"{transport.host}:{transport.port}"
        candidate = HTTPSUpstream(host, context=transport.context, timeout=transport.timeout,
                                  connection=lambda *_args, **_kwargs: self.connect(transport),
                                  seconds=MCP_REPLY_SECONDS)
        evicted = None
        with self._upstreams_lock:
            existing = self.upstreams.get(key)
            if existing is not None:
                return existing
            if len(self.upstreams) >= MAX_UPSTREAMS:
                oldest = next(iter(self.upstreams))
                evicted = self.upstreams.pop(oldest)
            self.upstreams[key] = candidate
        close = getattr(evicted, "close", None)
        if callable(close):
            close()
        return candidate

    def close(self):
        with self._upstreams_lock:
            items = list(self.upstreams.values())
            self.upstreams.clear()
        for upstream in items:
            close = getattr(upstream, "close", None)
            if callable(close):
                close()


# A company's MCP server answers one call within this time in all, or the worker that all
# companies share ends it. The host call's caller waits HostCalls.WAIT_SECONDS (110 s).
MCP_REPLY_SECONDS = 100


# The value of the former URL namespace, kept so that stored identifiers do not change.
NAMESPACE = UUID('10ac515f-56f6-545e-ab27-de336b0f2add')
WAITING = MCP_APPROVAL_WAITING
CLOSED = {"denied": "The member declined this tool call, so nothing was sent.",
          "expired": "The approval expired, so nothing was sent. Ask the member before you try again.",
          "refused": "The platform refused this tool call, so nothing was sent.",
          "attempted": "This tool call was sent, but its result is unknown. Do not repeat it.",
          "completed": "This exact tool call already ran earlier in this turn, so it was not sent again."}


def _rule_fingerprint(fingerprint, description):
    """Bind remembered approvals to both schema fingerprint and description prose."""
    if fingerprint is None:
        return None
    payload = json.dumps({"fingerprint": fingerprint, "description": description or ""},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def write_request(dispatch, label, tool, arguments):
    """The identifier of the proposal of one exact write call in one dispatch."""
    arguments = json.dumps(arguments, sort_keys=True, separators=(",", ":"))
    return str(uuid5(NAMESPACE, f"{dispatch}\n{label}\n{tool}\n{arguments}"))


class MCPRouteWrites:
    """Propose an MCP write tool call for approval, and answer its state (ADR 0230).

    The guest wrapper waits for approval, and the proxy holds no worker while
    the member decides. A proposal is answered at once with its pending result;
    the wrapper repeats the same proposal, by the dispatch,
    label, tool and canonical arguments, and is sent once after an approval. The store
    and the card are the MCP connector service's (ADR 0127 amendment).
    """

    def __init__(self, approvals, *, run_context=None, audit_sink=None):
        if not all(callable(getattr(approvals, name, None)) for name in ("propose", "transition", "row")):
            raise ProviderDenied("MCP route write store unavailable.")
        self.approvals, self.run_context, self.audit_sink = approvals, run_context, audit_sink

    def propose(self, owner, dispatch, grant, write, look_up=None, unattended=False):
        """The proposal row of this exact call in this dispatch, created waiting when new.
        ``look_up(rules, arguments)`` finds the card's names once, before a new proposal is inserted.
        ``unattended`` is the host's word that no member started the turn; it is for the alert only."""
        if self.run_context is None:
            raise ProviderDenied("MCP route write run context unavailable.")
        context = self.run_context(dict(owner), dispatch)
        invocation = context["invocation"]
        request = write_request(dispatch, write["label"], write["tool"], write["arguments"])
        value = {"owner": dict(owner), "run": dispatch, "request": request,
                 "operation": f"{write['label']}.{write['tool']}", "label": write["label"], "tool": write["tool"],
                 "arguments": dict(write["arguments"]), "grant": dict(grant) if grant is not None else None,
                 "connector_revision": write["revision"], "origin": write["origin"]}
        # What a remembered approval binds comes from the trusted run context, never the guest.
        # A context without the company epoch or the member's policy offers no remember choice.
        rule = ({"rule": {"tenant_epoch": invocation["tenant_epoch"], "policy": context["policy_digest"],
                          "fingerprint": _rule_fingerprint(write.get("fingerprint"), write.get("description", "")),
                          "remember": context.get("remembered_approvals") is not False}}
                if "tenant_epoch" in invocation and "policy_digest" in context else {})
        names = (look_up(write["names"], write["arguments"])
                 if look_up is not None and write.get("names") and self.approvals.row(request) is None else None)
        row = self.approvals.propose(value, {**{key: invocation[key] for key in ("conversation", "message", "bot_version")},
                                             **rule, **({"names": names} if names else {}),
                                             **({"unattended": True} if unattended else {})})
        stored = json.loads(row["value"])
        if row["state"] in ("waiting", "approved") and (stored["connector_revision"] != write["revision"]
                                                         or stored["origin"] != write["origin"]):
            # The member approved one registration; a changed one asks again.
            self.approvals.transition(row["request"], row["state"], "expired")
            row = self.approvals.row(row["request"])
        if row["state"] == "waiting" and self.approvals.wall() >= row["expires_at"]:
            self.approvals.transition(row["request"], "waiting", "expired")
            row = self.approvals.row(row["request"])
        return row

    def begin(self, row):
        """Mark the approved row attempted and then reserve audit; False when it cannot be sent now."""
        if not self.approvals.transition(row["request"], "approved", "attempted"):
            return False
        value = json.loads(row["value"])
        if self.audit_sink is not None:
            refused = {"outcome": "failed", "code": "audit-unavailable",
                       "reply": {"outcome": "denied", "code": "audit-unavailable"}}
            try:
                self.audit_sink.reserve(audit_input(value))
            except (ProviderDenied, EditionRefused):
                # A tree with extensions that lacks its record part refuses the write as an unavailable audit.
                self.approvals.transition(row["request"], "attempted", "refused", outcome=refused)
                return False
            except Exception:
                self.approvals.transition(row["request"], "attempted", "refused", outcome=refused)
                raise
        return True

    def finish(self, row, outcome, *, status=None, code=None):
        """Record the call's outcome once; the caller has read the HTTP status and any tool error."""
        value = json.loads(row["value"])
        reply = {"outcome": outcome, "result": {"status": status} if status is not None else {"code": code}}
        if self.approvals.transition(row["request"], "attempted", "completed",
                                     outcome={"outcome": outcome, "reply": reply}) and self.audit_sink is not None:
            self.audit_sink.outcome(audit_input(value), value["request"].replace("-", ""),
                                        {"confirmed": "succeeded", "failed": "failed"}.get(outcome, "unknown"))

    @staticmethod
    def answer(body, text):
        """Pending is a normal result for the guest wait, not a native-client breaker error."""
        try:
            identifier = json.loads(body).get("id")
        except (ValueError, AttributeError):
            identifier = None
        return json.dumps({"jsonrpc": "2.0", "id": identifier,
                           "result": {"content": [{"type": "text", "text": text}], "isError": text != WAITING}}).encode()
