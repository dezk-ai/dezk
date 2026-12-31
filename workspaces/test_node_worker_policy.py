"""Worker startup with real node reads; launcher process and model gate are fakes."""
from copy import deepcopy
from contextlib import nullcontext
from dataclasses import asdict
import json
import os
import socket
import sys
from pathlib import Path
import time
from uuid import uuid4
from types import SimpleNamespace
from threading import Lock
from unittest import mock

from scripts import published_model_worker as worker
from .denials import DiagnosticDenied
from .firecracker import ProviderDenied
from .model_node_policy import configured_node_policy
from . import test_model_node_policy as node_tests
from .test_profiles import ollama_endpoint
from testing.edition_test_support import as_open_edition


class NodeWorkerPolicyFixture(node_tests.NodeModelPolicyFixture):

    def setUp(self):
        super().setUp()
        self.now = int(time.time() * 1000)
        from dataclasses import replace
        self.session = replace(self.session, expires_at_ms=self.now + 30_000)
        self.grant.update(expires_at=self.now / 1000 + 30, run_deadline=self.now / 1000 + 120)
        self.config = {
            'root': str(self.root), 'binding': self.grant, 'targets': {},
            'model_protocol_version': 2,
            # docs/editions.md decision 5: an open worker takes NullAudit and no model audit target.
            'edition': 'open',
            'model_transport': 'endpoint', 'model_endpoint': ollama_endpoint(),
            'node_policy': {'socket': str(self.path), 'binding': asdict(self.binding),
                            'server_uid': os.getuid(), 'ceiling': ['model:respond']},
            # The worker opens only the selected PostgreSQL host gate; tests patch it inline.
            'host_gate': {'profile_fd': -1, 'profile_sha256': '0' * 64},
        }
        # The worker's model audit is not under test here (test_token_usage_writer checks it): only an open tree takes
        # the open worker's NullAudit, and this fixture also runs in a tree with extensions.
        self.enterContext(mock.patch.object(worker, 'configured_model_audit', return_value=None))


class _SelectedGate:
    """Patch the selected host gate with a synchronous mock behind the inline adapter."""

    def __enter__(self):
        from workspaces.async_host_gate import InlineAsyncHostGate
        inner = mock.MagicMock()
        inner.idle.return_value = True
        self.patcher = mock.patch.object(worker, 'SelectedAsyncHostGate',
                                         side_effect=lambda *args, **kwargs: InlineAsyncHostGate(inner))
        constructor = self.patcher.__enter__()
        constructor.inner = inner
        return constructor

    def __exit__(self, *exc):
        return self.patcher.__exit__(*exc)


