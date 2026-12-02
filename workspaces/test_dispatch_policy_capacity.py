"""The dispatch permission decisions open only in the controller database."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from dispatch_policy_store import open_store
from .firecracker import ProviderDenied
from .policy_decision import compile_policy_input


class DispatchPolicyCapacityTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'policy.db'

    def value(self, request):
        return compile_policy_input(
            owner={name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')},
            generation=1, run=str(uuid4()), dispatch=str(uuid4()), request=request,
            operation_class='tool', operation='records.read', arguments={},
            destination=None, audience=None, ceiling=['records:read'],
            required_capability='records:read', restriction_revision=1,
            current_restriction_revision=1, policy_revisions={'company': 1},
            current_policy_revisions={'company': 1}, policy_effect='allow',
            evaluated_at=100.0, reevaluate_at=110.0, expires_at=120.0)

    def test_runtime_without_the_controller_database_refuses_and_writes_no_file(self):
        # ADR 0198: no SQLite dispatch policy; the controller database holds the decisions.
        with self.assertRaisesRegex(ProviderDenied, 'Dispatch policy database required'):
            open_store(self.path)
        self.assertFalse(self.path.exists())
        controller = Mock()
        self.assertIs(open_store(self.path, controller=controller), controller.policy.return_value)
        controller.policy.assert_called_once_with(self.path)
