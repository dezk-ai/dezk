from uuid import uuid4
from datetime import timedelta
from unittest import mock, skipUnless
from django.utils import timezone

from django.test import TestCase
from tenancy.hostname_policy import create_hostname_policy
from tenancy.models import ConnectorGrant, Membership, PolicyProfile
from workspaces.firecracker import ProviderDenied
from workspaces.node_authority import NodeAuthorityDocument, SubjectAuthority
from .models import TenantAuthority
from .node_network import NodeNetworkPublisher
from . import test_node_authority as fixtures
from testing.membership_test_fixtures import assign_roles
from testing.edition_test_support import open_edition


class _NodeNetworkPublisherFixture:
    audit_ack = fixtures.NodeAuthorityAssemblyTests.audit_ack
    enroll = fixtures.NodeAuthorityAssemblyTests.enroll
    publish = fixtures.NodeAuthorityAssemblyTests.publish
    def setUp(self):
        fixtures.NodeAuthorityAssemblyTests.setUp(self)
        assign_roles(self.member, Membership.Role.NETWORK_ADMIN)
        self.set_policy('allow-all')
        self.publish()
        self.publisher = NodeNetworkPublisher(self.binding, lambda _: str(uuid4()))

    def set_policy(self, mode, **changes):
        fields = dict(company_defaults=[], company_restrictions=[], company_locks=[], team_grants={})
        fields.update(changes)
        return create_hostname_policy(self.member, mode=mode, **fields)


