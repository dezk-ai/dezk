"""The ADR 0230 route proxy for the MCP routes.

One `RouteProxy` serves one computer generation. Its owner and generation come
from the trusted listener that accepted the guest connection, never from the
request. For each request it matches the closed route table, checks current
dispatch and grant authority, reserves quota, resolves the delegated token from
custody, turns it into an authorization header, forwards the request over the
upstream, relays the response as a bounded stream, and appends one
call-log row with the HTTP outcome (ADR 0069 as amended by ADR 0230).

A registered remote MCP server is admitted per request by `connector_proxy_mcp`, which reads the JSON-RPC body and
names the upstream, path and grant class. The proxy refuses each other route. A connector kind can give a subclass
of this proxy (its `route_proxy`) that adds steps at the hooks below. The MCP credential sends a pasted MCP key,
which is its own bearer token (`mcp_bearer`), and it refuses a stored secret of another form.
Request headers pass through an allowlist, so a guest `Authorization`, `Cookie`,
`Host`, method override or forwarding header never reaches the upstream.
The token lives only for one request and never enters a response, an error or a
log. Every refusal the guest sees is a closed JSON body with no provider text.

The proxy runs in the connector service privilege domain, which already holds the
custody, quota and call-log identities; the per-generation gateway only hands it
the generation-bound connection (slice 2b). The proxy is the broker boundary;
the route table and header rules inside it are application guards.
"""

import base64
from dataclasses import dataclass, replace
import hashlib
import json
import time
from typing import Iterable
from uuid import UUID, uuid4

from .connector_routes import RouteRefused
from .connector_service import GrantRevoked, QuotaExhausted, TransportFailed
from .errors import ProviderDenied
from .extensions import NotOffered
from .mcp_bearer import signed_in

REQUEST_HEADERS = frozenset({
    "accept", "accept-language", "content-type", "if-match", "if-none-match",
    "if-modified-since", "range", "user-agent", "mcp-session-id", "mcp-protocol-version"})
RESPONSE_DROPPED = frozenset({
    "set-cookie", "connection", "keep-alive", "transfer-encoding", "trailer", "upgrade",
    "proxy-authenticate", "proxy-connection", "alt-svc", "content-length"})
MAX_HEADERS = 64
MAX_HEADER_BYTES = 8 * 1024
MAX_LOGGED_TARGET = 2048
MAX_CITATION = 512


class RelayStopped(ProviderDenied):
    """A relayed response stopped at its byte cap or an upstream failure; the writer must not end it cleanly."""


@dataclass(frozen=True)
class ProxyRequest:
    method: str
    target: str
    headers: tuple
    body: bytes = b""
    # The host's own call for a turn that no member started. No byte of a guest's request sets it.
    unattended: bool = False


@dataclass
class ProxyResponse:
    status: int
    headers: tuple
    chunks: Iterable


def refusal_response(status, code):
    body = json.dumps({"error": code}).encode()
    return ProxyResponse(status, (("content-type", "application/json"),), (body,))


_refusal = refusal_response


REFUSED = ("connector-route-unavailable", 403)


class MCPCredential:
    """A member's pasted MCP server token, which is its own bearer token.

    It sends only a pasted key. It refuses a stored secret of another form (``mcp_bearer.signed_in``) before any
    upstream call (``NotOffered``). The ``credential`` of a connector kind can give the route proxy workers another
    credential.

    The hook contract of a credential: ``header(token)`` gives the authorization header of one request, which
    ``send_route`` sends once. A credential that owns its sending instead gives ``send(match, token, request)``,
    where ``request(authorization)`` sends one request and gives its status, headers and chunks; it may send again
    at most once, and only after a 401 answer, and gives the last answer. ``send_route`` refuses any other request
    (``TransportFailed("credential-resend")``), so this limit is a property of the proxy, not of the credential. A credential may set ``unsent = True`` on a
    ``TransportFailed`` that it raises before any request of the call was sent, never after one, and give
    ``unsent_text``, the tool text of such a call. The proxy then records the call as not sent. Without both, a
    failure keeps its unknown outcome. This credential gives neither, and sends its header once."""

    def header(self, token):
        if signed_in(token):
            from .extensions import NotOffered
            raise NotOffered()
        return ("authorization", "Bearer " + bytes(token).decode("ascii"))


