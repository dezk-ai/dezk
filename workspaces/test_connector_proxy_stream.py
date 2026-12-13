"""The gateway-to-proxy bound stream of ADR 0230; application guards only."""
import gc
import os
import socket
from unittest import TestCase
from uuid import uuid4

from .connector_proxy import ProxyResponse, RelayStopped
from .connector_proxy_stream import (StreamRefused, binding_line, gateway_configuration, relay_bound_stream,
                                     serve_bound_stream)

GATEWAY_UID = 4242


class FakeProxy:
    def __init__(self, response):
        self.response, self.requests = response, []

    def handle(self, request):
        self.requests.append(request)
        return self.response


class BoundStreamTests(TestCase):

    def exchange(self, sent, *, uid=GATEWAY_UID, response=None):
        bound = []
        proxy = FakeProxy(response or ProxyResponse(200, (("content-type", "application/json"),), (b"{}",)))
        gateway, server = socket.socketpair()
        with gateway:
            gateway.sendall(sent)
            gateway.shutdown(socket.SHUT_WR)
            serve_bound_stream(server, gateway_uid=GATEWAY_UID, timeout=2.0, uid_of=lambda _: uid,
                               proxy_for=lambda owner, generation: bound.append((owner, generation)) or proxy)
            received = b""
            try:
                while part := gateway.recv(65536):
                    received += part
            except ConnectionResetError:
                pass
        return received, bound, proxy.requests

    def test_one_bound_request_is_served_and_everything_else_closes_or_refuses(self):
        owner = {"tenant": str(uuid4()), "subject": str(uuid4()), "workspace": str(uuid4())}
        line = binding_line(owner, 3)
        request = b"GET /google/gmail/v1/users/me/labels HTTP/1.1\r\nHost: connectors.internal\r\nAccept: */*\r\n\r\n"
        received, bound, requests = self.exchange(line + request)
        self.assertEqual(bound, [(owner, 3)])
        self.assertEqual((requests[0].method, requests[0].target, requests[0].body),
                         ("GET", "/google/gmail/v1/users/me/labels", b""))
        self.assertIn(("Accept", "*/*"), requests[0].headers)
        self.assertTrue(received.startswith(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"))
        self.assertIn(b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n", received)
        self.assertTrue(received.endswith(b"2\r\n{}\r\n0\r\n\r\n"))
        posted, _, requests = self.exchange(
            line + b"POST /google/gmail/v1/users/me/drafts HTTP/1.1\r\nContent-Length: 4\r\n\r\nbody")
        self.assertEqual(requests[0].body, b"body")

        def stopped():
            yield b"partial"
            raise RelayStopped("cap")
        cut, _, _ = self.exchange(line + request, response=ProxyResponse(200, (), stopped()))
        self.assertTrue(cut.endswith(b"7\r\npartial\r\n"))
        self.assertNotIn(b"0\r\n\r\n", cut)
        for sent, uid in ((line + request, GATEWAY_UID + 1), (b'{"schema":1}\n' + request, GATEWAY_UID),
                          (line.replace(b'"generation":3', b'"generation":0'), GATEWAY_UID),
                          (b" " + line + request, GATEWAY_UID), (b"", GATEWAY_UID)):
            with self.subTest(sent=sent[:40], uid=uid):
                self.assertEqual(self.exchange(sent, uid=uid)[:2], (b"", []))
        for bad in (b"GET /x HTTP/1.0\r\n\r\n", b"GET /x HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n",
                    b"POST /x HTTP/1.1\r\nContent-Length: 9999999\r\n\r\n",
                    b"POST /x HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 1\r\n\r\nx",
                    b"POST /x HTTP/1.1\r\nContent-Length: 5\r\n\r\nab", b"GET /x HTTP/1.1\r\nBad Header: 1\r\n\r\n",
                    b"POST /x HTTP/1.1\r\nContent-Length: \xb2\r\n\r\n", b"GET /\xff HTTP/1.1\r\n\r\n"):
            with self.subTest(bad=bad[:40]):
                received, _, requests = self.exchange(line + bad)
                self.assertTrue(received.startswith(b"HTTP/1.1 400 Bad Request\r\n"))
                self.assertEqual(requests, [])
        # A request that a renderer cannot take closes this connection and raises nothing.
        for error in (ValueError("nan"), RecursionError(), KeyError("x"), TypeError()):
            with self.subTest(error=error):
                def failing(*, _error=error):
                    raise _error
                    yield b""
                self.assertNotIn(b"0\r\n\r\n", self.exchange(line + request, response=ProxyResponse(200, (), failing()))[0])
        for owner_value, generation in (({**owner, "tenant": "x"}, 1), (owner, 0), ({"tenant": owner["tenant"]}, 1)):
            with self.assertRaises(StreamRefused):
                binding_line(owner_value, generation)
        # The gateway side: the binding line first, then the guest's bytes both ways.
        guest_outer, guest_inner = socket.socketpair()
        proxy_outer, proxy_inner = socket.socketpair()
        with guest_outer, proxy_outer:
            guest_outer.sendall(request)
            guest_outer.shutdown(socket.SHUT_WR)
            proxy_outer.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            proxy_outer.shutdown(socket.SHUT_WR)
            relay_bound_stream(guest_inner, lambda: proxy_inner, owner, 3, deadline_seconds=5)
            forwarded = b""
            while part := proxy_outer.recv(65536):
                forwarded += part
            answered = guest_outer.recv(65536)
        self.assertEqual(forwarded, line + request)
        self.assertEqual(answered, b"HTTP/1.1 200 OK\r\n\r\n")
        # One relay per guest request: a kept descriptor stopped the egress service at 977 calls.
        gc.disable()
        self.addCleanup(gc.enable)
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(8):
            guest_outer, guest_inner = socket.socketpair()
            proxy_outer, proxy_inner = socket.socketpair()
            with guest_outer, proxy_outer:
                guest_outer.shutdown(socket.SHUT_WR)
                proxy_outer.shutdown(socket.SHUT_WR)
                relay_bound_stream(guest_inner, lambda *, _proxy_inner=proxy_inner: _proxy_inner, owner, 3, deadline_seconds=5)
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        unreachable, _ = socket.socketpair()

        def refuse():
            raise OSError("no proxy")
        relay_bound_stream(unreachable, refuse, owner, 3)
        self.assertEqual(unreachable.fileno(), -1)
        for value in ({"socket": "/run/p.sock"},):
            self.assertEqual(gateway_configuration(value), "/run/p.sock")
        for value in ({"socket": "p.sock"}, {"socket": "/run/p.sock", "x": 1}, None, {"socket": "/" + "x" * 120}):
            with self.assertRaises(StreamRefused):
                gateway_configuration(value)
