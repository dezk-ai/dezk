"""Bounded reads of an http request: the head a guest sends first, and a body.

The pass-through gateway reads it to compare the `Host` header with the mapped
hostname, as it compares a TLS server name for https (ADR 0134 second slice). The
bytes are returned and forwarded unchanged; nothing else in the stream is parsed.
This is an application guard: the guest controls the header, and a mismatch is refused.

`read_body` reads a body at an aiohttp edge. One `StreamReader.read` returns only
the bytes that have arrived, so a body split across packets needs the loop.
"""

import re

MAX_REQUEST_HEAD = 8 * 1024
REQUEST_LINE = re.compile(rb'[A-Z]{3,10} \S{1,4096} HTTP/1\.[01]\r\n')


class RequestHeadUnobservable(ValueError):
    """No complete, bounded, well-formed request head arrived."""


async def read_body(content, limit):
    """The whole body, or `limit + 1` bytes of it when it is longer than `limit`."""
    raw = bytearray()
    while len(raw) <= limit and (part := await content.read(limit + 1 - len(raw))):
        raw.extend(part)
    return bytes(raw)


def read_request_head(connection, *, deadline, clock):
    data = bytearray()
    while b'\r\n\r\n' not in data:
        remaining = deadline - clock()
        if remaining <= 0:
            raise RequestHeadUnobservable('Request head did not arrive in time.')
        connection.settimeout(min(remaining, 1.0))
        try:
            chunk = connection.recv(MAX_REQUEST_HEAD + 1 - len(data))
        except TimeoutError:
            continue
        except OSError as exc:
            raise RequestHeadUnobservable('Request head could not be read.') from exc
        if not chunk:
            raise RequestHeadUnobservable('Connection closed before a request head.')
        data.extend(chunk)
        if len(data) > MAX_REQUEST_HEAD and b'\r\n\r\n' not in data[:MAX_REQUEST_HEAD]:
            raise RequestHeadUnobservable('Request head exceeds the bound.')
    return bytes(data)


def host_name(head):
    """The single `Host` header's name, lower-case, with an optional `:80`; else refused.

    The request target must be a path (or `*`), and the head must use CRLF only."""
    end = head.find(b'\r\n\r\n')
    if end < 0 or not REQUEST_LINE.match(head):
        raise RequestHeadUnobservable('Malformed request line.')
    # A server takes the authority of an absolute request target over Host (RFC 9112 3.2.2), so only
    # origin form (a path) and the asterisk form are checked by Host. A lenient server also ends a
    # header line at a bare LF or CR, which would hide a second Host from this reading.
    target = head.split(b' ', 2)[1]
    if not (target.startswith(b'/') or target == b'*'):
        raise RequestHeadUnobservable('Request target names its own authority.')
    if b'\r' in head[:end].replace(b'\r\n', b'') or b'\n' in head[:end].replace(b'\r\n', b''):
        raise RequestHeadUnobservable('Request head has a bare line break.')
    hosts = []
    for line in head[:end].split(b'\r\n')[1:]:
        name, separator, value = line.partition(b':')
        if not separator or name != name.strip() or not name:
            raise RequestHeadUnobservable('Malformed header.')
        if name.lower() == b'host':
            hosts.append(value.strip())
    if len(hosts) != 1:
        raise RequestHeadUnobservable('Exactly one Host header is required.')
    try:
        host = hosts[0].decode('ascii').lower()
    except UnicodeError as exc:
        raise RequestHeadUnobservable('Host header is not ASCII.') from exc
    if host.endswith(':80'):
        host = host[:-3]
    if not host or ':' in host or '/' in host or host.endswith('.'):
        raise RequestHeadUnobservable('Host header names another port or is malformed.')
    return host
