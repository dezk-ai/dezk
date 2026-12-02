from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import shlex
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, mock

from guest.desktop import browser_ready


class SocketFixture:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.sent = []
        self.addresses = []
        self.timeouts = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def settimeout(self, value):
        self.timeouts.append(value)

    def connect(self, value):
        self.addresses.append(value)

    def send(self, value):
        self.sent.append(value)

    sendall = send

    def recv(self, limit):
        result = self.responses.pop(0) if self.responses else b''
        if isinstance(result, Exception):
            raise result
        return result[:limit]


class BrowserLaunchReadinessTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.runtime = Path(self.directory.name)


    def test_wait_survives_long_closed_window_then_launches_once(self):
        probes, waits, launches = [], [], []

        def ready():
            probes.append(True)
            return len(probes) > 3600

        def launch(command, **kwargs):
            launches.append((command, kwargs))
            return 23

        self.assertEqual(browser_ready.run(['/synthetic/chrome', '--flag'], runtime=self.runtime,
                                          ready=ready, sleep=waits.append, launch=launch), 23)
        self.assertEqual(len(waits), 3600)
        self.assertEqual(launches, [(['/synthetic/chrome', '--flag'], {'close_fds': True})])


    @staticmethod
    def dns_response(*, flags=0x8180, answer='10.77.0.10', transaction=b'id'):
        return (transaction + struct.pack('!5H', flags, 1, 1, 0, 0)
                + browser_ready.QUESTION
                + struct.pack('!HHHIH', 0xC00C, 1, 1, 1, 4)
                + socket.inet_aton(answer))


    def test_closed_egress_remains_a_retryable_probe_failure(self):
        with mock.patch.object(browser_ready, '_dns_ready', side_effect=TimeoutError):
            self.assertFalse(browser_ready.fixture_ready())
        with mock.patch.object(browser_ready, '_dns_ready', return_value=True), \
                mock.patch.object(browser_ready, '_http_ready', side_effect=ConnectionRefusedError):
            self.assertFalse(browser_ready.fixture_ready())
