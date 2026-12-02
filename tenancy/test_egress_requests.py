"""ADR 0120 egress access requests at the service level: tests 1, 2, 4, 5, 6, 7, 8."""
from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase

from workspaces.hostname_policy import compile_policy, decide, decide_address

from . import egress_requests
from workspaces.hostname_policy import FINDING_CLASSES

from .egress_requests import (
    CEILING_MESSAGES,
    EgressRefused, approve, ceiling_refusal, expire, grant_delta, list_for_subject, parse_destination, propose,
    reject,
)
from .hostname_policy import create_hostname_policy, current_hostname_policy, generation_policy_source
from .models import EgressAccessRequest, HostnamePolicyDocument, Membership, Organization, PolicyTeamMembership, Team, User

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


class Fixture:
    def build(self):
        self.organization = Organization.objects.create(name='First', slug='first')
        self.other = Organization.objects.create(name='Other', slug='other')
        self.network = Membership.objects.create(
            organization=self.organization, user=User.objects.create_user(username='network'),
            role=Membership.Role.NETWORK_ADMIN)
        self.security = Membership.objects.create(
            organization=self.organization, user=User.objects.create_user(username='security'),
            role=Membership.Role.SECURITY_ADMIN)
        self.member = Membership.objects.create(
            organization=self.organization, user=User.objects.create_user(username='member'))
        self.team = Team.objects.create(organization=self.organization, name='Engineering', revision=1)
        self.join(self.member, self.team)
        self.document = self.policy()

    def join(self, member, team):
        return PolicyTeamMembership.objects.create(
            team=team, subject=member, revision=1, starts_at=NOW - timedelta(days=30))

    def policy(self, actor=None, **changes):
        values = {'mode': 'defaults-plus-team', 'company_defaults': ['docs.example.com'],
                  'company_restrictions': ['blocked.example.com'], 'company_locks': ['locked.example.com'],
                  'team_grants': {}, 'company_address_restrictions': [
                      {'cidr': '198.51.100.0/24', 'protocol': 'tcp', 'port_start': 1, 'port_end': 65535}]}
        values.update(changes)
        return create_hostname_policy(actor or self.network, **values)

    def propose(self, destination='example.org', member=None, now=NOW, **changes):
        values = {'bot': uuid4(), 'run': uuid4(), 'destination': destination, 'reason': 'docs', 'now': now}
        values.update(changes)
        return propose(self.organization, member or self.member, **values)

    def compiled(self, member=None, at=NOW):
        source = generation_policy_source(
            current_hostname_policy(self.organization), member or self.member,
            evaluated_at=int(at.timestamp()), expires_at=int(at.timestamp()) + 3600, platform_revision=1)
        return compile_policy(source, public_suffixes={'com', 'org'})


