"""Demo command selection and readiness lifetime application guards.

These tests do not qualify the guest, model, or desktop boundaries.
"""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
from control_plane import dezk_env

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from demo_runtime import LocalWorld, StatePins, parse_args, postgres_control_plane
from chat_runtime import serve_interactive, serve_lifetime


class DemoCommandTests(TestCase):
    def setUp(self):
        from testing.launcher_test_support import without_client_environment
        without_client_environment(self)

    def test_diagnostic_operations_refuse_a_policy_file_without_a_diagnostic_ceiling_part(self):
        from demo_runtime import diagnostic_operations
        from testing.launcher_test_support import launch_parts
        from workspaces.firecracker import ProviderDenied
        # docs/editions.md: without a diagnostic ceiling part a policy file is refused, and no file offers nothing.
        with launch_parts(diagnostic_ceiling=None):
            with patch.dict('os.environ', {'CONNECTOR_MEMBER_VPN_REVIEW_FILE': '/root/review'}), \
                    self.assertRaisesRegex(ProviderDenied, 'not offered in this edition'):
                diagnostic_operations(SimpleNamespace(web=True))
            with patch.dict('os.environ', {}, clear=True):
                self.assertEqual(diagnostic_operations(SimpleNamespace(web=True)), ())

    def test_missing_desktop_client_stops_before_creating_runtime(self):
        import demo_runtime
        args = SimpleNamespace(web=True, interactive_seconds=0)
        with patch.object(demo_runtime, 'parse_args', return_value=args), \
                patch.object(demo_runtime.os, 'geteuid', return_value=0), \
                patch.object(demo_runtime.Path, 'is_file', return_value=False), \
                patch.object(demo_runtime, 'fixture_root_lock') as lock, \
                patch.object(demo_runtime, 'run') as run:
            with self.assertRaisesRegex(SystemExit, 'install_desktop_client.py'):
                demo_runtime.main([])
        lock.assert_not_called()
        run.assert_not_called()
        # docs/editions.md: a launch service binds the admitted selection of an install. Without the service a start
        # never ignores one: it refuses a setting that names one, a pending run record, and a run record of the state
        # root that is not the launcher's own.
        from testing.launcher_test_support import launch_parts
        from workspaces.extensions import NotOffered
        from workspaces.firecracker import ProviderDenied
        own = {'run': '/var/run-1', 'cgroup': '/sys/fs/cgroup/run-1', 'incarnations': {str(uuid4()): str(uuid4())}}
        with launch_parts(admitted_launch=None), patch.object(demo_runtime.os, 'geteuid', return_value=0), \
                patch.object(demo_runtime, '_launch_prepared', return_value='started'), \
                TemporaryDirectory() as directory, patch.dict('os.environ', {}, clear=True):
            self.assertEqual(demo_runtime.launch_prepared(args), 'started')
            for name in demo_runtime.INSTALLED_SELECTION_SETTINGS:
                with self.subTest(name=name), patch.dict('os.environ', {name: ''}), self.assertRaises(NotOffered):
                    demo_runtime.launch_prepared(args)
            state = Path(directory)
            (state / 'pins').mkdir()
            placed = SimpleNamespace(web=True, interactive_seconds=0, state_root=state)
            self.assertEqual(demo_runtime.launch_prepared(placed), 'started')
            (state / 'pins/run.json').write_text('{}')
            read = 'workspaces.runtime_postgresql_profile.read_root_record'
            with patch(read, return_value=own):
                self.assertEqual(demo_runtime.launch_prepared(placed), 'started')
            for record, refusal in (({**own, 'schema': 2}, NotOffered), ({'run': own['run']}, NotOffered), ([], NotOffered),
                                    ({**own, 'run': 'relative/run'}, ProviderDenied),
                                    ({**own, 'incarnations': {'consumer': 'x'}}, ProviderDenied)):
                with self.subTest(record=record), patch(read, return_value=record), self.assertRaises(refusal):
                    demo_runtime.launch_prepared(placed)
            (state / 'pins/run.json.new').write_text('{}')
            with patch(read, return_value=own), self.assertRaises(NotOffered):
                demo_runtime.launch_prepared(placed)

    def test_reopen_forgets_the_boot_placement_of_a_stopped_owner(self):
        # A node boot places only its own generation, so no prepared
        # successor needs retirement before the placement is discarded.
        from workspaces.firecracker import Owner
        owner = Owner(uuid4(), uuid4(), uuid4())
        with TemporaryDirectory() as directory:
            root = Path(directory)
            placement = root / f'supervisor-placement-{owner.workspace}.json'
            placement.write_text('{}')
            pinned = StatePins(root, True)
            store = Mock()
            store.locked.side_effect = nullcontext
            store.inspect.return_value = {'state': 'stopped', 'generation': 6}
            backend = SimpleNamespace(root=root)
            pinned.recover_workspace(store, backend, owner)
            self.assertFalse(placement.exists())
            store.stop.assert_not_called()


    def test_postgresql_credentials_are_private_to_each_fixture_root(self):
        calls = []

        def run(command, **kwargs):
            # The SQL, and so any password, goes on stdin, never argv.
            self.assertNotIn('fixture-password', ' '.join(command))
            calls.append(kwargs['input'])
            return SimpleNamespace(stdout='')

        values = {'postgres-password': 'fixture-password'}
        pinned = SimpleNamespace(
            durable=True,
            directory=Path('/unused'),
            value=lambda name, make: values.get(name, make()),
        )
        with patch('demo_runtime.subprocess.run', side_effect=run):
            first = postgres_control_plane(
                SimpleNamespace(state=Path('/var/private-world-one')), pinned)
            second = postgres_control_plane(
                SimpleNamespace(state=Path('/var/private-world-two')), pinned)
        self.assertNotEqual(dezk_env.require('DEZK_DB_USER', environ=first),
                            dezk_env.require('DEZK_DB_USER', environ=second))
        self.assertTrue(dezk_env.require('DEZK_DB_USER', environ=first).startswith('ap_fixture_'))
        self.assertNotIn('ALTER ROLE agent_platform', '\n'.join(calls))
        self.assertIn(f'OWNER "{dezk_env.require("DEZK_DB_USER", environ=first)}"', '\n'.join(calls))

    def test_existing_durable_postgresql_fixture_keeps_legacy_role(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pinned = StatePins(root, True)
            (pinned.directory / 'postgres-password').write_text('legacy-password')
            calls = []

            def run(command, **kwargs):
                self.assertNotIn('legacy-password', ' '.join(command))
                calls.append(kwargs['input'])
                return SimpleNamespace(stdout='1')

            with patch('demo_runtime.subprocess.run', side_effect=run):
                environment = postgres_control_plane(
                    SimpleNamespace(state=root), pinned)
        self.assertEqual(dezk_env.require('DEZK_DB_USER', environ=environment), 'agent_platform')
        self.assertIn("ALTER ROLE \"agent_platform\" PASSWORD 'legacy-password'",
                      calls)

    def test_chat_demo_has_no_built_in_model_preparation(self):
        """ADR 0200: chat_demo sets up no built-in model, so no prepare command remains."""
        import chat_demo
        import multiprocessing.spawn as spawn
        # The edge selection sets this process's interpreter and its spawn data; restore them, or a later
        # test's spawned child starts with a release interpreter that this tree may not have (an open export).
        self.addCleanup(setattr, sys, 'executable', sys.executable)
        self.addCleanup(spawn.set_executable, spawn.get_executable())
        self.addCleanup(setattr, spawn, 'get_preparation_data', spawn.get_preparation_data)
        with patch.object(chat_demo, 'run') as run, redirect_stderr(StringIO()), \
                self.assertRaises(SystemExit):
            chat_demo.main(['prepare-model', '--profile', 'qualification'])
        run.assert_not_called()
        with patch.object(chat_demo, 'run') as run, redirect_stderr(StringIO()):
            chat_demo.main(['start', '--root', '/var/example'])
        run.assert_called_once_with(['--root', '/var/example'], demo_mode='start')
        # ADR 0279 edge amendment: the dev setting re-runs the edge in a root-owned environment, then
        # the edge uses the driver of that environment and starts services with the release interpreter.
        with TemporaryDirectory() as directory:
            venv = Path(directory, 'edge')
            (venv / 'bin').mkdir(parents=True)
            (venv / 'pyvenv.cfg').touch()
            (venv / 'bin/python').symlink_to(sys.executable)
            def owned(mode):
                return lambda path: SimpleNamespace(st_uid=0, st_gid=1, st_mode=os.stat(path, follow_symlinks=False).st_mode
                                                    & ~0o022 | mode)
            for lstat in (os.lstat, owned(0o020)):
                with patch.dict('os.environ', {chat_demo.EDGE_VENV: str(venv)}), patch.object(
                        chat_demo.os, 'lstat', lstat), patch.object(chat_demo.os, 'execve') as execve, patch.object(
                        chat_demo, 'run') as run, self.assertRaisesRegex(SystemExit, 'edge environment'):
                    chat_demo.main(['start', '--root', '/var/example'])
                execve.assert_not_called()
                run.assert_not_called()
            with patch.dict('os.environ', {chat_demo.EDGE_VENV: str(venv)}), patch.object(
                    chat_demo.os, 'lstat', owned(0)), patch.object(chat_demo.os, 'execve') as execve, \
                    patch.object(chat_demo, 'run'), redirect_stderr(StringIO()):
                chat_demo.main(['start', '--root', '/var/example'])
            python = str(venv / 'bin/python')
            self.assertEqual(execve.call_args.args[:2],
                             (python, [python, '-u', str(Path(chat_demo.__file__).resolve()), 'start', '--root', '/var/example']))
            self.assertNotIn('PSYCOPG_IMPL', execve.call_args.args[2])
            release = str(Path(chat_demo.__file__).resolve().parents[1] / '.venv/bin/python')
            import multiprocessing.spawn as spawn
            with patch.dict('os.environ', {chat_demo.EDGE_VENV: str(venv)}), \
                    patch.object(chat_demo.sys, 'prefix', str(venv)), patch.object(sys, 'executable'), \
                    patch.object(sys, 'path', [str(venv / 'lib'), *sys.path]), \
                    patch.object(spawn, 'get_preparation_data', spawn.get_preparation_data), \
                    patch.object(spawn, '_python_exe', spawn._python_exe), \
                    patch.object(chat_demo, 'run') as run, redirect_stderr(StringIO()) as log:
                chat_demo.main(['start', '--root', '/var/example'])
                self.assertEqual(sys.executable, release)
                # A spawned service gets the release interpreter and its library paths, not the edge's.
                self.assertEqual(os.fsdecode(spawn.get_executable()), release)
                child = spawn.get_preparation_data('service')['sys_path']
                self.assertNotIn(str(venv / 'lib'), child)
                self.assertTrue(any(path.endswith('.venv/lib/python3.14/site-packages') for path in child))
            run.assert_called_once_with(['--root', '/var/example'], demo_mode='start')
            self.assertIn('edge interpreter', log.getvalue())


    def test_qualify_rejects_explicitly_conflicting_renewable_variants(self):
        for option in ('--web-failures', '--web-delivery', '--web-replacement', '--web-combined'):
            with self.subTest(option=option), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    parse_args(['--root', '/var/example', '--web-renewable', option],
                               demo_mode='qualify-start')
                self.assertEqual(raised.exception.code, 2)


class SuccessorWaitTests(TestCase):
    """ADR 0087: a successor launched while its predecessor drains waits,
    bounded, for the state root instead of refusing it at once."""


    def test_no_wait_refuses_at_once_and_a_lasting_hold_refuses_at_the_bound(self):
        import demo_runtime
        from workspaces.firecracker import ProviderDenied
        held = Mock(side_effect=ProviderDenied('Another fixture already owns this root.'))
        with patch.object(demo_runtime, 'fixture_root_lock', held):
            with self.assertRaises(ProviderDenied):
                demo_runtime.acquire_state_root(Path('/state'))
            self.assertEqual(held.call_count, 1)
            clock = [0.0]
            with redirect_stdout(StringIO()), self.assertRaises(ProviderDenied):
                demo_runtime.acquire_state_root(Path('/state'), wait=5, clock=lambda: clock[0],
                                                sleep=lambda s: clock.__setitem__(0, clock[0] + s))
            self.assertEqual(held.call_count, 1 + 6)


class DemoLifetimeTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        args = SimpleNamespace(interactive_seconds=60)
        self.experiment = SimpleNamespace(root=self.root, processes={}, args=args, world=LocalWorld(args))
        self.report = {'interactive_desktop_verified': False,
                       'interactive_chat_verified': False, 'qualification_performed': False}
        self.thread = Mock()
        self.thread.is_alive.return_value = True

    def serve(self, errors, idle=None, output=None, busy=None):
        principal = Mock()
        principal.fields.return_value = {
            key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        with redirect_stdout(output if output is not None else StringIO()):
            serve_interactive(self.experiment, 'https://127.0.0.1:8443',
                              'synthetic-password', self.report, self.thread, errors, [principal], idle=idle,
                              busy=busy)


    def test_live_access_is_marked_unqualified_and_removed_on_stop(self):
        def stop(_):
            access = json.loads((self.root / 'interactive.json').read_text())
            self.assertFalse(access['qualification_performed'])
            self.assertFalse(access['chat_verified'])
            self.assertFalse(access['desktop_verified'])
            from scripts.demo_status import access_metadata
            self.assertEqual(access_metadata(json.dumps(access))[:2], ('127.0.0.1', 8443))
            self.assertEqual(set(access['principals']), {'synthetic'})
            self.assertEqual(
                set(access['principals']['synthetic']),
                {'tenant', 'subject', 'workspace'},
            )
            (self.root / 'stop-interactive').touch()
        with patch('chat_runtime.time.sleep', side_effect=stop):
            self.serve([])
        self.assertTrue(self.report['interactive_session_completed'])
        self.assertFalse((self.root / 'interactive.json').exists())
        # A Community Edition start is an installed service and serves past the fixture deadline until it
        # is stopped. The suite of an extension checks its own fixture's deadline (``lifetime_checks``).
        self.assertEqual(self.lifetime_checks('open'), 3)
        # A killed connector service stayed down with no log line. An open start stops and names it, so that
        # its unit restarts the install.
        self.experiment.processes = {'connector-service': Mock(poll=lambda: -9)}
        with patch('chat_runtime.time.sleep', side_effect=lambda _: (self.root / 'stop-interactive').touch()), \
                self.assertRaisesRegex(RuntimeError, '^Required service stopped: connector-service$'):
            self.serve([])
        self.experiment.processes = {}

    def lifetime_checks(self, edition):
        """Note: serve ``edition``'s start with a clock far past the deadline until the third sleep
        writes the stop marker; the number of sleeps it took."""
        (self.root / 'stop-interactive').unlink(missing_ok=True)
        self.experiment.args.edition = edition
        clock, slept = [1000.0], []

        def later(_):
            clock[0] += 100000
            slept.append(1)
            if len(slept) == 3:
                (self.root / 'stop-interactive').touch()
        with patch('chat_runtime.time.sleep', side_effect=later), \
                patch('chat_runtime.time.monotonic', side_effect=lambda: clock[0]):
            self.serve([])
        (self.root / 'stop-interactive').unlink(missing_ok=True)
        return len(slept)

    def test_failed_service_never_publishes_ready(self):
        self.thread.is_alive.return_value = False
        with self.assertRaisesRegex(RuntimeError, 'before handoff'):
            self.serve([])
        self.assertFalse((self.root / 'interactive.json').exists())

    def test_runtime_failure_removes_access_and_does_not_report_completion(self):
        errors = []
        with patch('chat_runtime.time.sleep', side_effect=lambda _: errors.append('failure')):
            with self.assertRaisesRegex(RuntimeError, 'unexpectedly'):
                self.serve(errors)
        self.assertNotIn('interactive_session_completed', self.report)
        self.assertFalse((self.root / 'interactive.json').exists())


# Service lifetimes fail closed before host qualification.
class ServiceLifetimeTests(TestCase):
    def test_service_lifetime_refuses_a_stopped_required_child(self):
        with TemporaryDirectory() as directory:
            # A room reviewer that a turn's end removes and closes after the check took its
            # list is no longer required; the stopped publisher still is.
            processes = {}
            processes['reviewer-0000aaaa'] = Mock(poll=lambda: processes.pop('reviewer-0000aaaa') and 0)
            processes['publisher'] = Mock(poll=lambda: 1)
            # The worker of a turn that just ended is not a service of the install.
            processes['model-worker-0000bbbb'] = Mock(poll=lambda: 0)
            # One broker domain process serves these two; its end names both.
            processes['model-authority'] = Mock(is_alive=lambda: False, spec=['is_alive'])
            processes['connector-service'] = Mock(is_alive=lambda: False, spec=['is_alive'])
            experiment = SimpleNamespace(root=Path(directory), processes=processes)
            thread = Mock(is_alive=lambda: True)
            with self.assertRaisesRegex(RuntimeError, 'stopped: connector-service, model-authority, publisher$'):
                serve_lifetime(experiment, {}, thread, [], deadline=None,
                               stop_marker='stop-service', check_children=True)
