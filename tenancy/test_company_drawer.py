"""ADR 0076: the Company drawer renders the tabs the signed-in role may act on, in order."""
from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Membership, Organization, PolicyTeamMembership, Team, User
from testing.membership_test_fixtures import cutover_roles
from unittest import skipUnless
from testing.edition_test_support import open_edition


def boot(client):
    """The standalone page's bootstrap (ADR 0084 step 4b removed the template page)."""
    return client.get(reverse('api-bootstrap')).json()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class CompanyDrawerTests(TestCase):
    # docs/editions.md: Community has no model class; an extension's suite gives the class of its model.
    # The roles that the reviewed cutover gave the security administrator (membership_test_fixtures.cutover_roles);
    # an extension's suite adds the roles of its own feature groups.
    ADMIN_ROLES = 'Company administrator, Security administrator'

    def publisher_link_checks(self, actions):
        """An extension adds the addresses of its own People actions; the open card has only its own."""
        self.assertEqual(set(actions), {'roles', 'ownership', 'status', 'invite', 'revoke_invitation', 'size',
                                        'default_size', 'reset_computer'})

    def model_card(self, name):
        """The Overview card of the company model; an extension adds the entries of its own model features."""
        return {'name': name, 'key_source': ''}

    def setUp(self):
        self.admin_user = User.objects.create_user(username='sec', password='synthetic-test-password', first_name='Sam', last_name='Admin', email='sam@example.test')
        self.network_user = User.objects.create_user(username='net', password='synthetic-test-password', first_name='Nia', last_name='Net')
        self.member_user = User.objects.create_user(username='mem', password='synthetic-test-password', email='mem@example.test')
        self.auditor_user = User.objects.create_user(username='aud', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.other = Organization.objects.create(name='Other Company', slug='other')
        self.admin = cutover_roles(Membership.objects.create(user=self.admin_user, organization=self.company, role=Membership.Role.SECURITY_ADMIN))
        self.network = Membership.objects.create(user=self.network_user, organization=self.company, role=Membership.Role.NETWORK_ADMIN)
        self.plain = Membership.objects.create(user=self.member_user, organization=self.company)
        self.auditor = Membership.objects.create(user=self.auditor_user, organization=self.company, role=Membership.Role.AUDITOR)
        Membership.objects.create(user=User.objects.create_user(username='zed', password='x'), organization=self.other)
        self.team = Team.objects.create(organization=self.company, name='Engineering', revision=1)
        PolicyTeamMembership.objects.create(team=self.team, subject=self.plain, revision=1, starts_at=timezone.now())


    def test_the_overview_names_the_tenant_user_role_teams_model_and_policy_time(self):
        from .hostname_policy import create_hostname_policy
        from .model_selection import select_model
        PolicyTeamMembership.objects.create(team=self.team, subject=self.admin, revision=2, starts_at=timezone.now())
        ended = Team.objects.create(organization=self.company, name='Former group', revision=1)
        PolicyTeamMembership.objects.create(team=ended, subject=self.admin, revision=1,
                                            starts_at=timezone.now() - timedelta(days=2),
                                            expires_at=timezone.now() - timedelta(days=1))
        self.client.force_login(self.admin_user)
        snapshot = boot(self.client)['snapshots']['company']
        self.assertEqual(snapshot['company'], 'Fixture Company')
        self.assertEqual((snapshot['viewer'], snapshot['email']), ('Sam Admin', 'sam@example.test'))
        self.assertEqual(snapshot['role'], self.ADMIN_ROLES)
        self.assertEqual(snapshot['teams'], ['Engineering'])
        self.assertEqual(snapshot['model'], self.model_card(''))
        self.assertEqual(snapshot['network'], {'saved_at': ''})
        self.assertEqual(snapshot['connectors'], [])
        self.assertNotIn('assistant_keys', snapshot)
        # Setup to-do list includes Set up Dezk Managed AI right after model (optional), with external portal link.
        import json as _json
        from .model_endpoints import register_model_endpoint
        from .models import ModelKey, ModelProviderKey, SetupStepEvent
        setup_url = reverse('setup-todos-api')
        initial_setup = self.client.get(setup_url).json()['steps']
        initial_keys = [row['key'] for row in initial_setup]
        self.assertEqual(initial_keys[initial_keys.index('model') + 1], 'managed_ai')
        managed_row = next(row for row in initial_setup if row['key'] == 'managed_ai')
        self.assertEqual((managed_row['state'], managed_row['level'], managed_row['may'],
                          managed_row['href'], managed_row['external_href']),
                         ('open', 'optional', True, '#drawer=settings&tab=models',
                          'https://console.dezk.ai/managed-ai/portal/'))
        # Another gateway refuses the keys of that console: the step links the install's own console, or none.
        for portal, link in (('', ('', '')),
                             ('https://console.example.test/managed-ai/portal/',
                              ('https://console.example.test/managed-ai/portal/', 'Get a key'))):
            with override_settings(DEZK_MANAGED_AI_GATEWAY_URL='https://gateway.example.test',
                                   DEZK_MANAGED_AI_PORTAL_URL=portal):
                other = next(row for row in self.client.get(setup_url).json()['steps'] if row['key'] == 'managed_ai')
                self.assertEqual((other['external_href'], other['external_label']), link)
        # An install that turned the service off has no such step.
        with override_settings(DEZK_MANAGED_AI_GATEWAY_URL='off'):
            self.assertNotIn('managed_ai', [row['key'] for row in self.client.get(setup_url).json()['steps']])
        # Saving only the Dezk Managed AI key puts managed_ai into partial state without marking completed.
        managed_key = ModelKey.objects.create(
            organization=self.company, provider=ModelProviderKey.Provider.OPENAI, name='Dezk Managed AI',
            created_by=self.admin,
        )
        ModelProviderKey.objects.create(
            organization=self.company, provider=ModelProviderKey.Provider.OPENAI, named_key=managed_key,
            provider_workspace='Dezk Managed AI', key_id='dezk_gw_partial', key_version=1,
            registered_by=self.admin, state=ModelProviderKey.State.ACTIVE,
        )
        partial_row = next(row for row in self.client.get(setup_url).json()['steps'] if row['key'] == 'managed_ai')
        self.assertEqual(partial_row['state'], 'partial')
        self.assertIn('Models', partial_row['detail'])
        self.assertEqual(self.client.post(setup_url, _json.dumps({'step': 'managed_ai', 'action': 'dismiss'}),
                                          content_type='application/json').status_code, 200)
        self.assertEqual(next(row for row in self.client.get(setup_url).json()['steps']
                              if row['key'] == 'managed_ai')['state'], 'dismissed')
        self.assertEqual(self.client.post(setup_url, _json.dumps({'step': 'managed_ai', 'action': 'restore'}),
                                          content_type='application/json').status_code, 200)
        register_model_endpoint(
            self.admin, label='dezk-managed-ai', kind='openai', base_url='https://models.dezk.ai',
            model='anthropic/claude-sonnet-5.5', context_tokens=200000, max_output_tokens=8192,
            use_key=True, model_key=str(managed_key.pk), display_name='Dezk Managed AI',
        )
        done_row = next(row for row in self.client.get(setup_url).json()['steps'] if row['key'] == 'managed_ai')
        self.assertEqual(done_row['state'], 'done')
        self.assertTrue(SetupStepEvent.objects.filter(
            organization=self.company, step='managed_ai', action='completed',
        ).exists())
        endpoint = register_model_endpoint(self.admin, label='vllm', kind='openai', base_url='https://vllm.example.test',
                                           model='qwen3.8-flash-next', context_tokens=131072, max_output_tokens=4096,
                                           display_name='Qwen Flash')
        select_model(self.admin, transport='endpoint', endpoint=endpoint.pk)
        policy = create_hostname_policy(self.admin, mode='none', company_defaults=['example.com'], company_restrictions=[],
                                        company_locks=[], team_grants={})
        snapshot = boot(self.client)['snapshots']['company']
        # ADR 0178 amendment 2026-10-21: the display name and class in plain words; no model id,
        # provider kind, address, or revision number. docs/editions.md: Community has no model class.
        self.assertEqual(snapshot['model'], self.model_card('Qwen Flash'))
        self.assertEqual(snapshot['network'], {'saved_at': policy.created_at.isoformat()})
        for word in ('vllm.example.test', 'qwen3.8-flash-next', 'revision'):
            self.assertNotIn(word, str({key: snapshot[key] for key in ('model', 'network', 'connectors')}))
        # The network administrator has the Network tab only, so the Model and Connectors cards are not sent.
        self.client.force_login(self.network_user)
        home = boot(self.client)
        company = home['snapshots']['company']
        self.assertEqual((company['model'], company['connectors']), (None, None))
        self.assertEqual(company['network'], {'saved_at': policy.created_at.isoformat()})
        self.assertEqual(company['role'], 'Network administrator')
        self.assertIsNone(company['people'])
        self.assertNotIn('models', home['shell']['company_tabs'])
        net_managed = next(row for row in self.client.get(setup_url).json()['steps'] if row['key'] == 'managed_ai')
        self.assertEqual((net_managed['may'], net_managed['href'], net_managed['external_href']),
                         (False, '', ''))


    def test_the_network_tab_lists_policy_teams_and_people_lists_memberships(self):
        self.client.force_login(self.admin_user)
        response = self.client.get(reverse('api-bootstrap'))
        home = response.json()
        self.assertIn('network', home['snapshots'])
        network = self.client.get(reverse('settings-panel-data', args=['network']))
        self.assertEqual(network.json()['groups'], [{'name': 'Engineering', 'members': ['mem@example.test'], 'connectors': []}])
        self.assertNotContains(network, 'zed')
        rows = {row['id']: row for row in home['snapshots']['company']['people']['rows']}
        self.assertEqual(rows[str(self.admin.pk)]['name'], 'Sam Admin')
        self.assertFalse(rows[str(self.admin.pk)]['editable'])
        self.assertEqual(rows[str(self.plain.pk)]['teams'], ['Engineering'])
        self.assertTrue(rows[str(self.plain.pk)]['editable'])
        self.assertEqual(rows[str(self.plain.pk)]['status_value'], 'active')
        self.assertNotContains(response, 'zed')  # the other tenant's member does not exist here
        actions = home['snapshots']['company']['people']['actions']
        self.publisher_link_checks(actions)

    def test_company_snapshot_is_role_scoped_and_script_safe(self):
        self.company.name = '</script><script>alert(1)</script>'
        self.company.save()
        self.client.force_login(self.admin_user)
        # The shell embeds no member data; the bootstrap is JSON, so the name stays data.
        self.assertNotContains(self.client.get('/'), 'alert(1)')
        response = self.client.get(reverse('api-bootstrap'))
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.json()['snapshots']['company']['company'], self.company.name)
        for user in (self.member_user,):
            self.client.force_login(user)
            snapshots = boot(self.client)['snapshots']
            self.assertNotIn('company', snapshots)
            self.assertNotIn('network', snapshots)

    def test_a_notice_opens_the_tab_it_concerns(self):
        self.client.force_login(self.admin_user)
        self.client.post(reverse('model-selection-update'), {'transport': 'default'}, follow=True)
        self.assertEqual(boot(self.client)['shell']['company_tab'], 'models')
        self.client.post(reverse('connector-endpoint-update'), {'label': 'docs', 'kind': 'mcp', 'origin': 'https://mcp.example.test', 'credential_mode': 'none', 'enabled': 'on'}, follow=True)
        self.assertEqual(boot(self.client)['shell']['company_tab'], 'connectors')
        form = {'mode': 'none', 'company_defaults': 'example.com', 'company_restrictions': '', 'company_locks': '', 'team_grants': '{}'}
        form['confirm'] = self.client.post(reverse('network-policy-preview'), form).json()['confirm']
        self.client.post(reverse('hostname-policy-update'), form, follow=True)
        home = boot(self.client)
        self.assertEqual(home['shell']['company_tab'], 'network')
        self.assertIn('Network rules saved:', home['notices']['network'])
        # The notice and the tab are consumed once; then the drawer opens on Overview.
        self.assertEqual(boot(self.client)['shell']['company_tab'], 'overview')
        # A stale tab name is ignored: the drawer opens on Overview.
        session = self.client.session
        session['settings_tab'] = 'admin'
        session.save()
        self.assertEqual(boot(self.client)['shell']['company_tab'], 'overview')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class PeopleEditorTests(TestCase):
    """ADR 0082: the People tab's editor."""

    def without_provider_sign_in(self):
        """Note: the open edition has no sign-in provider, so it has no setting to turn off. An
        extension's suite turns its own provider sign-in off here."""
        from contextlib import nullcontext
        return nullcontext()

    def invitation_start_checks(self):
        """The open edition has only the password page of an invitation. An extension's suite checks its own start
        route here, while its sign-in is off."""

    def provider_invitation_checks(self, step, sign_in, invite, before):
        """Only an extension offers an invitation that a sign-in provider accepts, and the setting of an
        extension changes nothing here. So the open company invites only on password and authenticator sign-in: the
        test signs in that way before the invitation and as before after it. An extension's suite needs no step."""
        if step == 'invite':
            self.assertEqual(self.client.post(reverse('people-invite'), invite).status_code, 404)
            self.assertFalse(boot(self.client)['snapshots']['company']['people']['invitations'])
            sign_in('password_totp', 'password_totp')
        else:
            sign_in('password_allowed', before)

    def setUp(self):
        self.admin_user = User.objects.create_user(username='people-admin', password='x')
        self.second_admin_user = User.objects.create_user(username='people-admin-2', password='x')
        self.member_user = User.objects.create_user(username='people-member', password='x', email='m@example.test')
        self.company = Organization.objects.create(name='People Company', slug='people')
        self.other = Organization.objects.create(name='Elsewhere', slug='elsewhere')
        self.admin = Membership.objects.create(user=self.admin_user, organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        self.plain = Membership.objects.create(user=self.member_user, organization=self.company)
        self.stranger = Membership.objects.create(user=User.objects.create_user(username='stranger', password='x'), organization=self.other)
        self.client.login(username='people-admin', password='x')

    def post(self, name, **data):
        return self.client.post(reverse(name), data, follow=True)

    def notice(self, response):
        # The redirect lands on the standalone shell; the bootstrap carries the notice.
        self.assertEqual(response.status_code, 200)
        return boot(self.client)['notices']['settings']

    def rows(self):
        return {row['id']: row for row in boot(self.client)['snapshots']['company']['people']['rows']}


    def test_role_change_is_recorded_and_bounded(self):
        import json
        from .models import MembershipRoleChange

        def roles(target, *values):
            target.refresh_from_db()
            return self.post('people-roles', membership=str(target.pk), expected_role_revision=str(target.role_revision),
                             roles=json.dumps(sorted(values)))
        self.assertIn('Roles saved', self.notice(roles(self.plain, 'activity_viewer')))
        self.plain.refresh_from_db()
        self.assertEqual(self.plain.assigned_roles, ['activity_viewer'])
        change = MembershipRoleChange.objects.get()
        self.assertEqual((change.actor_id, change.membership_id, change.previous, change.current),
                         (self.admin.pk, self.plain.pk, ['member'], ['activity_viewer']))
        # Not the viewer's own membership, not a stranger's tenant, not an unknown role.
        self.assertIn('Another company administrator', self.notice(roles(self.admin, 'member')))
        self.assertEqual(self.admin.assigned_roles, ['security_admin'])
        self.assertEqual(self.client.post(reverse('people-roles'), {'membership': str(self.stranger.pk),
            'expected_role_revision': '0', 'roles': '["member"]'}).status_code, 404)
        self.assertIn('supported roles', self.notice(roles(self.plain, 'king')))
        # A second administrator may be demoted while the first stays.
        second = Membership.objects.create(user=self.second_admin_user, organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        roles(second, 'member')
        second.refresh_from_db(); self.assertEqual(second.assigned_roles, ['member'])
        self.assertEqual(MembershipRoleChange.objects.count(), 2)

    def test_suspend_and_reactivate_close_and_restore_the_membership(self):
        from django.contrib.sessions.models import Session
        from django.test import Client
        from .models import MembershipChange
        # A suspension ends the member's live web session at once.
        browser = Client()
        browser.force_login(self.member_user)
        session = browser.session
        session['company_membership'] = str(self.plain.pk)
        session.save()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post('people-status', membership=str(self.plain.pk), action='suspend')
        self.assertFalse(Session.objects.filter(session_key=session.session_key).exists())
        self.plain.refresh_from_db()
        self.assertEqual(self.plain.status, Membership.Status.SUSPENDED)
        self.assertIn('They are signed out now.', self.notice(response))
        # The suspended member signs in to a page with no tenant: no chat, no company.
        self.client.login(username='people-member', password='x')
        page = self.client.get(reverse('home'))
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context['selected'])
        self.client.login(username='people-admin', password='x')
        self.post('people-status', membership=str(self.plain.pk), action='reactivate')
        self.plain.refresh_from_db()
        self.assertEqual(self.plain.status, Membership.Status.ACTIVE)
        self.assertEqual([c.current for c in MembershipChange.objects.order_by('created_at')], ['suspended', 'active'])
        # ADR 0150: only a suspended member is deleted.
        self.assertIn('Suspend the member before deleting them',
                      self.notice(self.post('people-status', membership=str(self.plain.pk), action='delete',
                                            confirm='m@example.test')))
        self.plain.refresh_from_db(); self.assertEqual(self.plain.status, Membership.Status.ACTIVE)
        self.assertIn('another security administrator', self.notice(self.post('people-status', membership=str(self.admin.pk), action='suspend')))
        # Provisioned and setup memberships cannot be suspended or activated directly from People before onboarding completes.
        for pending_status in (Membership.Status.PROVISIONED, Membership.Status.SETUP):
            u = User.objects.create_user(username=f'pending-{pending_status}', password='x', email=f'{pending_status}@example.test')
            m = Membership.objects.create(organization=self.company, user=u, status=pending_status)
            for action in ('suspend', 'reactivate'):
                msg = self.notice(self.post('people-status', membership=str(m.pk), action=action))
                self.assertIn('complete sign-in setup', msg)
                m.refresh_from_db()
                self.assertEqual(m.status, pending_status)
        # Stale company_membership fails closed for unknown, suspended, and cross-tenant IDs,
        # and only recovers when a deleted membership was replaced in the same organization.
        other_company = Organization.objects.create(name='Other Drawer Co', slug='other-drawer-co')
        other_membership = Membership.objects.create(organization=other_company, user=self.member_user)
        deleted_same_org = Membership.objects.create(
            organization=self.company, user=self.member_user, status=Membership.Status.DELETED)
        stale_browser = Client()
        stale_browser.force_login(self.member_user)
        # 1. Unknown membership ID fails closed.
        s = stale_browser.session
        s['company_membership'] = '00000000-0000-0000-0000-000000000099'
        s.save()
        self.assertIsNone(stale_browser.get(reverse('home')).context['selected'])
        # 2. Suspended membership in one company fails closed (never switches to other_company).
        self.plain.status = Membership.Status.SUSPENDED
        self.plain.save(update_fields=['status'])
        s = stale_browser.session
        s['company_membership'] = str(self.plain.pk)
        s.save()
        self.assertIsNone(stale_browser.get(reverse('home')).context['selected'])
        # 3. Deleted membership in self.company with no active replacement fails closed (never switches to other_company).
        s = stale_browser.session
        s['company_membership'] = str(deleted_same_org.pk)
        s.save()
        self.assertIsNone(stale_browser.get(reverse('home')).context['selected'])
        # 4. Deleted membership in self.company recovers ONLY when an active replacement exists in self.company.
        self.plain.status = Membership.Status.ACTIVE
        self.plain.save(update_fields=['status'])
        home_page = stale_browser.get(reverse('home'))
        self.assertEqual(home_page.status_code, 200)
        self.assertEqual(home_page.context['selected'], self.plain)
        other_membership.delete()
        deleted_same_org.delete()
        other_company.delete()

    def suspended(self):
        self.post('people-status', membership=str(self.plain.pk), action='suspend')
        self.plain.refresh_from_db()
        self.assertEqual(self.plain.status, Membership.Status.SUSPENDED)

    def test_delete_needs_the_typed_email_and_is_final(self):
        from .models import MembershipChange
        self.suspended()
        for confirm in ('', 'other@example.test'):
            with self.subTest(confirm=confirm):
                self.assertIn("Type the member's email", self.notice(self.post(
                    'people-status', membership=str(self.plain.pk), action='delete', confirm=confirm)))
        response = self.post('people-status', membership=str(self.plain.pk), action='delete', confirm=' M@Example.test ')
        self.assertIn('computer is deleted', self.notice(response))
        self.plain.refresh_from_db()
        self.assertEqual(self.plain.status, Membership.Status.DELETED)
        # Name and email stay; the change gives its actor to the audit sink.
        self.assertEqual((self.plain.user.username, self.plain.user.email), ('people-member', 'm@example.test'))
        change = MembershipChange.objects.order_by('created_at').last()
        self.assertEqual((change.actor_id, change.previous, change.current), (self.admin.pk, 'suspended', 'deleted'))
        # Never reactivated, never resolved as a member, and shown without controls.
        self.assertIn('is deleted', self.notice(self.post('people-status', membership=str(self.plain.pk), action='reactivate')))
        self.plain.refresh_from_db(); self.assertEqual(self.plain.status, Membership.Status.DELETED)
        rows = self.rows()
        self.assertFalse(rows[str(self.plain.pk)]['editable'])
        self.client.login(username='people-member', password='x')
        self.assertIsNone(self.client.get(reverse('home')).context['selected'])

    def test_deletion_asks_the_host_to_free_the_computer_and_retries_while_pending(self):
        # ADR 0150 slice 2: one command per member, the outcome recorded on the workspace row.
        from unittest.mock import patch
        from django.test import override_settings
        from workspaces.models import Workspace
        from .member_deletion import command_for
        workspace = Workspace.objects.create(subject=self.plain)
        self.suspended()
        calls = []

        def host(socket, operation, wait):
            calls.append(operation)
            return {'status': replies.pop(0), 'command': operation['command']['command']}
        replies = ['busy', 'completed']
        with override_settings(DESKTOP_AUTHORITY_SOCKET='/run/authority.sock'), \
                patch('tenancy.member_deletion.rpc', side_effect=host):
            response = self.post('people-status', membership=str(self.plain.pk), action='delete', confirm='m@example.test')
            notice = self.notice(response)
            self.assertIn('Freeing their computer is pending', notice)
            self.assertIn(self.RECORDS_PENDING, notice)
            workspace.refresh_from_db()
            self.assertEqual((workspace.desired_state, workspace.observed_state == Workspace.State.DELETED),
                             (Workspace.State.DELETED, False))
            rows = self.rows()
            self.assertFalse(rows[str(self.plain.pk)]['computer_freed'])
            response = self.post('people-status', membership=str(self.plain.pk), action='free')
            notice = self.notice(response)
            self.assertIn('computer is deleted; its storage is reclaimed later', notice)
            self.assertIn(self.RECORDS_FREED, notice)
        workspace.refresh_from_db()
        self.assertEqual(workspace.observed_state, Workspace.State.DELETED)
        self.assertEqual([call['command'] for call in calls], [{'command': command_for(self.plain), 'confirmation': 'DELETE'}] * 2)
        self.assertEqual(calls[0]['owner'], {'tenant': str(self.company.pk), 'subject': str(self.plain.pk),
                                             'workspace': str(workspace.pk)})
        self.assertEqual(calls[0]['actor'], {'kind': 'customer', 'id': str(self.admin_user.pk)})
        rows = self.rows()
        self.assertTrue(rows[str(self.plain.pk)]['computer_freed'])
        # Retry is for deleted members only.
        self.assertEqual(self.client.post(reverse('people-status'), {'membership': str(self.admin.pk),
                                                                     'action': 'free'}).status_code, 404)

    def test_an_unreachable_host_leaves_the_computer_pending(self):
        from unittest.mock import patch
        from django.test import override_settings
        from workspaces.firecracker import ProviderDenied
        from workspaces.models import Workspace
        Workspace.objects.create(subject=self.plain)
        self.suspended()
        with override_settings(DESKTOP_AUTHORITY_SOCKET='/run/authority.sock'), \
                patch('tenancy.member_deletion.rpc', side_effect=ProviderDenied('down')):
            response = self.post('people-status', membership=str(self.plain.pk), action='delete', confirm='m@example.test')
        self.assertIn('Freeing their computer is pending', self.notice(response))
        self.plain.refresh_from_db(); self.assertEqual(self.plain.status, Membership.Status.DELETED)

    # What the deletion notice says of the member's records (FD-1): the open daily cleanup erases them. An extension's
    # suite gives its own words.
    RECORDS_FREED = 'notes, agents and routines are erased by the daily cleanup.'
    RECORDS_PENDING = 'erased by the daily cleanup after their computer is freed.'

    def place_member_hold(self):
        """Hold the records of the suspended member; give the refusal of their deletion and a call that releases the
        hold. The open edition places no hold, so the record holds of an extension
        (``tenancy.record_purges.record_holds``) stand in here; an extension's suite places its own hold."""
        from types import SimpleNamespace
        from unittest import mock
        held, notice = {self.plain.pk}, 'A hold covers this member.'
        holds = SimpleNamespace(member_hold_reason=lambda member: notice if member.pk in held else None)
        self.enterContext(mock.patch('tenancy.record_purges.record_holds', return_value=holds))
        return notice, held.clear

    def place_computer_hold(self):
        """Hold the computer of the suspended member; give the refusal of their deletion. The holds of an extension
        stand in here, as in ``place_member_hold``; an extension's suite places its own hold."""
        from types import SimpleNamespace
        from unittest import mock
        notice = 'A hold covers this computer.'
        holds = SimpleNamespace(member_hold_reason=lambda member: notice if member.pk == self.plain.pk else None)
        self.enterContext(mock.patch('tenancy.record_purges.record_holds', return_value=holds))
        return notice

    def test_a_member_record_hold_or_a_computer_hold_blocks_deletion(self):
        self.suspended()
        notice, release = self.place_member_hold()
        self.assertIn(notice, self.notice(self.post(
            'people-status', membership=str(self.plain.pk), action='delete', confirm='m@example.test')))
        release()
        self.assertIn(self.place_computer_hold(), self.notice(self.post(
            'people-status', membership=str(self.plain.pk), action='delete', confirm='m@example.test')))
        self.plain.refresh_from_db(); self.assertEqual(self.plain.status, Membership.Status.SUSPENDED)

    def test_invitation_carries_the_chosen_role(self):
        from .models import CohortInvitation
        from .sign_in import AUTH_METHOD
        invite = {'email': 'new@example.test', 'role': 'network_admin'}
        before = self.client.session.get(AUTH_METHOD)

        def sign_in(policy, method):
            Organization.objects.filter(pk=self.company.pk).update(sign_in_policy=policy)
            session = self.client.session
            session.pop(AUTH_METHOD, None)
            if method is not None:
                session[AUTH_METHOD] = method
            session.save()
        self.provider_invitation_checks('invite', sign_in, invite, before)
        response = self.client.post(reverse('people-invite'), invite)
        self.assertEqual(response.status_code, 200)
        self.assertIn('lands as Network administrator', response.content.decode())
        invitation = CohortInvitation.objects.get()
        self.assertEqual((invitation.email, invitation.role), ('new@example.test', 'network_admin'))
        self.assertIn('listed roles', self.notice(self.post('people-invite', email='x@example.test', role='king')))
        self.provider_invitation_checks('invited', sign_in, invite, before)
        # Without a federated sign-in, only a company on password and authenticator sign-in invites (the open edition).
        with self.without_provider_sign_in():
            self.assertEqual(self.client.post(reverse('people-invite'), {'email': 'b@example.test'}).status_code, 404)
            self.assertFalse(boot(self.client)['snapshots']['company']['people']['invitations'])
            sign_in('password_totp', 'password_totp')
            self.assertTrue(boot(self.client)['snapshots']['company']['people']['invitations'])
            # The open edition has no single sign-on route, so its link opens the password page.
            with override_settings(FEATURES=frozenset()):
                created = self.client.post(reverse('people-invite'), {'email': 'b@example.test'})
            self.assertEqual(created.status_code, 200)
            self.assertIn(reverse('password-invitation') + '?invitation=', created.content.decode())
            self.invitation_start_checks()
        self.assertTrue(CohortInvitation.objects.filter(email='b@example.test', password_sign_in=False).exists())

    def test_role_and_status_recheck_stale_administrator_inside_transaction(self):
        from unittest.mock import patch
        from .models import MembershipChange
        for role, status in ((Membership.Role.MEMBER, Membership.Status.ACTIVE),
                             (Membership.Role.SECURITY_ADMIN, Membership.Status.SUSPENDED)):
            from .models import MembershipRole
            Membership.objects.filter(pk=self.admin.pk).update(status=status)
            MembershipRole.objects.filter(membership=self.admin).update(role=role)
            for route, data in (('people-status', {'action': 'suspend'}),):
                with patch('tenancy.views._people_editor', return_value=self.admin):
                    response = self.client.post(reverse(route), {'membership': str(self.plain.pk), **data})
                self.assertEqual(response.status_code, 404)
                self.plain.refresh_from_db()
                self.assertEqual(self.plain.assigned_roles, [Membership.Role.MEMBER])
                self.assertEqual(self.plain.status, Membership.Status.ACTIVE)
                self.assertFalse(MembershipChange.objects.exists())

    def test_record_failure_rolls_back_membership_change(self):
        from unittest.mock import patch
        for route, data in (('people-status', {'action': 'suspend'}),):
            with patch('tenancy.models.MembershipChange.objects.create', side_effect=RuntimeError('record unavailable')):
                with self.assertRaises(RuntimeError):
                    self.client.post(reverse(route), {'membership': str(self.plain.pk), **data})
            self.plain.refresh_from_db()
            self.assertEqual(self.plain.assigned_roles, [Membership.Role.MEMBER])
            self.assertEqual(self.plain.status, Membership.Status.ACTIVE)