class ProposalTests(Fixture, TestCase):
    def setUp(self):
        self.build()


    def test_an_address_proposal_stores_the_canonical_rule(self):
        answer = self.propose(destination='203.0.113.0/24 TCP 8443')
        row = EgressAccessRequest.objects.get(pk=answer['id'])
        self.assertEqual((row.kind, row.destination, row.rule), (
            'address', '203.0.113.0/24 tcp 8443-8443',
            {'cidr': '203.0.113.0/24', 'protocol': 'tcp', 'port_start': 8443, 'port_end': 8443}))

    def test_refused_destinations_are_never_stored(self):
        cases = [
            ('localhost', 'loopback-or-metadata'),
            ('app.localhost', 'loopback-or-metadata'),
            ('metadata.google.internal', 'loopback-or-metadata'),
            ('printer.local', 'loopback-or-metadata'),
            ('instance-data', 'loopback-or-metadata'),
            ('127.0.0.0/8 tcp 1-65535', 'loopback-or-metadata'),
            ('169.254.169.254/32 tcp 80-80', 'loopback-or-metadata'),
            ('*.example.com', 'wildcard'),
            ('example.com:8080', 'hostname-port-unsupported'),
            ('example.com:http', 'invalid-destination'),
            ('', 'invalid-destination'),
            ('203.0.113.1', 'invalid-destination'),
            ('2001:db8::/32 tcp 443-443', 'invalid-destination'),
            ('203.0.113.0/24 icmp 1-1', 'invalid-destination'),
            ('203.0.113.1/24 tcp 443-443', 'invalid-destination'),
            ('ex ample.com', 'invalid-destination'),
            ('example.com\n', 'invalid-destination'),
            ('x' * 400 + '.com', 'invalid-destination'),
        ]
        for destination, code in cases:
            with self.subTest(destination=destination):
                with self.assertRaises(EgressRefused) as caught:
                    self.propose(destination=destination)
                self.assertEqual(caught.exception.code, code)
        with self.settings(PLATFORM_DENIALS=('*.corp.example.com',), MANDATORY_MEDIATION=('mail.example.com',),
                           NETWORK_PLATFORM_RANGES=('10.10.0.0/16',),
                           MANDATORY_ADDRESS_MEDIATION=('192.0.2.0/24',)):
            for destination, code in [
                ('git.corp.example.com', 'platform-denied'),
                ('mail.example.com', 'mandatory-mediation'),
                ('10.10.4.0/24 tcp 22-22', 'platform-denied'),
                ('10.0.0.0/8 udp 53-53', 'platform-denied'),
                ('192.0.2.8/32 tcp 443-443', 'mandatory-mediation'),
            ]:
                with self.subTest(destination=destination):
                    with self.assertRaises(EgressRefused) as caught:
                        self.propose(destination=destination)
                    self.assertEqual(caught.exception.code, code)
        self.assertEqual(EgressAccessRequest.objects.count(), 0)

    def test_parse_destination_is_closed(self):
        self.assertEqual(parse_destination('Example.COM:443'), ('hostname', 'example.com', {'hostname': 'example.com'}))
        self.assertEqual(parse_destination('203.0.113.0/24 tcp 1-1024')[1], '203.0.113.0/24 tcp 1-1024')
        for code in egress_requests.REFUSALS:
            EgressRefused(code)
        with self.assertRaises(ValueError):
            EgressRefused('something-else')

    def test_a_tenant_without_a_network_policy_or_a_member_without_a_group_is_refused(self):
        loner = Membership.objects.create(
            organization=self.organization, user=User.objects.create_user(username='loner'))
        with self.assertRaises(EgressRefused) as caught:
            self.propose(member=loner)
        self.assertEqual(caught.exception.code, 'no-group')
        HostnamePolicyDocument.objects.all().delete()
        with self.assertRaises(EgressRefused) as caught:
            self.propose()
        self.assertEqual(caught.exception.code, 'no-network-policy')
        self.assertEqual(EgressAccessRequest.objects.count(), 0)

    def test_a_member_of_several_groups_leaves_the_owner_to_the_approver(self):
        second = Team.objects.create(organization=self.organization, name='Second', revision=1)
        self.join(self.member, second)
        row = EgressAccessRequest.objects.get(pk=self.propose()['id'])
        self.assertIsNone(row.team_id)
        self.assertEqual(row.candidate_teams, sorted([str(self.team.pk), str(second.pk)]))

    def test_the_subject_and_tenant_limits_hold_and_a_rejection_frees_a_slot(self):
        for index in range(10):
            self.propose(destination=f'host{index}.example.org')
        with self.assertRaises(EgressRefused) as caught:
            self.propose(destination='eleventh.example.org')
        self.assertEqual(caught.exception.code, 'subject-limit')
        self.assertEqual(self.propose(destination='host3.example.org')['state'], 'pending')
        reject(self.network, self.propose(destination='host3.example.org')['id'], now=NOW)
        self.assertEqual(self.propose(destination='eleventh.example.org')['state'], 'pending')
        with mock.patch.object(egress_requests, 'TENANT_LIMIT', 12):
            other = Membership.objects.create(
                organization=self.organization, user=User.objects.create_user(username='second'))
            self.join(other, self.team)
            self.propose(destination='a.example.org', member=other)
            self.propose(destination='b.example.org', member=other)
            with self.assertRaises(EgressRefused) as caught:
                self.propose(destination='c.example.org', member=other)
            self.assertEqual(caught.exception.code, 'tenant-limit')
        self.assertEqual(EgressAccessRequest.objects.filter(state='pending').count(), 12)

    def test_malformed_trusted_input_is_a_caller_error(self):
        foreign = Membership.objects.create(
            organization=self.other, user=User.objects.create_user(username='foreign'))
        with self.assertRaises(ValidationError):
            self.propose(member=foreign)
        with self.assertRaises(ValidationError):
            self.propose(bot='not-a-uuid')
        with self.assertRaises(ValidationError):
            self.propose(reason='x' * 513)
        self.assertEqual(EgressAccessRequest.objects.count(), 0)

    def test_the_subject_list_is_bounded_and_closed(self):
        self.assertEqual(list_for_subject(self.organization, self.member), [])
        answer = self.propose()
        reject(self.network, answer['id'], note='Use the mirror.', now=NOW)
        self.assertEqual(list_for_subject(self.organization, self.member), [
            {'id': answer['id'], 'state': 'rejected', 'destination': 'example.org', 'note': 'Use the mirror.'}])
        self.assertEqual(list_for_subject(self.organization, self.network), [])
        with mock.patch.object(egress_requests, 'LIST_LIMIT', 2):
            for index in range(3):
                self.propose(destination=f'host{index}.example.org', now=NOW + timedelta(minutes=index))
            self.assertEqual([item['destination'] for item in list_for_subject(self.organization, self.member)],
                             ['host2.example.org', 'host1.example.org'])


