"""Fencing a generation whose guardian died with a crashed controller (ADR 0043)."""
import socket
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .browser_provider import BrowserBackend
from .firecracker import ProviderDenied


class FakeClock:
    """The fence's five-second wait for a socket to disappear, without waiting."""
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class DeadGuardianFenceTests(SimpleTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.backend = BrowserBackend.__new__(BrowserBackend)
        self.backend.root = Path(self.temp.name) / 'provider'
        self.backend.root.mkdir()
        self.backend.guardians = {}
        self.state = {'uid': 100001, 'generation': 25, 'owner': {'workspace': 'w'}}
        self.path = self.backend.guard_socket(self.state)

    def fence(self, compute=None):
        with patch('workspaces.encrypted_disks.EncryptedJailerBackend.fence', side_effect=compute), \
             patch('workspaces.browser_network.cleanup_network'), \
             patch('workspaces.browser_provider.time', FakeClock()):
            self.backend.fence(self.state)

    def test_a_socket_nobody_listens_on_is_removed_after_independent_fencing(self):
        # A socket file left by a guardian that was killed with its controller.
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.path))
        self.assertTrue(self.path.exists())
        self.fence()
        self.assertFalse(self.path.exists())

    def test_a_dead_socket_stays_when_independent_fencing_failed(self):
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.path))
        with self.assertRaisesRegex(ProviderDenied, 'cleanup failed'):
            self.fence(compute=ProviderDenied('compute'))
        self.assertTrue(self.path.exists())


    def test_egress_failure_does_not_skip_compute_or_namespace_fencing(self):
        egress = Mock()
        egress.fence.side_effect = ProviderDenied('egress')
        self.backend.hostname_egress = egress
        with patch('workspaces.encrypted_disks.EncryptedJailerBackend.fence') as compute, \
             patch('workspaces.browser_network.cleanup_network') as network:
            with self.assertRaisesRegex(ProviderDenied, 'cleanup failed') as caught:
                self.backend.fence(self.state)
        egress.fence.assert_called_once_with(self.state)
        compute.assert_called_once_with(self.state)
        network.assert_called_once_with(self.state)
        self.assertEqual(str(caught.exception.__cause__), 'egress')