class NodeNetworkPublisherTests(_NodeNetworkPublisherFixture, TestCase):
    def test_unchanged_publication_reuses_the_exact_validated_document(self):
        first = self.publisher.publish()
        self.assertIs(self.publisher.publish(), first)

    def test_fresh_publication_retains_identical_compiled_policy(self):
        first = self.publisher.publish()
        with mock.patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(seconds=16)):
            second = self.publisher.publish()
        self.assertGreater(second.revision, first.revision)
        self.assertEqual(second.policies[0].hostname_policy, first.policies[0].hostname_policy)
        self.assertEqual(second.policies[0].operations, ())

    def test_published_policy_denies_platform_ranges_including_configured_ones(self):
        import json
        from django.test import override_settings
        from workspaces.hostname_passthrough import unrestricted_passthrough
        from workspaces.hostname_policy import decide, decide_address
        at = int(timezone.now().timestamp()) + 1
        with override_settings(
            NETWORK_PLATFORM_RANGES=('10.9.0.0/16',),
            PLATFORM_DENIALS=('*.corp.example.com',),
            MANDATORY_MEDIATION=('mail.example.com',),
            MANDATORY_ADDRESS_MEDIATION=('192.0.2.0/24',),
        ):
            policy = json.loads(self.publisher.publish().policies[0].hostname_policy)
        self.assertEqual({rule['cidr'] for rule in policy['address_platform_denials']},
                         {'169.254.0.0/16', '127.0.0.0/8', '::1/128', 'fe80::/10', '10.9.0.0/16'})
        for address, protocol in (('169.254.169.254', 'tcp'), ('10.9.1.4', 'udp')):
            with self.subTest(address=address):
                decision = decide_address(policy, address=address, protocol=protocol, port=80, at=at)
                self.assertEqual((decision['decision'], decision['reason']), ('deny', 'platform-denied'))
        for hostname, protocol, port, reason in (
            ('a.corp.example.com', 'https', 443, 'platform-denied'),
            ('a.corp.example.com', 'http', 80, 'platform-denied'),
            ('mail.example.com', 'https', 443, 'mandatory-mediated'),
        ):
            with self.subTest(hostname=hostname, protocol=protocol, port=port):
                decision = decide(policy, hostname=hostname, protocol=protocol, port=port, at=at)
                self.assertEqual((decision['decision'], decision['reason']), ('deny', reason))
        self.assertFalse(unrestricted_passthrough(policy))
        decision = decide_address(policy, address='192.0.2.10', protocol='tcp', port=443, at=at)
        self.assertEqual((decision['decision'], decision['reason']), ('deny', 'mandatory-mediated'))
        with self.assertRaises(ProviderDenied), override_settings(NETWORK_PLATFORM_RANGES=('10.9.1.1/16',)):
            NodeNetworkPublisher(self.binding, lambda _: str(uuid4())).publish()
        with self.assertRaises(ProviderDenied), override_settings(PLATFORM_DENIALS=('bad host',)):
            NodeNetworkPublisher(self.binding, lambda _: str(uuid4())).publish()

    def test_policy_change_recompiles_and_ineligible_subject_is_removed(self):
        first = self.publisher.publish()
        self.set_policy('none')
        second = self.publisher.publish()
        self.assertNotEqual(first.policies[0].hostname_policy, second.policies[0].hostname_policy)
        self.member.status = Membership.Status.SUSPENDED
        self.member.save(update_fields=['status'])
        self.assertEqual(self.publisher.publish().policies, ())

    def test_an_observed_candidate_is_published_beside_the_enforced_policy_under_schema_4(self):
        """ADR 0120 observe mode: the candidate rides as `observed_policy`,
        the enforced bytes are unchanged, and the observed bytes compile the
        candidate as the revision it would become."""
        import json
        from tenancy.network_observation import start_observation, withdraw_observation
        from workspaces.node_authority import NodeAuthorityDocument
        self.set_policy('defaults-plus-team', company_defaults=['docs.example.com', 'www.example.com'])
        before = self.publisher.publish()
        self.assertIsNone(before.policies[0].observed_policy)
        self.assertNotEqual(before.schema, 4)
        observation = start_observation(
            self.member, mode='defaults-plus-team', company_defaults=['docs.example.com'],
            company_restrictions=[], company_locks=[], team_grants={})
        with mock.patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(seconds=5)):
            during = self.publisher.publish()
        self.assertEqual(during.schema, 4)
        self.assertEqual(during.policies[0].hostname_policy, before.policies[0].hostname_policy)
        observed = json.loads(during.policies[0].observed_policy)
        self.assertEqual(observed['policy_revision'], 3)
        self.assertEqual({rule['hostname'] for rule in observed['allows']}, {'docs.example.com', 'archive.ubuntu.com', 'security.ubuntu.com'})  # ADR 0026 package defaults
        self.assertEqual(NodeAuthorityDocument.decode(during.encode()), during)
        with mock.patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(seconds=21)):
            again = self.publisher.publish()
        self.assertEqual(again.policies[0].observed_policy, during.policies[0].observed_policy)
        self.assertTrue(again.renews(during))
        withdraw_observation(self.member, observation)
        with mock.patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(seconds=15)):
            after = self.publisher.publish()
        self.assertIsNone(after.policies[0].observed_policy)
        self.assertEqual(after.policies[0].hostname_policy, before.policies[0].hostname_policy)
        self.assertFalse(after.renews(during))

    def test_an_expired_or_superseded_candidate_stops_within_one_cycle(self):
        from tenancy.models import NetworkPolicyObservation
        from tenancy.network_observation import OBSERVATION_DAYS, start_observation
        self.set_policy('defaults-plus-team', company_defaults=['docs.example.com', 'www.example.com'])
        started = timezone.now()
        observation = start_observation(
            self.member, now=started, mode='defaults-plus-team', company_defaults=['docs.example.com'],
            company_restrictions=[], company_locks=[], team_grants={})
        self.assertIsNotNone(self.publisher.publish().policies[0].observed_policy)
        # A new enforced revision supersedes the observed delta: the candidate is no longer published.
        self.set_policy('defaults-plus-team', company_defaults=['www.example.com'])
        with mock.patch('django.utils.timezone.now', return_value=started + timedelta(seconds=5)):
            self.assertIsNone(self.publisher.publish().policies[0].observed_policy)
        self.assertEqual(NetworkPolicyObservation.objects.get(pk=observation.pk).state, 'observing')
        # Day fourteen: the publisher expires the row before it compiles anything.
        with mock.patch('django.utils.timezone.now', return_value=started + timedelta(days=OBSERVATION_DAYS)):
            document = self.publisher.publish()
        self.assertTrue(all(policy.observed_policy is None for policy in document.policies))
        self.assertEqual(NetworkPolicyObservation.objects.get(pk=observation.pk).state, 'expired')


from django.test import TransactionTestCase
from . import test_node_publication as transport_fixtures
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture


