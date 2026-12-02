"""Tests for durable raw HTTPS pass-through dial ownership."""

from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import UUID

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_gateway import _dial_request
from .hostname_passthrough import HostnamePassthroughDialer


class HostnamePassthroughDialerTests(SelectedHostnameStores, TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.client, self.upstream = socket.socketpair()
        self.addCleanup(self.client.close)
        self.addCleanup(self.upstream.close)
        self.calls = []

        def connect(endpoint, timeout):
            self.calls.append((endpoint, timeout))
            return self.client

        values = iter((
            UUID("00000000-0000-4000-8000-000000000001"),
            UUID("00000000-0000-4000-8000-000000000002"),
        ))
        self.path = self.root / "dialer.sqlite3"
        self.dialer = HostnamePassthroughDialer(
            self.path,
            connection_factory=connect,
            uuid_factory=lambda: next(values),
            initialize=True,
            capacity=2,
        )
        self.addCleanup(self.dialer.close_store)
        self.request = _dial_request({
            "attempt_id": "10000000-0000-4000-8000-000000000001",
            "hostname": "example.com",
            "upstream_address": "93.184.216.34",
            "protocol": "https",
            "port": 443,
            "expires_at": 2_000_000_030,
        })

    def test_dial_commits_before_socket_is_exposed_and_close_is_exact(self):
        result = self.dialer.dial(self.request)
        self.assertEqual(result["status"], "connected")
        self.assertIs(
            self.dialer.take(self.request, result["receipt"]), self.client)
        self.assertEqual(self.calls, [(('93.184.216.34', 443), 2.0)])
        closed = self.dialer.close(self.request, result["receipt"])
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(
            self.dialer.close(self.request, result["receipt"]), closed)

    def test_restart_reports_connected_socket_as_unknown(self):
        result = self.dialer.dial(self.request)
        self.dialer.db.close()
        self.dialer.live.clear()
        self.dialer = HostnamePassthroughDialer(self.path, capacity=2)
        self.assertEqual(self.dialer.reconcile(self.request)["status"], "unknown")
        self.assertIsNotNone(result["receipt"])

    def test_failed_connect_has_a_durable_terminal_result(self):
        other_path = self.root / "failed.sqlite3"
        failed = HostnamePassthroughDialer(
            other_path,
            connection_factory=lambda endpoint, timeout: (_ for _ in ()).throw(
                OSError("denied")),
            initialize=True,
        )
        self.addCleanup(failed.close_store)
        result = failed.dial(self.request)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(failed.reconcile(self.request), result)
