"""The bound-stream contract between the generation gateway and the route proxy.

The per-generation egress service accepts the guest's plain HTTP connection to the
proxy hostname. It connects to the connector service's proxy socket, sends one
binding line, and then relays the guest's bytes unchanged in both directions.

Wire shape, closed:

    gateway -> proxy  {"schema": 1, "owner": {"tenant", "subject", "workspace"}, "generation": n}\n
    gateway -> proxy  the guest's HTTP/1.1 request bytes
    proxy -> gateway  one HTTP/1.1 response, `Transfer-Encoding: chunked`, `Connection: close`

Failure semantics:

- A caller whose peer uid is not the gateway identity, or an invalid binding line,
  gets the connection closed with no bytes; the gateway reports an unavailable route.
- A request the proxy cannot read (bad head, chunked request body, oversized body,
  timeout) gets the closed 400 body and the connection closes.
- One request per connection. The response is chunked, so a relay that stops at a byte
  cap or an upstream failure ends without the final zero chunk and the guest's client
  sees an incomplete response, never a shorter complete one.

The owner and generation in the binding come from the gateway's own generation
context, which the trusted node supplied; the guest never writes them. The gateway
identity check is a peer-credential check on the Unix socket, an operating-system
control; everything after it is the route proxy's broker boundary.
"""

import json
import re
import selectors
import socket
import time

from .connector_proxy import ProxyRequest
from .firecracker import ProviderDenied
from .http_request_head import RequestHeadUnobservable, read_request_head
from .unix_peer import peer_uid

SCHEMA = 1
# The proxy socket, relative to a launcher's experiment root; the connector service and
# the egress world of one launcher both derive it from here.
ROUTE_PROXY_SOCKET = "run/connector/service/proxy.sock"
BINDING_LIMIT = 1024
MAX_REQUEST_BODY = 1024 * 1024
HEADER = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
REQUEST = re.compile(rb"(GET|POST|PUT|PATCH|DELETE) (\S{1,4096}) HTTP/1\.1\Z")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
REASONS = {200: "OK", 201: "Created", 202: "Accepted", 204: "No Content", 400: "Bad Request",
           403: "Forbidden", 404: "Not Found", 429: "Too Many Requests", 502: "Bad Gateway"}


class StreamRefused(ProviderDenied):
    """The bound stream or its request cannot be served."""


def binding_line(owner, generation):
    """The gateway side: the closed binding line for one generation's connection."""
    return _checked_binding({"schema": SCHEMA, "owner": owner, "generation": generation}) + b"\n"


def _checked_binding(value):
    owner = value.get("owner") if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) != {"schema", "owner", "generation"} or value["schema"] != SCHEMA
            or not isinstance(owner, dict) or set(owner) != {"tenant", "subject", "workspace"}
            or any(not isinstance(owner[k], str) or not UUID.match(owner[k]) for k in owner)
            or type(value["generation"]) is not int or not 1 <= value["generation"] < 2 ** 63):
        raise StreamRefused("Invalid route proxy binding.")
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read_binding(connection, *, deadline, clock=time.monotonic):
    line = bytearray()
    while not line.endswith(b"\n"):
        if len(line) > BINDING_LIMIT or clock() >= deadline:
            raise StreamRefused("Invalid route proxy binding.")
        connection.settimeout(max(0.05, min(1.0, deadline - clock())))
        try:
            part = connection.recv(1)
        except (TimeoutError, OSError):
            raise StreamRefused("Invalid route proxy binding.") from None
        if not part:
            raise StreamRefused("Invalid route proxy binding.")
        line += part
    try:
        value = json.loads(bytes(line))
    except ValueError:
        raise StreamRefused("Invalid route proxy binding.") from None
    if _checked_binding(value) + b"\n" != bytes(line):
        raise StreamRefused("Invalid route proxy binding.")
    return value["owner"], value["generation"]


def read_request(connection, *, deadline, clock=time.monotonic):
    """One bounded HTTP/1.1 request from the guest stream, or StreamRefused."""
    try:
        data = read_request_head(connection, deadline=deadline, clock=clock)
    except RequestHeadUnobservable:
        raise StreamRefused("Unreadable request.") from None
    end = data.index(b"\r\n\r\n")
    lines = data[:end].split(b"\r\n")
    request = REQUEST.match(lines[0])
    if request is None:
        raise StreamRefused("Unreadable request.")
    headers, length = [], 0
    for line in lines[1:]:
        name, separator, value = line.partition(b":")
        if not separator or not HEADER.match(name):
            raise StreamRefused("Unreadable request.")
        lowered = name.lower()
        try:
            text = value.strip().decode("latin-1")
        except UnicodeError:
            raise StreamRefused("Unreadable request.") from None
        if lowered == b"transfer-encoding":
            raise StreamRefused("Unreadable request.")
        if lowered == b"content-length":
            # str.isdigit() is also true for digits such as '²', which int() refuses.
            if length or not (text.isascii() and text.isdigit()) or int(text) > MAX_REQUEST_BODY:
                raise StreamRefused("Unreadable request.")
            length = int(text)
        headers.append((name.decode("ascii"), text))
    body = bytearray(data[end + 4:])
    while len(body) < length:
        if clock() >= deadline:
            raise StreamRefused("Unreadable request.")
        connection.settimeout(max(0.05, min(1.0, deadline - clock())))
        try:
            part = connection.recv(min(65536, length - len(body)))
        except (TimeoutError, OSError):
            raise StreamRefused("Unreadable request.") from None
        if not part:
            raise StreamRefused("Unreadable request.")
        body += part
    if len(body) != length:
        raise StreamRefused("Unreadable request.")
    return ProxyRequest(request.group(1).decode(), request.group(2).decode("ascii"), tuple(headers), bytes(body))


