"""The plain http request head check is an application guard on a guest-controlled header."""
import socket
import threading
from unittest import TestCase

from .http_request_head import MAX_REQUEST_HEAD, RequestHeadUnobservable, host_name, read_request_head


class RequestHeadTests(TestCase):
    def test_one_host_header_names_the_route(self):
        for head, host in ((b'GET / HTTP/1.1\r\nHost: Example.COM\r\n\r\n', 'example.com'),
                           (b'GET //b.com/x HTTP/1.1\r\nHost: a.com\r\n\r\n', 'a.com'),
                           (b'OPTIONS * HTTP/1.1\r\nHost: a.com\r\n\r\n', 'a.com'),
                           (b'POST /a?b HTTP/1.0\r\nhost: example.com:80\r\nX: y\r\n\r\nbody', 'example.com')):
            self.assertEqual(host_name(head), host)
        for head in (b'GET / HTTP/1.1\r\n\r\n', b'GET / HTTP/1.1\r\nHost: a.com\r\nHost: b.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nHost: a.com:8080\r\n\r\n', b'GET / HTTP/2\r\nHost: a.com\r\n\r\n',
                     b'\x16\x03\x01', b'GET / HTTP/1.1\r\nHost : a.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nHost: \xc3\xa9.com\r\n\r\n', b'GET / HTTP/1.1\r\nHost: a.com\r\n',
                     # Review: a server uses the request target's own authority over Host (RFC 9112
                     # 3.2.2), and a lenient one splits a header at a bare LF or CR.
                     b'GET http://b.com/ HTTP/1.1\r\nHost: a.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nX: y\nHost: b.com\r\nHost: a.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nX: y\rHost: b.com\r\nHost: a.com\r\n\r\n'):
            with self.subTest(head=head), self.assertRaises(RequestHeadUnobservable):
                host_name(head)

    def test_the_head_is_bounded_in_bytes_and_time(self):
        guest, peer = socket.socketpair()
        with guest, peer:
            threading.Thread(target=lambda: guest.sendall(b'GET / HTTP/1.1\r\nX: ' + b'a' * MAX_REQUEST_HEAD),
                             daemon=True).start()
            with self.assertRaises(RequestHeadUnobservable):
                read_request_head(peer, deadline=float('inf'), clock=lambda: 0)
        guest, peer = socket.socketpair()
        with guest, peer:
            with self.assertRaises(RequestHeadUnobservable):
                read_request_head(peer, deadline=1, clock=iter((0, 2, 2, 2)).__next__)
