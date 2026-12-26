"""ADR 0107 slice 17d: one publisher over the world's ready companies."""
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import SimpleTestCase, TestCase

from publication.content_publisher import ContentPublisher
from publication.node_authority import NodePublicationService
from tenancy.models import Organization, World, WorldAssignment
from workspaces.firecracker import ProviderDenied
from workspaces.node_authority import NodeAuthorityBinding
from workspaces.service_rpc import RPC_MAX_RESPONSE_LIMIT, RPC_RESPONSE_LIMIT, canonical
from . import test_node_publication as transport_fixtures

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import world_launch  # noqa: E402


class StandingMetadataTransportTests(SimpleTestCase):
    server = transport_fixtures.NodePublicationTransportTests.server

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.publisher = object.__new__(ContentPublisher)
        self.publisher.config = {'targets': {'content': {'id': 'c'}, 'custody': {'id': 'k'}}}
        self.publisher.timings = {}
        self.publisher._stage, self.publisher._entered = 'startup', time.monotonic()
        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.schedule = dict(id=str(uuid4()), conversation=str(uuid4()), owner=owner,
            ends=1_800_000_000.0, proposer_session_digest='a' * 64, proposer_run=str(uuid4()),
            permission_revision=1, authority_digest='b' * 64)
        self.turn = dict(id=str(uuid4()), tenant=owner['tenant'], owner=owner['subject'],
            room=str(uuid4()), room_bot=str(uuid4()), asker=owner['subject'],
            workspace=owner['workspace'], created=1_800_000_000.0, authority_digest='c' * 64)

    def read(self, value, action, *, role='content', uid=None):
        import os
        core = SimpleNamespace(handle=lambda request, peer: value)
        with self.server('metadata', lambda: core) as path:
            target = {**self.publisher.config['targets'][role], 'socket': str(path),
                      'uid': os.getuid() if uid is None else uid}
            return self.publisher.call(target, {'action': action})

    def test_complete_aggregate_standing_lists_cross_the_small_reply_limit(self):
        for action, value in (('schedule.standing', [self.schedule] * 500),
                              ('room.standing', [self.turn] * 200)):
            with self.subTest(action=action):
                size = len((canonical({'ok': True, 'result': value}) + '\n').encode())
                self.assertGreater(size, RPC_RESPONSE_LIMIT)
                self.assertLess(size, RPC_MAX_RESPONSE_LIMIT)
                self.assertEqual(self.read(value, action), value)


def company(slug, world, state):
    organization = Organization.objects.create(name=slug, slug=slug)
    WorldAssignment.objects.create(organization=organization, world=world, state=state)
    return organization