def write_response(connection, response):
    """Write a chunked, connection-closing response; stop without the final chunk on failure."""
    head = [f"HTTP/1.1 {response.status} {REASONS.get(response.status, 'Status')}"]
    head += [f"{name}: {value}" for name, value in response.headers]
    head += ["Transfer-Encoding: chunked", "Connection: close", "", ""]
    connection.sendall("\r\n".join(head).encode("latin-1"))
    for chunk in response.chunks:
        if chunk:
            connection.sendall(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
    connection.sendall(b"0\r\n\r\n")


def _refused(connection):
    body = b'{"error": "connector-request-unreadable"}'
    connection.sendall(b"HTTP/1.1 400 Bad Request\r\ncontent-type: application/json\r\n"
                       b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)



def serve_bound_stream(connection, *, gateway_uid, proxy_for, timeout=30.0, clock=time.monotonic,
                       uid_of=peer_uid):
    """Serve one gateway connection: check the peer, read the binding, answer one request.

    `proxy_for(owner, generation)` returns the `RouteProxy` for that generation.
    The connection is always closed on return.
    """
    try:
        if uid_of(connection) != gateway_uid:
            return
        deadline = clock() + timeout
        try:
            owner, generation = read_binding(connection, deadline=deadline, clock=clock)
        except StreamRefused:
            return
        try:
            request = read_request(connection, deadline=deadline, clock=clock)
        except (StreamRefused, ValueError):  # ValueError: bytes that do not decode.
            _refused(connection)
            return
        connection.settimeout(timeout)
        write_response(connection, proxy_for(owner, generation).handle(request))
    except (OSError, ProviderDenied):
        return
    except (ValueError, RecursionError, LookupError, TypeError):
        # The guest writes these bytes. A request that a parser or renderer cannot
        # take ends this connection only; the worker's catch-all would stop every connector.
        return
    finally:
        connection.close()


RELAY_CHUNK = 64 * 1024
MAX_RELAY_SECONDS = 600


def relay_bound_stream(guest, connect, owner, generation, *, deadline_seconds=MAX_RELAY_SECONDS,
                       clock=time.monotonic):
    """The gateway side: bind one guest connection to the proxy and relay it.

    `connect()` returns a connected Unix stream socket to the connector service's
    proxy socket. The gateway writes the binding from its own generation context,
    then copies bytes both ways until both directions end or the deadline passes.
    A failed connect closes the guest connection with no bytes. Both sockets are
    closed on return; the bytes are never parsed here.
    """
    line = binding_line(owner, generation)
    try:
        proxy = connect()
    except OSError:
        guest.close()
        return
    deadline = clock() + deadline_seconds
    selector = selectors.DefaultSelector()
    try:
        proxy.sendall(line)
        peers = {guest: proxy, proxy: guest}
        for sock in peers:
            sock.setblocking(False)
            selector.register(sock, selectors.EVENT_READ)
        open_reads = set(peers)
        while open_reads and clock() < deadline:
            for key, _ in selector.select(max(0.0, min(1.0, deadline - clock()))):
                source = key.fileobj
                try:
                    data = source.recv(RELAY_CHUNK)
                except BlockingIOError:
                    continue
                except OSError:
                    return
                if not data:
                    selector.unregister(source)
                    open_reads.discard(source)
                    try:
                        peers[source].shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    continue
                target = peers[source]
                target.setblocking(True)
                target.settimeout(max(0.05, deadline - clock()))
                try:
                    target.sendall(data)
                except OSError:
                    return
                finally:
                    target.setblocking(False)
    except OSError:
        return
    finally:
        selector.close()
        proxy.close()
        guest.close()


def gateway_configuration(value):
    """The closed egress service's `connector_proxy` section: exactly one absolute socket path."""
    if (not isinstance(value, dict) or set(value) != {"socket"} or not isinstance(value["socket"], str)
            or not value["socket"].startswith("/") or len(value["socket"]) > 107 or "\x00" in value["socket"]):
        raise StreamRefused("Invalid connector proxy gateway configuration.")
    return value["socket"]


def connect_proxy(path, *, timeout=5.0):
    """A connected stream socket to the connector service's proxy socket."""
    proxy = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        proxy.settimeout(timeout)
        proxy.connect(path)
    except OSError:
        proxy.close()
        raise
    return proxy
