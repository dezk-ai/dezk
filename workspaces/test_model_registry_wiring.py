"""Registry composition with private process fakes; no live services or model calls."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from scripts import published_bot_model_fixture as launcher
from .firecracker import ProviderDenied


class ModelRegistryWiringTests(TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.model = object.__new__(launcher.LiveModelFixture)
        self.model.experiment = SimpleNamespace(root=self.root, state=self.root / 'state',
            custody_uid=310, processes={}, own=Mock(), reserve=Mock(return_value=[410]),
            audit_config={'socket': '/private/audit.sock'}, custody_config={'kms': {'socket': '/private/kms.sock'}},
            args=SimpleNamespace(web=True))
        self.model.owner = SimpleNamespace(tenant='company')
        self.model.account = SimpleNamespace(pw_uid=210, pw_gid=210)
        self.model.model_registry = {'uid': 110}
        self.model.python, self.model.runtime = '/private/python', self.root / 'runtime'
        # docs/editions.md: the start of the conversation keys; the custody of a launch service gives its own.
        self.model.start_conversation_keys = Mock()
        self.targets = {'custody': {'socket': '/private/custody.sock'},
                        'content': {'uid': 510}, 'broker': {'socket': '/private/broker.sock', 'uid': 0}}

    def test_malformed_registry_is_refused_before_files_or_processes(self):
        for value in (False, [], {}, {'database': '/db', 'uid': 110}, {'uid': 110, 'extra': True}):
            with self.subTest(value=value), patch.object(Path, 'mkdir') as mkdir, \
                    patch('workspaces.service_rpc.serve') as serve, \
                    patch.object(launcher.subprocess, 'Popen') as popen:
                with self.assertRaisesRegex(ProviderDenied, 'Invalid model registry'):
                    launcher.LiveModelFixture(Mock(), Mock(), 'version', model_registry=value)
                mkdir.assert_not_called()
                serve.assert_not_called()
                popen.assert_not_called()

    def test_absent_registry_starts_only_conversation_custody(self):
        self.model.model_registry = None
        del self.model.experiment.args
        with patch.object(self.model, 'start_model_provider_custody') as custody, \
                patch.object(self.model, 'start_model_selection_registry') as selection:
            self.model.connect(self.targets)
        self.model.start_conversation_keys.assert_called_once_with(self.targets)
        custody.assert_not_called()
        selection.assert_not_called()
        with self.assertRaisesRegex(ProviderDenied, 'needs a key registry'):
            self.model.start_model_provider_custody()
        self.assertFalse((self.root / 'state').exists())