class PublisherTests(TestCase):
    def setUp(self):
        self.world = World.objects.create(pk='demo')
        self.launch = company('launch', self.world, 'ready')
        self.ready = company('ready', self.world, 'ready')
        company('pending', self.world, 'pending')
        company('refused', self.world, 'refused')
        other = World.objects.create(pk='elsewhere')
        company('elsewhere', other, 'ready')
        publisher = object.__new__(ContentPublisher)
        publisher.config = {'tenant': str(self.launch.pk), 'world': 'demo', 'node_authority': True,
                            'targets': {'content': {'id': 'c'}, 'custody': {'id': 'k'}}}
        publisher.node_network = mock.Mock(binding=NodeAuthorityBinding(str(uuid4()), str(self.launch.pk),
                                                                         str(self.launch.authority_epoch)),
                                           audit=mock.Mock(), operations=())
        publisher.company_networks, publisher.timings = {}, {}
        publisher._stage, publisher._entered = 'startup', time.monotonic()
        publisher.call = mock.Mock(return_value=[])
        self.publisher = publisher


    def test_a_refusal_is_logged_with_its_message(self):
        def publish(content, tenant):
            if tenant == str(self.ready.pk):
                raise ProviderDenied('Node authority tenant source is unavailable.')
        with mock.patch.object(self.publisher, 'publish_company', side_effect=publish), \
                mock.patch('publication.content_publisher._log') as log:
            self.publisher.cycle()
        line = log.call_args[0][0]
        self.assertIn(f'tenant={self.ready.pk}', line)
        self.assertIn('reason=ProviderDenied: Node authority tenant source is unavailable.', line)

    def test_a_ready_company_without_an_authority_row_gets_one(self):
        from publication.models import TenantAuthority
        self.assertFalse(TenantAuthority.objects.filter(organization=self.ready).exists())
        self.publisher.issuer = mock.Mock()
        with mock.patch.object(self.publisher, 'keep_schedule_authorities'), \
                mock.patch.object(self.publisher, 'company_network'):
            self.publisher.publish_company({'id': 'c'}, str(self.ready.pk))
        self.assertTrue(TenantAuthority.objects.filter(organization=self.ready).exists())


    def test_egress_expiry_runs_once_per_interval_and_expires_overdue_requests(self):
        """ADR 0120 test 8 at the publisher: the egress-expiry stage runs on
        the first cycle, not again within the interval, and again after it;
        it moves a pending request whose expiry passed to expired."""
        from datetime import timedelta
        from django.utils import timezone
        from tenancy.models import EgressAccessRequest, Membership, User
        member = Membership.objects.create(organization=self.launch, user=User.objects.create_user(username='m'))
        overdue = EgressAccessRequest.objects.create(
            organization=self.launch, subject=member, candidate_teams=[], bot=uuid4(), run=uuid4(),
            policy_revision=1, kind='hostname', destination='example.org', rule={'hostname': 'example.org'},
            reason='docs', expires_at=timezone.now() - timedelta(seconds=1))
        clock = [1000.0]
        with mock.patch.object(self.publisher, 'publish_company'), \
                mock.patch('publication.content_publisher.time.monotonic', lambda: clock[0]):
            self.publisher.cycle()
            overdue.refresh_from_db()
            self.assertEqual(overdue.state, 'expired')
            self.assertIn('egress-expiry', self.publisher.timings)
            fresh = EgressAccessRequest.objects.create(
                organization=self.launch, subject=member, candidate_teams=[], bot=uuid4(), run=uuid4(),
                policy_revision=1, kind='hostname', destination='later.example.org',
                rule={'hostname': 'later.example.org'}, reason='docs',
                expires_at=timezone.now() - timedelta(seconds=1))
            clock[0] += 59.0
            self.publisher.cycle()
            fresh.refresh_from_db()
            self.assertEqual(fresh.state, 'pending')
            self.assertNotIn('egress-expiry', self.publisher.timings)
            clock[0] += 1.0
            self.publisher.cycle()
            fresh.refresh_from_db()
            self.assertEqual(fresh.state, 'expired')
        self.assertEqual(self.publisher.stage, 'ready')


class NodePublicationTests(TestCase):
    def setUp(self):
        self.world = World.objects.create(pk='demo')
        self.launch = company('launch', self.world, 'ready')
        self.ready = company('ready', self.world, 'ready')
        self.pending = company('pending', self.world, 'pending')
        self.binding = NodeAuthorityBinding(str(uuid4()), str(self.launch.pk), str(self.launch.authority_epoch))
        patcher = mock.patch('publication.node_authority.current_node_authority',
                             side_effect=lambda binding: binding.tenant.encode())
        self.current = patcher.start()
        self.addCleanup(patcher.stop)

    def test_launch_request_keeps_its_shape(self):
        service = NodePublicationService(self.binding, node_uids=frozenset({0}))
        self.assertEqual(service.handle({'action': 'node.current'}, 0), str(self.launch.pk))
        with self.assertRaises(ProviderDenied):
            service.handle({'action': 'node.current', 'tenant': str(self.ready.pk)}, 0)

    def test_world_service_answers_ready_companies_only(self):
        service = NodePublicationService(self.binding, node_uids=frozenset({0}), world='demo')
        self.assertEqual(service.handle({'action': 'node.current', 'tenant': str(self.ready.pk)}, 0),
                         str(self.ready.pk))
        binding = self.current.call_args.args[0]
        self.assertEqual((binding.node, binding.tenant_epoch), (self.binding.node, str(self.ready.authority_epoch)))
        # The publisher names the refused company and a closed reason, which the node's log cannot see.
        with self.assertLogs('publication.node_authority', 'WARNING') as logs, self.assertRaises(ProviderDenied):
            service.handle({'action': 'node.current', 'tenant': str(self.pending.pk)}, 0)
        self.assertEqual(logs.output, [f'WARNING:publication.node_authority:Node publication refused: '
                                       f'tenant={self.pending.pk} reason=not-ready'])
        for request in ({'action': 'node.current', 'tenant': str(uuid4())},
                        {'action': 'node.current', 'tenant': 'not-a-uuid'},
                        {'action': 'node.current', 'tenant': str(self.ready.pk), 'extra': 1}):
            with self.subTest(request=request), self.assertRaises(ProviderDenied):
                service.handle(request, 0)
        with self.assertRaises(ProviderDenied):
            service.handle({'action': 'node.current'}, 5)


