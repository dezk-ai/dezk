"""The ClientHello server-name reader sees exactly the name the client sends."""
import socket
import ssl
import struct
import threading
from unittest import TestCase

from .tls_client_hello import (ClientHelloUnobservable, MAX_CLIENT_HELLO, read_client_hello,
                               record_length, server_name)


def client_hello(hostname=None):
    """A real ClientHello from the ssl module, without any network."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = hostname is not None
    context.verify_mode = ssl.CERT_REQUIRED if hostname is not None else ssl.CERT_NONE
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = context.wrap_bio(incoming, outgoing, server_side=False, server_hostname=hostname)
    try:
        tls.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return outgoing.read()


class ServerNameTests(TestCase):

    def test_no_name_several_names_or_ech_is_unobservable(self):
        with self.assertRaises(ClientHelloUnobservable):
            server_name(client_hello(None))
        data = bytearray(client_hello("one.example"))
        # Splice a second server_name extension in: two names is not one.
        ext = struct.pack("!H", 0) + _server_name_extension(b"two.example")
        data = _append_extension(data, ext)
        with self.assertRaises(ClientHelloUnobservable):
            server_name(bytes(data))
        data = _append_extension(bytearray(client_hello("one.example")), struct.pack("!HH", 0xFE0D, 4) + b"\x00\x00\x00\x00")
        with self.assertRaises(ClientHelloUnobservable):
            server_name(bytes(data))
        # Review: the name is the client's own, lower-cased; a trailing dot, a NUL, a non-ASCII byte
        # or a hello split over two records cannot pass for a mapped name.
        self.assertEqual(server_name(client_hello("One.Example")), "one.example")
        for name in (b"one.example.", b"one.example\x00.evil", b"\xc3\xa9.example", b"one_x.example"):
            with self.subTest(name=name), self.assertRaises(ClientHelloUnobservable):
                server_name(bytes(_append_extension(client_hello(None), struct.pack("!H", 0) + _server_name_extension(name))))
        whole = client_hello("one.example")
        body = whole[5:]
        split = (whole[:3] + struct.pack("!H", 40) + body[:40]
                 + whole[:3] + struct.pack("!H", len(body) - 40) + body[40:])
        with self.assertRaises(ClientHelloUnobservable):
            server_name(split)

    def test_non_handshake_truncated_and_oversized_records_are_unobservable(self):
        data = client_hello("a.example")
        for bad in (b"\x17" + data[1:], data[:-1] + b"", b"\x16\x03\x01\x00\x00", b"GET / HTTP/1.1\r\n"):
            with self.subTest(bad=bad[:6]), self.assertRaises(ClientHelloUnobservable):
                server_name(bad)
        self.assertIsNone(record_length(b"\x16\x03"))
        huge = b"\x16\x03\x01" + struct.pack("!H", MAX_CLIENT_HELLO)
        with self.assertRaises(ClientHelloUnobservable):
            record_length(huge)

    def test_read_client_hello_returns_the_exact_record_bytes_bounded_in_time(self):
        guest, peer = socket.socketpair()
        self.addCleanup(guest.close)
        self.addCleanup(peer.close)
        data = client_hello("b.example")
        threading.Thread(target=lambda: (peer.sendall(data[:7]), peer.sendall(data[7:])), daemon=True).start()
        clock = [100.0]
        got = read_client_hello(guest, deadline=105.0, clock=lambda: clock[0])
        self.assertEqual(got, data)
        self.assertEqual(server_name(got), "b.example")
        silent, _ = socket.socketpair()
        self.addCleanup(silent.close)
        def ticking():
            clock[0] += 3
            return clock[0]
        with self.assertRaises(ClientHelloUnobservable):
            read_client_hello(silent, deadline=104.0, clock=ticking)


def _server_name_extension(name):
    entry = b"\x00" + struct.pack("!H", len(name)) + name
    body = struct.pack("!H", len(entry)) + entry
    return struct.pack("!H", len(body)) + body


def _append_extension(data, ext):
    """Append one extension to a ClientHello, fixing every enclosing length."""
    data = bytearray(data)
    record_len = struct.unpack("!H", data[3:5])[0]
    hs_len = int.from_bytes(data[6:9], "big")
    body = data[9:5 + record_len]
    offset = 2 + 32
    offset += 1 + body[offset]
    offset += 2 + struct.unpack("!H", body[offset:offset + 2])[0]
    offset += 1 + body[offset]
    ext_len = struct.unpack("!H", body[offset:offset + 2])[0]
    body[offset:offset + 2] = struct.pack("!H", ext_len + len(ext))
    body.extend(ext)
    new = data[:5] + b"\x01" + (hs_len + len(ext)).to_bytes(3, "big") + body
    new[3:5] = struct.pack("!H", len(new) - 5)
    return new