class ConcurrentProposalTests(Fixture, TransactionTestCase):
    def setUp(self):
        self.build()

    def test_a_concurrent_insert_for_the_same_destination_answers_the_existing_request(self):
        # The second writer wins the partial unique index between the
        # existence check and the insert; the loser's savepoint is rolled back
        # and it answers the winner's request, so no second row exists.
        winner = {}

        def race(member, at=None):
            winner['answer'] = EgressAccessRequest.objects.create(
                organization=self.organization, subject=member, team=self.team,
                candidate_teams=[str(self.team.pk)], bot=uuid4(), run=uuid4(),
                policy_revision=self.document.revision, kind='hostname', destination='example.org',
                rule={'hostname': 'example.org'}, reason='first', expires_at=NOW + timedelta(days=7))
            return [str(self.team.pk)]

        with mock.patch.object(egress_requests, 'active_team_ids', race):
            answer = self.propose()
        self.assertEqual(answer['id'], str(winner['answer'].pk))
        self.assertEqual(EgressAccessRequest.objects.count(), 1)


class DecisionTests(Fixture, TestCase):
    def setUp(self):
        self.build()
        self.request_id = self.propose()['id']


    def test_a_grant_the_delta_marks_platform_adjacent_is_refused_and_recorded(self):
        request_id = self.propose(destination='10.9.1.0/24 tcp 443-443')['id']
        # The proposal passed with no platform ranges; the deployment names one
        # before the decision, and the ceiling check is bypassed to reach the
        # delta's own refusal, which bounds the save path whatever the caller.
        with self.settings(NETWORK_PLATFORM_RANGES=('10.9.0.0/16',)), \
                mock.patch.object(egress_requests, 'ceiling_refusal', return_value=None), \
                mock.patch.object(egress_requests, '_refused') as record:
            with self.assertRaisesMessage(ValidationError, 'overlaps addresses the platform itself uses'):
                approve(self.network, request_id, expected_network_revision=1, now=NOW)
        record.assert_called_once_with(self.organization, self.network, 'policy.egress-approve', 'platform-adjacent')
        self.assertEqual(EgressAccessRequest.objects.get(pk=request_id).state, 'pending')
        self.assertEqual(HostnamePolicyDocument.objects.count(), 1)

    def test_an_address_approval_merges_into_the_group_address_grants(self):
        request_id = self.propose(destination='203.0.113.0/24 tcp 443-443')['id']
        row = approve(self.network, request_id, expected_network_revision=1, now=NOW)
        document = current_hostname_policy(self.organization)
        self.assertEqual(document.team_address_grants, {str(self.team.pk): [
            {'cidr': '203.0.113.0/24', 'protocol': 'tcp', 'port_start': 443, 'port_end': 443}]})
        self.assertEqual(row.granted_revision, document.revision)
        decision = decide_address(self.compiled(), address='203.0.113.7', protocol='tcp', port=443,
                                  at=int(NOW.timestamp()))
        self.assertEqual(decision['decision'], 'allow')

    def test_a_grant_the_policy_already_carries_records_the_current_revision(self):
        self.policy(team_grants={str(self.team.pk): ['example.org']})
        row = approve(self.network, self.request_id, expected_network_revision=2, now=NOW)
        self.assertEqual((row.granted_revision, HostnamePolicyDocument.objects.count()), (2, 2))


    def test_a_grant_outside_the_company_ceiling_is_refused_with_the_reason(self):
        cases = [
            ('locked.example.com', {}, 'company-locked'),
            ('blocked.example.com', {}, 'restricted'),
            ('sub.corp.example.com', {'PLATFORM_DENIALS': ('*.corp.example.com',)}, 'platform-denied'),
            ('mail.example.com', {'MANDATORY_MEDIATION': ('mail.example.com',)}, 'mandatory-mediated'),
            ('198.51.100.0/26 tcp 443-443', {}, 'restricted'),
            ('10.10.0.0/16 tcp 22-22', {'NETWORK_PLATFORM_RANGES': ('10.10.5.0/24',)}, 'platform-denied'),
        ]
        for destination, overrides, reason in cases:
            with self.subTest(destination=destination):
                request_id = self.propose(destination=destination)['id']
                row = EgressAccessRequest.objects.get(pk=request_id)
                if overrides:
                    self.assertIsNone(ceiling_refusal(row, self.document))
                with self.settings(**overrides):
                    self.assertEqual(ceiling_refusal(row, self.document), reason)
                    with self.assertRaisesMessage(ValidationError, CEILING_MESSAGES[reason]):
                        approve(self.network, request_id, expected_network_revision=1, now=NOW)
                self.assertEqual(EgressAccessRequest.objects.get(pk=request_id).state, 'pending')
        self.assertEqual(HostnamePolicyDocument.objects.count(), 1)
        self.assertEqual(ceiling_refusal(EgressAccessRequest.objects.get(pk=self.request_id),
                                         self.policy(mode='none', company_defaults=[])), 'mode-none')

    def test_a_stale_revision_an_unknown_request_and_a_member_are_refused(self):
        self.policy()
        with self.assertRaisesMessage(ValidationError, 'The network policy changed. Reload before saving.'):
            approve(self.network, self.request_id, expected_network_revision=1, now=NOW)
        with self.assertRaisesMessage(ValidationError, 'Unknown egress request.'):
            approve(self.network, uuid4(), expected_network_revision=2, now=NOW)
        foreign = Membership.objects.create(
            organization=self.other, user=User.objects.create_user(username='foreign'),
            role=Membership.Role.NETWORK_ADMIN)
        with self.assertRaisesMessage(ValidationError, 'Unknown egress request.'):
            approve(foreign, self.request_id, expected_network_revision=2, now=NOW)
        with self.assertRaises(ValidationError):
            approve(self.member, self.request_id, expected_network_revision=2, now=NOW)
        with self.assertRaises(ValidationError):
            reject(self.member, self.request_id, now=NOW)
        self.assertEqual(EgressAccessRequest.objects.get().state, 'pending')


    def test_rejection_and_a_decided_request_cannot_move_again(self):
        row = reject(self.network, self.request_id, note='no', now=NOW)
        self.assertEqual((row.state, row.note, row.decided_by_id, row.granted_revision), ('rejected', 'no', self.network.pk, None))
        with self.assertRaisesMessage(ValidationError, 'already rejected'):
            approve(self.network, self.request_id, expected_network_revision=1, now=NOW)
        row.note = 'changed'
        with self.assertRaises(ValidationError):
            row.save()
        pending = EgressAccessRequest.objects.get(pk=self.propose(destination='other.example.org')['id'])
        pending.destination = 'changed.example.org'
        pending.state = 'rejected'
        pending.decided_at = NOW
        pending.decided_by = self.network
        with self.assertRaisesMessage(ValidationError, 'immutable'):
            pending.save()