@skipUnless(POSTGRES, 'Requires private verified-TLS PostgreSQL.')
class NodeNetworkTransportTests(transport_fixtures.PublicationFixture, HostnameParentFixture, TransactionTestCase):
    server = transport_fixtures.NodePublicationTransportTests.server

    def test_audited_django_publication_drives_world_and_source_loss_closes_it(self):
        import os
        from pathlib import Path
        from testing.audit_sink_test_support import MemoryAudit
        from workspaces.firecracker import ProviderDenied
        from workspaces.node_authority_runtime import DurableNodeAuthority
        from testing.node_fixture_records import FixtureNodeRecords
        from workspaces.node_authority_source import LocalNodeAuthoritySource, NodePublicationAudit
        from workspaces.node_network_world import NodeNetworkWorld
        from workspaces.test_hostname_egress_supervisor import Component
        from .node_authority import NodePublicationService
        assign_roles(self.member, Membership.Role.NETWORK_ADMIN)
        create_hostname_policy(self.member, mode='allow-all', company_defaults=[],
                               company_restrictions=[], company_locks=[], team_grants={})
        root = Path(self.temp.name)
        node_root = root / 'node'
        node_root.mkdir(mode=0o700)
        now = timezone.now()
        node = DurableNodeAuthority(node_root, self.binding, records=FixtureNodeRecords(self.binding),
                                    wall_ms=lambda: int(now.timestamp() * 1000))
        lifecycle = self.selected_world(root / 'network', parent=self.hostname_parent(root / 'network'),
            mode='allow-all', policy_source=lambda _: self.fail('Runtime queried control-plane policy'))
        events = []
        lifecycle.runtime.adapter.packets = Component(events, 'packets')
        lifecycle.runtime.adapter.services = Component(events, 'services')
        # Publisher, source check, and node use the same clock throughout the exercise.
        with (self.server('audit', lambda: MemoryAudit(os.getuid())) as audit_path,
              mock.patch.object(timezone, 'now', side_effect=lambda: now)):
            publisher = NodeNetworkPublisher(self.binding, NodePublicationAudit(audit_path, audit_uid=os.getuid()))
            first = publisher.publish()
            with self.server('node-publisher', lambda: NodePublicationService(
                    self.binding, node_uids=frozenset({os.getuid()}))) as source_path:
                world = NodeNetworkWorld(node, lifecycle, LocalNodeAuthoritySource(
                    source_path, self.binding, publisher_uid=os.getuid()))
                world.network.open_dns = mock.Mock()
                try:
                    world.refresh()
                    state = {'owner': {'tenant': self.binding.tenant, 'subject': str(self.member.pk),
                                       'workspace': str(self.workspace.pk)}, 'generation': 1}
                    world.start(state)
                    events.clear()
                    now += timedelta(seconds=3)
                    with mock.patch('publication.node_authority._renewal_due', return_value=True):
                        second = publisher.publish()
                    world.refresh()
                    self.assertGreater(second.revision, first.revision)
                    self.assertEqual(node.applied().revision, second.revision)
                    self.assertEqual(events, [])
                    self.member.status = Membership.Status.SUSPENDED
                    self.member.save(update_fields=['status'])
                    with self.assertRaises(ProviderDenied):
                        world.refresh()
                    # The applied document stands until its own expiry (2026-09-19:
                    # a restriction barrier refuses node.current for a cycle, and
                    # closing on that fetch cost every running bot its network).
                    self.assertTrue(world.ready)
                    self.assertEqual(node.applied().revision, second.revision)
                    self.assertNotIn('services-stopped', events)
                    now += timedelta(seconds=60)
                    with self.assertRaises(ProviderDenied):
                        world.refresh()
                    self.assertIn('services-stopped', events)
                    self.assertFalse(world.ready)
                    with self.assertRaises(ProviderDenied):
                        node.applied()
                finally:
                    world.close()