class AttachTests(TestCase):
    def setUp(self):
        self.world = World.objects.create(pk='demo')
        self.ready = company('ready', self.world, 'ready')
        self.node = str(uuid4())
        # The service calls close_old_connections between passes, outside a transaction.
        # Inside this TestCase transaction it would close the PostgreSQL connection.
        self.enterContext(mock.patch('django.db.close_old_connections'))

    def test_attach_opens_the_company_journal_and_named_source(self):
        node_runtime = mock.Mock()
        node_runtime.node.binding.node = self.node
        network = mock.Mock()
        binding = world_launch.attach_company(node_runtime, network, '/run/node.sock', 510000, self.ready.pk)
        self.assertEqual(binding, NodeAuthorityBinding(self.node, str(self.ready.pk), str(self.ready.authority_epoch)))
        node_runtime.add_tenant.assert_called_once_with(binding)
        store, source = network.add_tenant.call_args.args
        self.assertIs(store, node_runtime.add_tenant.return_value)
        self.assertTrue(source.named)
        self.assertEqual(source.binding, binding)

    def test_attach_ready_continues_past_failures_and_retries_them(self):
        # A failed attach names the company, shows to an operator, and is retried with a wait.
        # Note: each operator action gives its history writer its fields.
        from testing.edition_test_support import operator_history
        history = self.enterContext(operator_history())
        other = company('other', self.world, 'ready')
        seen, now, failing = [], [100.0], {str(self.ready.pk)}

        def attach(organization_id):
            seen.append(str(organization_id))
            if str(organization_id) in failing:
                raise ProviderDenied('KMS unavailable.')
        retry = world_launch.AttachRetry('demo', attach, clock=lambda: now[0])
        with self.assertLogs('agent_platform.world_provisioner', 'WARNING') as logs:
            attached = world_launch.attach_ready('demo', attach, retry)
        self.assertEqual(set(seen), {str(self.ready.pk), str(other.pk)})
        self.assertEqual(attached, [other.pk])
        self.assertEqual(logs.output, [f'WARNING:agent_platform.world_provisioner:Company attach failed: '
                                       f'company={str(self.ready.pk)[:8]} attempt=1 reason=ProviderDenied: KMS unavailable.'])
        assignment = WorldAssignment.objects.get(organization=self.ready)
        self.assertEqual(assignment.reason, 'Company attach failed: ProviderDenied: KMS unavailable. Retrying while the world runs.')
        self.assertEqual(WorldAssignment.objects.get(organization=other).reason, '')
        seen.clear()
        now[0] += world_launch.RETRY_SECONDS[0] - 1
        retry.retry_due()
        self.assertEqual(seen, [])
        now[0] += 1
        with self.assertLogs('agent_platform.world_provisioner', 'WARNING'):
            retry.retry_due()
        self.assertEqual(seen, [str(self.ready.pk)])
        self.assertEqual(retry.failed[str(self.ready.pk)], (2, now[0] + world_launch.RETRY_SECONDS[1]))
        self.assertEqual([row['action'] for row in history].count('world.attach_failed'), 1)
        failing.clear()
        now[0] += world_launch.RETRY_SECONDS[1]
        with self.assertLogs('agent_platform.world_provisioner', 'WARNING'):
            retry.retry_due()
        self.assertEqual((retry.failed, WorldAssignment.objects.get(organization=self.ready).reason), ({}, ''))
        self.assertCountEqual([(row['action'], row['detail']) for row in history
                               if row['organization_id'] == str(self.ready.pk)],
                              [('world.attach_failed', {'world': 'demo', 'attempts': 1, 'error': 'ProviderDenied'}),
                               ('world.attached', {'world': 'demo', 'attempts': 2})])


