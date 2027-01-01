from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from publication.models import AuthorityRecord, TenantAuthority
from .groups import active_memberships, remove_group, save_group
from .group_views import group_snapshot
from .group_model_policy import effective_group_model, save_group_model_policy
from .hostname_policy import create_hostname_policy, current_hostname_policy, generation_policy_source
from .managed_policy import resolve_subject_policy
from .models import Membership, Organization, PolicyProfile, PolicyTeamMembership, Team, User
from .model_selection import select_model
from testing.membership_test_fixtures import cutover_roles
from datetime import timedelta
from .teams import (
    RETIRED_TEAM,
    active_team_ids,
    memberships_in_force,
    subject_memberships_in_force,
    team_names,
)
from testing.skill_test_fixtures import SkillCatalogFixture
from .views import _active_group_names


class GroupSettingsTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Company', slug='company')
        self.admin = cutover_roles(Membership.objects.create(organization=self.org, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='admin')))
        self.person = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='member'))
        self.foreign = Membership.objects.create(organization=Organization.objects.create(name='Elsewhere', slug='elsewhere'),
            user=User.objects.create_user(username='foreign'))
        self.client.force_login(self.admin.user)
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': ['bot:dispatch']}]
        PolicyProfile.objects.create(organization=self.org, revision=1, company_defaults=dims,
            platform_envelope=dims, team_delegation_ceiling=dims)
        TenantAuthority.objects.create(organization=self.org, current_revision=1)
        # ADR 0200: the company's model choices are its registered endpoints.
        from .model_endpoints import register_model_endpoint
        register = lambda label, origin: register_model_endpoint(
            self.admin, label=label, kind='openai', base_url=origin, model=label + '-model',
            context_tokens=131072, max_output_tokens=4096)
        self.qwen_endpoint = register('qwen', 'https://qwen.example.test')
        self.spark_endpoint = register('spark', 'https://spark.example.test')
        self.qwen, self.spark = f'endpoint:{self.qwen_endpoint.pk}', f'endpoint:{self.spark_endpoint.pk}'

    def create(self, **changes):
        return save_group(self.admin, **{'name': 'Research', 'subjects': [str(self.person.pk)], **changes})

    def test_snapshot_flags_read_current_authority_once(self):
        # The five editor flags share one capability read.
        import tenancy.capabilities as capabilities
        with patch.object(capabilities, 'current_member', wraps=capabilities.current_member) as current:
            snapshot = group_snapshot(self.admin)
        flags = {name: snapshot[name] for name in ('can_manage_models', 'can_manage_security', 'can_manage_network',
                                                   'can_manage_members', 'can_manage_sharing')}
        self.assertEqual(flags, {name: True for name in flags})
        self.assertLessEqual(current.call_count, 2)
        self.assertEqual(self.client.get(reverse('model-access')).json()['can_manage'], True)
        self.client.force_login(self.person.user)
        self.assertEqual(self.client.get(reverse('model-access')).status_code, 404)


    def test_one_mapping_names_each_group_model_keys_transport(self):
        from .group_model_policy import key_transport
        # ADR 0200: only a registered endpoint is a transport; removed choices name none.
        self.assertEqual([key_transport(key) for key in ('local:qwen', 'anthropic-direct', f'endpoint:{uuid4()}',
                                                         'runtime-default', None)],
                         [None, None, 'endpoint', None, None])

    def test_creation_and_removal_use_existing_membership_and_audited_outbox(self):
        group = self.create()
        self.assertEqual(list(active_memberships(group).values_list('subject_id', flat=True)), [self.person.pk])
        # docs/editions.md: only an extension adds the provider write operations; the open edition adds none.
        from .test_managed_policy import connector_write_operations
        google = connector_write_operations()
        self.assertEqual({d.name: d.value for d in resolve_subject_policy(self.person).policy.dimensions}['operations'],
                         tuple(sorted({'bot:dispatch'} | google)))
        record = AuthorityRecord.objects.latest('revision')
        self.assertEqual(record.payload['members'], [str(self.person.pk)])
        self.assertFalse(record.audit_acknowledged)
        self.assertFalse(record.published)
        saved = save_group(self.admin, group=str(group.pk), expected_revision=group.revision, name='Research', subjects=[])
        self.assertGreater(saved.revision, group.revision)
        self.assertFalse(active_memberships(saved).exists())
        self.assertEqual(PolicyTeamMembership.objects.filter(team=group).count(), 1)
        self.assertIsNotNone(PolicyTeamMembership.objects.get(team=group).expires_at)
        self.assertEqual(AuthorityRecord.objects.latest('revision').payload['previous_members'], [str(self.person.pk)])

    def test_remove_group_retires_access_and_preserves_history(self):
        group = self.create()
        original_name = group.name
        removed = remove_group(self.admin, str(group.pk), expected_revision=group.revision)
        self.assertFalse(removed.active)
        self.assertFalse(active_memberships(removed).exists())
        self.assertTrue(PolicyTeamMembership.objects.filter(team=removed).exists())
        self.assertEqual(AuthorityRecord.objects.latest('revision').payload['previous_name'], original_name)
        self.assertFalse(any(row['id'] == str(group.pk) for row in group_snapshot(self.admin)['groups']))
        replacement = self.create()
        self.assertEqual(replacement.name, original_name)
        with self.assertRaises(ValidationError):
            remove_group(self.admin, str(group.pk), expected_revision=group.revision)

    def network_policy(self, **grants):
        return create_hostname_policy(self.admin, mode='team-only', company_defaults=[],
            company_restrictions=[], company_locks=[], **{'team_grants': {}, **grants})

    def test_remove_group_is_refused_while_the_network_policy_grants_to_it(self):
        group = self.create()
        rule = {'cidr': '203.0.113.10/32', 'protocol': 'tcp', 'port_start': 1194, 'port_end': 1194}
        self.network_policy(team_grants={str(group.pk): ['vpn.example.com']},
                            team_address_grants={str(group.pk): [rule]})
        row = next(row for row in group_snapshot(self.admin)['groups'] if row['id'] == str(group.pk))
        self.assertEqual((row['hostnames'], row['address_grants']), (['vpn.example.com'], 1))
        with self.assertRaisesMessage(ValidationError, 'still grants 1 hostname and 1 IP address rule'):
            remove_group(self.admin, str(group.pk), expected_revision=group.revision)
        group.refresh_from_db()
        self.assertTrue(group.active)
        self.assertTrue(active_memberships(group).exists())
        self.network_policy(team_address_grants={str(group.pk): [rule]})
        with self.assertRaisesMessage(ValidationError, 'still grants 1 IP address rule in'):
            remove_group(self.admin, str(group.pk), expected_revision=group.revision)
        self.network_policy()
        self.assertFalse(remove_group(self.admin, str(group.pk), expected_revision=group.revision).active)


    def test_network_page_names_removed_groups_the_saved_policy_still_grants_to(self):
        from .network_view import retired_policy_teams
        group, kept = self.create(), self.create(name='Kept')
        rule = {'cidr': '203.0.113.10/32', 'protocol': 'tcp', 'port_start': 1194, 'port_end': 1194}
        self.network_policy(team_grants={str(kept.pk): ['kept.example.com']},
                            team_address_grants={str(group.pk): [rule]})
        self.assertEqual(retired_policy_teams(current_hostname_policy(self.org)), [])
        # A group removed before removal checked grants left its rule behind.
        Team.objects.filter(pk=group.pk).update(active=False)
        self.assertEqual(retired_policy_teams(current_hostname_policy(self.org)), [str(group.pk)])
        with self.assertRaisesMessage(ValidationError, 'unavailable group'):
            self.network_policy(team_address_grants={str(group.pk): [rule]})
        self.network_policy(team_address_grants={str(kept.pk): [rule]})
        self.assertEqual(retired_policy_teams(current_hostname_policy(self.org)), [])

    def test_remove_group_form_requires_current_revision_and_admin(self):
        group = self.create()
        url = reverse('company-groups')
        self.assertRedirects(self.client.post(url, {'remove_group': str(group.pk), 'revision': '0'}),
                             reverse('home'), fetch_redirect_response=False)
        self.assertNotEqual(self.client.session['settings_notice'], 'Group removed. Its access ends within a few minutes.')
        group.refresh_from_db()
        self.assertTrue(group.active)
        self.client.force_login(self.person.user)
        self.assertEqual(self.client.post(url, {
            'remove_group': str(group.pk), 'revision': str(group.revision)}).status_code, 404)
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.post(url, {
            'remove_group': str(group.pk), 'revision': str(group.revision)}).status_code, 302)
        group.refresh_from_db()
        self.assertFalse(group.active)

    def test_role_tenant_and_stale_revision_are_checked_without_mutation(self):
        group = self.create()
        count = AuthorityRecord.objects.count()
        bad = [(self.person, {}), (self.admin, {'subjects': [str(self.foreign.pk)]}),
               (self.admin, {'group': str(uuid4()), 'expected_revision': group.revision}),
               (self.admin, {'group': str(group.pk), 'expected_revision': 0})]
        for actor, change in bad:
            with self.subTest(change=change), self.assertRaises(ValidationError):
                save_group(actor, **{'name': 'Another', 'subjects': [], **change})
        Membership.objects.filter(pk=self.admin.pk).update(status=Membership.Status.SUSPENDED)
        with self.assertRaises(ValidationError):
            self.create(name='Stale administrator')
        self.assertEqual(AuthorityRecord.objects.count(), count)
        self.assertEqual(Team.objects.count(), 1)


    def test_network_editor_preserves_company_restrictions_and_other_group_grants(self):
        group = self.create()
        other = self.create(name='Other', subjects=[])
        network = create_hostname_policy(self.admin, mode='team-only', company_defaults=[],
            company_restrictions=['blocked.example.com'], company_locks=[],
            team_grants={str(other.pk): ['other.example.com']},
            company_address_grants=[{'cidr': '203.0.113.0/24', 'protocol': 'tcp',
                                     'port_start': 443, 'port_end': 443}])
        form = {'group': str(group.pk), 'revision': group.revision, 'name': group.name,
                'subjects': [str(self.person.pk)], 'hostnames': 'research.example.com', 'network_revision': network.revision}
        # The change is reviewed and confirmed before it is saved (ADR 0120).
        unconfirmed = self.client.post(reverse('company-groups'), form)
        self.assertRedirects(unconfirmed, reverse('home'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['settings_notice'], 'Review the network change and confirm.')
        self.assertEqual(current_hostname_policy(self.org).revision, network.revision)
        form['confirm'] = self.client.post(reverse('network-policy-preview'), form).json()['confirm']
        response = self.client.post(reverse('company-groups'), form)
        self.assertEqual(response.status_code, 302)
        saved = current_hostname_policy(self.org)
        self.assertEqual(saved.delta_counts['new-hostname'], 1)
        self.assertEqual(saved.company_restrictions, ['blocked.example.com'])
        self.assertEqual(saved.team_grants, {str(group.pk): ['research.example.com'], str(other.pk): ['other.example.com']})
        self.assertEqual(saved.company_address_grants, network.company_address_grants)
        now = int(timezone.now().timestamp()) + 1
        source = generation_policy_source(saved, self.person, evaluated_at=now, expires_at=now+60, platform_revision=1)
        self.assertEqual([t['team'] for t in source['teams']], [str(group.pk)])

    def test_stale_network_form_rolls_back_membership_and_name_changes(self):
        group = self.create()
        create_hostname_policy(self.admin, mode='team-only', company_defaults=[],
            company_restrictions=[], company_locks=[], team_grants={})
        response = self.client.post(reverse('company-groups'), {
            'group': str(group.pk), 'revision': group.revision, 'name': 'Changed',
            'subjects': [], 'hostnames': 'new.example.com', 'network_revision': '0'})
        self.assertRedirects(response, reverse('home'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['settings_tab'], 'groups')
        group.refresh_from_db()
        self.assertEqual(group.name, 'Research')
        self.assertTrue(active_memberships(group).exists())

    def test_page_csrf_roles_and_effective_policy_owner_filter(self):
        self.create()
        page = self.client.get(reverse('company-groups'))
        self.assertRedirects(page, reverse('home'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['settings_tab'], 'groups')
        effective = self.client.get(reverse('company-groups'), {'format': 'json', 'subject': str(self.person.pk)})
        from .test_managed_policy import connector_write_operations
        google = connector_write_operations()
        self.assertEqual({d['name']: d['value'] for d in effective.json()['dimensions']}['operations'],
                         sorted({'bot:dispatch'} | google))
        for subject in (str(self.foreign.pk), 'not-an-identifier'):
            self.assertEqual(self.client.get(reverse('company-groups'), {
                'format': 'json', 'subject': subject}).status_code, 404)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.admin.user)
        self.assertEqual(csrf.post(reverse('company-groups'), {'name': 'Blocked'}).status_code, 403)
        self.client.force_login(self.person.user)
        self.assertEqual(self.client.get(reverse('company-groups')).status_code, 404)
        self.assertEqual(self.client.post(reverse('company-groups'), {'name': 'Blocked'}).status_code, 404)


    def test_a_revised_endpoint_carries_the_company_selection_and_group_policies(self):
        """Product owner, 2026-10-02: raising an endpoint's output limit must
        not need a second selection; a replaced revision is unavailable."""
        from .model_endpoints import register_model_endpoint, revise_model_endpoint
        fields = dict(kind='openai', base_url='https://api.openai.com', model='gpt-5.6-luna',
                      context_tokens=262144, max_output_tokens=1024)
        endpoint = register_model_endpoint(self.admin, label='luna', **fields)
        select_model(self.admin, transport='endpoint', endpoint=endpoint.pk)
        key, qwen = f'endpoint:{endpoint.pk}', self.qwen
        # A key in the group's list that is no longer a company choice must not stop the carry.
        sol = register_model_endpoint(self.admin, label='sol', **{**fields, 'model': 'gpt-5.6-sol'})
        group = self.create()
        save_group_model_policy(self.admin, group, allowed_models=[key, qwen, f'endpoint:{sol.pk}'], default_model=key)
        before = effective_group_model(self.person)
        self.assertEqual(before['key'], key)
        # A bot's own pick follows the revision too.
        from .bot_model import choose
        from .group_model_policy import bot_model
        bot = str(uuid4())
        choose(self.person, bot, key)
        from .models import BotModelChoice
        from .test_rooms import saved_rows
        with saved_rows(BotModelChoice) as saved:
            revise_model_endpoint(self.admin, sol, **{**fields, 'model': 'gpt-5.6-sol', 'enabled': False})
            revised = revise_model_endpoint(self.admin, endpoint, **{**fields, 'max_output_tokens': 4096})
        self.assertEqual([getattr(row, '_carried_by', None) for row in saved], [self.admin.pk])
        new = f'endpoint:{revised.pk}'
        self.assertEqual(self.org.model_selections.latest('revision').endpoint, revised)
        policy = group.model_policies.latest('revision')
        self.assertEqual((sorted(policy.allowed_models), policy.default_model), (sorted([new, qwen]), new))
        after = effective_group_model(self.person)
        self.assertEqual((after['key'], after['selection']['endpoint']['max_output_tokens']), (new, 4096))
        self.assertEqual((bot_model(self.person, bot)['key'], bot_model(self.person, bot)['source']), (new, 'bot-choice'))
        # A disabled revision is not selectable, so nothing moves to it.
        selections = self.org.model_selections.count()
        disabled = revise_model_endpoint(self.admin, revised, **{**fields, 'enabled': False})
        self.assertEqual(self.org.model_selections.count(), selections)
        self.assertEqual(self.org.model_selections.latest('revision').endpoint, revised)
        self.assertNotIn(f'endpoint:{disabled.pk}', group.model_policies.latest('revision').allowed_models)
        # The pick is not moved to it or to another model.
        self.assertEqual(self.person.bot_model_choices.get().model_key, new)

    def test_explicit_empty_group_model_allowlist_denies_and_stale_save_is_atomic(self):
        group = self.create()
        policy = save_group_model_policy(self.admin, group, allowed_models=[])
        # Without a company model a member has no model at all (ADR 0200), so
        # the empty allowlist's own denial shows once the company has one.
        self.assertIsNone(effective_group_model(self.person)['selection'])
        select_model(self.admin, transport='endpoint', endpoint=self.spark_endpoint.pk)
        self.assertFalse(effective_group_model(self.person)['available'])
        count = AuthorityRecord.objects.count()
        with self.assertRaises(ValidationError):
            save_group_model_policy(self.admin, group, allowed_models=[self.spark], expected_revision=0)
        self.assertEqual(AuthorityRecord.objects.count(), count)
        self.assertEqual(group.model_policies.latest('revision'), policy)

    def test_group_page_saves_and_displays_model_policy(self):
        group = self.create()
        response = self.client.post(reverse('company-groups'), {
            'group': str(group.pk), 'revision': group.revision, 'name': group.name,
            'subjects': [str(self.person.pk)], 'model_policy': '1',
            'model_revision': '', 'allowed_models': [self.spark], 'default_model': self.spark})
        self.assertEqual(response.status_code, 302)
        model = self.client.get(reverse('company-groups'), {
            'format': 'json', 'subject': str(self.person.pk)}).json()['model']
        self.assertEqual((model['key'], model['source']), (self.spark, 'group-default'))
        # Disabling an allowed model marks it unavailable in group_snapshot and lets an admin add qwen without dropping it;
        # an unrestricted group (allowed_models=None) in the same organization also renders cleanly.
        from .models import ModelEndpoint
        unrestricted = save_group(self.admin, name='Unrestricted', subjects=[])
        save_group_model_policy(self.admin, unrestricted, allowed_models=None, default_model='')
        ModelEndpoint.objects.filter(pk=self.spark_endpoint.pk).update(enabled=False)
        snap = group_snapshot(self.admin)
        self.assertEqual({c['key']: c.get('unavailable') for c in snap['model_choices']}[self.spark], 'disabled')
        group.refresh_from_db()
        policy = group.model_policies.latest('revision')
        added = self.client.post(reverse('company-groups'), {
            'group': str(group.pk), 'revision': group.revision, 'name': group.name,
            'subjects': [str(self.person.pk)], 'model_policy': '1',
            'model_revision': str(policy.revision), 'allowed_models': [self.spark, self.qwen], 'default_model': self.spark})
        self.assertEqual(added.status_code, 302)
        self.assertEqual(sorted(group.model_policies.latest('revision').allowed_models), sorted([self.spark, self.qwen]))
        # Removing an allowed model by appending a tombstone revision reports 'removed', not 'earlier revision'.
        from django.db import transaction
        from .model_endpoints import remove_model_endpoint
        self.spark_endpoint.refresh_from_db()
        with transaction.atomic():
            remove_model_endpoint(self.admin, self.spark_endpoint)
        removed_snap = group_snapshot(self.admin)
        self.assertEqual({c['key']: c.get('unavailable') for c in removed_snap['model_choices']}[self.spark], 'removed')
        # Adding an uncarried cross-tenant or unknown model key is still refused.
        other_admin = cutover_roles(Membership.objects.create(
            organization=self.foreign.organization, role=Membership.Role.COMPANY_ADMIN,
            user=User.objects.create_user(username='other-admin')))
        from .model_endpoints import register_model_endpoint
        foreign_ep = register_model_endpoint(
            other_admin, label='foreign', kind='openai', base_url='https://foreign.example.test',
            model='foreign-model', context_tokens=131072, max_output_tokens=4096)
        with self.assertRaises(ValidationError):
            save_group_model_policy(
                self.admin, group, allowed_models=[self.qwen, f'endpoint:{foreign_ep.pk}'],
                expected_revision=group.model_policies.latest('revision').revision)


# --- Merged from tenancy/test_colleagues.py ---

URL = '/account/colleagues/api/'

class ColleagueListTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Company', slug='company')
        self.other_org = Organization.objects.create(name='Other', slug='other')
        member = lambda org, name, **fields: Membership.objects.create(
            organization=org, user=User.objects.create_user(username=name, email=f'{name}@example.com', first_name=name.title()), **fields)
        self.me = member(self.org, 'me')
        self.ada = member(self.org, 'ada')
        self.suspended = member(self.org, 'gone', status=Membership.Status.SUSPENDED)
        self.foreign = member(self.other_org, 'foreign')


    def test_lists_only_active_colleagues_of_the_same_company(self):
        self.client.force_login(self.me.user)
        answer = self.client.get(URL)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer['Cache-Control'].count('no-store'), 1)
        self.assertEqual(answer.json(), {'colleagues': [
            {'subject': str(self.ada.pk), 'name': 'Ada', 'handle': 'ada@example.com'}]})

    def test_an_inactive_member_reads_nothing(self):
        self.client.force_login(self.suspended.user)
        self.assertEqual(self.client.get(URL).status_code, 404)


# --- Merged from tenancy/test_people_and_teams.py ---

class TeamQueryTests(SkillCatalogFixture):
    def test_memberships_in_force_exclude_future_and_expired_rows(self):
        now = timezone.now()
        later = Team.objects.create(organization=self.company, name='Later', revision=1)
        gone = Team.objects.create(organization=self.company, name='Gone', revision=1)
        PolicyTeamMembership.objects.create(team=later, subject=self.inside, revision=1,
                                            starts_at=now + timedelta(hours=1))
        PolicyTeamMembership.objects.create(team=gone, subject=self.inside, revision=1,
                                            starts_at=now - timedelta(days=2), expires_at=now - timedelta(days=1))
        self.assertEqual(active_team_ids(self.inside, now), [str(self.engineering.pk)])
        self.assertEqual(list(subject_memberships_in_force(self.inside, now).values_list('team_id', flat=True)),
                         [self.engineering.pk])
        self.assertEqual(_active_group_names(self.inside, now), ['Engineering'])
        self.assertEqual(list(memberships_in_force(now, team=later)), [])

    def test_team_names_keep_order_and_never_name_another_tenants_team(self):
        self.assertEqual(team_names(self.company.pk, [str(self.retired.pk), str(self.foreign.pk), self.engineering.pk]),
                         [f'Removed group {str(self.retired.pk)[:8]} (applies to no one)', RETIRED_TEAM, 'Engineering'])
