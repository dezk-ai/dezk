"""ADR 0263: one remote MCP tool call from the host, with no computer.

The call goes through `RouteProxy.handle`, the path a guest's MCP client uses, so the offered
list, the write approval, quota, custody and the call log stay in one place. The connector
service runs this; the worker holds no credential. These are application guards.
"""
import json
import queue
import threading

from guest.hermes.protocol import MCP_APPROVAL_WAITING

from .connector_proxy import ProxyRequest
from .errors import ProviderDenied
from .mcp_transport import CLIENT_INFO, PROTOCOL_REVISIONS

RESULT_LIMIT = 16 * 1024


def _body(response):
    return b"".join(response.chunks)


def _message(response):
    """The JSON-RPC message of a reply, which is JSON or one event of an event stream."""
    raw = _body(response).decode("utf-8", "replace")
    kind = dict((name.lower(), value) for name, value in response.headers).get("content-type", "")
    if kind.startswith("text/event-stream"):
        for event in raw.split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
            if data:
                raw = data
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise _named(ProviderDenied("Invalid MCP reply."), 'connector-server-error')
    return value


def _named(denied, code):
    """A denial with its closed code; the journal keeps its host text."""
    from .denials import diagnostic
    denied.diagnostic = diagnostic(code)
    return denied


def _refused(proxy, step, status):
    """Which check refused a host MCP step: the route proxy's own checks, or the MCP server."""
    reason = getattr(proxy, "refusal", None)
    if reason:
        return _named(ProviderDenied(f"Connector route refused the MCP {step} ({reason})."), 'connector-call-refused')
    detail = getattr(proxy, "detail", None)
    if detail:
        # The route refused after its checks and kept the code; the host text names why.
        return _named(ProviderDenied(f"MCP route answered the {step} with HTTP {int(status)}: {detail}"),
                      'connector-server-error')
    return _named(ProviderDenied(f"MCP server answered the {step} with HTTP {int(status)}."), 'connector-server-error')


class ServerAnswered(ProviderDenied):
    """The MCP server itself answered a host step with HTTP 429 or 5xx. A tool call returns
    ``result`` to the model, which can wait, try again or tell the member; another caller sees a denial."""

    def __init__(self, step, status, label):
        super().__init__(f"MCP server answered the {step} with HTTP {int(status)}.")
        _named(self, 'connector-server-error')
        if status == 429:
            outcome = "HTTP 429 (too many requests). Nothing was done."
        elif step == "session":
            outcome = f"HTTP {int(status)}. Nothing was done."
        else:
            outcome = f"HTTP {int(status)}. The call may have taken effect; check before you try again."
        self.result = (f"The {label} MCP server answered {outcome} "
                       "Wait a minute and try once more, or tell the member.")


def _failed(proxy, label, step, status):
    """The denial of a host step that did not answer HTTP 200. Only the server's own 429 or 5xx is a
    ServerAnswered; a refusal of the route proxy's checks, quota included, stays a plain denial."""
    if (status == 429 or status >= 500) and not getattr(proxy, "refusal", None) and not getattr(proxy, "detail", None):
        return ServerAnswered(step, status, label)
    return _refused(proxy, step, status)


def _post(proxy, label, session, message, revision=None, unattended=False):
    headers = (("content-type", "application/json"), ("accept", "application/json, text/event-stream"),
               *((("mcp-protocol-version", revision),) if revision else ()),
               *((("mcp-session-id", session),) if session else ()))
    return proxy.handle(ProxyRequest("POST", f"/mcp/{label}", headers, json.dumps(message).encode(), unattended))


def bounded(text):
    """The head and tail of a long result, with a note, as ADR 0259 does for a page. The bound is in
    bytes, as the record's is: a long result in another script or with emoji ended the turn."""
    raw = text.encode("utf-8")
    if len(raw) <= RESULT_LIMIT:
        return text
    note = f"\n\n[{len(raw) - RESULT_LIMIT} bytes left out of the middle of this result.]\n\n"
    side = (RESULT_LIMIT - len(note.encode("utf-8"))) // 2
    return raw[:side].decode("utf-8", "ignore") + note + raw[-side:].decode("utf-8", "ignore")


# The lengths that long strings of a JSON result are cut to, longest first, so a long list
# keeps every item before the head-and-tail cut of `bounded` leaves out its middle.
STRING_CUTS = (2000, 800, 300, 120, 40)


def _pruned(value):
    """A JSON value without the empty fields of its objects."""
    if isinstance(value, dict):
        kept = {key: _pruned(item) for key, item in value.items()}
        return {key: item for key, item in kept.items() if item not in (None, '', [], {})}
    if isinstance(value, list):
        return [_pruned(item) for item in value]
    return value