# ADR 0300: the guest names its turn, so a proxy with several turns in its generation knows whose
# grant applies. The name selects one of the owner's live turns; it is not authority by itself.
TURN_HEADER = "x-dezk-turn"


def _turn(values):
    named = [item[1] for item in values if isinstance(item, tuple) and len(item) == 2
             and isinstance(item[0], str) and item[0].lower() == TURN_HEADER]
    if not named:
        return {}
    try:
        if len(named) != 1 or str(UUID(named[0])) != named[0]:
            raise ValueError
    except (TypeError, ValueError):
        raise RouteRefused("malformed") from None
    return {"turn": named[0]}


def route_scope(route):
    """The scope that the authority checks: the scope that a route of an extension's table names, or None for a
    route that names none."""
    return getattr(route, "scope", None)


_scope = route_scope


def _headers(values):
    if not isinstance(values, tuple) or len(values) > MAX_HEADERS:
        raise RouteRefused("malformed")
    kept, size = [], 0
    for item in values:
        if not (isinstance(item, tuple) and len(item) == 2 and all(isinstance(part, str) for part in item)):
            raise RouteRefused("malformed")
        name, value = item[0].lower(), item[1]
        size += len(name) + len(value)
        if size > MAX_HEADER_BYTES or any(c in value for c in "\r\n\x00"):
            raise RouteRefused("malformed")
        if name in REQUEST_HEADERS:
            kept.append((name, value))
    return tuple(kept)


