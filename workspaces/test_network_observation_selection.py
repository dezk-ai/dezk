"""Runtime source selection failures and launcher descriptor delivery."""
import os
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .network_observation_fence import marker_path
from .network_observation_selection import open_observation_store, observation_configuration


class ObservationSelectionTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'network-observations.sqlite3'


    def test_unmarked_profile_and_any_marker_refuse_without_creating_sqlite(self):
        # No selection means no store: observations have no SQLite fallback.
        for profile in (None, 1234):
            with self.subTest(profile=profile), self.assertRaises(ProviderDenied):
                open_observation_store(self.path,profile)
        self.assertEqual(observation_configuration(self.path), {})
        with self.assertRaises(ProviderDenied):
            observation_configuration(self.path,1234)
        self.assertFalse(self.path.exists())
        marker = marker_path(self.path)
        marker.symlink_to(self.root/'missing')
        with self.assertRaises(ProviderDenied):
            open_observation_store(self.path)
        marker.unlink(); marker.write_text('{}'); marker.chmod(0o600)
        with self.assertRaises(ProviderDenied):
            observation_configuration(self.path,1234)
        self.assertFalse(self.path.exists())
        # Note: an open tree reads only the schema 3 receipt of a fresh selection; a stored
        # receipt of a further schema refuses in an open tree, and in a commercial tree without its part.
        from .network_observation_selection import further_receipt
        with patch('workspaces.edition.open_tree', return_value=True):
            for schema in (1, 2, 4):
                self.assertIsNone(further_receipt(schema))
        with patch('workspaces.edition.open_tree', return_value=False), \
                patch('workspaces.extensions.registry', return_value=SimpleNamespace(get=lambda name: None)), \
                self.assertRaises(ValueError):
            further_receipt(2)
        import stat
        from .store_selection import canonical, file_identity, replace_record, validate_uuid
        record_path = self.root / 'record.json'
        replace_record(record_path, {'schema': 1, 'step': 1})
        before_identity = file_identity(record_path.lstat())
        replace_record(record_path, {'schema': 1, 'step': 2})
        self.assertEqual(record_path.read_bytes(), canonical({'schema': 1, 'step': 2}))
        self.assertFalse(record_path.with_name('record.json.new').exists())
        after_info = record_path.lstat()
        self.assertEqual(stat.S_IMODE(after_info.st_mode), 0o600)
        self.assertNotEqual(file_identity(after_info), before_identity)
        descriptor = os.open(record_path, os.O_RDONLY)
        try:
            self.assertEqual(file_identity(os.fstat(descriptor)), file_identity(after_info))
        finally:
            os.close(descriptor)
        validate_uuid('11111111-1111-4111-8111-111111111111')
        with self.assertRaises(ValueError):
            validate_uuid('not-a-uuid')

    def test_report_launcher_passes_only_its_explicit_observation_descriptor(self):
        from scripts import chat_runtime
        descriptor = os.open(self.root/'capability',os.O_RDONLY|os.O_CREAT,0o600)
        try:
            (self.root/'run').mkdir(mode=0o700)
            experiment = SimpleNamespace(root=self.root,custody_uid=os.getegid(),processes={})
            with patch.object(chat_runtime,'wait_for'), patch.object(chat_runtime.os,'chown'), \
                    patch.object(chat_runtime.subprocess,'Popen',return_value=Mock()) as popen, \
                    patch('workspaces.network_observation_selection.observation_configuration',
                          return_value={'observation_profile_fd': descriptor}):
                settings = chat_runtime.start_network_observation(experiment,'python','/runtime',self.root,123,
                                                                  profile_fd=descriptor)
            self.assertEqual(popen.call_args.kwargs['pass_fds'],(descriptor,))
            self.assertEqual(popen.call_args.args[0][-2:],['--observation-profile-fd',str(descriptor)])
            self.assertEqual(set(settings),{'NETWORK_OBSERVATION_SOCKET','NETWORK_OBSERVATION_UID'})
            self.assertNotIn(str(descriptor),settings.values())
        finally:
            os.close(descriptor)