def _cut(value, limit):
    """A JSON value whose strings are at most ``limit`` characters, with a mark where one was cut."""
    if isinstance(value, dict):
        return {key: _cut(item, limit) for key, item in value.items()}
    if isinstance(value, list):
        return [_cut(item, limit) for item in value]
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + '…'
    return value


def result_text(result):
    """What the model reads of one MCP tool result: the text of its text blocks, or the
    result as JSON when it has other blocks, no text or a shape that is not the protocol's."""
    content = result.get('content') if isinstance(result, dict) else None
    if (isinstance(content, list) and content
            and all(isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str)
                    for block in content)):
        text = '\n'.join(block['text'] for block in content)
        return ('The MCP tool reported an error: ' + text) if result.get('isError') is True else text
    return json.dumps(result, ensure_ascii=False)


def _plain(item):
    """An object without its nested objects and lists of objects. GitLab issues keep
    their title, state, dates and labels, but not author, assignees, links or time stats."""
    if not isinstance(item, dict):
        return item
    return {key: value for key, value in item.items()
            if not isinstance(value, dict)
            and not (isinstance(value, list) and any(isinstance(part, (dict, list)) for part in value))}


def _items(value):
    """The list of a JSON result and how to put a changed list back: the result itself, or the
    longest list of an object such as {"items": [...], "total": 164}."""
    if isinstance(value, list):
        return value, lambda items: items
    if isinstance(value, dict):
        lists = [key for key, item in value.items() if isinstance(item, list)]
        if lists:
            key = max(lists, key=lambda name: len(value[name]))
            return value[key], lambda items: {**value, key: items}
    return None, None


def _encoded(note, value):
    return note + json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def fitted(text):
    """A result within RESULT_LIMIT that keeps every item of a JSON list where it can.
    A JSON text drops its empty fields, then cuts its long strings, shorter each step. An internal issue:
    a list that still does not fit drops the nested objects of its items, and then keeps the first
    whole items that fit with a count, never a cut in its middle. Other text keeps its head and
    tail (`bounded`)."""
    if len(text.encode('utf-8')) <= RESULT_LIMIT:
        return text
    try:
        value = _pruned(json.loads(text))
    except ValueError:
        return bounded(text)
    compact = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if len(compact.encode('utf-8')) <= RESULT_LIMIT:
        return compact
    for limit in STRING_CUTS:
        note = (f'[This result was long: text values longer than {limit} characters were cut and end in "…". '
                'Ask for one item to read it whole.]\n')
        cut = _encoded(note, _cut(value, limit))
        if len(cut.encode('utf-8')) <= RESULT_LIMIT:
            return cut
    limit = STRING_CUTS[-2]
    items, rebuilt = _items(_cut(value, limit))
    if not items:
        return bounded(compact)
    plain = [_plain(item) for item in items]
    note = (f'[This result was long: text values longer than {limit} characters were cut and end in "…", '
            'and nested fields of each item were left out. Ask for one item to read it whole.]\n')
    cut = _encoded(note, rebuilt(plain))
    if len(cut.encode('utf-8')) <= RESULT_LIMIT:
        return cut

    def first(shown):
        return _encoded(f'[This result was long: it shows the first {shown} of its {len(plain)} items, text values '
                        f'longer than {limit} characters were cut and end in "…", and nested fields of each item '
                        'were left out. Ask for fewer items at a time to read the others.]\n', rebuilt(plain[:shown]))
    low, high = 0, len(plain) - 1
    while low < high:
        middle = (low + high + 1) // 2
        if len(first(middle).encode('utf-8')) <= RESULT_LIMIT:
            low = middle
        else:
            high = middle - 1
    return first(low) if low else bounded(compact)


def _open(proxy, label):
    """One MCP session: its id, which a server may not give, and its protocol revision."""
    opened = _post(proxy, label, None, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL_REVISIONS[0], "capabilities": {}, "clientInfo": dict(CLIENT_INFO)}})
    if opened.status != 200:
        _body(opened)
        raise _failed(proxy, label, "session", opened.status)
    session = dict((name.lower(), value) for name, value in opened.headers).get("mcp-session-id")
    result = _message(opened).get("result")
    revision = result.get("protocolVersion") if isinstance(result, dict) else None
    if revision not in PROTOCOL_REVISIONS:
        revision = PROTOCOL_REVISIONS[0]
    _body(_post(proxy, label, session, {"jsonrpc": "2.0", "method": "notifications/initialized"}, revision))
    return session, revision


def _usable_opened(opened):
    return (isinstance(opened, (tuple, list)) and len(opened) == 2
            and (opened[0] is None or isinstance(opened[0], str))
            and isinstance(opened[1], str) and bool(opened[1]))


