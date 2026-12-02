"""Synthetic reliability-harness checks, not live desktop or isolation evidence."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import check_demo_reliability as harness


class SyntheticBrowser:
    def __init__(self, root, fail_action=None):
        self.directory = root / 'browser-client'
        self.directory.mkdir()
        self.fail_action = fail_action
        self.calls = []
        self.visible = False
        self.frames = 0
        self.close = Mock()

    def call(self, action, **fields):
        self.calls.append(action)
        if action == 'connect':
            self.visible = True  # Admission may succeed before display timeout.
        if action == self.fail_action:
            raise RuntimeError('Do not disclose private browser error text.')
        if action == 'release':
            self.visible = False
        if action == 'desktop_status':
            return {'frame_hidden': not self.visible, 'status': 'You have control'}
        if action == 'screenshot':
            (self.directory / (fields['name'] + '.png')).write_bytes(b'\x89PNG\r\n\x1a\nsynthetic-black-image')
        if action == 'metrics':
            self.frames += 1
            return {'receivedFrames': self.frames, 'chatStreams': 1}
        if action == 'chat_wait':
            return {'answers': ['private-answer-one', 'private-answer-two'][:fields['count']],
                    'url': 'https://example.test/#private-conversation'}
        return {}


class DemoReliabilityTests(SimpleTestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'kms').mkdir()
        (self.root / 'kms/tls.pem').write_bytes(b'synthetic-certificate')
        (self.root / 'model').mkdir()
        (self.root / 'runtime').mkdir()
        self.args = SimpleNamespace(root=self.root, url='https://example.test',
                                    access_file=None, artifacts_dir=self.root / 'evidence',
                                    desktop_wait_seconds=35)

    def execute(self, fail_action=None):
        certificate = Mock()
        certificate.public_key.return_value.public_bytes.return_value = b'synthetic-public-key'
        output = StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.object(harness, 'credentials', return_value=('private-user', 'private-password')))
            sleep = stack.enter_context(patch.object(harness.time, 'sleep'))
            stack.enter_context(patch.object(harness.x509, 'load_pem_x509_certificate', return_value=certificate))
            def create(experiment, *unused):
                self.browser = SyntheticBrowser(experiment.root, fail_action)
                return self.browser
            stack.enter_context(patch.object(harness, 'BrowserDriver', side_effect=create))
            with redirect_stdout(output):
                result = harness.run(self.args)
        self.output = output.getvalue()
        return result, json.loads(self.output), sleep

    def test_success_separates_transport_and_chat_from_unverified_rendering(self):
        result, report, sleep = self.execute()
        self.assertEqual(result, 0)
        self.assertTrue(report['completed'] and report['logout_confirmed'])
        self.assertEqual(report['verification'], {
            'desktop_transport': True, 'chat_two_turns': True, 'saved_history': True,
            'browser_rendering': 'manual-review-required'})
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual([row['received_frames'] for row in report['desktop_observations']], [1, 2, 3, 4])
        for row in report['desktop_observations']:
            self.assertEqual(row['browser_rendering'], 'manual-review-required')
            artifact = self.args.artifacts_dir / row['screenshot']
            self.assertTrue(artifact.exists())
            self.assertEqual(artifact.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.browser.calls.count('chat_send'), 2)
        self.assertEqual(self.browser.calls.count('chat_reopen'), 1)
        self.browser.close.assert_called_once()
        self.assertFalse(self.browser.directory.exists())
        for secret in ('private-user', 'private-password', 'private-answer', 'private-conversation'):
            self.assertNotIn(secret, self.output)


    def test_oversized_screenshot_is_not_retained(self):
        browser = SyntheticBrowser(self.root)
        browser.visible = True
        original = browser.call
        def call(action, **fields):
            if action == 'screenshot':
                with (browser.directory / (fields['name'] + '.png')).open('wb') as output:
                    output.truncate(harness.MAX_SCREENSHOT_BYTES + 1)
                return {}
            return original(action, **fields)
        browser.call = call
        self.args.artifacts_dir.mkdir()
        with self.assertRaises(ValueError):
            harness.capture_desktop(browser, self.args.artifacts_dir, 'desktop-opened')
        self.assertEqual(list(self.args.artifacts_dir.iterdir()), [])


    def test_failure_capture_problem_does_not_prevent_cleanup(self):
        original = harness.capture_desktop
        def capture(*args, **kwargs):
            if kwargs.get('require_attached') is False:
                raise ValueError('private image failure')
            return original(*args, **kwargs)
        with patch.object(harness, 'capture_desktop', side_effect=capture):
            result, report, _ = self.execute('connect')
        self.assertEqual(result, 1)
        self.assertTrue(report['failure_evidence']['capture_failed'])
        self.assertTrue(report['logout_confirmed'])
        self.assertIn('release', self.browser.calls)
        self.assertNotIn('private image failure', self.output)

    def test_startup_report_contains_only_bounded_observed_numeric_milestones(self):
        timings = {'wall_started': 1000., 'authorization_seconds': .1,
                   'ticket_seconds': 32., 'canvas_seconds': 34., 'control_seconds': 35.}
        result = harness.startup_observation({'csrf': 'private-token', 'startup_observation': timings})
        self.assertTrue(result['available'])
        self.assertEqual(result['ticket_seconds'], 32.)
        self.assertEqual(result['browser_rendering'], 'manual-review-required')
        self.assertNotIn('private', json.dumps(result))
        for bad in ({**timings, 'csrf': 'private-token'}, {**timings, 'control_seconds': float('inf')},
                    {**timings, 'canvas_seconds': -1}, {**timings, 'ticket_seconds': True}):
            self.assertFalse(harness.startup_observation({'startup_observation': bad})['available'])
