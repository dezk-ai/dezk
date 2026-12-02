import ipaddress
import json
import os
import socket
import subprocess
import sys
from unittest import TestCase, skipUnless

from . import network_platform_denials as denials
from .network_platform_denials import (
    IFA_ADDRESS,
    IFA_LOCAL,
    IFADDRMSG,
    NLM_F_DUMP_INTR,
    NLMSG_DONE,
    NLMSG_ERROR,
    NLMSGHDR,
    RTATTR,
    RTM_NEWADDR,
    NetworkPlatformDenialError,
    host_interface_addresses,
)

PORT_ID = 4242
NLM_F_MULTI = 0x2  # The netlink flag of a multipart answer; the reader does not need it.


def attribute(kind, value):
    length = RTATTR.size + len(value)
    padding = b"\0" * ((4 - length % 4) % 4)
    return RTATTR.pack(length, kind) + value + padding


def message(kind, body, *, seq, pid=PORT_ID, flags=NLM_F_MULTI):
    length = NLMSGHDR.size + len(body)
    padding = b"\0" * ((4 - length % 4) % 4)
    return NLMSGHDR.pack(length, kind, flags, seq, pid) + body + padding


def address(text, *, peer=None, family=None, **kwargs):
    value = ipaddress.ip_address(text)
    family = family or (
        socket.AF_INET if value.version == 4 else socket.AF_INET6)
    attributes = attribute(IFA_LOCAL, value.packed) if peer else b""
    attributes += attribute(
        IFA_ADDRESS, ipaddress.ip_address(peer or text).packed)
    return lambda seq: message(
        RTM_NEWADDR,
        IFADDRMSG.pack(family, value.max_prefixlen, 0, 0, 2) + attributes,
        seq=seq, **kwargs)


def done(*, errno=0, **kwargs):
    return lambda seq: message(
        NLMSG_DONE, errno.to_bytes(4, "little", signed=True),
        seq=seq, **kwargs)


class FakeNetlinkSocket:
    """Kernel test double that replies to the sequence in the request."""

    def __init__(self, datagrams, *, flags=0, sender=(0, 0)):
        self.datagrams = list(datagrams)
        self.flags = flags
        self.sender = sender
        self.sequence = None
        self.timeouts = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def settimeout(self, value):
        self.timeouts.append(value)

    def bind(self, address):
        if address != (0, 0):
            raise OSError("bind")

    def getsockname(self):
        return (PORT_ID, 0)

    def sendto(self, data, address):
        length, kind, flags, seq, pid = NLMSGHDR.unpack_from(data)
        if (length, kind, flags, pid, address) != (
                len(data), denials.RTM_GETADDR,
                denials.NLM_F_REQUEST | denials.NLM_F_DUMP, 0, (0, 0)):
            raise OSError("request")
        if IFADDRMSG.unpack_from(data, NLMSGHDR.size)[0] != socket.AF_UNSPEC:
            raise OSError("family")
        self.sequence = seq
        return len(data)

    def recvmsg(self, size):
        if not self.datagrams:
            raise TimeoutError
        parts = self.datagrams.pop(0)
        data = b"".join(part(self.sequence) for part in parts)
        return data[:size], [], self.flags, self.sender


def observe(*datagrams, **kwargs):
    fake = FakeNetlinkSocket(datagrams, **kwargs)
    try:
        return host_interface_addresses(socket_factory=lambda: fake)
    finally:
        assert fake.closed


class NetworkPlatformDenialTests(TestCase):


    def test_failed_malformed_or_unexpected_reply_denies(self):
        def wrong_seq(part):
            return lambda seq: part(seq + 1)

        def truncated(part):
            return lambda seq: part(seq)[:-3]

        def raw(data):
            return lambda seq: data

        error = lambda seq: message(
            NLMSG_ERROR, (-1).to_bytes(4, "little", signed=True) +
            NLMSGHDR.pack(24, 22, 0x301, seq, 0), seq=seq, flags=0)
        cases = {
            "error": ([[error]], {}),
            "done-with-error": ([[address("10.0.0.1"), done(errno=-16)]], {}),
            "missing-done": ([[address("10.0.0.1")]], {}),
            "truncated-message": ([[truncated(address("10.0.0.1"))]], {}),
            "short-header": ([[address("10.0.0.1"), raw(b"\0" * 8)]], {}),
            "wrong-sequence": ([[wrong_seq(address("10.0.0.1")), done()]],
                               {}),
            "wrong-sequence-done": ([[address("10.0.0.1"),
                                      wrong_seq(done())]], {}),
            "wrong-port": ([[address("10.0.0.1", pid=7), done()]], {}),
            "interrupted": ([[address("10.0.0.1"),
                              done(flags=NLM_F_DUMP_INTR)]], {}),
            "data-after-done": ([[done(), address("10.0.0.1")]], {}),
            "datagram-truncated": ([[address("10.0.0.1"), done()]],
                                   {"flags": socket.MSG_TRUNC}),
            "not-from-kernel": ([[address("10.0.0.1"), done()]],
                                {"sender": (99, 0)}),
            "bad-length": ([[raw(NLMSGHDR.pack(8, RTM_NEWADDR, 2, 0, 0))]],
                           {}),
            "unknown-family": ([[address("10.0.0.1", family=99), done()]],
                               {}),
            "wrong-address-length": ([[address(
                "10.0.0.1", family=socket.AF_INET6), done()]], {}),
            "unknown-type": ([[lambda seq: message(99, b"", seq=seq),
                               done()]], {}),
            "empty-datagram": ([[]], {}),
        }
        for name, (datagrams, kwargs) in cases.items():
            with self.subTest(name), self.assertRaises(
                    NetworkPlatformDenialError):
                observe(*datagrams, **kwargs)

    def test_missing_attribute_or_bad_attribute_length_denies(self):
        header = IFADDRMSG.pack(socket.AF_INET, 32, 0, 0, 2)
        bodies = (
            header,
            header + RTATTR.pack(2, IFA_LOCAL),
            header + RTATTR.pack(64, IFA_LOCAL) + b"\x0a\0\0\x01",
            header + attribute(IFA_LOCAL, b"\x0a\0\0\x01") * 2,
        )
        for body in bodies:
            with self.subTest(body=body), self.assertRaises(
                    NetworkPlatformDenialError):
                observe([lambda seq, body=body: message(
                    RTM_NEWADDR, body, seq=seq), done()])


    def test_reply_size_is_bounded(self):
        original = denials.MAX_MESSAGES
        denials.MAX_MESSAGES = 2
        try:
            with self.assertRaises(NetworkPlatformDenialError):
                observe([address("10.0.0.1"), address("10.0.0.2"),
                         address("10.0.0.3"), done()])
        finally:
            denials.MAX_MESSAGES = original


@skipUnless(sys.platform.startswith("linux")
            and hasattr(socket, "AF_NETLINK")
            and os.access("/usr/sbin/ip", os.X_OK),
            "Requires Linux netlink and /usr/sbin/ip.")
class HostNetlinkMatchesIproute2Tests(TestCase):
    def test_netlink_addresses_match_ip_address_show(self):
        output = subprocess.run(
            ["/usr/sbin/ip", "-j", "address", "show"],
            check=True, text=True, capture_output=True, timeout=5).stdout
        expected = frozenset(
            item["local"]
            for interface in json.loads(output)
            for item in interface.get("addr_info", []))
        self.assertEqual(host_interface_addresses(), expected)
