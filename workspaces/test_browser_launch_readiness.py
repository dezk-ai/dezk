from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from guest.desktop import browser_ready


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

    def test_closed_egress_remains_a_retryable_probe_failure(self):
        with mock.patch.object(browser_ready, '_dns_ready', side_effect=TimeoutError):
            self.assertFalse(browser_ready.fixture_ready())
        with mock.patch.object(browser_ready, '_dns_ready', return_value=True), \
                mock.patch.object(browser_ready, '_http_ready', side_effect=ConnectionRefusedError):
            self.assertFalse(browser_ready.fixture_ready())