class CompanyStatementTests(TestCase):
    """ADR 0107 slice 17e: a company ready while the world runs gets a statement."""

    def setUp(self):
        from tenancy.models import Membership, User
        self.world = World.objects.create(pk='demo')
        self.ready = company('ready', self.world, WorldAssignment.State.READY)
        self.first = User.objects.create_user('first', password='x' * 16)
        second = User.objects.create_user('second', password='x' * 16)
        Membership.objects.create(organization=self.ready, user=self.first)
        Membership.objects.create(organization=self.ready, user=second)
        # The service calls close_old_connections between passes, outside a transaction.
        # Inside this TestCase transaction it would close the PostgreSQL connection.
        self.enterContext(mock.patch('django.db.close_old_connections'))

    def resolve(self, organization):
        return world_launch.company_statement(organization.pk, 'demo', wait=lambda pin: 'pinned')

    def test_a_company_without_a_statement_gets_the_platform_default_once(self):
        # ADR 0107 amendment of 2026-11-12: the world publishes the default when it finds the company
        # ready, by a platform service and by no member, and a turn's resolve only pins and writes nothing.
        from publication.models import AuthorityRecord
        from publication.statement import PLATFORM_STATEMENT, published_statement
        from tenancy.models import CompanyStatement
        CompanyStatement.objects.create(organization=self.ready, version=2, guidance='Their own draft.')
        self.assertEqual(world_launch.attach_ready('demo', attach=lambda organization: True), [self.ready.pk])
        statement = published_statement(self.ready.pk)
        self.assertEqual((statement.version, statement.guidance, statement.published_by_id),
                         (3, PLATFORM_STATEMENT, None))
        record = AuthorityRecord.objects.get(organization=self.ready, revision=statement.authority_revision)
        self.assertEqual(record.payload['actor'], 'world-provisioner')
        self.assertNotIn('operator', record.payload)
        self.assertEqual(CompanyStatement.objects.get(organization=self.ready, version=2).status,
                         CompanyStatement.Status.DRAFT)
        world_launch.attach_ready('demo', attach=lambda organization: True)
        self.assertEqual(self.resolve(self.ready), 'pinned')
        self.assertEqual(CompanyStatement.objects.filter(organization=self.ready).count(), 2)

    def test_unready_or_memberless_companies_are_refused(self):
        from tenancy.models import CompanyStatement
        pending = company('pending', self.world, WorldAssignment.State.PENDING)
        empty = company('empty', self.world, WorldAssignment.State.READY)
        elsewhere = company('elsewhere', World.objects.create(pk='other'), WorldAssignment.State.READY)
        for organization in (pending, elsewhere):
            with self.subTest(organization=organization.slug), self.assertRaises(ProviderDenied):
                self.resolve(organization)
        # A ready company with no member still pins; a resolve never publishes.
        self.assertEqual(self.resolve(empty), 'pinned')
        self.assertFalse(CompanyStatement.objects.filter(organization__in=(pending, empty, elsewhere)).exists())


