"""Closed launch wiring tests; real UID and SQL qualification is separate."""
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts import content_database_launcher as selection
from workspaces.firecracker import ProviderDenied
from workspaces.operator_records import digest
from workspaces.test_demo_runtime import demo_runtime


class ContentCapabilityLaunchTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / 'run').mkdir()
        self.experiment = SimpleNamespace(root=self.root, custody_uid=77, processes={})
        self.active = []
        outer = self
        class Launcher:
            @contextmanager
            def exec_configuration(self):
                outer.active.append(41)
                try:
                    yield dict(profile_fd=41, profile_sha256='a' * 64)
                finally:
                    outer.active.remove(41)
        class Model:
            account = SimpleNamespace(pw_uid=91)
            def effects(self, role, directory, identities):
                return {'content_root': str(directory)} if role == 'content' else None
        self.launch = demo_runtime.ConsumerLaunch(self.experiment, 'python', self.root, '00', 7,
            Model(), True, False, None, content_database=Launcher())
        self.content_root = self.root / 'content'
        self.content_root.mkdir()

    def start(self, role='content'):
        return demo_runtime.launch_consumer(self.launch, '', role, 88, 'consumer', 'incarnation', {}, self.content_root)

    def wiring(self, callback, **environ):
        return patch.multiple(demo_runtime, wait_for=Mock(), private_file=Mock(),
            subprocess=SimpleNamespace(Popen=callback), os=SimpleNamespace(chown=Mock(), environ={'KEPT': '1', **environ}))


    def test_content_and_activity_descriptors_live_through_exec_and_both_parent_scopes_close(self):
        outer = self
        class Activity:
            @contextmanager
            def exec_configuration(self):
                outer.active.append(42)
                try:yield dict(profile_fd=42, profile_sha256='b' * 64)
                finally:outer.active.remove(42)
        # The further steps of a launch service give the descriptors of its consumer (consumer_descriptors).
        def consumer_descriptors(launch, config, role, uid, scope):
            return [scope.enter_context(Activity().exec_configuration())['profile_fd']]
        self.experiment.start_steps = SimpleNamespace(consumer_descriptors=Mock(side_effect=consumer_descriptors))
        # ADR 0279: a prepared content environment starts the content service with the selected thread
        # count, and with the driver of that environment (amendment of 2026-11-11).
        content_python = self.root / '.venv-content/bin/python'
        content_python.parent.mkdir(parents=True)
        content_python.touch()
        def popen(*args, **kwargs):
            self.assertEqual(self.active, [41, 42])
            self.assertEqual(kwargs['pass_fds'], (41, 42))
            self.assertEqual(args[0][:3], [str(content_python), '-m', 'workspaces.bot_authority_service'])
            self.assertNotIn('env', kwargs)  # It inherits the launcher's environment.
            return Mock()
        with patch('workspaces.runtime_postgresql_profile.protect_service_profile'):
            for threads in ('29', '7', ' 9'):
                with self.wiring(Mock(), DEZK_CONTENT_THREADS=threads), self.assertRaisesRegex(
                        ProviderDenied, 'content thread count'):
                    self.start()
                self.assertFalse((self.root / 'bot-content').exists())
            with self.wiring(popen, DEZK_CONTENT_THREADS='28'):
                self.start()
                config = json.loads(demo_runtime.private_file.call_args.args[1])
        self.assertEqual(config['effects']['content_database'], dict(profile_fd=41, profile_sha256='a' * 64))
        self.assertEqual(config['effects']['threads'], 28)
        self.assertEqual(self.active, [])
        self.assertEqual(self.experiment.start_steps.consumer_descriptors.call_args.args[2], 'content')


    def test_missing_effects_or_nondurable_current_refuses_before_launch_mutation(self):
        for launch in (replace(self.launch, model=None), replace(self.launch, durable=False)):
            self.launch = launch
            with self.wiring(Mock()), self.assertRaises(ProviderDenied):self.start()
            self.assertFalse((self.root / 'bot-content').exists())
            self.assertFalse((self.root / 'run/bot-content').exists())

    def test_stale_historical_content_refuses_and_preserves_bytes_before_launch_mutation(self):
        for name in ('schedules.sqlite3', 'delivery-policy.db', 'tenant.sqlite3',
                     'tenant.sqlite3-wal', 'delivery-policy.db-journal'):
            path = self.content_root / name
            path.write_bytes(b'preserved historical facts')
            with self.wiring(Mock()), self.assertRaises(ProviderDenied):self.start()
            self.assertFalse((self.root / 'bot-content').exists())
            self.assertEqual(path.read_bytes(), b'preserved historical facts')
            path.unlink()

    def test_exec_body_error_retains_identity_and_closes_parent_capability(self):
        failure = OSError('exec failed')
        popen = Mock(side_effect=failure)
        with self.wiring(popen), patch('workspaces.runtime_postgresql_profile.protect_service_profile'):
            with self.assertRaises(OSError) as caught:self.start()
        self.assertIs(caught.exception, failure)
        # Without a content environment the service keeps the shared interpreter and environment.
        self.assertEqual(popen.call_args.args[0][0], 'python')
        self.assertNotIn('env', popen.call_args.kwargs)
        self.assertEqual(self.active, [])

    def test_invalid_current_descriptor_refuses_before_creating_service_state(self):
        with self.wiring(Mock()), patch('workspaces.runtime_postgresql_profile.protect_service_profile',
                side_effect=ValueError('bad profile')), self.assertRaises(ProviderDenied):
            self.start()
        self.assertFalse((self.root/'bot-content').exists())
        self.assertEqual(self.active, [])