class RouteProxy:
    """Serve the routes of one generation's guest; see the module notes."""

    # Which check of the last request refused it, for the host's own journal. It never
    # goes on the wire: the guest and the model see the one refusal, whatever refused.
    refusal = None
    # The fixed host text of a refusal after the route checks that keeps the closed code it
    # had, such as an MCP write that could not be proposed. The journal and refusal log only.
    detail = None
    # The further fields of the grant in the authority's answer, beyond its handle and version, that a subclass of an
    # extension reads (docs/editions.md). An answer with other fields is refused.
    GRANT_FIELDS = frozenset()

    def __init__(self, *, owner, generation, table, enabled, authority, custody, credentials,
                 upstreams, quota, call_log, revoked=None, clock=time.time, mcp=None, mcp_writes=None,
                 dispatch=None):
        # ADR 0263: a host call has no computer, so it names its dispatch, with generation 0.
        if (not isinstance(owner, dict) or set(owner) != {"tenant", "subject", "workspace"}
                or type(generation) is not int or generation < (0 if dispatch is not None else 1)
                or dispatch is not None and generation != 0):
            raise ProviderDenied("Invalid route proxy owner.")
        if not all(callable(f) for f in (enabled, authority, custody, upstreams, clock)) or not isinstance(credentials, dict):
            raise ProviderDenied("Route proxy dependency unavailable.")
        self.owner, self.generation, self.table = dict(owner), generation, table
        self.bound = {} if dispatch is None else {"dispatch": dispatch}
        self.enabled, self.authority, self.custody = enabled, authority, custody
        self.credentials, self.upstreams = credentials, upstreams
        self.quota, self.call_log, self.revoked, self.clock = quota, call_log, revoked, clock
        self.mcp, self.mcp_writes = mcp, mcp_writes

    def handle(self, request):
        self.refusal = self.detail = None
        try:
            if not isinstance(request, ProxyRequest):
                raise RouteRefused("malformed")
            headers = _headers(request.headers)
            unattended = request.unattended is True
            named = self.bound or _turn(request.headers)
            request, fields, answer = self._before_route(request, named)
            if answer is not None:
                return answer
            match = self.table.match(request.method, request.target,
                                     enabled=frozenset(self.enabled(dict(self.owner))))
            admitted = finish = None
            if match.route.effect_class == "read" and match.provider.key == "mcp":
                if self.mcp is None:
                    raise RouteRefused("unknown-provider")
                admitted = self.mcp.admit(dict(self.owner), match.values["label"], request.body,
                                          from_host="dispatch" in self.bound)
                call = _Call(admitted.grant, admitted.upstream, admitted.target, request.body,
                             f"mcp {match.values['label']} {admitted.operation}")
            else:
                call, finish = self._route_call(match, request)
        except ProviderDenied as exc:  # RouteRefused, and a route call that a subclass refuses.
            self.refusal = "route: " + str(exc)[:60]  # A fixed host string, as every ProviderDenied text.
            return _refusal(REFUSED[1], REFUSED[0])
        try:
            granted = self.authority(dict(self.owner), self.generation, match.provider.key, call.grant,
                                     _scope(match.route), **named, **fields)
        except ProviderDenied:
            self.refusal = "authority"
            return (self._refused(call, fields, named)
                    or self._guest_mcp_refusal(match, request.body, REFUSED[0], reason=self.refusal)
                    or _refusal(REFUSED[1], REFUSED[0]))
        grant = granted.get("grant") if isinstance(granted, dict) else None
        if (not isinstance(granted, dict) or set(granted) - {"read_only"} != {"dispatch", "grant"}
                or granted.get("read_only", True) is not True
                or (call.grant is None) != (grant is None)
                or grant is not None and (not isinstance(grant, dict)
                                          or set(grant) != {"handle", "grant_version", *self.GRANT_FIELDS})):
            self.refusal = "authority grant"
            return (self._guest_mcp_refusal(match, request.body, REFUSED[0], reason=self.refusal)
                    or _refusal(REFUSED[1], REFUSED[0]))
        if "read_only" in granted and (match.route.effect_class != "read"
                                       or admitted is not None and admitted.write is not None):
            # ADR 0260 section 6: a broker boundary. Nothing is staged, so no approval can apply.
            self.refusal = "read-only run"
            return (self._guest_mcp_refusal(match, request.body, REFUSED[0], reason=self.refusal)
                    or _refusal(REFUSED[1], REFUSED[0]))
        if finish is not None:
            return finish(headers, granted)
        if admitted is not None and admitted.write is not None:
            return self._mcp_write(match, headers, granted, call, admitted.write, request.body, unattended)
        return self._forward(match, headers, granted, self._bound(call, granted))

    # The hooks of a subclass that a connector kind gives (its ``route_proxy``). This proxy answers each one as below.
    def _before_route(self, request, named):
        """The request to match, the further fields of the authority question, and an answer to give instead of
        matching it, or None."""
        return request, {}, None

    def _refused(self, call, fields, named):
        """The answer to a request that the authority refused, or None for the closed refusal."""
        return None

    def _route_call(self, match, request):
        """The call of a request on a route other than an MCP read, and None or ``finish(headers, granted)``, the
        answer to give after the authority admitted it. This proxy refuses each such route."""
        raise RouteRefused("no-route")

    def _bound(self, call, granted):
        """The call to forward for the run and grant that the authority named."""
        return call

    def _send_approved(self, row, sent, headers, granted, call, done):
        """Send an approved MCP write once, or None when it cannot be sent now."""
        if self.mcp_writes.begin(row):
            return self._forward(sent, headers, granted, call, done=done)
        return None

    def _request_credential(self, credential, granted, call, token):
        """The credential of this one request."""
        return credential

    def _citation(self, match, target):
        """The citation of a logged read of ``target``, or None for a read that cites nothing."""
        return f"{match.provider.key}:{target[:MAX_LOGGED_TARGET]}"

    def _reply(self, match, headers, reply):
        """The reply ``(status, headers, chunks)`` to relay."""
        return reply

    def _guest_body(self, match, granted, call, event, status, chunks):
        """The chunks to relay to the guest and None, or None and a refusal to answer instead."""
        return chunks, None

    def _uncertain(self, match, status):
        """Whether a reply with ``status`` does not show if a write took effect."""
        return False

    def _expired_status(self, match):
        """The HTTP status of the refusal of a grant that the provider refused."""
        return 403

    def _unsent(self, call):
        """Whether the upstream of ``call`` sent nothing."""
        return False

    def _mcp_write(self, match, headers, granted, call, write, body, unattended=False):
        """ADR 0230: propose an MCP write tool call, or send it once when approved."""
        try:
            if self.mcp_writes is None:
                raise ProviderDenied("MCP route writes unavailable.")
            row = self.mcp_writes.propose(dict(self.owner), granted["dispatch"], granted["grant"], write,
                                          look_up=self._names(write["label"], granted["dispatch"]),
                                          unattended=unattended)
        except ProviderDenied as exc:
            self.detail = str(exc)[:80]  # A fixed host string, as every ProviderDenied text.
            return self._guest_mcp_refusal(match, body, REFUSED[0]) or _refusal(REFUSED[1], REFUSED[0])
        from .connector_proxy_mcp import CLOSED, WAITING
        state = row["state"]

        def done(outcome, status=None, code=None):
            # Only an attempted row completes, so a call that was not sent records nothing.
            self.mcp_writes.finish(row, outcome, status=status, code=code)
        # The call log records the sent call as a write.
        sent = replace(match, route=replace(match.route, effect_class="write-reversible"))
        if state == "approved":
            answer = self._send_approved(row, sent, headers, granted, call, done)
            if answer is not None:
                return answer
            # Another request began it, or the audit reservation failed.
            row = self.mcp_writes.approvals.row(row["request"])
            state = row["state"]
        if state in ("waiting", "approved"):
            text = WAITING
        elif state == "completed" and (unsent := self._unsent_text(match)) is not None and self._not_sent_row(row):
            text = unsent
        else:
            text = CLOSED.get(state, CLOSED["refused"])
        return ProxyResponse(200, (("content-type", "application/json"),), (self.mcp_writes.answer(body, text),))

    def _unsent_text(self, match):
        """The tool text of a call that the route's credential failed before sending it (its
        ``unsent_text``), or None when the credential gives none. Without it a failure keeps its unknown outcome."""
        text = getattr(self.credentials.get(match.provider.grant), "unsent_text", None)
        return text if isinstance(text, str) and text else None

    @staticmethod
    def _not_sent_row(row):
        """Whether a completed MCP write row ended before anything was sent (not 'already ran')."""
        raw = row.get("outcome") if isinstance(row, dict) else None
        if not raw:
            return False
        try:
            recorded = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            return False
        code = (recorded.get("reply") or {}).get("result", {}).get("code") if isinstance(recorded, dict) else None
        return isinstance(recorded, dict) and recorded.get("outcome") == "failed" and code == "not-sent"

    def _names(self, label, dispatch):
        """A new card's names, from Read tools of the same connector through this proxy's own Read
        path, in the write's own dispatch, with the member's grant, quota and call log. A page aid; the
        call is sent unchanged."""
        from .connector_host_mcp import read_result
        from .mcp_names import look_up

        def names(rules, arguments):
            refusal, bound = self.refusal, self.bound
            self.bound = {"dispatch": dispatch}
            try:
                return look_up(rules, arguments, lambda tool, values: read_result(self, label, tool, values))
            finally:
                self.refusal, self.bound = refusal, bound
        return names

    def _log(self, match, granted, call, audit_event, outcome, failure=None, digest=None, status=None):
        """One call-log row through the log's own `record`; the body digest rides in the arguments."""
        if self.call_log is None:
            return
        target = call.target[:MAX_LOGGED_TARGET]
        citation = self._citation(match, call.target)
        grant = granted["grant"]
        arguments = {"method": match.route.method, "target": target, "status": status, "body_sha256": digest}
        self.call_log.record(
            owner=dict(self.owner), dispatch=granted["dispatch"], provider=match.provider.key,
            operation=call.operation[:128],
            arguments=arguments,
            outcome=outcome, failure=failure, audit_event=audit_event, grant=grant["handle"] if grant else None,
            citation=citation if (outcome == "read" and status in (200, 204) and citation is not None
                                  and len(citation) <= MAX_CITATION) else None)

    def _forward(self, match, headers, granted, call, done=None):
        """Send one request; `done(outcome, status, code)` hears a write's exact outcome once."""
        done = done or (lambda outcome, status=None, code=None: None)
        event = str(uuid4())
        tenant, subject = self.owner["tenant"], self.owner["subject"]
        try:
            self.quota.reserve(tenant, match.provider.grant, subject, 1)
        except QuotaExhausted:
            self._log(match, granted, call, event, "throttled", "quota-local")
            done("failed", code="connector-quota")
            self.refusal = "quota"  # The proxy's own 429, which a host call keeps as a denial.
            return _refusal(429, "connector-quota")
        credential = None
        if call.grant is not None:
            credential = self.credentials.get(match.provider.grant)
            if credential is None:
                self._log(match, granted, call, event, "denied", "grant-unavailable")
                done("failed", code="grant-unavailable")
                self.refusal = "grant-unavailable"
                return (self._guest_mcp_refusal(match, call.body, REFUSED[0], reason=self.refusal)
                        or _refusal(REFUSED[1], REFUSED[0]))
        token = None
        try:
            upstream = call.upstream or self.upstreams(match.provider, dict(self.owner))
            if credential is not None:
                token = self._token(granted, call.grant)
                credential = self._request_credential(credential, granted, call, token)
        except ProviderDenied:
            self._log(match, granted, call, event, "denied", "grant-unavailable")
            done("failed", code="grant-unavailable")
            self.refusal = "grant-unavailable"
            return (self._guest_mcp_refusal(match, call.body, REFUSED[0], reason=self.refusal)
                    or _refusal(REFUSED[1], REFUSED[0]))
        try:
            status, answer, chunks = self._reply(
                match, headers, self._send(match, call, headers, upstream, credential, token))
        except GrantRevoked:
            if self.revoked is not None:
                self.revoked(dict(self.owner), dict(granted["grant"]))
            self._log(match, granted, call, event, "credential-expired", "grant-revoked")
            done("failed", code="credential-expired")
            self.refusal = "credential-expired"
            return (self._guest_mcp_refusal(match, call.body, "connector-credential-expired")
                    or _refusal(self._expired_status(match), "connector-credential-expired"))
        except NotOffered:
            raise
        except ProviderDenied as exc:
            self.refusal = str(exc)[:60] or "provider-denied"
            write = match.route.effect_class != "read" or (match.provider.key != "mcp" and bool(call.body))
            if getattr(exc, "unsent", False) is True or not write:
                self._log(match, granted, call, event, "denied", "provider-denied")
                done("failed", code="provider-denied")
            else:
                self._log(match, granted, call, event, "unknown", "provider-denied")
                done("unknown", code="provider-denied")
            return self._guest_mcp_refusal(match, call.body, REFUSED[0]) or _refusal(REFUSED[1], REFUSED[0])
        except TransportFailed as exc:
            label = _label(exc)
            self.detail = label
            unsent = self._unsent_text(match) if getattr(exc, "unsent", False) is True else None
            if unsent is not None:
                # The credential failed before any request reached the provider (it marks the failure).
                self._log(match, granted, call, event, "denied", label)
                done("failed", code="not-sent")
                return (self._mcp_unsent(match, call, unsent)
                        or self._guest_mcp_refusal(match, call.body, "connector-provider-unavailable", label=label)
                        or _refusal(502, "connector-provider-unavailable"))
            # A write may have reached the provider before the failure: its outcome is unknown.
            write = match.route.effect_class != "read" or (match.provider.key != "mcp" and bool(call.body))
            self._log(match, granted, call, event, "unknown" if write else "provider-failed", label)
            done("unknown", code=label)
            return (self._mcp_failure(match, call, exc)
                    or (None if label == "session" else self._guest_mcp_refusal(
                        match, call.body, "connector-provider-unavailable", label=label))
                    or _refusal(502, "connector-provider-unavailable"))
        finally:
            del token
        # A write's outcome is its provider status, recorded before the body is relayed. An MCP tool
        # call can fail with HTTP 200, so its outcome waits for the end of the reply.
        tool_call = match.provider.key == "mcp" and status < 400 and _is_tool_call(call.body)
        if not tool_call:
            done("unknown" if self._uncertain(match, status) else "confirmed" if status < 400 else "failed",
                 status=status)
        chunks, refused = self._guest_body(match, granted, call, event, status, chunks)
        if refused is not None:
            return refused
        if match.provider.key == "mcp" and status == 403 and not self.bound and _is_tool_call(call.body):
            # done("failed", status=403) already ran above because status >= 400.
            _close(chunks)
            self._log(match, granted, call, event, "provider-failed", "api-403", status=403)
            return self._guest_mcp_refusal(match, call.body, "connector-provider-unavailable", label="403")
        relay = self._relay(match, granted, call, event, status, chunks,
                            tool_reply=(answer, done) if tool_call else None)
        if match.provider.key == "mcp" and status >= 400:
            return self._mcp_refusal(status, answer, relay, call.body)
        return ProxyResponse(status, answer, relay)

    def _guest_mcp_refusal(self, match, body, code, *, reason=None, label=None):
        """Translate a closed proxy refusal on a guest MCP `tools/call` into a host-authored tool error."""
        if self.bound or match.provider.key != "mcp":
            return None
        from .connector_proxy_mcp import MCPRouteWrites, classify, proxy_refusal
        if classify(body)[1] is None:
            return None
        text = proxy_refusal(code, reason=reason, label=label)
        if text is None:
            return None
        return ProxyResponse(200, (("content-type", "application/json"),), (MCPRouteWrites.answer(body, text),))

    @staticmethod
    def _mcp_unsent(match, call, text):
        """A credential failure before an MCP tool call is sent reaches the model as a retryable tool error."""
        if match.provider.key != "mcp":
            return None
        from .connector_proxy_mcp import MCPRouteWrites, classify
        if classify(call.body)[1] is None:
            return None
        return ProxyResponse(200, (("content-type", "application/json"),),
                             (MCPRouteWrites.answer(call.body, text),))

    @staticmethod
    def _mcp_failure(match, call, failure):
        """A JSON-RPC error on an MCP route reaches the model with the server's words."""
        detail = getattr(failure, "detail", None)
        if match.provider.key != "mcp" or detail is None:
            return None
        from .connector_proxy_mcp import MCPRouteWrites, classify, rpc_refusal
        text = rpc_refusal(detail)
        if text is None or classify(call.body)[1] is None:
            return None
        return ProxyResponse(200, (("content-type", "application/json"),), (MCPRouteWrites.answer(call.body, text),))

    @staticmethod
    def _mcp_refusal(status, answer, relay, request):
        """A refused tool call reaches the model as a tool error with the server's words."""
        from .connector_proxy_mcp import MCPRouteWrites, classify, tool_refusal
        stream = any(k.lower() == "content-type" and v.lower().startswith("text/event-stream") for k, v in answer)
        if stream or classify(request)[1] is None:
            return ProxyResponse(status, answer, relay)
        try:
            body = b"".join(relay)
        except RelayStopped:
            body = b""
        text = tool_refusal(status, body)
        if text is None:
            return ProxyResponse(status, answer, (body,))
        return ProxyResponse(200, (("content-type", "application/json"),), (MCPRouteWrites.answer(request, text),))

    def _binding(self, granted, grant_class):
        return {"class": "delegated-token", "provider": grant_class,
                "owner": {"tenant": self.owner["tenant"], "subject": self.owner["subject"]},
                "grant_version": granted["grant"]["grant_version"]}

    def _token(self, granted, grant_class):
        """The delegated token custody releases for the current dispatch only."""
        encoded = self.custody({"action": "resolve", "handle": granted["grant"]["handle"],
                                "binding": self._binding(granted, grant_class),
                                "dispatch": granted["dispatch"]})
        try:
            token = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise ProviderDenied("Connector grant unavailable.") from None
        finally:
            del encoded
        if not token:
            raise ProviderDenied("Connector grant unavailable.")
        return token

    def _send(self, match, call, headers, upstream, credential, token):
        return send_route(match, call.target, headers, call.body, upstream, credential, token)

    def _relay(self, match, granted, call, event, status, chunks, tool_reply=None):
        digest, size, outcome, failure = hashlib.sha256(), 0, "unknown", "relay-interrupted"
        # An MCP tool reply streams complete sanitized SSE frames as they arrive while keeping a copy
        # for tool_failed; non-SSE replies are checked as one JSON body before yielding.
        kept = [] if tool_reply is not None else None
        sse, pending = False, b""
        if tool_reply is not None:
            from .connector_proxy_mcp import (
                is_sse_reply, neutralize_waiting, sanitize_sse_event, split_sse_events, tool_failed,
            )
            sse = is_sse_reply(tool_reply[0])
        try:
            for chunk in chunks:
                size += len(chunk)
                if size > match.route.max_response_bytes:
                    outcome, failure = "provider-failed", "oversized"
                    raise RelayStopped("Connector response exceeded its route cap.")
                if kept is not None:
                    kept.append(chunk)
                    if sse and chunk:
                        ready, pending = split_sse_events(pending + chunk)
                        for item in ready:
                            out = sanitize_sse_event(item)
                            digest.update(out)
                            if out:
                                yield out
                else:
                    digest.update(chunk)
                    yield chunk
            raw = b"".join(kept) if kept is not None else None
            if tool_reply is not None:
                if sse:
                    if pending:
                        out = sanitize_sse_event(pending)
                        digest.update(out)
                        yield out
                else:
                    out = neutralize_waiting(raw, tool_reply[0], call.body)
                    digest.update(out)
                    if out:
                        yield out
            success = "written" if match.route.effect_class != "read" else "read"
            outcome, failure = ((success, None) if status < 400
                                else ("unknown" if self._uncertain(match, status) else "provider-failed",
                                      f"api-{status}"))
            if tool_reply is not None:
                refused = tool_failed(raw, tool_reply[0], call.body)
                if refused:
                    outcome, failure = "provider-failed", "mcp-tool-error"
                elif refused is None and match.route.effect_class != "read":
                    outcome, failure = "unknown", "mcp-reply-unread"
            if self._unsent(call):
                outcome, failure = "denied", "not-sent"
        except TransportFailed as exc:
            outcome, failure = "provider-failed", _label(exc)
            raise RelayStopped("Connector response was interrupted.") from None
        except GeneratorExit:
            # The host saw only that its reader stopped first, for a client byte budget or a
            # broken guest link alike. The outcome stays unknown; no guest statement replaces it.
            failure = "reader-stopped"
            raise
        finally:
            _close(chunks)
            if tool_reply is not None:
                # A write whose reply stopped early may have run, so only the server's refusal is a failure.
                tool_reply[1]("confirmed" if outcome == "written" else "failed" if failure == "mcp-tool-error"
                              else "unknown", status=None if failure else status, code=failure)
            self._log(match, granted, call, event, outcome, failure,
                      digest.hexdigest() if outcome in ("read", "written") else None, status)