class ModelStatementResolverTests(TestCase):
    def fixture(self, resolver):
        import threading
        from published_bot_model_fixture import LiveModelFixture
        model = LiveModelFixture.__new__(LiveModelFixture)
        model.company_statements, model.statement_resolver = {}, resolver
        model.company_statement_versions = {}
        model.statement_lock = threading.Lock()
        return model

    def owner(self, tenant):
        return {'tenant': tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())}

    def test_each_admission_re_pins_and_keeps_earlier_versions(self):
        """A newly published statement reached turns only after a restart
        (iteration 492, 2026-10-02); each admission now re-pins it."""
        from types import SimpleNamespace
        calls, current = [], {'version': 3}

        def resolver(tenant):
            calls.append(tenant)
            return SimpleNamespace(tenant=tenant, version=current['version'],
                                   issue=lambda issuer, version=current['version']: {'version': version})
        model = self.fixture(resolver)
        model.company_statement_issuer = object()
        tenant = str(uuid4())
        owner = self.owner(tenant)
        self.assertEqual(model.statement_version(owner), 3)
        current['version'] = 4
        self.assertEqual(model.statement_version(owner), 4)
        self.assertEqual(calls, [tenant, tenant])
        # A turn admitted under version 3 still gets its own envelope.
        self.assertEqual(model.statement_envelope(owner, 3), {'version': 3})
        self.assertEqual(model.statement_envelope(owner, 4), {'version': 4})
        with self.assertRaises(ProviderDenied):
            model.statement_envelope(owner, 5)
        # A published version never goes backwards.
        current['version'] = 2
        with self.assertRaisesRegex(ProviderDenied, 'went backwards'):
            model.statement_version(owner)
        # ADR 0024 amendment of 2026-11-12: with a connected listener the pin stays until the
        # company's notice, a reconnection or a lost listener; another company's notice changes nothing.
        from workspaces.stream_wake import EVERY, StatementNotices, statement_key
        model.statement_notices = notices = StatementNotices()
        current['version'] = 5
        notices.set_health(True)
        calls.clear()
        for _ in range(3):
            self.assertEqual(model.statement_version(owner), 5)
        self.assertEqual(calls, [tenant])
        notices.wake([statement_key(str(uuid4()))])
        current['version'] = 6
        self.assertEqual(model.statement_version(owner), 5)
        notices.wake([statement_key(tenant)])
        self.assertEqual((model.statement_version(owner), model.statement_version(owner)), (6, 6))
        current['version'] = 7
        notices.wake([EVERY])
        self.assertEqual(model.statement_version(owner), 7)
        notices.set_health(False)
        current['version'] = 8
        self.assertEqual((model.statement_version(owner), model.statement_version(owner)), (8, 8))
        self.assertEqual(calls, [tenant] * 5)


    def test_a_statement_for_another_company_or_no_resolver_is_refused(self):
        from types import SimpleNamespace
        model = self.fixture(lambda tenant: SimpleNamespace(tenant=str(uuid4()), version=1))
        with self.assertRaises(ProviderDenied):
            model.statement_version(self.owner(str(uuid4())))
        self.assertEqual(model.company_statements, {})
        with self.assertRaises(ProviderDenied):
            self.fixture(None).statement_version(self.owner(str(uuid4())))


class RestartRecoveryTests(TestCase):
    """ADR 0107 slice 17f: a restart serves every company ready in its world."""


    def test_the_alert_notifier_serves_every_ready_company_and_each_one_readied_later(self):
        """ADR 0097 amendment 2026-10-12: the launcher's company set for the
        alert notifier, read back as the notifier reads it."""
        from tempfile import TemporaryDirectory
        from demo_runtime import AlertCompanies
        from workspaces.alert_notifier import served_companies
        world = World.objects.create(pk='demo')
        launch = company('launch', world, WorldAssignment.State.READY)
        ready = company('ready', world, WorldAssignment.State.READY)
        pending = company('pending', world, WorldAssignment.State.PENDING)
        company('refused', world, WorldAssignment.State.REFUSED)
        company('elsewhere', World.objects.create(pk='other'), WorldAssignment.State.READY)
        with TemporaryDirectory() as directory, mock.patch('os.chown') as chown:
            path = Path(directory) / 'alert-companies.json'
            companies = AlertCompanies.for_world(path, 4242, [launch], 'demo')
            self.assertEqual(list(companies), [str(launch.pk), str(ready.pk)])
            # The provisioning loop readies a company before the notifier starts.
            companies.add(pending.pk)
            self.assertFalse(path.exists())
            launched = companies.start()
            self.assertEqual(launched, [str(launch.pk), str(ready.pk), str(pending.pk)])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual({call.args[1:] for call in chown.call_args_list}, {(4242, 4242)})
            self.assertEqual(served_companies(path, [str(launch.pk)]), launched)
            # And another while it runs; a repeat changes nothing.
            later = str(uuid4())
            companies.add(later)
            companies.add(later)
            self.assertEqual(served_companies(path, launched), [*launched, later])
            with self.assertRaises(ValueError):
                companies.add('not-a-company')

    def test_known_members_of_a_ready_company_are_owners_at_start(self):
        from demo_runtime import known_members
        from tenancy.models import Membership, User
        from workspaces.models import Workspace
        world = World.objects.create(pk='demo')
        ready = company('ready', world, WorldAssignment.State.READY)
        user = User.objects.create_user('member', password='x' * 16)
        member = Membership.objects.create(organization=ready, user=user)
        workspace = Workspace.objects.create(subject=member, desired_state='awake', authority_revision=1)
        found = known_members([ready], [], workspace_model=Workspace, membership_model=Membership)
        self.assertEqual([(str(owner.tenant), str(owner.workspace), name) for owner, name in found],
                         [(str(ready.pk), str(workspace.pk), 'member')])

    def test_start_statements_may_omit_companies_resolved_later(self):
        import threading
        from types import SimpleNamespace
        from published_bot_model_fixture import LiveModelFixture
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        launch, other = uuid4(), uuid4()
        model = LiveModelFixture.__new__(LiveModelFixture)
        model.owner = SimpleNamespace(tenant=launch)
        model.owners = [model.owner, SimpleNamespace(tenant=other)]
        model.statement_lock = threading.Lock()
        key = Ed25519PrivateKey.generate()
        model.configure_company_statements({str(launch): 'pinned'}, signing_key=key, issuer_incarnation='i')
        for statements in ({str(other): 'pinned'}, {str(launch): 'pinned', str(uuid4()): 'pinned'}, {}):
            with self.subTest(statements=statements), self.assertRaises(ProviderDenied):
                model.configure_company_statements(statements, signing_key=key, issuer_incarnation='i')
        # The start pins the launch companies that have an owner, or every launch company when it has no owner.
        from demo_runtime import LocalWorld
        statement_companies = LocalWorld(SimpleNamespace()).statement_companies
        world, attached = SimpleNamespace(pk=uuid4()), SimpleNamespace(pk=launch)
        lookup = {launch: attached}.__getitem__
        self.assertEqual(statement_companies([attached], model.owners, lookup), [attached])
        self.assertEqual(statement_companies([world], model.owners, lookup), [])
        self.assertEqual(statement_companies([world], [], lookup), [world])