class ContentSelectionTests(TestCase):
    def test_absent_partial_or_boolean_pair_refuses(self):
        with TemporaryDirectory() as directory, patch.object(selection.os, 'geteuid', return_value=0):
            root = Path(directory)
            # ADR 0198: no pin means no content; nothing falls back to SQLite.
            with self.assertRaisesRegex(ProviderDenied, 'PostgreSQL pin required'):
                selection.configured_content_launcher(root, service_uid=88)
            (root / 'pins').mkdir()
            path = root / 'pins/content-service-database.json'
            path.write_text('{}')
            with self.assertRaises(ProviderDenied):selection.configured_content_launcher(root, service_uid=88)
            value = dict(schema=True, service='content-service', runtime_profile='/private/profile',
                profile_sha256='a'*64, binding={}, operator='operator', service_uid=88)
            marker = dict(schema=1, service='content-service', launch_sha256=digest(value))
            with patch.object(selection, 'read_root_record', side_effect=[value, marker]):
                (root/'content-service.postgresql-required.json').touch()
                with self.assertRaises(ProviderDenied):selection.configured_content_launcher(root, service_uid=88)
        from scripts import current_leaf_database_launcher as leaf
        from scripts import node_process_launcher as node_launcher
        with TemporaryDirectory() as directory:
            other = Path(directory)
            # Content and leaf refuse non-root callers before checking for missing pins; node allows missing pins.
            with patch.object(selection.os, 'geteuid', return_value=1000), \
                    self.assertRaises(ProviderDenied):
                selection.configured_content_launcher(other, service_uid=88)
            with patch.object(leaf.os, 'geteuid', return_value=1000), \
                    self.assertRaises(ProviderDenied):
                leaf.configured_browser_launcher(other, service_uid=0, required=False)
            with patch.object(leaf.os, 'geteuid', return_value=0):
                self.assertIsNone(leaf.configured_browser_launcher(other, service_uid=0, required=False))
                (other / 'pins').mkdir()
                leaf_pin = dict(schema=1, service='browser-execution', runtime_profile='/private/profile',
                    profile_sha256='a'*64, binding={}, operator='operator:alice', service_uid=0)
                leaf_marker = dict(schema=1, service='browser-execution', launch_sha256=digest(leaf_pin))
                (other / 'pins/browser-execution-database.json').touch()
                (other / 'browser-execution.postgresql-required.json').touch()
                failing_launcher = Mock(side_effect=ValueError('boom'))
                with patch.object(leaf, 'read_root_record', side_effect=[leaf_pin, leaf_marker]), \
                        self.assertRaises(ProviderDenied):
                    leaf._configured(other, 'browser-execution', service_uid=0, required=True,
                        launcher=failing_launcher)
                failing_launcher.assert_called_once_with(leaf_pin, service_uid=0)
            with patch.object(node_launcher.os, 'geteuid', return_value=1000):
                self.assertIsNone(node_launcher.configured_node_process_launcher(other, service_uid=99))
            (other / 'pins/node-process-database.json').write_text('{}')
            with patch.object(node_launcher.os, 'geteuid', return_value=0), \
                    self.assertRaises(ProviderDenied):
                node_launcher.configured_node_process_launcher(other, service_uid=99)