class NodeWorldPublisherTests(_NodeNetworkPublisherFixture, TestCase):


    def test_activity_read_follows_only_its_own_capability_and_survives_an_older_profile(self):
        # ADR 0178: the company activity view, for its own capability only. A profile that admits activity:read keeps it.
        from tenancy.models import MembershipRole, PolicyProfile
        from workspaces.node_world_runtime import WORLD_OPERATIONS
        # The roles and operations of an extension's feature groups are in the extension's suite (docs/editions.md).
        publisher = NodeNetworkPublisher(self.binding, lambda _: str(uuid4()), operations=(*WORLD_OPERATIONS, 'activity:read'))
        Membership.objects.filter(pk=self.member.pk).update(role_revision=1)
        MembershipRole.objects.create(membership=self.member, role='security_admin')
        self.assertNotIn('activity:read', publisher.publish().policies[0].operations)
        MembershipRole.objects.create(membership=self.member, role='activity_viewer')
        operations = publisher.publish().policies[0].operations
        self.assertIn('activity:read', operations)
        MembershipRole.objects.filter(membership=self.member).exclude(role='activity_viewer').delete()
        operations = publisher.publish().policies[0].operations
        self.assertIn('activity:read', operations)
        TenantAuthority.objects.filter(organization=self.member.organization).update(current_revision=2)
        def profile(revision, extra):
            rows = [{'name': 'operations', 'type': 'allowed-set', 'value': sorted({*WORLD_OPERATIONS, *extra})}]
            PolicyProfile.objects.create(organization=self.member.organization, revision=revision,
                platform_envelope=rows, company_defaults=rows, team_delegation_ceiling=rows)
        profile(1, {'activity:read'})
        self.assertIn('activity:read', publisher.publish().policies[0].operations)
        profile(2, set())
        self.assertNotIn('activity:read', publisher.publish().policies[0].operations)