class ExpiryTests(Fixture, TestCase):
    def setUp(self):
        self.build()

    def test_a_pending_request_expires_after_seven_days(self):
        request_id = self.propose()['id']
        later = NOW + timedelta(days=7)
        self.assertEqual(expire(now=later - timedelta(seconds=1)), 0)
        out = StringIO()
        with mock.patch.object(egress_requests.timezone, 'now', lambda: later):
            call_command('expire_egress_requests', stdout=out)
        self.assertEqual(out.getvalue().strip(), 'expired 1')
        row = EgressAccessRequest.objects.get(pk=request_id)
        self.assertEqual((row.state, row.decided_at, row.decided_by_id), ('expired', later, None))
        with self.assertRaisesMessage(ValidationError, 'already expired'):
            approve(self.network, request_id, expected_network_revision=1, now=later)
        self.assertEqual(self.propose(now=later)['state'], 'pending')
        # A decided or expired request leaves 92 days after its decision; a
        # pending one stays, and so does any request of a company that an extension's record hold keeps.
        from types import SimpleNamespace
        from .record_purges import purge_records
        self.assertEqual(purge_records(now=later + timedelta(days=92))['EgressAccessRequest'], 0)
        holds = SimpleNamespace(held_companies=lambda: {row.organization_id})
        with mock.patch('tenancy.record_purges.record_holds', return_value=holds):
            self.assertEqual(purge_records(now=later + timedelta(days=92, seconds=1))['EgressAccessRequest'], 0)
        self.assertEqual(purge_records(now=later + timedelta(days=92, seconds=1))['EgressAccessRequest'], 1)
        self.assertEqual(list(EgressAccessRequest.objects.values_list('state', flat=True)), ['pending'])
