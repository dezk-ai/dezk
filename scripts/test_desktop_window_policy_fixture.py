"""Selected-source failure tests; no database or boundary qualification."""
import importlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import scripts.desktop_window_policy_fixture as window_policy_fixture
from workspaces.firecracker import ProviderDenied
from workspaces.policy_decision import PolicyDecisionStore


class WindowPolicySourceTests(TestCase):
    def test_selected_failure_never_creates_a_legacy_store(self):
        # Installed release bundles omit testing/: reloading and using a selected controller must not import it.
        with patch.dict(sys.modules, {'testing': None, 'testing.policy_fixture_records': None}):
            reloaded = importlib.reload(window_policy_fixture)
            with TemporaryDirectory() as directory:
                path = Path(directory) / 'window.sqlite3'
                controller = Mock()
                controller.policy.return_value = Mock(spec=PolicyDecisionStore)
                factory = reloaded.qualification_desktop_window_policy(path, Mock(), controller=controller)
                factory()
                self.assertEqual(controller.policy.call_count, 2)
                self.assertFalse(path.exists())
        for fail_initial in (True, False):
            with self.subTest(fail_initial=fail_initial), TemporaryDirectory() as directory:
                path=Path(directory)/'window.sqlite3'
                failure=ProviderDenied('Selected controller unavailable')
                controller=Mock()
                controller.policy.side_effect=([failure] if fail_initial else [Mock(),failure])
                with patch('scripts.desktop_window_policy_fixture.fixture_policy_store',
                           side_effect=AssertionError('Selected source used process-local decisions')):
                    with self.assertRaises(ProviderDenied) as caught:
                        factory=window_policy_fixture.qualification_desktop_window_policy(path,Mock(),controller=controller)
                        factory()
                self.assertIs(caught.exception,failure)
                self.assertFalse(path.exists())