class _NodeConnectorGrantFixture(_NodeNetworkPublisherFixture):
    """Offered personal grants share the node publication, without credential values. The fixture publishes an
    offered connector grant under a profile that allows the connector write operations of the edition. docs/editions.md
    The open edition has no provider connector and no such operation, so its grant has a neutral provider.
    An extension's suite gives the grant of its own provider (``GRANT`` and ``DESTINATION``)."""
    GRANT = {'provider': 'research', 'account': 'owner@example.test', 'scopes': ['notes.write']}
    DESTINATION = 'connector:research'

    def setUp(self):
        super().setUp()
        from tenancy.test_managed_policy import connector_write_operations
        self.operations = tuple(sorted(connector_write_operations()))
        self.connection = ConnectorGrant.objects.create(organization=self.member.organization, subject=self.member,
                                                        grant_version=1, **self.GRANT)
        TenantAuthority.objects.filter(organization=self.member.organization).update(current_revision=1)
        self.dimensions = [
            {'name': 'operations', 'type': 'allowed-set', 'value': list(self.operations)},
            {'name': 'destinations', 'type': 'destination-set', 'value': [self.DESTINATION]}]
        self.save_policy()
        self.publisher = NodeNetworkPublisher(self.binding, lambda _: str(uuid4()), operations=self.operations)

    def save_policy(self):
        self.dimensions.sort(key=lambda item: item['name'])
        PolicyProfile.objects.create(organization=self.member.organization, revision=1,
            platform_envelope=self.dimensions, company_defaults=self.dimensions, team_delegation_ceiling=self.dimensions)


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class NodeConnectorGrantPublicationTests(_NodeConnectorGrantFixture, TestCase):
    def grant_publication_checks(self, document, grants):
        """docs/editions.md: the open edition has no provider write operation, so it publishes no provider grant. An
        extension's suite gives its own checks. The open edition has no grant sources, so it also refuses a document
        that holds a grant, whatever its scopes."""
        self.assertEqual((grants, document.policies[0].operations), ((), ()))
        grant = {'handle': str(self.connection.handle), 'grant_version': 1, 'provider': self.connection.provider,
                 'account': self.connection.account, 'scopes': []}
        from workspaces.extensions import NotOffered
        with self.assertRaises(NotOffered):
            SubjectAuthority.from_value({**document.policies[0].value(), 'connector_grants': [grant]})

    def test_active_offered_grants_round_trip_without_credentials(self):
        document = self.publisher.publish()
        self.assertEqual(NodeAuthorityDocument.decode(document.encode()), document)
        grants = document.policies[0].connector_grants
        self.grant_publication_checks(document, grants)


    def test_network_only_and_launch_without_explicit_destination_grant_no_writes(self):
        self.assertEqual(NodeNetworkPublisher(self.binding, lambda _: str(uuid4())).publish().policies[0].connector_grants, ())
        PolicyProfile.objects.all().delete()
        # docs/editions.md: the open edition has no grant sources, so a launch ceiling that names a provider
        # write operation publishes none, as a launch ceiling without a destination grant does in every edition. The
        # profile removal changed the sources, so this is a full build.
        # The write operation of an extension where it has one; the stored form of one where it has none.
        write = min(self.operations, default='connector:example:mail.send')
        ceiling = NodeNetworkPublisher(self.binding, lambda _: str(uuid4()), operations=('bot:dispatch', write))
        self.assertEqual(ceiling.publish().policies[0].operations, ('bot:dispatch',))
        self.set_policy('allow-all')
        document = self.publisher.publish()
        self.assertEqual(document.policies[0].connector_grants, ())
        self.assertEqual(document.policies[0].operations, ())


    def test_the_regulated_profile_publishes_approval_only_or_no_writes(self):
        """ADR 0157 item 6: approval-only writes publish that no remembered approval admits a write;
        writes off publish no connector write operation. Other companies' documents do not change."""
        from tenancy.models import RegulatedProfileRevision
        plain = self.publisher.publish().policies[0]
        self.assertTrue(plain.remembered_approvals)
        self.assertNotIn('remembered_approvals', plain.value())
        # ADR 0157 items 3 and 4 ride with item 6, and only for a restricting company.
        self.assertTrue(plain.hub_skills and plain.package_installs)
        self.assertFalse({'hub_skills', 'package_installs'} & set(plain.value()))
        RegulatedProfileRevision.objects.create(organization=self.member.organization, revision=100, state='on',
                                                reason='Examiner', created_by=self.member)
        document = self.publisher.publish()
        policy = document.policies[0]
        self.assertFalse(policy.remembered_approvals)
        self.assertEqual(set(policy.operations) & set(self.operations), set(self.operations))
        self.assertIs(policy.value()['remembered_approvals'], False)
        self.assertFalse(policy.hub_skills or policy.package_installs)
        self.assertIs(policy.value()['hub_skills'], False)
        self.assertIs(policy.value()['package_installs'], False)
        self.assertEqual(NodeAuthorityDocument.decode(document.encode()), document)
        RegulatedProfileRevision.objects.create(organization=self.member.organization, revision=101, state='on',
                                                reason='Writes off', created_by=self.member, connector_writes='off')
        self.assertEqual(set(self.publisher.publish().policies[0].operations) & set(self.operations), set())

    def test_ordinary_security_settings_publish_independent_runtime_flags(self):
        from tenancy.models import RegulatedProfileRevision
        from tenancy.security_control_contract import DEFAULTS
        values = {**DEFAULTS, 'package_installation': False}
        RegulatedProfileRevision.objects.create(organization=self.member.organization, revision=100, state='on',
            reason='Disable package target', created_by=self.member, controls=values, connector_writes='allowed',
            browser=True, desktop=True, tunnels=True)
        policy = self.publisher.publish().policies[0]
        self.assertFalse(policy.package_installs)
        self.assertTrue(policy.remembered_approvals)
        self.assertTrue(policy.hub_skills)
        self.assertEqual(set(policy.operations) & set(self.operations), set(self.operations))

    def test_public_hub_install_publishes_only_when_turned_on_with_the_hub(self):
        """Off by default, on with its control, and never past an off hub switch."""
        from tenancy.models import RegulatedProfileRevision
        from tenancy.security_control_contract import DEFAULTS
        self.assertFalse(self.publisher.publish().policies[0].hub_skill_install)
        for revision, values, expected in ((100, {**DEFAULTS, 'hub_skill_install': True}, True),
                                           (101, {**DEFAULTS, 'hub_skill_install': True, 'skill_hub': False}, False)):
            with self.subTest(values=values):
                RegulatedProfileRevision.objects.create(organization=self.member.organization, revision=revision,
                    state='on', reason='Hub install', created_by=self.member, controls=values,
                    connector_writes='allowed', browser=True, desktop=True, tunnels=True)
                policy = self.publisher.publish().policies[0]
                self.assertIs(policy.hub_skill_install, expected)
                self.assertEqual('hub_skill_install' in policy.value(), expected)

    def test_approval_only_company_writes_cannot_reuse_a_remembered_approval(self):
        from tenancy.models import RegulatedProfileRevision
        from tenancy.security_control_contract import DEFAULTS
        values = {**DEFAULTS, 'connector_writes': 'approval'}
        RegulatedProfileRevision.objects.create(organization=self.member.organization, revision=100, state='on',
            reason='Approve each write', created_by=self.member, controls=values, connector_writes='approval',
            browser=True, desktop=True, tunnels=True)
        policy = self.publisher.publish().policies[0]
        self.assertFalse(policy.remembered_approvals)
        self.assertTrue(policy.hub_skills and policy.package_installs)
        self.assertEqual(set(policy.operations) & set(self.operations), set(self.operations))