@dataclass(frozen=True)
class ProxyCall:
    """What one admitted request forwards: its grant class, upstream, target and logged operation."""
    grant: str | None
    upstream: object
    target: str
    body: bytes
    operation: str


_Call = ProxyCall


def send_route(match, target, headers, body, upstream, credential, token):
    """Send one request on a matched route. A credential with ``send`` owns the sending (``MCPCredential`` states the
    contract); any other credential's header is sent once. A 401 answer to a credential's request is a revoked
    grant. A credential's ``send`` may resend at most once, and only after a 401 answer: any other request is refused
    (``TransportFailed("credential-resend")``) and nothing more is sent. A failure after a request was attempted
    never counts as unsent, whatever the credential marked."""
    sent = []

    def request(authorization):
        if len(sent) >= 2 or sent and sent[0] != 401:
            raise TransportFailed("credential-resend")
        sent.append(None)
        status, answer, chunks = upstream.request(match.route.method, target, headers + authorization, body,
                                                  limit=match.route.max_response_bytes)
        sent[-1] = status
        return status, answer, chunks
    try:
        if credential is None:
            status, answer, chunks = request(())
        elif callable(getattr(credential, "send", None)):
            status, answer, chunks = credential.send(match, token, request)
        else:
            status, answer, chunks = request((credential.header(token),))
    except TransportFailed as exc:
        if sent:
            exc.unsent = False
        raise
    except ProviderDenied as exc:
        exc.unsent = not sent
        raise
    if status == 401 and credential is not None:
        _close(chunks)
        raise GrantRevoked("api-401")
    return status, tuple((k, v) for k, v in answer if k.lower() not in RESPONSE_DROPPED), chunks


def _is_tool_call(body):
    from .connector_proxy_mcp import classify
    return classify(body)[1] is not None


def error_label(exc):
    text = str(exc)
    return text if text and len(text) <= 32 and text.replace("-", "").isalnum() else "connection"


_label = error_label


def close_stream(chunks):
    close = getattr(chunks, "close", None)
    if callable(close):
        close()


_close = close_stream
