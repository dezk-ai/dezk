from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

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
