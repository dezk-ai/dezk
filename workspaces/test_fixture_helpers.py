"""The shared live-fixture helpers, exercised with fake backends and fake clouds.

These are test-tooling checks. They do not qualify a microVM, a network
namespace, or any cloud resource.
"""
import time
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from fixture_helpers import (  # noqa: E402
    HOST_MODEL_GATE, console_json, guest_python, paused_process, require_denial,
    shell_check,
)

from .firecracker import ProviderDenied


class Stdin:
    def __init__(self):
        self.written = b''

    def write(self, data):
        self.written += data

    def flush(self):
        pass


class ConsoleBackend:
    """A fake backend whose guest prints ``output`` when a command is issued."""

    def __init__(self, root, output=''):
        self.root = Path(root)
        (self.root / 'jail').mkdir()
        self.stdin = Stdin()
        self.processes = {'jail-1': SimpleNamespace(stdin=self.stdin)}
        self.output = output
        self.waits = []

    def jail_id(self, state):
        return 'jail-1'

    def jail(self, state):
        return self.root / 'jail' / 'root'

    def wait_console(self, state, marker, timeout=20):
        self.waits.append((marker, timeout))
        with (self.root / 'jail' / 'console.log').open('a') as console:
            console.write(self.output)


class RequireDenialTests(TestCase):

    def test_an_accepted_call_fails_with_the_callers_message(self):
        with self.assertRaisesRegex(AssertionError, '^Expected host denial[.]$'):
            require_denial(lambda: None)
        with self.assertRaisesRegex(AssertionError, '^Accepted$'):
            require_denial(lambda: None, message='Accepted')


class ShellCheckTests(TestCase):

    def test_unsplittable_or_quoting_markers_are_refused_before_the_guest_is_written(self):
        # Both earlier copies wrote these to the guest console unchecked.
        with TemporaryDirectory() as root:
            backend = ConsoleBackend(root)
            for marker in ('x', '', "ab'; reboot; '", 'a b', 'ab\ncd', 'm' * 129, None):
                with self.subTest(marker=marker), self.assertRaises(ValueError):
                    shell_check(backend, {}, 'true', marker)
            self.assertEqual(backend.stdin.written, b'')
            self.assertEqual(backend.waits, [])


class ConsoleJSONTests(TestCase):
    def test_reads_only_output_written_after_the_command(self):
        with TemporaryDirectory() as root:
            backend = ConsoleBackend(root, 'noise\nAP_TAG {"fresh": true}\nAP_TAG {"second": true}\n')
            (Path(root) / 'jail' / 'console.log').write_text('AP_TAG {"stale": true}\n')
            self.assertEqual(console_json(backend, {}, guest_python('print(1)'), 'AP_TAG'), {'fresh': True})


    def test_a_missing_observation_is_an_assertion_failure(self):
        with TemporaryDirectory() as root:
            backend = ConsoleBackend(root, 'nothing here\n')
            (Path(root) / 'jail' / 'console.log').write_text('AP_TAG {"stale": true}\n')
            with self.assertRaisesRegex(AssertionError, 'did not reach the console'):
                console_json(backend, {}, 'true', 'AP_TAG')


class PausedProcessTests(TestCase):
    @staticmethod
    def state(pid):
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]

    def test_the_process_is_stopped_for_the_block_and_continued_after_a_failure(self):
        child = subprocess.Popen(['sleep', '30'])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        with self.assertRaises(RuntimeError):
            with paused_process(child.pid):
                # SIGSTOP is asynchronous; 200 yields lost the race on a loaded
                # CI runner ('R' and 'D' != 'T', 2026-10-02). Wait up to 5 s.
                deadline = time.monotonic() + 5
                while self.state(child.pid) != 'T' and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(self.state(child.pid), 'T')
                raise RuntimeError('block failed')
        self.assertNotEqual(self.state(child.pid), 'T')
