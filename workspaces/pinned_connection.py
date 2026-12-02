"""Pinned connections to a registered connector origin (ADR 0051, ADR 0126).

A connector transport resolves its origin's host name exactly once per
connection, refuses a loopback, link-local, metadata or private destination
unless the operator pinned exactly those addresses, and connects to a checked
address without a second lookup that a rebinding name server could answer
differently.
"""
import http.client
import ipaddress
import socket

from .connector_service import TransportFailed


def _resolved(host):
    """The addresses the registered origin resolves to, in resolver order,
    each with its socket family. Resolved exactly once per connection."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise TransportFailed("destination") from None
    return list(dict.fromkeys((info[0], info[4][0].split("%")[0]) for info in infos))


def _private_address(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return True
    # Every address that is not global, which adds the shared range 100.64.0.0/10.
    return not address.is_global


def destinations(host, pinned=frozenset(), *, allow_private=False):
    """The checked addresses a connection to the registered origin may use.
    The profile refuses an origin resolving to a loopback, link-local,
    metadata or private address — unless the operator pinned exactly those
    addresses for it (a company GitLab on the company network), in which
    case every resolved address must be a pinned one. The connection then
    goes to one of these addresses and never to a second resolution, which
    a rebinding name server could answer differently."""
    resolved = _resolved(host)
    if not resolved:
        raise TransportFailed("destination")
    addresses = {address for _family, address in resolved}
    if pinned:
        if not addresses <= pinned:
            raise TransportFailed("destination")
    elif not allow_private and any(_private_address(address) for address in addresses):
        raise TransportFailed("destination")
    return resolved


def _connect(resolved, port, timeout, source_address=None):
    """A TCP socket to the first reachable checked address, built without
    another name lookup."""
    failure = None
    for family, address in resolved:
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            if source_address is not None:
                sock.bind(source_address)
            sock.connect((address, port))
            return sock
        except OSError as exc:
            sock.close()
            failure = exc
    raise failure if failure is not None else OSError("no address")


def connection(transport, *, timeout=None, resolved=None):
    """An HTTPS connection to the checked destination of ``transport``; TLS is
    verified against the registered host name, not the address. ``resolved``
    is an answer ``destinations`` already checked for this transport."""
    if resolved is None:
        resolved = destinations(transport.host, transport.pinned, allow_private=transport.allow_private)
    wait = transport.timeout if timeout is None else timeout
    # ADR 0126: only an MCP transport to pinned private addresses is plain http.
    link = (http.client.HTTPSConnection(transport.host, transport.port, context=transport.context, timeout=wait)
            if getattr(transport, 'tls', True) else
            http.client.HTTPConnection(transport.host, transport.port, timeout=wait))
    # http.client resolves self.host again inside connect(); this hook
    # replaces that lookup with the addresses checked above.
    link._create_connection = lambda _origin, wait, source: _connect(resolved, transport.port, wait, source)
    return link