class RestartKeyTests(SimpleTestCase):
    """ADR 0107 slice 17f: a restart reuses a runtime-admitted member's key."""

    def setUp(self):
        import os
        from tempfile import TemporaryDirectory
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        (self.state / 'content' / 'keys').mkdir(parents=True)
        (self.state / 'custody').mkdir()
        self.subject = str(uuid4())
        self.binding = {'class': 'conversation-key', 'owner': {'tenant': str(uuid4()), 'subject': self.subject},
                        'key_version': 1}
        self.path = self.state / 'custody' / f'model-conversation-key-{self.subject}.json'
        self.uid = os.getuid()
        self.created = []

    def create(self, binding):
        envelope = {'binding': binding, 'wrapped': f'new-{len(self.created)}'}
        self.created.append(envelope)
        return envelope

    def envelope(self, durable=True):
        from published_bot_model_fixture import durable_owner_envelope
        return durable_owner_envelope(self.state, self.path, self.subject, self.binding, durable=durable,
                                      create=self.create, custody_uid=self.uid)


    def test_a_runtime_key_is_adopted_when_no_custody_envelope_exists(self):
        import json
        runtime = {'binding': self.binding, 'wrapped': 'runtime'}
        (self.state / 'content' / 'keys' / f'{self.subject}.json').write_text(json.dumps(runtime))
        self.assertEqual(self.envelope(), runtime)
        self.assertEqual(json.loads(self.path.read_text()), runtime)
        self.assertEqual(self.created, [])

    def test_a_durable_envelope_is_reused_and_a_new_key_is_created_once(self):
        first = self.envelope()
        self.assertEqual(self.envelope(), first)
        self.assertEqual(len(self.created), 1)

    def test_another_owners_key_is_refused(self):
        import json
        other = {**self.binding, 'owner': {'tenant': str(uuid4()), 'subject': self.subject}}
        (self.state / 'content' / 'keys' / f'{self.subject}.json').write_text(json.dumps({'binding': other}))
        with self.assertRaises(ProviderDenied):
            self.envelope()
        # A first owner that the historical envelope does not name uses its own envelope.
        from published_bot_model_fixture import owner_envelope_path
        historical = self.state / 'custody' / 'model-conversation-key.json'
        self.assertEqual(owner_envelope_path(self.state, self.subject, self.binding, first=True, durable=True),
                         historical)
        historical.write_text(json.dumps({'binding': other}))
        self.assertEqual(owner_envelope_path(self.state, self.subject, self.binding, first=True, durable=True),
                         self.path)
        self.assertEqual(owner_envelope_path(self.state, self.subject, other, first=True, durable=True), historical)
        self.assertEqual(owner_envelope_path(self.state, self.subject, other, first=False, durable=True), self.path)