class NodeWorkerPolicyTests(NodeWorkerPolicyFixture):
    def test_absent_mode_alone_returns_legacy_selection(self):
        self.assertIsNone(configured_node_policy({}))
        for value in (None, {}, False):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                configured_node_policy({**self.config, 'node_policy': value})

    def test_mixed_foreign_or_malformed_configuration_is_denied(self):
        invalid = [dict(self.config, managed_policy={}), dict(self.config, model_protocol_version=True)]
        for field, value in [('socket', 'relative.sock'), ('server_uid', True),
                              ('ceiling', ['model:respond', 'model:respond']),
                              ('binding', {**asdict(self.binding), 'tenant': str(uuid4())})]:
            invalid.append({**self.config, 'node_policy': {**self.config['node_policy'], field: value}})
        for config in invalid:
            with self.subTest(config=config), self.assertRaises(ProviderDenied):
                configured_node_policy(config)

    async def test_worker_reaches_session_without_managed_consumer_or_receiver(self):
        self.install(revision=2, restriction=1)
        with _SelectedGate() as gate, \
             mock.patch.object(worker, 'resolve_statement', side_effect=ProviderDenied('session reached')), \
             mock.patch('builtins.print'):
            with self.assertRaisesRegex(ProviderDenied, 'session reached'):
                await worker.run(self.config, -1)
        gate.inner.close.assert_called_once()
        report = json.loads((self.root / 'report.json').read_text())
        self.assertEqual(report['failure_stage'], 'published-session')
        self.assertTrue(report['node_policy'])
        self.assertFalse(report['managed_policy'])
        # The policy's revision is the restriction mark, not the publisher cycle.
        self.assertEqual(report['node_policy_revision'], 1)
        self.assertFalse((self.root / 'managed-policy').exists())

        # Worker report persists parent trajectory_facts and delegated child diagnostics even on failure/cancel.
        import asyncio
        for failure in (ProviderDenied('turn failed'), asyncio.CancelledError()):
            child = SimpleNamespace(
                tool_routing_reasons=[], argument_refusals=[], follow_through_corrections=[],
                follow_through_count=0, ending_checks=[{'round': 2, 'verdict': 'not_finished'}],
                provider_retries=[{'round': 2, 'status': 502}],
                trajectory_facts={'tool_calls': 1, 'tool_errors': 1, 'tool_errors_unrecovered': 1,
                                  'repeated_tool_calls': 0},
                hidden_context={}, repeat_stop=None,
                round_timings=[{'round': 2, 'provider_seconds': 0.5, 'review_seconds': 0.0,
                                'alignment_seconds': 0.0, 'host_seconds': 0.1}],
                reply_observations=[], last_failure=None, last_review_failure=None, last_diagnostic=None,
            )
            fake_broker = SimpleNamespace(
                tool_routing_reasons=['unknown-name'], argument_refusals=[],
                follow_through_corrections=[], follow_through_count=0,
                ending_checks=[{'round': 1, 'verdict': 'finished'}],
                provider_retries=[{'round': 1, 'status': 503}],
                trajectory_facts={'tool_calls': 2, 'tool_errors': 1, 'tool_errors_unrecovered': 1,
                                  'repeated_tool_calls': 1},
                hidden_context={}, repeat_stop=None, round_timings=[], reply_observations=[],
                last_failure={'code': 'model_service_error', 'stage': 'stream'},
                last_review_failure=None, last_diagnostic=None,
                _delegations={(str(uuid4()), 0): {'broker': child, 'refused': False}},
            )
            fake_ledger = mock.MagicMock()
            fake_ledger.open_worker_state.return_value = (mock.MagicMock(), mock.MagicMock())
            sock_a, sock_b = socket.socketpair()
            self.addCleanup(sock_b.close)
            with _SelectedGate(), \
                 mock.patch.object(worker, 'resolve_statement', return_value={'version': 1}), \
                 mock.patch.object(worker, 'configured_model_session', return_value=mock.MagicMock()), \
                 mock.patch.object(worker, 'open_model_ledger', return_value=fake_ledger), \
                 mock.patch.object(worker, 'assemble', return_value=SimpleNamespace(
                     broker=fake_broker, transport=SimpleNamespace(timings=[], gate_timings=None))), \
                 mock.patch.object(worker, 'serve_turn_v2', side_effect=failure), \
                 mock.patch('builtins.print'):
                with self.assertRaises(type(failure)):
                    await worker.run(self.config, sock_a.detach())
            saved = json.loads((self.root / 'report.json').read_text())
            self.assertEqual(saved['trajectory_facts'], fake_broker.trajectory_facts)
            self.assertEqual(saved['provider_retries'], fake_broker.provider_retries)
            self.assertEqual(saved['ending_checks'], fake_broker.ending_checks)
            self.assertEqual(len(saved['delegations']), 1)
            self.assertEqual(saved['delegations'][0]['round_timings'], child.round_timings)
            self.assertEqual(saved['delegations'][0]['provider_retries'], child.provider_retries)
            self.assertEqual(saved['delegations'][0]['ending_checks'], child.ending_checks)
            self.assertEqual(saved['delegations'][0]['trajectory_facts'], child.trajectory_facts)

    async def test_scripted_local_tools_worker_uses_node_policy_without_legacy_receiver(self):
        self.install(revision=2, restriction=1)
        config = {**self.config, 'local_tools': True, 'model_transport': None, 'model_endpoint': None}
        with _SelectedGate(), \
             mock.patch.object(worker, 'resolve_statement', side_effect=ProviderDenied('scripted session reached')), \
             mock.patch('builtins.print'):
            with self.assertRaisesRegex(ProviderDenied, 'scripted session reached'):
                await worker.run(config, -1)
        report = json.loads((self.root / 'report.json').read_text())
        self.assertTrue(report['node_policy'] and report['scripted_local_tools'])
        self.assertFalse(report['managed_policy'] or report['real_model'])
        self.assertEqual(report['failure_stage'], 'published-session')
        self.assertFalse((self.root / 'managed-policy').exists())

    async def test_unapplied_node_stops_before_session_without_fallback(self):
        with _SelectedGate(), \
             mock.patch.object(worker, 'resolve_statement') as statement, \
             mock.patch('builtins.print'):
            with self.assertRaises(ProviderDenied):
                await worker.run(self.config, -1)
        statement.assert_not_called()
        report = json.loads((self.root / 'report.json').read_text())
        self.assertEqual(report['failure_stage'], 'node-policy-startup')

    async def test_mixed_configuration_fails_before_gate_or_audit(self):
        # The worker starts no audit process of its own; the gate is the first service it opens.
        with _SelectedGate() as gate:
            with self.assertRaises(ProviderDenied):
                await worker.run({**self.config, 'managed_policy': {}}, -1)
        gate.assert_not_called()

    def live_fixture(self):
        with mock.patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'scripts'), *sys.path]):
            from scripts import published_bot_model_fixture as launcher
        fixture = object.__new__(launcher.LiveModelFixture)
        fixture.completed_reviewer_runs = {}
        fixture.remote_workers = {}
        fixture.root, fixture.roots = self.root, {}
        fixture.serving_images = {}
        fixture.node_policy = mock.Mock(return_value=deepcopy(self.config['node_policy']))
        fixture.owner = SimpleNamespace(tenant=self.binding.tenant)
        fixture.experiment = SimpleNamespace(args=SimpleNamespace(interactive_seconds=0, web=False, model=True,
                                                local_tools=False, guest_tools=False,
                                                principal_topology='single-tenant'),
                                            custody_uid=os.getgid(), processes={})
        fixture.targets = {}
        fixture.local_tools = fixture.guest_tools = fixture.connector_tools = False
        fixture.node_dispatch = {key: self.config['node_policy'][key]
                                 for key in ('socket', 'binding', 'server_uid')}
        fixture.host_browser_tools = fixture.host_connector_tools = None
        # ADR 0200: no built-in model; the registry answers the company's registered endpoint.
        endpoint = {'revision': 1, 'label': 'gpu-vllm', 'kind': 'openai', 'base_url': 'https://spark.example.test',
                    'model': 'qwen3.8-flash-next', 'context_tokens': 131072, 'max_output_tokens': 4096,
                    'digest': None, 'key': None}
        fixture.model_selection = lambda tenant, subject, bot=None: {
            'tenant': tenant, 'revision': 1, 'transport': 'endpoint', 'local_model': None, 'endpoint': endpoint}
        fixture.launch = launcher.launch_model(key_store=False)
        fixture.schedules_offered = lambda: False
        fixture.room_files_offered = lambda: False
        fixture.statement_envelope = lambda *args: {}
        fixture.company_statement_public_key = ''
        fixture.account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        fixture.reviewers = mock.Mock()
        fixture.reviewers.get.return_value.turn.return_value = nullcontext(
            {'socket': '/run/reviewer.sock', 'uid': 0, 'binding': {'run': self.grant['run']}})
        fixture.python, fixture.runtime = 'python', str(self.root)
        return launcher, fixture

    def test_launcher_node_mode_skips_policy_socket_and_delivery(self):
        self.enterContext(as_open_edition())
        launcher, fixture = self.live_fixture()
        run = mock.Mock()
        run.authorize.return_value = deepcopy(self.grant)
        channel, guest = socket.socketpair()
        self.addCleanup(channel.close)
        self.addCleanup(guest.close)
        guest_fd = channel.fileno()
        launch_lock = Lock()
        with mock.patch.object(launcher, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
             mock.patch.object(launcher.subprocess, 'Popen') as process:
            process.return_value.communicate.return_value = (b'{"completed":true,"host_gate_idle":true}', b'')
            process.return_value.returncode = 0
            def start_worker(*args, **kwargs):
                self.assertTrue(launch_lock.locked())
                self.assertEqual(channel.fileno(), guest_fd)
                return process.return_value

            process.side_effect = start_worker
            result = fixture.model(channel, run, launch_lock=launch_lock)
        self.assertTrue(result['completed'])
        self.assertEqual(process.call_args.kwargs['pass_fds'], (guest_fd,))
        self.assertEqual(process.call_args.args[0][-2:], ['--guest-fd', str(guest_fd)])
        saved = json.loads((self.root / 'model-worker.json').read_text())
        self.assertNotIn('managed_policy', saved)
        self.assertEqual(saved['node_policy'], self.config['node_policy'])
        self.assertEqual(saved['reviewer_action_class'], 'connector')
        self.assertIn('independent_shell_reviewer', saved)
        fixture.node_policy.assert_called_once_with(self.grant)
        self.assertFalse((self.root / 'policy-supervisor.sock').exists())

        self.assertEqual(channel.fileno(), -1)
        with mock.patch.object(launcher, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
             mock.patch.object(launcher.subprocess, 'Popen',
                               side_effect=ValueError('bad value(s) in fds_to_keep')) as process:
            with self.assertRaises(DiagnosticDenied) as refused:
                fixture.model(channel, run, launch_lock=launch_lock)
        self.assertEqual(refused.exception.diagnostic['code'], 'worker-unavailable')
        process.assert_not_called()
        self.assertFalse((self.root / 'turns' / (self.grant['run'] + '.json')).exists())

    def test_conflicting_capability_flags_refuse_before_authorization(self):
        for name, attribute in (('local_tools', 'local_tools'),
                                ('guest_tools', 'guest_tools'), ('web', 'connector_tools')):
            for actual in (False, True):
                with self.subTest(capability=name, actual=actual):
                    launcher, fixture = self.live_fixture()
                    setattr(fixture.experiment.args, name, not actual)
                    setattr(fixture, attribute, actual)
                    fixture.room_answer = mock.Mock()
                    run = mock.Mock()
                    with mock.patch.object(launcher.subprocess, 'Popen') as process:
                        with self.assertRaisesRegex(ProviderDenied, 'Handoff capability selection conflicts'):
                            fixture.model(mock.Mock(), run)
                    run.authorize.assert_not_called()
                    fixture.room_answer.assert_not_called()
                    fixture.reviewers.get.assert_not_called()
                    process.assert_not_called()

    def test_guest_tools_turn_keeps_registered_model_controls_and_node_delivery(self):
        # docs/editions.md: the open controls; a launch service checks the controls that its part adds.
        self.enterContext(as_open_edition())
        for revision, images in ((None, False), ('base:workspace-images-v1', True),
                                 ('base:workspace-images-v10', False)):
            with self.subTest(revision=revision):
                launcher, fixture = self.live_fixture()
                fixture.guest_tools = fixture.experiment.args.guest_tools = True
                fixture.experiment.args.browser_tools = False
                modes = {'shell': 'required', 'automation': 'required', 'connector': 'off'}
                controls = {'review_modes': modes, 'review_model': {'published': 'review'},
                            'sovereign': {'protection': 'on'}, 'spend_caps': {'caps': 'published'}}
                fixture.turn_settings = mock.Mock(return_value=deepcopy(controls))
                channel = mock.Mock()
                if revision is not None:
                    fixture.serving_images[channel] = revision
                run = mock.Mock()
                run.authorize.return_value = deepcopy(self.grant)
                with mock.patch.object(launcher, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
                        mock.patch.object(launcher.subprocess, 'Popen') as process:
                    process.return_value.communicate.return_value = (b'{"completed":true,"host_gate_idle":true}', b'')
                    process.return_value.returncode = 0
                    fixture.model(channel, run)
                saved = json.loads((self.root / 'model-worker.json').read_text())
                self.assertTrue(saved['guest_tools'])
                self.assertFalse(saved['local_tools'])
                self.assertIs(saved['host_workspace_image_tools'], images)
                self.assertEqual(saved['model_endpoint']['base_url'], 'https://spark.example.test')
                self.assertEqual(saved['node_policy'], self.config['node_policy'])
                self.assertNotIn('managed_policy', saved)
                self.assertIsNone(saved['host_browser_tools'])
                # docs/editions.md: the other controls reach the worker only through a launch service's part.
                for field, expected in controls.items():
                    if field in ('review_modes', 'review_model'):
                        self.assertEqual(saved[field], expected)
                    else:
                        self.assertNotIn(field, saved)
                fixture.turn_settings.assert_called_once()
                fixture.node_policy.assert_called_once_with(self.grant)
                fixture.reviewers.get.return_value.turn.assert_called_once()
                process.assert_called_once()
        # ADR 0300: a reviewer serves one turn at a time. A turn that runs beside another of the workspace claims
        # the next reviewer of it; a released one is taken again; a replay claims the one that served its run.
        workspace = self.grant['owner']['workspace']
        first, second = fixture.claim_reviewer(workspace, 'run-1'), fixture.claim_reviewer(workspace, 'run-2')
        self.assertEqual((first[0], first[2], second[0]), (workspace, False, workspace + ':1'))
        fixture.release_reviewer(workspace)
        self.assertEqual(fixture.claim_reviewer(workspace, 'run-3')[0], workspace)
        fixture.release_reviewer(workspace + ':1')
        fixture.completed_reviewer_runs[workspace] = ('run-2', workspace + ':1')
        replayed = fixture.claim_reviewer(workspace, 'run-2')
        self.assertEqual((replayed[0], replayed[2]), (workspace + ':1', True))
        # The computer stopped: a reviewer that no turn holds ends and leaves the required services first; a held one
        # and another workspace's stay.
        held, idle, other = (mock.Mock() for _ in range(3))
        fixture.reviewers.entries = {workspace: idle, workspace + ':1': held, 'other': other}
        fixture.release_reviewer(workspace)
        names = ['reviewer-' + workspace[:8], 'reviewer-' + workspace[:8] + ':1', 'reviewer-other']
        fixture.experiment.processes = dict.fromkeys(names)
        fixture.experiment.cleanup_callbacks = [idle.close, held.close]
        required = []
        # A replay that starts while its reviewer ends does not get that reviewer: both read the completed run
        # under the lock of the claims.
        locked = self

        class Completed(dict):
            def get(self, *args):
                locked.assertTrue(launcher._REVIEWER_CLAIMS.locked())
                return super().get(*args)
        fixture.completed_reviewer_runs = Completed({workspace: ('run-3', workspace)})

        def drop(key):
            required.append((key, list(fixture.experiment.processes)))
            late = fixture.claim_reviewer(workspace, 'run-3')
            self.assertEqual((late[0], late[2]), (workspace + ':2', False))
            fixture.release_reviewer(late[0])
        fixture.reviewers.drop.side_effect = drop
        fixture.release_idle_reviewers(workspace)
        self.assertEqual(required, [(workspace, names[1:])])
        self.assertEqual(fixture.experiment.cleanup_callbacks, [held.close])
        self.assertEqual(fixture.claim_reviewer(workspace, 'run-4')[0], workspace)

    def test_scripted_web_workload_keeps_published_settings(self):
        # docs/editions.md: the open controls; a launch service checks the controls that its part adds.
        self.enterContext(as_open_edition())
        launcher, fixture = self.live_fixture()
        fixture.local_tools = fixture.experiment.args.local_tools = True
        fixture.connector_tools = fixture.experiment.args.web = True
        modes = {'shell': 'advisory', 'connector': 'off'}
        settings = {'review_model': {'published': 'review'}, 'sovereign': {'protection': 'on'},
                    'spend_caps': {'caps': 'published'}}
        # docs/editions.md decision 2g: the open edition's published company prices reach the worker as its company rates.
        own = {'m': {'input': 1, 'output': 2, 'cache_read': 0, 'cache_write': 1}}
        for prices in ({}, {'prices': own}):
            fixture.turn_settings = lambda binding, *, _prices=prices, **options: {'review_modes': modes, **settings, **_prices}
            run = mock.Mock()
            run.authorize.return_value = deepcopy(self.grant)
            with mock.patch.object(launcher, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
                 mock.patch.object(launcher.subprocess, 'Popen') as process:
                process.return_value.communicate.return_value = (b'{"completed":true,"host_gate_idle":true}', b'')
                process.return_value.returncode = 0
                fixture.model(mock.Mock(), run)
            saved = json.loads((self.root / 'model-worker.json').read_text())
            self.assertEqual(saved['review_modes'], modes)
            for field, value in settings.items():
                self.assertEqual(saved.get(field), value if field == 'review_model' else None)
            self.assertEqual(saved.get('company_rates'), prices.get('prices'))
            process.assert_called_once()


    def test_browser_tools_bind_one_service_for_a_granted_run_and_unbind_after(self):
        self.enterContext(as_open_edition())
        # ADR 0243: the host's question uses the same content reads as the turn, with a queued claim.
        launcher, fixture = self.live_fixture()
        fixture.guest_tools, fixture.local_tools = True, False
        fixture.targets = {'content': {'socket': '/content', 'uid': 0}}
        owner = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        claim = {'owner': owner, 'context': {'conversation': str(uuid4()), 'message': str(uuid4())}}

        # Another host's turn that reads its own agent during this read does not change this choice.
        from uuid import UUID
        for answer, expected in (({}, False), ({'deferred': True}, True), ({'kind': 'admin_assistant', 'deferred': True}, True)):
            def content(_socket, request, *, _answer=answer, **_options):
                if request['action'] == 'room.turn':
                    return {'asker': None}
                return {'bot': str(uuid4()), **_answer}

            def other_turn(value, *, _expected=expected):
                fixture.run_bot_deferred = not _expected
                return UUID(value)

            with mock.patch.object(launcher, 'rpc', side_effect=content), mock.patch.object(
                    launcher, 'UUID', side_effect=other_turn):
                self.assertIs(fixture.defers(claim), expected)
        # A room turn follows its agent's answer as well.
        room = {'asker': None, 'turn': str(uuid4())}
        with mock.patch.object(launcher, 'rpc', side_effect=lambda _socket, request, **_options: (
                room if request['action'] == 'room.turn' else {'bot': str(uuid4()), 'deferred': True})):
            self.assertIs(fixture.defers(claim), True)
        from contextlib import contextmanager
        launcher, fixture = self.live_fixture()
        fixture.guest_tools = fixture.experiment.args.guest_tools = True
        fixture.browser_tools = True
        fixture.node_dispatch = {'socket': '/run/dispatch.sock', 'binding': {}, 'server_uid': 0}
        fixture.experiment.root = self.root
        fixture.experiment.audit_config, fixture.experiment.audit_uid = {'socket': '/run/audit.sock'}, 5102
        handle = {'socket': '/run/reviewer.sock', 'uid': 0, 'binding': {'run': self.grant['run']}}
        turns = []

        @contextmanager
        def turn(config):
            turns.append(config['reviewer_action_class'])
            yield handle
        fixture.reviewers = mock.Mock()
        fixture.reviewers.get.return_value.turn = turn
        browser = {'state': {'owner': self.grant['owner'], 'generation': self.grant['generation']},
                   'guard_socket': '/run/guard.sock', 'vsock': '/jail/browser.vsock',
                   'hostname': {'policies': '/p.sqlite3', 'bindings': '/b.sqlite3'},
                   'window': str(uuid4()), 'dispatch': 'fixture-dispatch'}
        entry = {'enabled': True, 'owner': self.grant['owner'], 'generation': self.grant['generation'],
                 'run': self.grant['run'], 'service': {'socket': '/run/browser-tools.sock', 'uid': 0}}
        # A room turn binds no browser service, deferred or not.
        # The choice of the agent's owner names the agent's own browser session for the run; without it
        # none is named. One read of the run's bot serves the session and the site logins.
        agent = str(uuid4())
        for ceiling, bound, room_turn, own in ((['browser:automate'], False, None, False),
                                               (['bot:dispatch'], True, None, False), (['bot:dispatch'], True, None, True),
                                               (['bot:dispatch'], False, str(uuid4()), False)):
            with self.subTest(ceiling=ceiling, room=room_turn is not None, own=own), mock.patch.object(
                    fixture, 'room_answer', return_value=None if room_turn is None else {'asker': None, 'turn': room_turn}), mock.patch.object(
                    fixture, 'run_bot', return_value=(agent, None, False, own)), mock.patch.object(
                    fixture, 'turn_bot', side_effect=AssertionError('a second read of the run\'s bot')):
                grant = {**deepcopy(self.grant), 'ceiling': ceiling}
                run = mock.Mock()
                run.authorize.return_value = grant
                turns.clear()
                with mock.patch.object(launcher, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
                     mock.patch.object(launcher.subprocess, 'Popen') as process, \
                     mock.patch('workspaces.worker_assembly.resolve_statement', return_value={'version': 1}), \
                     mock.patch('workspaces.browser_tool_launcher.RunBrowserToolLauncher') as tools:
                    tools.return_value.bind.return_value = entry
                    process.return_value.communicate.return_value = (b'{"completed":true,"host_gate_idle":true}', b'')
                    process.return_value.returncode = 0
                    fixture.model(mock.Mock(), run, browser=browser)
                saved = json.loads((self.root / 'model-worker.json').read_text())
                self.assertEqual(saved['host_browser_tools'], entry if bound else None)
                self.assertEqual('computer-use' in turns[0], bound)
                if bound:
                    options = tools.call_args.kwargs
                    self.assertEqual((options['guard_socket'], options['vsock'], options['worker_uid']),
                                     ('/run/guard.sock', '/jail/browser.vsock', os.getuid()))
                    tools.return_value.bind.assert_called_once_with(
                        binding=grant, window=browser['window'], dispatch='fixture-dispatch',
                        deadline=grant['run_deadline'], reviewer=handle, client_entry=None, input_lock=None,
                        session=agent if own else None)
                    tools.return_value.unbind.assert_called_once_with(run=grant['run'])
                else:
                    tools.assert_not_called()
        # ADR 0243, an internal change: a deferred turn binds at attach; in the open edition the worker declares only its open
        # browser tools and adds no extension tool feature.
        from workspaces.browser_console import BROWSER_CONSOLE_V2, BROWSER_HERMES
        labels = [BROWSER_CONSOLE_V2, BROWSER_HERMES]
        run = mock.Mock(deferred=True, deferred_image='base:deferred', deferred_revision='base:' + ':'.join(labels))
        run.authorize.return_value = grant = {**deepcopy(self.grant), 'ceiling': ['bot:dispatch']}
        # docs/editions.md: the model host adds the turn configuration of each tool kind to the worker
        # configuration, and the worker gives that configuration to the worker settings of each kind. This kind is a
        # fixture, beside the kinds of the edition.
        from workspaces import extensions, worker_assembly
        registry = extensions.registry
        kind = {'id': 'fixture-kind', 'surface': 'agent', 'declarations': lambda context: (), 'executors': {},
                'turn_configuration': lambda host, binding, *turn: {'fixture_kind': binding['run']},
                'worker_settings': lambda broker, config: setattr(broker, 'fixture_kind', config['fixture_kind'])}
        with as_open_edition():
            kinds = extensions.Registry('tools', [kind])
            with mock.patch.object(fixture, 'room_answer', return_value=None), mock.patch.object(
                    fixture, 'run_bot', return_value=(agent, None, False, False)), \
                 mock.patch.object(launcher, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
                 mock.patch.object(launcher.subprocess, 'Popen') as process, \
                 mock.patch.object(extensions, 'registry', side_effect=lambda name, *options: (
                     kinds if name == 'tools' else registry(name, *options))), \
                 mock.patch('workspaces.browser_tool_launcher.RunBrowserToolLauncher') as tools:
                process.return_value.communicate.return_value = (b'{"completed":true,"host_gate_idle":true}', b'')
                process.return_value.returncode = 0
                fixture.model(mock.Mock(), run, browser=None)
                saved = json.loads((self.root / 'model-worker.json').read_text())
                broker = mock.Mock(spec=[])
                worker_assembly.tool_kind_settings(broker, saved)
        tools.assert_not_called()
        self.assertEqual((saved['fixture_kind'], broker.fixture_kind), (grant['run'], grant['run']))
        deferred = saved['host_browser_tools']
        self.assertEqual(sorted(deferred['features']), sorted(labels))
        # Staging 2026-11-17: a refused binding leaves the run without browser tools, and the turn starts.
        run = mock.Mock()
        run.authorize.return_value = {**deepcopy(self.grant), 'ceiling': ['bot:dispatch']}
        with mock.patch.object(fixture, 'room_answer', return_value=None), \
             mock.patch.object(launcher, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
             mock.patch.object(launcher.subprocess, 'Popen') as process, \
             mock.patch('workspaces.worker_assembly.resolve_statement', return_value={'version': 1}), \
             mock.patch('workspaces.browser_tool_launcher.RunBrowserToolLauncher') as tools, \
             self.assertLogs('scripts.published_bot_model_fixture', 'WARNING') as refused:
            tools.return_value.bind.side_effect = ProviderDenied('Completed selected hostname enrollment required.')
            process.return_value.communicate.return_value = (b'{"completed":true,"host_gate_idle":true}', b'')
            process.return_value.returncode = 0
            fixture.model(mock.Mock(), run, browser=browser)
        self.assertIsNone(json.loads((self.root / 'model-worker.json').read_text())['host_browser_tools'])
        process.assert_called_once()
        self.assertIn('Browser tools refused', refused.output[0])
