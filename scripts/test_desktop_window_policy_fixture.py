"""Selected-source failure tests; no database or boundary qualification."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts.desktop_window_policy_fixture import qualification_desktop_window_policy
from workspaces.firecracker import ProviderDenied


class WindowPolicySourceTests(TestCase):
    def test_selected_failure_never_creates_a_legacy_store(self):
        for fail_initial in (True, False):
            with self.subTest(fail_initial=fail_initial), TemporaryDirectory() as directory:
                path=Path(directory)/'window.sqlite3'
                failure=ProviderDenied('Selected controller unavailable')
                controller=Mock()
                controller.policy.side_effect=([failure] if fail_initial else [Mock(),failure])
                with patch('scripts.desktop_window_policy_fixture.fixture_policy_store',
                           side_effect=AssertionError('Selected source used process-local decisions')):
                    with self.assertRaises(ProviderDenied) as caught:
                        factory=qualification_desktop_window_policy(path,Mock(),controller=controller)
                        factory()
                self.assertIs(caught.exception,failure)
                self.assertFalse(path.exists())