def call_tool(proxy, label, tool, arguments, opened=None, unattended=False):
    """Call one tool and return its result text, whether a write still waits for the member,
    and the session, which a repeat of a waiting call reuses. A refusal raises; the server's own
    HTTP 429 or 5xx is a result."""
    reused = _usable_opened(opened)
    current = (opened[0], opened[1]) if reused else (None, None)
    try:
        if reused:
            session, revision = current
        else:
            session, revision = _open(proxy, label)
            current = (session, revision)
        reply = _post(proxy, label, session, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                              "params": {"name": tool, "arguments": arguments}}, revision, unattended)
        if (reused and session is not None and reply.status == 404
                and not getattr(proxy, "refusal", None) and not getattr(proxy, "detail", None)):
            _body(reply)
            current = (None, None)
            session, revision = _open(proxy, label)
            current = (session, revision)
            reply = _post(proxy, label, session, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                                  "params": {"name": tool, "arguments": arguments}}, revision, unattended)
        if reply.status != 200:
            _body(reply)
            raise _failed(proxy, label, "call", reply.status)
    except ServerAnswered as answered:
        return answered.result, False, current
    message = _message(reply)
    if "result" not in message:
        from .connector_proxy_mcp import rpc_refusal
        error = message.get("error")
        detail = error.get("message") if isinstance(error, dict) else error
        text = rpc_refusal(detail) or "The MCP server refused this call."
        return json.dumps({"error": text}, ensure_ascii=False), False, (session, revision)
    content = message["result"].get("content") if isinstance(message["result"], dict) else None
    waiting = content == [{"type": "text", "text": MCP_APPROVAL_WAITING}]
    return fitted(result_text(message["result"])), waiting, (session, revision)


def read_result(proxy, label, tool, arguments):
    """One Read tool result for a card's name, through the proxy's own Read path, or None.
    A reply over the name lookup limit gives None."""
    from dataclasses import replace
    from .mcp_names import REPLY_LIMIT
    session, revision = _open(proxy, label)
    reply = _post(proxy, label, session, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                          "params": {"name": tool, "arguments": arguments}}, revision)
    body = _body(reply)
    if reply.status != 200 or len(body) > REPLY_LIMIT:
        return None
    result = _message(replace(reply, chunks=(body,))).get("result")
    return result if isinstance(result, dict) else None


class HostCalls:
    """Hand a call to a route proxy worker, which holds the bookkeeping connections."""

    WAIT_SECONDS = 110

    def __init__(self, *, max_concurrent=None):
        if max_concurrent is not None and (type(max_concurrent) is not int or max_concurrent < 1):
            raise ProviderDenied("Invalid host MCP concurrency limit.")
        self.accepted = None
        self._slots = threading.BoundedSemaphore(max_concurrent) if max_concurrent is not None else None

    def run(self, owner, dispatch, label, tool, arguments, opened=None, unattended=False):
        return self.submit(owner, dispatch, lambda proxy: call_tool(proxy, label, tool, arguments, opened, unattended))

    def submit(self, owner, dispatch, work):
        """Run ``work(proxy)`` on a route proxy worker, with this owner's and dispatch's proxy."""
        if self.accepted is None:
            raise _named(ProviderDenied("Host MCP calls are unavailable."), 'service-unavailable')
        if self._slots is not None and not self._slots.acquire(blocking=False):
            raise _named(ProviderDenied("Host MCP calls are busy."), 'service-unavailable')
        try:
            done, answer = threading.Event(), {}

            def job(proxy_for):
                try:
                    answer["result"] = work(proxy_for(owner, 0, dispatch=dispatch))
                except Exception as exc:
                    answer["error"] = exc
                finally:
                    done.set()
            try:
                self.accepted.put(job, timeout=5)
            except queue.Full:
                raise _named(ProviderDenied("Host MCP calls are busy."), 'service-unavailable') from None
            if not done.wait(self.WAIT_SECONDS):
                raise _named(ProviderDenied("Host MCP call timed out."), 'outcome-unconfirmed')
            if "error" in answer:
                raise _host_failure(answer["error"]) from answer["error"]
            return answer["result"]
        finally:
            if self._slots is not None:
                self._slots.release()


def _host_failure(error):
    """The service journal printed "Host MCP call refused." for every cause on an install.
    A refusal keeps its fixed host text and closed code; another error gives its class and raise
    site, never its message, as the service's own failure line does."""
    from .denials import relabeled
    if isinstance(error, ProviderDenied):
        return relabeled("Host MCP call refused: " + str(error)[:90], error)
    import traceback
    frames = " ".join(f"{frame.name}:{frame.lineno}" for frame in traceback.extract_tb(error.__traceback__)[-3:])
    return ProviderDenied(f"Host MCP call failed: {type(error).__name__} at {frames}"[:120])
