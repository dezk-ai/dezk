"""Read the server name a TLS client names, before any byte reaches an upstream.

The host gateway relays TLS between a guest and one mapped hostname without
terminating it. A guest may connect to the address an allowed hostname
resolved to and name a different host in its handshake; on a shared CDN
address that reaches a site the policy never allowed (ADR 0026). The
ClientHello is the one plaintext record the gateway sees, and its
server_name extension is the client's own statement of which host it wants.
This parser reads exactly that and nothing else: no key material, no
session, no cipher choice.

A record that is not a ClientHello, carries no server name, names several,
carries an encrypted client hello, or does not fit the bound is
unobservable, and the caller treats unobservable as denied.
"""
import struct

RECORD_HEADER = 5
MAX_CLIENT_HELLO = 16 * 1024 + RECORD_HEADER
HANDSHAKE = 0x16
CLIENT_HELLO = 0x01
SERVER_NAME = 0x0000
ENCRYPTED_CLIENT_HELLO = 0xFE0D
HOST_NAME = 0x00


class ClientHelloUnobservable(ValueError):
    """The bytes are not a ClientHello whose server name can be read."""


def record_length(data):
    """Bytes the first TLS record spans, or None while the header is incomplete."""
    if len(data) < RECORD_HEADER:
        return None
    kind, major, minor, length = data[0], data[1], data[2], struct.unpack("!H", data[3:5])[0]
    if kind != HANDSHAKE or major != 3 or minor > 4 or length == 0 or length > MAX_CLIENT_HELLO - RECORD_HEADER:
        raise ClientHelloUnobservable("Not a TLS handshake record.")
    return RECORD_HEADER + length


def server_name(data):
    """The single host_name the ClientHello names, lowercased, or a denial."""
    name = optional_server_name(data)
    if name is None:
        raise ClientHelloUnobservable("ClientHello names no single server.")
    return name


def optional_server_name(data):
    """The single host_name the ClientHello names, or None when it names none.

    A direct-address connection may name no server; one that names several,
    hides its name in an encrypted client hello, or is malformed is still
    unobservable."""
    total = record_length(data)
    if total is None or len(data) < total:
        raise ClientHelloUnobservable("Incomplete ClientHello.")
    body = memoryview(data)[RECORD_HEADER:total]
    try:
        return _parse(body)
    except (IndexError, struct.error) as exc:
        raise ClientHelloUnobservable("Malformed ClientHello.") from exc


def _parse(body):
    if body[0] != CLIENT_HELLO:
        raise ClientHelloUnobservable("Not a ClientHello.")
    length = int.from_bytes(bytes(body[1:4]), "big")
    if 4 + length != len(body):
        raise ClientHelloUnobservable("ClientHello length conflicts with its record.")
    offset = 4 + 2 + 32                      # client_version, random
    session_id = body[offset]
    offset += 1 + session_id
    ciphers = struct.unpack("!H", bytes(body[offset:offset + 2]))[0]
    offset += 2 + ciphers
    compressions = body[offset]
    offset += 1 + compressions
    if offset == len(body):
        return None
    extensions = struct.unpack("!H", bytes(body[offset:offset + 2]))[0]
    offset += 2
    end = offset + extensions
    if end != len(body):
        raise ClientHelloUnobservable("ClientHello extensions length conflicts.")
    names = []
    while offset < end:
        kind, size = struct.unpack("!HH", bytes(body[offset:offset + 4]))
        offset += 4
        value = bytes(body[offset:offset + size])
        if len(value) != size:
            raise ClientHelloUnobservable("ClientHello extension is truncated.")
        offset += size
        if kind == ENCRYPTED_CLIENT_HELLO:
            raise ClientHelloUnobservable("Encrypted client hello is unobservable.")
        if kind == SERVER_NAME:
            names.extend(_server_names(value))
    if not names:
        return None
    if len(names) != 1:
        raise ClientHelloUnobservable("ClientHello names no single server.")
    name = names[0]
    if (not name or len(name) > 253 or name.endswith(".") or not name.isascii()
            or any(not part or len(part) > 63 for part in name.split("."))
            or any(not (c.isalnum() or c in "-.") for c in name)):
        raise ClientHelloUnobservable("ClientHello server name is invalid.")
    return name


def _server_names(value):
    if len(value) < 2:
        raise ClientHelloUnobservable("ClientHello server name list is truncated.")
    size = struct.unpack("!H", value[:2])[0]
    if 2 + size != len(value):
        raise ClientHelloUnobservable("ClientHello server name list conflicts.")
    offset, names = 2, []
    while offset < len(value):
        kind = value[offset]
        length = struct.unpack("!H", value[offset + 1:offset + 3])[0]
        entry = value[offset + 3:offset + 3 + length]
        if len(entry) != length:
            raise ClientHelloUnobservable("ClientHello server name is truncated.")
        offset += 3 + length
        if kind == HOST_NAME:
            names.append(entry.decode("ascii", errors="strict").lower() if entry.isascii() else "\x00")
    return names


def read_client_hello(connection, *, deadline, clock):
    """The first TLS record from a guest, bounded in bytes and time; the bytes are
    returned so the relay can send them on unchanged once the name is admitted."""
    data = bytearray()
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise ClientHelloUnobservable("ClientHello did not arrive in time.")
        needed = record_length(bytes(data))
        if needed is not None and len(data) >= needed:
            return bytes(data)
        connection.settimeout(min(remaining, 1.0))
        want = (needed - len(data)) if needed is not None else (RECORD_HEADER - len(data))
        try:
            chunk = connection.recv(want)
        except TimeoutError:
            continue
        except OSError as exc:
            raise ClientHelloUnobservable("ClientHello could not be read.") from exc
        if not chunk:
            raise ClientHelloUnobservable("Connection closed before a ClientHello.")
        data.extend(chunk)
        if len(data) > MAX_CLIENT_HELLO:
            raise ClientHelloUnobservable("ClientHello exceeds the bound.")
