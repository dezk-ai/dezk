"""Launcher seam for host browser tools; fakes stand in for processes and services."""
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4

from testing.edition_test_support import commercial_support
from testing.hostname_state_test_support import SelectedHostnameStores
from .browser_console import NAVIGATED
from .browser_tool_config import published_browser_tools
from .browser_tool_launcher import RunBrowserToolLauncher
from .browser_tool_service import browser_tool_process, node_policy_context
from .firecracker import ProviderDenied


class FakeProcess:
    def __init__(self, socket_path=None, alive=True):
        self.socket_path, self.alive, self.terminated = socket_path, alive, False
        if socket_path is not None:
            Path(socket_path).touch()

    def poll(self):
        return None if self.alive else 1

    def terminate(self):
        self.terminated, self.alive = True, False

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.alive = False


class RunBrowserToolLauncherTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'browser-tools'
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.binding = {'owner': self.owner, 'generation': 3, 'run': str(uuid4()), 'schema': 2,
                        'ceiling': ['bot:dispatch', 'browser:automate'], 'run_deadline': 2e9}
        self.processes, self.calls = [], []
        self.reply = {'bound': True}

        def spawn(command, **options):
            config = Path(command[command.index('--config') + 1])
            import json
            socket_path = json.loads(config.read_text())['socket']
            process = FakeProcess(socket_path)
            self.processes.append((command, options, process))
            return process

        def call(path, request, **options):
            self.calls.append((str(path), deepcopy(request), options))
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply
        # Review and policy evidence need the PostgreSQL browser namespace.
        self.records = SimpleNamespace(close_namespace=mock.Mock(), close=mock.Mock())
        factory = SimpleNamespace(open_namespace=mock.Mock(return_value=self.records), close=mock.Mock())
        patcher = mock.patch('workspaces.browser_execution_database.BrowserConnectionFactory',
                             return_value=factory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.database = {'profile_fd': 99, 'profile_sha256': '0' * 64}
        # The world's protected hostname channel for the service's stores.
        self.hostname_context = {'schema': 1, 'owner': self.owner, 'generation': 3, 'mode': 'none', 'context_digest': 'd'}
        self.channel = {'schema': 1, 'profiles': {group: {'profile_fd': fd} for group, fd in
                                                  (('state', 11), ('windows', 12), ('archive', 13))}}
        self.hostname_records = SimpleNamespace(child_selection=lambda context: {'selection': context['generation']},
                                                launch_channel=lambda context: deepcopy(self.channel))
        self.launcher = RunBrowserToolLauncher(
            root=self.root, python='/venv/bin/python', runtime='/runtime', worker_uid=5101, worker_gid=5101,
            statement={'version': 1}, audit={'socket': '/run/audit.sock', 'uid': 5102},
            dispatch={'socket': '/run/dispatch.sock', 'binding': {}, 'server_uid': 0},
            state={'owner': self.owner, 'generation': 3, 'uid': 7}, guard_socket='/run/guard.sock',
            vsock='/jail/browser.vsock', hostname={'policies': '/p', 'bindings': '/b'},
            spawn=spawn, call=call, database=self.database, hostname_records=self.hostname_records,
            hostname_context=self.hostname_context)
        self.reviewer = {'socket': '/run/reviewer.sock', 'uid': 0, 'binding': {'run': self.binding['run']}}

    def bind(self, **overrides):
        values = dict(binding=self.binding, window=str(uuid4()), dispatch='fixture-dispatch',
                      deadline=self.binding['run_deadline'], reviewer=self.reviewer)
        values.update(overrides)
        return self.launcher.bind(**values)

    def test_bind_starts_one_service_binds_the_run_and_returns_the_worker_entry(self):
        window = str(uuid4())
        entry = self.bind(window=window)
        self.assertEqual(len(self.processes), 1)
        command, options, _process = self.processes[0]
        # An import, not `-m`, so a release's compiled module starts.
        self.assertEqual(command[:3], ['/venv/bin/python', '-c', 'from workspaces.browser_tool_service import main; main()'])
        self.assertEqual(options['cwd'], '/runtime')
        path, request, rpc = self.calls[0]
        self.assertEqual(request, {'action': 'browser.bind', 'run': self.binding['run'], 'window': window,
                                   'dispatch': 'fixture-dispatch', 'deadline': 2e9,
                                   'reviewer': self.reviewer})
        self.assertEqual(rpc, {'expected_uid': os.geteuid()})
        self.assertEqual(entry['service'], {'socket': path, 'uid': os.geteuid()})
        self.assertIsNotNone(published_browser_tools(entry, self.binding, protocol_version=2))
        private = self.root / self.binding['run'] / 'private'
        self.assertEqual(oct(private.stat().st_mode & 0o777), '0o700')
        self.assertEqual(oct((private / 'config.json').stat().st_mode & 0o777), '0o600')
        import json
        config = json.loads((private / 'config.json').read_text())
        self.assertEqual(config['state'], {'owner': self.owner, 'generation': 3})
        self.assertEqual(config['guardian'], {'socket': '/run/guard.sock', 'uid': os.geteuid()})
        self.assertEqual((config['worker_uid'], config['controller_uid']), (5101, os.geteuid()))
        self.assertEqual((config['database'], options['pass_fds']), (self.database, (99, 13, 11, 12)))
        # The service gets the hostname selection, context and channel, as the DNS service does.
        from .hostname_state import ENVIRONMENT
        self.assertEqual((config['hostname_database'], config['hostname_context']), ({'selection': 3}, self.hostname_context))
        self.assertEqual(json.loads(options['env'][ENVIRONMENT]), self.channel)
        self.assertNotIn('stores', config)
        self.assertNotIn('input_lock', config)
        with self.assertRaisesRegex(ProviderDenied, 'already bound'):
            self.bind()
        # ADR 0110 (2026-11-14): a run beside the member's desktop names the gateway for its input lock.
        lock = {'socket': '/run/desktop-authority.sock'}
        self.binding = {**self.binding, 'run': str(uuid4())}
        with self.assertRaisesRegex(ProviderDenied, 'input lock'):
            self.bind(input_lock={'socket': 7})
        self.bind(input_lock=lock)
        shared = json.loads((self.root / self.binding['run'] / 'private' / 'config.json').read_text())
        self.assertEqual(shared['input_lock'], lock)
        with self.assertRaisesRegex(ProviderDenied, 'database capability required'):
            RunBrowserToolLauncher(
                root=self.root / 'none', python='/venv/bin/python', runtime='/runtime', worker_uid=5101,
                worker_gid=5101, statement={'version': 1}, audit={}, dispatch={},
                state={'owner': self.owner, 'generation': 3}, guard_socket='/g', vsock='/v', hostname={})
        # Without the hostname records the service gets no channel or descriptor, and refuses at start.
        bare = RunBrowserToolLauncher(
            root=self.root / 'no-hostname', python='/venv/bin/python', runtime='/runtime', worker_uid=5101,
            worker_gid=5101, statement={'version': 1}, audit={}, dispatch={},
            state={'owner': self.owner, 'generation': 3}, guard_socket='/g', vsock='/v', hostname={},
            spawn=self.launcher.spawn, call=self.launcher.call, database=self.database)
        bare.bind(binding=self.binding, window=str(uuid4()), dispatch='fixture-dispatch',
                  deadline=self.binding['run_deadline'], reviewer=self.reviewer)
        _command, options, _process = self.processes[-1]
        config = json.loads((self.root / 'no-hostname' / self.binding['run'] / 'private' / 'config.json').read_text())
        self.assertEqual((config['hostname_database'], config['hostname_context'], options['pass_fds']), (None, None, (99,)))
        self.assertNotIn('env', options)
        # A computer on this host needs its guardian socket and vsock. A launcher that reaches a computer another
        # way is a subclass of an extension (docs/editions.md), which the commercial edition checks.
        with self.assertRaisesRegex(ProviderDenied, 'paths required'):
            RunBrowserToolLauncher(
                root=self.root / 'linked', python='/venv/bin/python', runtime='/runtime', worker_uid=5101,
                worker_gid=5101, statement={'version': 1}, audit={}, dispatch={},
                state={'owner': self.owner, 'generation': 3}, guard_socket=None, vsock=None, hostname=None,
                spawn=self.launcher.spawn, call=self.launcher.call, database=self.database)
        support = commercial_support()
        if support is not None:
            support.host_link_checks.browser_launcher_link(self)

    def test_image_label_names_the_relay_features_for_service_and_worker(self):
        import json
        from .browser_tool_contract import browser_features
        entry = self.bind()
        config = json.loads((self.root / self.binding['run'] / 'private' / 'config.json').read_text())
        # An image without the label keeps the original five tools.
        self.assertEqual(config['features'], [])
        self.assertNotIn('features', entry)
        self.assertEqual(sorted(published_browser_tools(entry, self.binding, protocol_version=2)),
                         ['browser.click', 'browser.find', 'browser.navigate', 'browser.read',
                          'browser.type'])
        labelled = RunBrowserToolLauncher(
            root=self.root / 'v2', python='/venv/bin/python', runtime='/runtime', worker_uid=5101,
            worker_gid=5101, statement={'version': 1}, audit={'socket': '/run/audit.sock', 'uid': 5102},
            dispatch={'socket': '/run/dispatch.sock', 'binding': {}, 'server_uid': 0},
            state={'owner': self.owner, 'generation': 3,
                   'image': 'fc-1.16.1:browser-links-v1:browser-console-v2:unknown-v9'},
            guard_socket='/run/guard.sock', vsock='/jail/browser.vsock',
            hostname={'policies': '/p', 'bindings': '/b'}, spawn=self.launcher.spawn,
            call=self.launcher.call, database=self.database, hostname_records=self.hostname_records,
            hostname_context=self.hostname_context)
        entry = labelled.bind(binding=self.binding, window=str(uuid4()), dispatch='fixture-dispatch',
                              deadline=self.binding['run_deadline'], reviewer=self.reviewer)
        config = json.loads((self.root / 'v2' / self.binding['run'] / 'private' / 'config.json').read_text())
        self.assertEqual((config['features'], entry['features']),
                         (['browser-console-v2'], ['browser-console-v2']))
        self.assertIn('browser.press', published_browser_tools(entry, self.binding, protocol_version=2))
        self.assertEqual(config['state'], {'owner': self.owner, 'generation': 3})
        for image in (None, 7, '', 'browser-console-v1:browser-console-v2x'):
            with self.subTest(image=image):
                self.assertEqual(browser_features(image), [])
        support = commercial_support()
        if support is not None:
            # docs/editions.md: the relay features that a tool kind of an extension adds.
            support.tool_kind_checks.launcher_features(self, RunBrowserToolLauncher, published_browser_tools)
        self.check_agent_session_needs_the_label_a_named_session_and_no_desktop()

    def check_agent_session_needs_the_label_a_named_session_and_no_desktop(self):
        """browser-agent-session-v1 reaches the service and worker only for a run that uses its session."""
        import json
        labelled = 'fc-1.16.1:browser-console-v2:browser-agent-session-v1'
        session, lock = str(uuid4()), {'socket': '/run/desktop-authority.sock'}
        for name, image, named, input_lock, own in (
                ('own', labelled, session, None, True), ('unnamed', labelled, None, None, False),
                ('desktop', labelled, session, lock, False),
                ('old-image', 'fc-1.16.1:browser-console-v2', session, None, False)):
            with self.subTest(name=name):
                launcher = RunBrowserToolLauncher(
                    root=self.root / name, python='/venv/bin/python', runtime='/runtime', worker_uid=5101,
                    worker_gid=5101, statement={'version': 1}, audit={'socket': '/run/audit.sock', 'uid': 5102},
                    dispatch={'socket': '/run/dispatch.sock', 'binding': {}, 'server_uid': 0},
                    state={'owner': self.owner, 'generation': 3, 'image': image},
                    guard_socket='/run/guard.sock', vsock='/jail/browser.vsock',
                    hostname={'policies': '/p', 'bindings': '/b'}, spawn=self.launcher.spawn,
                    call=self.launcher.call, database=self.database, hostname_records=self.hostname_records,
                    hostname_context=self.hostname_context)
                entry = launcher.bind(binding=self.binding, window=str(uuid4()), dispatch='fixture-dispatch',
                                      deadline=self.binding['run_deadline'], reviewer=self.reviewer,
                                      session=named, input_lock=input_lock)
                config = json.loads((self.root / name / self.binding['run'] / 'private' / 'config.json').read_text())
                self.assertEqual(config.get('session'), session if own else None)
                for features in (config['features'], entry['features']):
                    self.assertEqual('browser-agent-session-v1' in features, own)
                # An agent session has one page, so its run is offered no tab tools.
                self.assertEqual('browser.tabs' in published_browser_tools(entry, self.binding, protocol_version=2),
                                 not own)
        # A run beside the desktop, or with no session, never keeps the session label.
        from .browser_tool_launcher import run_features
        image = ['browser-console-v2', 'browser-agent-session-v1']
        for named, input_lock, expected in ((session, None, image), (session, lock, ['browser-console-v2']),
                                            (None, None, ['browser-console-v2'])):
            with self.subTest(named=named is not None, desktop=input_lock is not None):
                self.assertEqual(run_features(image, client=False, session=named, input_lock=input_lock), expected)
        support = commercial_support()
        if support is not None:
            # docs/editions.md: the tool kind features of a run come from the plugin.
            support.tool_kind_checks.launcher_session_features(self, session, lock)

    def test_v3_only_image_refuses_before_service_or_private_root_creation(self):
        root = self.root / 'invalid'
        with self.assertRaisesRegex(ProviderDenied, 'features'):
            RunBrowserToolLauncher(
                root=root, python='/venv/bin/python', runtime='/runtime', worker_uid=5101,
                worker_gid=5101, statement={'version': 1}, audit={'socket': '/run/audit.sock', 'uid': 5102},
                dispatch={'socket': '/run/dispatch.sock', 'binding': {}, 'server_uid': 0},
                state={'owner': self.owner, 'generation': 3, 'image': 'fc:browser-console-v3'},
                guard_socket='/run/guard.sock', vsock='/jail/browser.vsock',
                hostname={'policies': '/p', 'bindings': '/b'}, spawn=self.launcher.spawn,
                call=self.launcher.call)
        self.assertFalse(root.exists())
        self.assertEqual(self.processes, [])
        self.assertEqual(self.calls, [])

    def test_pilot_length_service_root_fits_unix_socket_limit(self):
        from .browser_tool_launcher import MAX_UNIX_PATH_BYTES
        pilot_root = Path('/srv/bw/service-265b4e34-bb8a-47eb-96c6-2310f56f7b2e')
        socket = pilot_root / 'b' / self.binding['run'] / 'b.sock'
        self.assertLessEqual(len(os.fsencode(socket)), MAX_UNIX_PATH_BYTES)
        old_socket = pilot_root / 'run' / 'browser-tools' / self.binding['run'] / 'browser-tools.sock'
        self.assertGreater(len(os.fsencode(old_socket)), MAX_UNIX_PATH_BYTES)

    def test_overlong_socket_path_fails_before_service_start(self):
        self.launcher.root = self.root / ('x' * 90)
        with self.assertRaisesRegex(ProviderDenied, 'Unix pathname limit'):
            self.bind()
        self.assertEqual(self.processes, [])

    def test_missing_prerequisites_declare_nothing_and_leave_no_service(self):
        self.assertIsNone(self.bind(window=None))
        self.assertIsNone(self.bind(binding={**self.binding, 'ceiling': ['browser:automate']}))
        self.assertEqual(self.processes, [])
        self.reply = ProviderDenied('Browser destination policy unavailable.')
        self.assertIsNone(self.bind())
        self.assertTrue(self.processes[0][2].terminated)
        self.assertEqual(self.launcher.runs, {})

    def test_a_service_that_never_listens_is_stopped(self):
        def dead(command, **options):
            process = FakeProcess(alive=False)
            self.processes.append((command, options, process))
            return process
        self.launcher.spawn = dead
        self.assertIsNone(self.bind())
        self.assertEqual(self.calls, [])

    def test_unbind_retires_the_binding_and_stops_the_service_even_if_the_reply_is_lost(self):
        self.bind()
        self.reply = ProviderDenied('Host service unavailable.')
        self.launcher.unbind(run=self.binding['run'])
        self.assertEqual(self.calls[-1][1], {'action': 'browser.unbind', 'run': self.binding['run']})
        self.assertTrue(self.processes[0][2].terminated)
        self.launcher.unbind(run=self.binding['run'])
        self.assertEqual(len(self.calls), 2)

    def current_records(self):
        records = SimpleNamespace(close_namespace=mock.Mock(),close=mock.Mock())
        self.launcher.database = dict(profile_fd=99,profile_sha256='0'*64)
        self.launcher.database_factory = SimpleNamespace(open_namespace=mock.Mock(return_value=records))
        return records

    def test_config_failure_before_spawn_closes_and_releases_namespace(self):
        records = self.current_records()
        original = OSError('Synthetic config persistence refusal')
        spawn = self.launcher.spawn = mock.Mock()
        with mock.patch('workspaces.browser_tool_launcher.json.dump',side_effect=original):
            with self.assertRaises(OSError) as caught:
                self.bind()
        self.assertIs(caught.exception,original)
        spawn.assert_not_called()
        records.close_namespace.assert_called_once()
        records.close.assert_called_once()
        self.assertEqual(self.launcher.namespaces,{})
        self.assertEqual(self.launcher.runs,{})

    def test_no_child_spawn_refusal_closes_and_releases_namespace(self):
        records = self.current_records()
        original = FileNotFoundError('Synthetic executable missing')
        self.launcher.spawn = mock.Mock(side_effect=original)
        with self.assertRaises(FileNotFoundError) as caught:
            self.bind()
        self.assertIs(caught.exception,original)
        records.close_namespace.assert_called_once()
        records.close.assert_called_once()
        self.assertEqual(self.launcher.namespaces,{})
        self.assertEqual(self.launcher.runs,{})

    def test_error_after_spawn_stops_child_before_namespace_close(self):
        from contextlib import contextmanager
        import builtins
        records = self.current_records()
        original = OSError('Synthetic stderr close refusal')
        @contextmanager
        def failing_close(*arguments,**options):
            with builtins.open(*arguments,**options) as stream:
                yield stream
            raise original
        with mock.patch('workspaces.browser_tool_launcher.open',failing_close,create=True):
            with self.assertRaises(OSError) as caught:
                self.bind()
        self.assertIs(caught.exception,original)
        self.assertTrue(self.processes[0][2].terminated)
        records.close_namespace.assert_called_once()
        records.close.assert_called_once()
        self.assertEqual(self.launcher.namespaces,{})
        self.assertEqual(self.launcher.runs,{})

    def test_uncertain_spawn_failure_preserves_open_namespace_and_releases_handle(self):
        records = self.current_records()
        original = RuntimeError('Synthetic launch outcome unavailable')
        self.launcher.spawn = mock.Mock(side_effect=original)
        with self.assertRaises(RuntimeError) as caught:
            self.bind()
        self.assertIs(caught.exception,original)
        records.close_namespace.assert_not_called()
        records.close.assert_called_once()
        self.assertEqual(self.launcher.namespaces,{})
        self.assertEqual(self.launcher.runs,{})

    def test_database_close_follows_confirmed_process_stop(self):
        self.bind()
        process = self.processes[0][2]
        checks = []
        def close_namespace():
            checks.append(process.poll())
        records = SimpleNamespace(close_namespace=close_namespace,close=lambda: checks.append('released'))
        self.launcher.namespaces[self.binding['run']] = records
        self.launcher.unbind(run=self.binding['run'])
        self.assertEqual(checks,[1,'released'])

    def test_unknown_process_stop_never_closes_database_namespace(self):
        import subprocess
        self.bind()
        process = self.processes[0][2]
        process.wait = mock.Mock(side_effect=subprocess.TimeoutExpired('browser',5))
        records = SimpleNamespace(close_namespace=mock.Mock(),close=mock.Mock())
        self.launcher.namespaces[self.binding['run']] = records
        with self.assertRaisesRegex(ProviderDenied,'retirement unconfirmed'):
            self.launcher.unbind(run=self.binding['run'])
        records.close_namespace.assert_not_called()
        records.close.assert_not_called()

    def test_database_close_failure_is_unconfirmed_retirement(self):
        self.bind()
        records = SimpleNamespace(close_namespace=mock.Mock(side_effect=ProviderDenied('Lost closure reply')),close=mock.Mock())
        self.launcher.namespaces[self.binding['run']] = records
        with self.assertRaisesRegex(ProviderDenied,'closure unconfirmed'):
            self.launcher.unbind(run=self.binding['run'])
        records.close.assert_called_once()


class NodePolicyContextTests(TestCase):
    def setUp(self):
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.run = str(uuid4())
        self.grant = {'owner': self.owner, 'generation': 3, 'run': self.run, 'node_revision': 9,
                      'permission_revision': 4,
                      'ceiling': ['model:respond', 'browser:automate', 'bot:dispatch'], 'expires_at': 1030.0}
        self.dispatch = mock.Mock()
        self.dispatch.check.side_effect = lambda run: deepcopy(self.grant)
        self.context = node_policy_context(self.dispatch, wall=lambda: 1000.0)
        self.authority = {'owner': self.owner, 'generation': 3, 'run': self.run}

    def test_current_grant_supplies_the_closed_policy_context(self):
        value = self.context(self.authority, {'action': 'read'})
        self.dispatch.check.assert_called_once_with(self.run)
        self.assertEqual(value, {
            'ceiling': ['bot:dispatch', 'browser:automate', 'model:respond'],
            'required_capability': 'bot:dispatch', 'restriction_revision': 4,
            'current_restriction_revision': 4, 'policy_revisions': {'node': 4},
            'current_policy_revisions': {'node': 4}, 'policy_effect': 'allow',
            'evaluated_at': 1000.0, 'expires_at': 1030.0, 'reevaluate_at': 1030.0})


    def test_connector_operation_grants_stay_out_of_the_browser_policy_input(self):
        """A world launched with provider writes carries dotted operation grants in
        the node ceiling; every browser decision refused as "Invalid frozen
        broker ceiling" on iteration 203 (2026-09-24)."""
        from .policy_decision import compile_policy_input
        self.grant['ceiling'] = ['bot:dispatch', 'browser:automate', 'connector:google:gmail.draft.create',
                                 'connector:google:drive.sheet.cell.update', 'desktop:window', 'model:respond']
        value = self.context(self.authority, {'action': 'navigate'})
        self.assertEqual(value['ceiling'], ['bot:dispatch', 'browser:automate', 'desktop:window', 'model:respond'])
        self.assertEqual(value['policy_effect'], 'allow')
        compiled = compile_policy_input(
            owner=self.owner, generation=3, run=self.run, dispatch=str(uuid4()), request=str(uuid4()),
            operation_class='computer-use', operation='browser.navigate', arguments={'url': 'https://example.com/'},
            destination='https://example.com/', audience=None, **{key: value[key] for key in value})
        self.assertEqual(compiled['ceiling'], value['ceiling'])

    def test_missing_capability_or_expired_grant_denies_and_a_foreign_grant_raises(self):
        self.grant['ceiling'] = ['browser:automate']
        self.assertEqual(self.context(self.authority, {})['policy_effect'], 'deny')
        self.grant.update(ceiling=['bot:dispatch'], expires_at=999.0)
        self.assertEqual(self.context(self.authority, {})['policy_effect'], 'deny')
        for change in ({'run': str(uuid4())}, {'generation': 4},
                       {'owner': {**self.owner, 'subject': str(uuid4())}}):
            self.grant.update(expires_at=1030.0, **change)
            with self.subTest(change=change), self.assertRaisesRegex(ProviderDenied, 'conflicts'):
                self.context(self.authority, {})
            self.grant.update(owner=self.owner, generation=3, run=self.run)

    def test_process_refuses_an_incomplete_configuration(self):
        from .browser_tool_service import PROCESS_FIELDS
        historical = dict.fromkeys(PROCESS_FIELDS - {'database', 'database_binding'}) | {'stores': {}}
        # A configuration without the hostname channel (before an internal issue) opens no store.
        unselected = dict.fromkeys(PROCESS_FIELDS - {'hostname_database', 'hostname_context'})
        # A host link and a local computer path together, or neither, is not a configuration.
        both = {**dict.fromkeys(PROCESS_FIELDS), 'guardian': {'socket': '/g'}, 'vsock': '/v',
                'link': {'relay': '/r', 'workspace': 'w', 'run': 'r'}}
        neither = {**dict.fromkeys(PROCESS_FIELDS), 'guardian': {'socket': None}, 'vsock': None}
        for config in (None, {}, {'socket': '/s'}, historical, unselected, both, neither):
            with self.subTest(config=config), self.assertRaisesRegex(ProviderDenied, 'Invalid'):
                browser_tool_process(config)


SLOT = str(uuid4())


class ChatHostBrowserTurnTests(TestCase):
    def host(self, **changes):
        from scripts.chat_host import ChatHost
        host = ChatHost.__new__(ChatHost)
        self.state = {'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}, 'generation': 4,
                      'uid': 7, 'boot_mode': 'automated'}
        store = SimpleNamespace(path=Path('/state/policies.sqlite3'))
        bindings = SimpleNamespace(path=Path('/state/bindings.sqlite3'))
        self.records = SimpleNamespace()
        world = SimpleNamespace(lifecycle=SimpleNamespace(store=store, binding_store=bindings,
                                                          hostname_records=self.records, mode='none'))
        host.backend = SimpleNamespace(hostname_egress=world, guard_socket=lambda state: Path('/run/guard-7-4.sock'),
                                       jail=lambda state: Path('/jail/w-4/root'))
        host.store = SimpleNamespace(inspect=lambda owner: dict(self.state))
        host.owner = 'owner'
        host.model = SimpleNamespace(browser_tools=True)
        # ADR 0300: the window belongs to the turn of the claim's slot.
        window = changes.pop('window', {'window': 'held-window'})
        host.turns = {}
        if window is not None:
            host.host_turn({'slot': SLOT}).window = window
        for name, value in changes.items():
            setattr(host, name, value)
        return host


    def test_turn_passes_the_trusted_image_label_for_relay_features(self):
        image = 'fc-1.16.1:browser-links-v1:browser-console-v2'
        self.state = None
        host = self.host()
        host.store = SimpleNamespace(inspect=lambda owner: {**self.state, 'image': image})
        browser = host.browser_turn({'generation': 4, 'slot': SLOT})['browser']
        self.assertEqual(browser['state'], {'owner': self.state['owner'], 'generation': 4, 'image': image})
        # The world's hostname records and this generation's context go to the launcher.
        from .hostname_egress_runtime import generation_context
        self.assertIs(browser['hostname_records'], self.records)
        self.assertEqual(browser['hostname_context'], generation_context(self.state, 'none'))
        # The run's admission slot reaches the launcher for the tool kinds of the plugin (docs/editions.md).
        slot = SLOT
        self.assertEqual(browser['run_slot'], slot)

    def test_turn_is_empty_without_the_flag_a_window_stores_or_the_same_generation(self):
        self.assertEqual(self.host(model=SimpleNamespace()).browser_turn({'generation': 4, 'slot': SLOT}), {})
        self.assertEqual(self.host(window=None).browser_turn({'generation': 4, 'slot': SLOT}), {})
        bare = SimpleNamespace(hostname_egress=None, guard_socket=None, jail=None)
        self.assertEqual(self.host(backend=bare).browser_turn({'generation': 4, 'slot': SLOT}), {})
        host = self.host()
        host.backend.hostname_egress.lifecycle.hostname_records = None
        self.assertEqual(host.browser_turn({'generation': 4, 'slot': SLOT}), {})
        self.assertEqual(self.host().browser_turn({'generation': 5, 'slot': SLOT}), {})
        host = self.host()
        self.state['boot_mode'] = 'desktop'
        self.assertEqual(host.browser_turn({'generation': 4, 'slot': SLOT}), {})
        # ADR 0110 (2026-11-14): a run beside the member's desktop shares its browser and window.
        coexisting = {'generation': 4, 'slot': SLOT, 'channel_class': 'coexisting'}
        self.assertEqual(host.browser_turn(coexisting), {})
        host.turns[SLOT].window = {'window': 'member-window', 'channel_class': 'coexisting'}
        browser = host.browser_turn(coexisting)['browser']
        self.assertEqual((browser['window'], browser['shared']), ('member-window', True))
        # Dev, 2026-11-14: a desktop boot records no boot mode, and its shared run had no browser.
        del self.state['boot_mode']
        self.assertTrue(host.browser_turn(coexisting)['browser']['shared'])
        self.state['boot_mode'] = 'desktop'
        self.assertEqual(host.browser_turn({'generation': 4, 'slot': SLOT}), {})
        self.state['boot_mode'] = 'automated'
        self.assertNotIn('shared', host.browser_turn(coexisting)['browser'])


class WireTests(SelectedHostnameStores, TestCase):
    """The service over real Unix sockets: guardian, audit, relay and reviewer
    are small fakes speaking the real framing; the stores are real."""
    selected_modules = ('test_browser_tool_service',)

    def setUp(self):
        import json
        import socket
        import threading
        from .alignment import _result, _reviewed
        from .browser_console import BrowserConsole, BrowserToolClient, browser_host_tools
        from .browser_destination import GenerationDestinations
        from .browser_review import BrowserReviewStore
        from testing.review_fixture_records import fixture_review_store
        from .browser_tool_service import BrowserToolService
        from testing.policy_fixture_records import fixture_policy_store
        from .reviewer_adapters import required_action_reviewer
        from .reviewer_transport import ReviewerConnectionHandler
        from .test_browser_tool_service import NOW, GenerationStores
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        root.chmod(0o700)
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.run, self.window = str(uuid4()), str(uuid4())
        self.forwarded, self.audit, self.reviewed = [], [], []
        self.stop = threading.Event()
        self.addCleanup(self.stop.set)

        def serve(path, answer):
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(path))
            listener.listen(8)
            listener.settimeout(.1)
            self.addCleanup(listener.close)

            def loop():
                while not self.stop.is_set():
                    try:
                        connection, _ = listener.accept()
                    except (TimeoutError, OSError):
                        continue
                    with connection:
                        try:
                            answer(connection)
                        except Exception:
                            pass
            threading.Thread(target=loop, daemon=True).start()

        def line_service(respond):
            def answer(connection):
                request = json.loads(connection.makefile('rb').readline())
                connection.sendall((json.dumps({'ok': True, 'result': respond(request)}) + '\n').encode())
            return answer

        status = {'active': True, 'window': self.window, 'mode': 'held', 'dispatch': 'fixture-dispatch',
                  'owner': self.owner, 'generation': 3}
        serve(root / 'guard.sock', line_service(lambda request: dict(status)))

        def audit(request):
            self.audit.append(request)
            return request.get('event', str(uuid4())) if request['action'] == 'reserve' else True
        serve(root / 'audit.sock', line_service(audit))

        def relay(connection):
            stream = connection.makefile('rb')
            if stream.readline() != b'CONNECT 5000\n':
                return
            connection.sendall(b'OK 1073741824\n')
            request = json.loads(stream.readline())
            self.forwarded.append(request)
            result = ({'url': 'https://portal.example.com/', 'title': 'Portal', 'text': 'Invoices'}
                      if request['action'] == 'read' else {})
            connection.sendall((json.dumps({'ok': True, 'result': result}) + '\n').encode())
        serve(root / 'browser.vsock', relay)

        statement = {'published': True, 'version': 2, 'guidance': 'Protect customer trust.'}
        binding = {'owner': self.owner, 'generation': 3, 'run': self.run, 'policy_input_digest': 'a' * 64}

        def evaluate(statement, *, subject, content, operation, mode):
            self.reviewed.append(content)
            return _result(statement['version'], _reviewed(subject, content, operation),
                           decision='pass', mode=mode, reason='Synthetic wire review.')
        handler = ReviewerConnectionHandler(client_uid=frozenset({os.getuid()}), binding=binding,
                                            statement=statement, evaluator=evaluate)
        serve(root / 'reviewer.sock', handler.handle)

        self.now = NOW + 10
        stores = GenerationStores(self, self.owner).install()
        self.grant = {'owner': self.owner, 'generation': 3, 'run': self.run, 'node_revision': 4,
                      'permission_revision': 2, 'ceiling': ['bot:dispatch', 'browser:automate'], 'expires_at': self.now + 30}
        dispatch = mock.Mock()
        dispatch.check.side_effect = lambda run: deepcopy(self.grant)
        uid = os.getuid()
        console = BrowserConsole(
            {'owner': self.owner, 'generation': 3}, str(root / 'guard.sock'), str(root / 'audit.sock'),
            str(root / 'browser.vsock'),
            action_reviewer=required_action_reviewer(statement, action_class='computer-use',
                                                     path=str(root / 'reviewer.sock'), service_uid=uid,
                                                     binding=binding),
            review_store=fixture_review_store(BrowserReviewStore, statement),
            policy_store=fixture_policy_store(capacity=64),
            policy_context=node_policy_context(dispatch, wall=lambda: self.now), wall=lambda: self.now,
            guardian_uid=uid, audit_uid=uid)
        self.service = BrowserToolService(
            console, GenerationDestinations(stores.policies, stores.bindings, wall=lambda: self.now),
            worker_uid=uid + 1, controller_uid=uid, wall=lambda: self.now,
            shared_visible=False,
            reviewer=lambda path, service_uid, binding: required_action_reviewer(
                statement, action_class='computer-use', path=path, service_uid=service_uid, binding=binding))
        self.service.handle({'action': 'browser.bind', 'run': self.run, 'window': self.window,
                             'dispatch': 'fixture-dispatch', 'deadline': self.now + 100,
                             'reviewer': {'socket': str(root / 'reviewer.sock'), 'uid': uid, 'binding': binding}},
                            uid)
        # The worker's client, delivered to the service's handler as its own uid.
        client = BrowserToolClient('/unused', service_uid=uid,
                                   call=lambda path, message, **options: self.service.handle(message, uid + 1))
        self.tools = browser_host_tools(client)

    def call(self, name, **arguments):
        import json
        return json.loads(self.tools[name]['execute'](
            {'owner': self.owner, 'generation': 3, 'run': self.run}, {},
            {'id': str(uuid4()), 'name': name, 'arguments': arguments}))

    def test_navigate_then_read_crosses_every_real_socket_once(self):
        self.assertEqual(self.call('browser.navigate', url='https://portal.example.com/invoices'), NAVIGATED)
        self.assertEqual(self.call('browser.read')['text'], 'Invoices')
        self.assertEqual([item['action'] for item in self.forwarded], ['navigate', 'read'])
        self.assertEqual([item['operation'] for item in self.reviewed], ['browser.navigate', 'browser.read'])
        self.assertEqual([item['outcome'] for item in self.audit if item['action'] == 'finish'],
                         ['created', 'created'])

    def test_a_grant_without_the_capability_denies_before_review_or_relay(self):
        self.grant['ceiling'] = ['browser:automate']
        with self.assertRaises(ProviderDenied):
            self.call('browser.navigate', url='https://portal.example.com/')
        self.assertEqual((self.forwarded, self.reviewed), ([], []))
