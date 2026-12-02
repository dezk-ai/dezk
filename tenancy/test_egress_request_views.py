"""ADR 0120 tests 3 and 5 at the view level: the approver decides an egress
access request on the company Network tab."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from workspaces.hostname_policy import FINDING_CLASSES

from .egress_requests import propose
from .hostname_policy import create_hostname_policy, current_hostname_policy
from .models import EgressAccessRequest, HostnamePolicyDocument, Membership, Organization, PolicyTeamMembership, Team, User
from .membership_test_fixtures import assign_roles
from .network_view import EGRESS_DELTA_LIMIT, egress_request_rows

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


@override_settings(NETWORK_PLATFORM_RANGES=())
class EgressRequestViewTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name='First', slug='first')
        self.network = self.membership('network', Membership.Role.NETWORK_ADMIN, first_name='Nina', last_name='Net')
        self.security = self.membership('security', Membership.Role.SECURITY_ADMIN)
        self.member = self.membership('member', Membership.Role.MEMBER, first_name='Alice', last_name='Ardent')
        self.team = Team.objects.create(organization=self.organization, name='Engineering', revision=1)
        self.join(self.member, self.team)
        self.document = self.policy()
        self.client.force_login(self.network.user)

    def membership(self, username, role, **names):
        user = User.objects.create_user(username=username, email=f'{username}@example.test', **names)
        return Membership.objects.create(organization=self.organization, user=user, role=role)

    def join(self, member, team):
        return PolicyTeamMembership.objects.create(
            team=team, subject=member, revision=1, starts_at=timezone.now() - timedelta(days=30))

    def policy(self, actor=None, **changes):
        values = {'mode': 'defaults-plus-team', 'company_defaults': ['docs.example.com'],
                  'company_restrictions': ['blocked.example.com'], 'company_locks': ['locked.example.com'],
                  'team_grants': {}}
        values.update(changes)
        return create_hostname_policy(actor or self.network, **values)

    def propose(self, destination='example.org', member=None, reason='docs'):
        return propose(self.organization, member or self.member, bot=uuid4(), run=uuid4(),
                       destination=destination, reason=reason)['id']

    def decide(self, request_id, decision='approve', **fields):
        form = {'request_id': request_id, 'decision': decision, 'network_revision': str(self.document.revision),
                'note': '', **fields}
        self.client.post(reverse('egress-request-decide'), form)
        # ADR 0084 step 4b: the decision's notice and tab reach the page through the bootstrap.
        return self.client.get(reverse('api-bootstrap'))

    def snapshot(self):
        # The bootstrap carries the network panel; the panel endpoint serves the same snapshot.
        response = self.client.get(reverse('api-bootstrap'))
        self.assertEqual(response.status_code, 200)
        snapshot = response.json()['snapshots']['network']
        data = self.client.get(reverse('settings-panel-data', args=['network']))
        self.assertEqual(data.status_code, 200)
        self.assertEqual(data.json()['egress_requests'], snapshot['egress_requests'])
        return snapshot

    # --- the snapshot ---------------------------------------------------------


    def test_the_snapshot_marks_a_ceiling_refusal_and_a_stale_request(self):
        refused = self.propose(destination='locked.example.com')
        self.document = self.policy(company_defaults=['docs.example.com', 'other.example.com'])
        stale = self.propose(destination='fresh.example.org')
        rows = {row['id']: row for row in self.snapshot()['egress_requests']}
        self.assertEqual((rows[refused]['ceiling_refusal'], rows[refused]['delta'], rows[refused]['stale']),
                         ('company-locked', None, True))
        self.assertEqual((rows[stale]['ceiling_refusal'], rows[stale]['stale'], rows[stale]['policy_revision']),
                         (None, False, 2))
        self.assertEqual(rows[stale]['delta']['counts']['new-hostname'], 1)


    def test_a_page_decision_answers_in_place_with_the_fresh_network_snapshot(self):
        """The Network tab posts with Accept: application/json and stays where it
        was (2026-10-11); the answer carries the notice and the fresh snapshot,
        and leaves no notice or tab in the session for a later page load."""
        first, second = self.propose(), self.propose(destination='second.example.org')
        response = self.client.post(reverse('egress-request-decide'), {
            'request_id': first, 'decision': 'approve', 'network_revision': str(self.document.revision), 'note': ''},
            headers={'Accept': 'application/json'})
        self.assertEqual(response.status_code, 200)
        answer = response.json()
        self.assertTrue(answer['ok'])
        self.assertIn('example.org granted to Engineering in revision 2', answer['text'])
        self.assertEqual(answer['network']['revision'], 2)
        self.assertEqual([row['id'] for row in answer['network']['egress_requests']], [second])
        self.assertEqual(answer['network']['team_grants'], {str(self.team.pk): ['example.org']})
        self.assertNotIn('network_notice', self.client.session)
        self.assertNotIn('settings_tab', self.client.session)
        # A refused decision answers not ok with the same fresh snapshot.
        refused = self.client.post(reverse('egress-request-decide'), {
            'request_id': second, 'decision': 'approve', 'network_revision': '1', 'note': ''},
            headers={'Accept': 'application/json'}).json()
        self.assertFalse(refused['ok'])
        self.assertTrue(refused['text'])
        self.assertEqual([row['id'] for row in refused['network']['egress_requests']], [second])
        self.assertEqual(EgressAccessRequest.objects.get(pk=second).state, 'pending')

    def test_a_member_without_a_network_role_sees_no_requests_and_cannot_decide(self):
        request_id = self.propose()
        self.client.force_login(self.member.user)
        page = self.client.get(reverse('api-bootstrap')).json()
        self.assertNotIn('network', page['snapshots'])
        self.assertNotIn('network', page['shell']['company_tabs'])
        # The panel endpoint answers a member without a network role not found.
        self.assertEqual(self.client.get(reverse('settings-panel-data', args=['network'])).status_code, 404)
        self.assertEqual(self.client.post(reverse('egress-request-decide'), {
            'request_id': request_id, 'decision': 'approve', 'network_revision': '1'}).status_code, 404)
        self.assertEqual(self.client.get(reverse('egress-request-decide')).status_code, 405)
        self.assertEqual(EgressAccessRequest.objects.get().state, 'pending')

    # --- test 3: the approval creates the grant ---------------------------------


    def test_the_requester_cannot_approve_its_own_request(self):
        assign_roles(self.member, Membership.Role.NETWORK_ADMIN)
        request_id = self.propose()
        self.client.force_login(self.member.user)
        response = self.decide(request_id)
        self.assertContains(response, 'You cannot approve your own request.')
        self.assertEqual(EgressAccessRequest.objects.get().state, 'pending')
        self.assertEqual(HostnamePolicyDocument.objects.count(), 1)

    # --- test 5: the company ceiling --------------------------------------------

    def test_a_grant_outside_the_company_ceiling_is_refused_from_the_view(self):
        request_id = self.propose(destination='blocked.example.com')
        self.assertEqual(self.snapshot()['egress_requests'][0]['ceiling_refusal'], 'restricted')
        response = self.decide(request_id)
        self.assertIn("Your company's restrictions block this destination, so it can't be approved for a group.",
                      response.json()['notices']['network'])
        self.assertEqual(EgressAccessRequest.objects.get().state, 'pending')
        self.assertEqual(HostnamePolicyDocument.objects.count(), 1)

    def test_a_stale_revision_is_refused_with_the_reload_message(self):
        request_id = self.propose()
        self.policy()
        response = self.decide(request_id, network_revision='1')
        self.assertContains(response, 'The network policy changed. Reload before saving.')
        response = self.decide(request_id, network_revision='')
        self.assertContains(response, 'The network revision is missing.')
        self.assertEqual(EgressAccessRequest.objects.get().state, 'pending')

    def test_a_multi_group_request_requires_a_chosen_group(self):
        second = Team.objects.create(organization=self.organization, name='Second', revision=1)
        self.join(self.member, second)
        request_id = self.propose()
        [row] = self.snapshot()['egress_requests']
        self.assertEqual((row['team'], [team['name'] for team in row['candidate_teams']]), (None, ['Engineering', 'Second']))
        self.assertContains(self.decide(request_id), 'Choose the group that receives this grant.')
        self.assertContains(self.decide(request_id, team=str(uuid4())), 'That group is not available for this request.')
        response = self.decide(request_id, team=str(second.pk))
        self.assertContains(response, 'Egress request approved: example.org granted to Second in revision 2.')
        self.assertEqual(current_hostname_policy(self.organization).team_grants, {str(second.pk): ['example.org']})

    def test_rejection_records_the_note_and_malformed_posts_are_notices(self):
        request_id = self.propose()
        response = self.decide(request_id, decision='reject', note='Use the mirror instead.')
        self.assertContains(response, 'Egress request rejected.')
        row = EgressAccessRequest.objects.get()
        self.assertEqual((row.state, row.note, row.decided_by_id), ('rejected', 'Use the mirror instead.', self.network.pk))
        self.assertEqual(HostnamePolicyDocument.objects.count(), 1)
        self.assertContains(self.decide(request_id, decision='maybe'), 'Choose approve or reject.')
        self.assertContains(self.decide(request_id, note='n' * 201), 'The note field is invalid.')
        self.assertContains(self.decide(str(uuid4())), 'Unknown egress request.')
        self.assertContains(self.decide(request_id), 'This request is already rejected.')
