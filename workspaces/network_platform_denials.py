"""Observe host interface addresses that tenant policy cannot delegate.

The host reads its interface addresses over an rtnetlink socket on every call.
No address is cached, so a newly assigned host address is denied at the next dial.
This is an application guard in trusted host code, not an operating-system boundary.
Any failed, malformed, truncated, or unexpected reply raises so callers refuse the dial.
"""
import ipaddress
import os
import socket
import struct
import time


class NetworkPlatformDenialError(ValueError):
    pass


NETLINK_ROUTE = 0
NLMSG_ERROR = 2
NLMSG_DONE = 3
RTM_NEWADDR = 20
RTM_GETADDR = 22
NLM_F_REQUEST = 0x1
NLM_F_DUMP_INTR = 0x10
NLM_F_DUMP = 0x300
IFA_ADDRESS = 1
IFA_LOCAL = 2

NLMSGHDR = struct.Struct("=IHHII")
IFADDRMSG = struct.Struct("=BBBBI")
RTATTR = struct.Struct("=HH")
ERRNO = struct.Struct("=i")
_ADDRESS_LENGTHS = {socket.AF_INET: 4, socket.AF_INET6: 16}

RECEIVE_BUFFER_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4 * 1024 * 1024
MAX_DATAGRAMS = 1024
MAX_MESSAGES = 65536
TIMEOUT_SECONDS = 2.0


def _align(length):
    return (length + 3) & ~3


def _netlink_route_socket():
    family = getattr(socket, "AF_NETLINK", None)
    if family is None:
        raise OSError("Netlink is unavailable on this platform.")
    return socket.socket(
        family, socket.SOCK_RAW | socket.SOCK_CLOEXEC, NETLINK_ROUTE)


def _malformed():
    return NetworkPlatformDenialError(
        "Host interface observation reply is malformed.")


def _over_bound():
    return NetworkPlatformDenialError(
        "Host interface observation exceeds its bound.")


def _address_from(body):
    if len(body) < IFADDRMSG.size:
        raise _malformed()
    expected = _ADDRESS_LENGTHS.get(IFADDRMSG.unpack_from(body)[0])
    if expected is None:
        raise _malformed()
    attributes = {}
    offset = _align(IFADDRMSG.size)
    while offset < len(body):
        if len(body) - offset < RTATTR.size:
            raise _malformed()
        length, kind = RTATTR.unpack_from(body, offset)
        if length < RTATTR.size or length > len(body) - offset:
            raise _malformed()
        if kind in (IFA_ADDRESS, IFA_LOCAL):
            if kind in attributes:
                raise _malformed()
            attributes[kind] = body[offset + RTATTR.size:offset + length]
        offset += _align(length)
    # iproute2 reports IFA_LOCAL as "local" and falls back to IFA_ADDRESS.
    raw = attributes.get(IFA_LOCAL, attributes.get(IFA_ADDRESS))
    if raw is None or len(raw) != expected:
        raise _malformed()
    return str(ipaddress.ip_address(raw))


def _parse_datagram(data, *, sequence, port_id, addresses, budget):
    """Parse one datagram and return whether it ends the dump."""
    offset = 0
    while offset < len(data):
        budget[0] -= 1
        if budget[0] < 0:
            raise _over_bound()
        if len(data) - offset < NLMSGHDR.size:
            raise _malformed()
        length, kind, flags, seq, pid = NLMSGHDR.unpack_from(data, offset)
        if length < NLMSGHDR.size or length > len(data) - offset:
            raise _malformed()
        if seq != sequence or pid != port_id:
            raise _malformed()
        if flags & NLM_F_DUMP_INTR:
            raise _malformed()
        body = data[offset + NLMSGHDR.size:offset + length]
        offset = min(len(data), offset + _align(length))
        if kind == NLMSG_DONE:
            if len(body) < ERRNO.size or ERRNO.unpack_from(body)[0] != 0:
                raise _malformed()
            if offset != len(data):
                raise _malformed()
            return True
        if kind != RTM_NEWADDR:
            # NLMSG_ERROR, overrun, no-op, and unknown types all deny.
            raise _malformed()
        addresses.add(_address_from(body))
    return False


def host_interface_addresses(*, socket_factory=_netlink_route_socket):
    """Return exact addresses assigned to the current host network namespace."""
    try:
        deadline = time.monotonic() + TIMEOUT_SECONDS
        sequence = int.from_bytes(os.urandom(4), "little") or 1
        request = NLMSGHDR.pack(
            NLMSGHDR.size + IFADDRMSG.size,
            RTM_GETADDR,
            NLM_F_REQUEST | NLM_F_DUMP,
            sequence,
            0,
        ) + IFADDRMSG.pack(socket.AF_UNSPEC, 0, 0, 0, 0)
        with socket_factory() as channel:
            channel.settimeout(TIMEOUT_SECONDS)
            channel.bind((0, 0))
            port_id = channel.getsockname()[0]
            if not isinstance(port_id, int) or port_id <= 0:
                raise _malformed()
            if channel.sendto(request, (0, 0)) != len(request):
                raise _malformed()
            addresses = set()
            budget = [MAX_MESSAGES]
            received = 0
            for _ in range(MAX_DATAGRAMS):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                channel.settimeout(remaining)
                data, _, message_flags, sender = channel.recvmsg(
                    RECEIVE_BUFFER_BYTES)
                if message_flags & socket.MSG_TRUNC:
                    raise _malformed()
                if not data or tuple(sender) != (0, 0):
                    raise _malformed()
                received += len(data)
                if received > MAX_REPLY_BYTES:
                    raise _over_bound()
                if _parse_datagram(
                        data, sequence=sequence, port_id=port_id,
                        addresses=addresses, budget=budget):
                    return frozenset(addresses)
            raise _over_bound()
    except NetworkPlatformDenialError:
        raise
    except (OSError, ValueError, TypeError, struct.error) as exc:
        raise NetworkPlatformDenialError(
            "Host interface addresses are unavailable.") from exc
