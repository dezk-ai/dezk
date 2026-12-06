"""The standalone client's bootstrap and shell (ADR 0084 standalone entry)."""
import json

from control_plane.content_security import policy
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from workspaces.models import Workspace
from .bootstrap_view import SNAPSHOTS, current_bundle
from .announcements import owner_context
from .models import Membership, Organization, PolicyProfile, User
from .membership_test_fixtures import assign_roles, cutover_roles
from testing.edition_test_support import as_open_edition, no_extensions, open_edition

FIELDS = {'schema', 'bundle', 'member', 'account', 'about', 'shell', 'notices', 'snapshots', 'announcements',
          'start_computer'}


@override_settings(DESKTOP_AUTHORITY_SOCKET='/private/authority.sock')
class BootstrapTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='alice', email='alice@example.com', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        Workspace.objects.create(subject=self.member, observed_state=Workspace.State.AWAKE)
        other = Organization.objects.create(name='Elsewhere Private Company', slug='elsewhere')
        self.stranger = cutover_roles(Membership.objects.create(
            user=User.objects.create_user(username='mallory'), organization=other,
            role=Membership.Role.SECURITY_ADMIN))
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': ['bot:dispatch']}]
        for organization in (self.company, other):
            PolicyProfile.objects.create(organization=organization, revision=1, company_defaults=dims,
                                         platform_envelope=dims, team_delegation_ceiling=dims)
        self.client.force_login(self.user)

    def bootstrap(self, client=None):
        response = (client or self.client).get(reverse('api-bootstrap'))
        return response, response.json()

    def expected_snapshots(self):
        """The snapshots the template page embeds for this session, built the same way."""
        from .views import home_context
        request = RequestFactory().get('/')
        request.user, request.session = self.user, self.client.session
        context = home_context(request)
        return {name for name, key in SNAPSHOTS if context.get(key) is not None}

    def test_signed_out_request_gets_only_the_login_url(self):
        response, body = self.bootstrap(Client())
        self.assertEqual(response.status_code, 401)
        self.assertEqual(body, {'error': 'signed-out', 'login_url': reverse('login')})
        self.assertEqual(Client().post(reverse('api-bootstrap')).status_code, 405)

    def test_member_sees_the_template_pages_data_and_nothing_foreign(self):
        response, body = self.bootstrap()
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(set(body), FIELDS)
        self.assertEqual(body['schema'], 1)
        self.assertEqual(body['bundle'], current_bundle())
        self.assertEqual(body['member']['organization'], 'Fixture Company')
        self.assertEqual(body['account']['email'], 'alice@example.com')
        self.assertEqual(body['announcements'], {'feed_url': reverse('announcements-active'),
                                               'dismiss_url': reverse('announcements-dismiss'),
                                               'context': owner_context(member=self.member)})
        self.assertIsNone(body['account']['announcements_url'])
        self.assertIsNone(body['account']['privacy_url'])
        with override_settings(PUBLIC_PRODUCT_PAGES=True):
            self.assertEqual(self.bootstrap()[1]['account']['privacy_url'], '/privacy/')
        self.assertEqual(body['account']['memberships'], [
            {'id': str(self.member.pk), 'organization': 'Fixture Company', 'role': self.member.get_role_display(), 'selected': True}])
        self.assertIsNone(body['member']['computer_setup']['setup_url'])
        self.assertFalse(body['shell']['settings'])
        self.assertEqual(body['shell']['company_tabs'], [])
        self.assertFalse(body['shell'].get('network_policy_editor'))
        self.assertEqual(body['shell']['desktop']['state'], Workspace.State.AWAKE.label)
        # docs/editions.md: the shell entries of the site logins feature group come from the plugin; without an
        # extension there are none.
        from .member_hooks import shell_fields
        entries = shell_fields(self.member)
        self.assertEqual({key: body['shell'][key] for key in entries}, entries)
        with as_open_edition('web', 'hooks'):
            bare = self.bootstrap()[1]
            self.assertEqual(shell_fields(self.member), {})
        # docs/editions.md amendment of 2026-11-26: the shell offers the frontend slot entries of the web extensions; without
        # an extension it offers none. Each identifier shows once, in registry order, and an entry without bootstrap
        # offers none.
        from unittest.mock import patch
        from workspaces.extensions import Registry
        from . import bootstrap_view
        self.assertEqual(set(body['shell']['extensions']), {'offered'})
        self.assertEqual(bare['shell']['extensions'], {'offered': {}})
        offer = lambda value: lambda context: value
        given = Registry('web', ({'id': 'b', 'urlpatterns': list, 'bootstrap': offer({'one.slot': ('x', 'y')})},
                                 {'id': 'a', 'urlpatterns': list, 'bootstrap': offer({'one.slot': ('y',), 'two.slot': ('z',)})},
                                 {'id': 'c', 'urlpatterns': list}))
        with patch.object(bootstrap_view, 'registry', return_value=given) as read:
            plain = self.bootstrap()[1]
            self.assertEqual(plain['shell']['extensions'], {'offered': {'one.slot': ['y', 'x'], 'two.slot': ['z']}})
        read.assert_called_with('web')
        # Owner, 2026-11-26: the open parts of the bootstrap name no extension entry. A web extension adds its
        # entries (bootstrap_fields) after the open entry that it names, or replaces a value in its place.
        parts = ('account', 'shell', 'notices')
        self.assertEqual({part: [key for key in bare[part] if key not in plain[part]] for part in parts},
                         dict.fromkeys(parts, []))
        for part in parts:
            self.assertEqual([key for key in body[part] if key in plain[part]], list(plain[part]))
        fields = {'one': 1, 'two': 2, 'three': 3}
        given = Registry('web', ({'id': 'f', 'urlpatterns': list, 'bootstrap_fields': lambda part, context, request: (
            ('one', {'four': 4, 'three': 0}), (None, {'two': 5, 'six': 6}),
            # An entry before each open entry of the part.
            (bootstrap_view.FIRST, {'zero': 0})) if part == 'shell' else ()},))
        with patch.object(bootstrap_view, 'registry', return_value=given):
            self.assertEqual(list(bootstrap_view.extended('shell', dict(fields), {}).items()),
                             [('zero', 0), ('one', 1), ('four', 4), ('three', 0), ('two', 5), ('six', 6)])
            self.assertEqual(bootstrap_view.extended('account', dict(fields), {}), fields)
        # The open bootstrap sends no entry that only an extension's page reads: no address of a company
        # switch. An extension adds it, with its other entries, at the former place.
        self.assertNotIn('select_company_url', plain['account'])
        # Note: nor the public link flag, which only the public link control of an extension reads.
        for entry in ('network_policy_editor', 'public_links'):
            self.assertNotIn(entry, plain['shell'])
            self.assertNotIn(entry, bare['shell'])
        self.assertEqual(list(bare['account'])[:3], ['email', 'sign_in_method', 'memberships'])
        # The sign-in page offers only its own slot of the shell offer (S1.9).
        offered = body['shell']['extensions']['offered']
        self.assertEqual(bootstrap_view.sign_in_offered(), {key: offered[key] for key in offered if key == 'sign-in.option'})
        self.assertNotIn('groups', body['snapshots'])
        self.assertEqual(set(body['snapshots']), self.expected_snapshots())
        text = json.dumps(body)
        self.assertNotIn('Elsewhere Private Company', text)
        self.assertNotIn(str(self.stranger.pk), text)
        cutover_roles(assign_roles(self.member, Membership.Role.COMPANY_OWNER))
        setup = self.bootstrap()[1]['member']['computer_setup']
        self.assertIn('computer_member=' + str(self.member.pk), setup['setup_url'])
        self.assertIn('computer_size=large', setup['setup_url'])

    def test_notices_and_the_sign_in_computer_start_are_consumed_once(self):
        session = self.client.session
        session['connector_notice'] = 'Example connected.'
        session.save()
        self.assertEqual(self.bootstrap()[1]['notices']['connector'], 'Example connected.')
        self.assertIsNone(self.bootstrap()[1]['notices']['connector'])
        # The first page after a sign-in starts the member's computer once; a reload does not.
        with override_settings(BOT_CHAT_CONFIGURED=True):
            fresh = Client()
            fresh.force_login(self.user)
            self.assertTrue(self.bootstrap(fresh)[1]['shell']['chat'])
            fresh.force_login(self.user)
            self.assertEqual([self.bootstrap(fresh)[1]['start_computer'] for _ in range(2)], [True, False])
            # A member with no computer, or a locked-down company, starts nothing and keeps no mark.
            Workspace.objects.filter(subject=self.member).delete()
            cutover_roles(assign_roles(self.member, Membership.Role.COMPANY_ADMIN))
            fresh.force_login(self.user)
            response, body = self.bootstrap(fresh)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(body['start_computer'])
            self.assertFalse(body['shell']['chat'])
            self.assertIn('models', body['shell']['company_tabs'])
            self.assertNotIn('start_computer_after_sign_in', fresh.session)
            self.assertEqual(fresh.session['_auth_user_id'], str(self.user.pk))
            self.assertFalse(Workspace.objects.filter(subject=self.member).exists())
            workspace = Workspace.objects.create(subject=self.member)
            for state, chat in ((Workspace.State.SUSPENDED, False), (Workspace.State.DELETED, False),
                                (Workspace.State.STOPPED, True)):
                workspace.observed_state = state
                workspace.save(update_fields=['observed_state'])
                with self.subTest(state=state):
                    self.assertIs(self.bootstrap(fresh)[1]['shell']['chat'], chat)

    def test_a_login_without_a_company_has_no_member(self):
        user = User.objects.create_user(username='carol')
        client = Client()
        client.force_login(user)
        with override_settings(BOT_CHAT_CONFIGURED=True):
            response, body = self.bootstrap(client)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(body['member'])
        self.assertFalse(body['shell']['chat'])
        # The page learns how this session signed in, so the sign-in page can offer it again.
        self.assertEqual((body['account']['email'], body['account']['sign_in_method']), ('carol', 'password'))
        # The start waits until a company is selected.
        self.assertFalse(body['start_computer'])
        self.assertIs(client.session['start_computer_after_sign_in'], True)
        self.assertEqual(body['account']['memberships'], [])
        session = client.session
        session['auth_method'] = 'oidc'
        session.save()
        # A provider sign-in method comes from a web extension (bootstrap_fields); without one it is not named.
        # The open tree knows no provider method, so there such a session ends and has no account.
        # An extension's suite checks the session of its own tree (check_member_entries).
        if open_edition():
            with no_extensions('web'):
                self.assertNotIn('account', self.bootstrap(client)[1])

    def test_home_serves_only_the_shell_and_ignores_the_client_choice(self):
        # ADR 0084 step 4b (2026-10-17): the template page is removed. Installed
        # apps open `/?client=standalone`, so any `client` query serves the shell.
        for path in ('/', '/?client=standalone', '/?client=template', '/?client=unknown'):
            with self.subTest(path=path):
                shell = self.client.get(path)
                self.assertContains(shell, 'id="app-root"')
                self.assertContains(shell, 'tenancy/app.js')
                self.assertIn(current_bundle().encode(), shell.content)
                self.assertNotContains(shell, 'tenancy/home.js')
                self.assertNotContains(shell, 'Fixture Company')
                self.assertEqual(shell['Content-Security-Policy'], policy())
                self.assertEqual(shell['Permissions-Policy'], 'microphone=(self)')
                # A form reaches the sources of FORM_ACTION_SOURCES ('self' in the open settings); an extension
                # may add sources.
                from django.conf import settings
                form_action = shell['Content-Security-Policy'].split('form-action ')[1].split(';')[0]
                self.assertEqual(form_action, ' '.join(settings.FORM_ACTION_SOURCES))
                self.assertNotRegex(shell.content.decode(), r'<script(?![^>]*\bsrc=)')
        for path in ('/', '/?client=template'):
            with self.subTest(anonymous=path):
                self.assertEqual(Client().get(path).status_code, 302)

    def test_model_selection_detail_follows_the_models_tab(self):
        from .models import ModelSelection
        self.assertIsNone(self.bootstrap()[1]['shell']['model_selection_detail'])
        cutover_roles(assign_roles(self.member, Membership.Role.SECURITY_ADMIN))
        no_model = 'Your company has no model yet. An administrator can add one in Admin \u203a Models.'
        self.assertEqual(self.bootstrap()[1]['shell']['model_selection_detail'],
                         {'default': True, 'text': no_model, 'revision': None})
        self.user.first_name, self.user.last_name = 'Alice', 'Admin'
        self.user.save(update_fields=('first_name', 'last_name'))
        # ADR 0200: a saved built-in selection is no model.
        ModelSelection.objects.create(organization=self.company, revision=3, transport='local',
                                      local_model='resident-a', created_by=self.member)
        self.assertEqual(self.bootstrap()[1]['shell']['model_selection_detail'],
                         {'default': True, 'text': no_model, 'revision': 3})
        from .model_endpoints import register_model_endpoint
        endpoint = register_model_endpoint(self.member, label='vllm', kind='openai', base_url='https://vllm.example.test',
                                           model='qwen3.8-flash-next', context_tokens=131072, max_output_tokens=4096)
        ModelSelection.objects.create(organization=self.company, revision=4, transport='endpoint', endpoint=endpoint,
                                      created_by=self.member)
        detail = self.bootstrap()[1]['shell']['model_selection_detail']
        self.assertFalse(detail['default'])
        self.assertEqual((detail['revision'], detail['selected_by']), (4, 'Alice Admin'))

    def test_the_shell_follows_the_deployment_and_company_settings(self):
        self.assertFalse(self.bootstrap()[1]['shell']['alerts'])
        with override_settings(ALERT_NOTIFIER_SOCKET='/private/alerts.sock'):
            self.assertTrue(self.bootstrap()[1]['shell']['alerts'])
        # ADR 0224 test 8: pages run only with a network rule other than "No egress", the
        # unmediated routes and interactive pages controls on, and no lockdown.
        from .models import HostnamePolicyDocument, RegulatedProfileRevision
        from .security_control_contract import DEFAULTS
        pages = lambda: self.bootstrap()[1]['shell']['pages']
        self.assertFalse(pages())
        admin = cutover_roles(assign_roles(self.member, Membership.Role.SECURITY_ADMIN))
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=admin, revision=1, mode='none')
        self.assertFalse(pages())
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=admin, revision=2, mode='team-only')
        self.assertTrue(pages())
        for revision, change in enumerate(({'interactive_pages': False}, {'unmediated_routes': False}), 1):
            with self.subTest(change=change):
                RegulatedProfileRevision.objects.create(organization=self.company, revision=revision, state='off',
                                                        controls={**DEFAULTS, **change}, reason='Fixture', created_by=admin)
                self.assertFalse(pages())
        RegulatedProfileRevision.objects.create(organization=self.company, revision=3, state='off',
                                                controls=dict(DEFAULTS), reason='Fixture', created_by=admin)
        self.assertTrue(pages())
        # docs/editions.md: without an extension, a row that an earlier release stored with a control of an
        # extension reads without that control. An extension that defines the control refuses an unknown one.
        from unittest.mock import patch
        from . import security_control_contract
        from .security_control_contract import stored_controls, valid_controls
        earlier = {**DEFAULTS, 'earlier_control': True}
        with patch.object(security_control_contract, '_EXTENSION', {}):
            self.assertEqual((valid_controls(earlier), stored_controls(earlier)), (True, dict(DEFAULTS)))
        self.assertFalse(valid_controls({**DEFAULTS, 'earlier_control': 'on'}))
        Organization.objects.filter(pk=self.company.pk).update(workspace_profile=Organization.WorkspaceProfile.LOCKDOWN)
        self.assertFalse(pages())
        # ADR 0305: the browser voices of read-aloud. A company with no row offers local and online voices; only an
        # administrator with the Models capability changes it, and the change stays in that company.
        voice = lambda: self.bootstrap()[1]['shell']['voice']
        save = lambda value, client=self.client: client.post(
            reverse('company-voice-settings'), json.dumps({'browser_voices': value}), content_type='application/json')
        self.assertEqual(voice(), {'browser_voices': 'local_and_online'})
        plain = Client()
        plain.force_login(Membership.objects.create(user=User.objects.create_user(username='bob'),
                                                    organization=self.company).user)
        self.assertEqual(save('off', plain).status_code, 404)
        self.assertEqual(plain.get(reverse('api-bootstrap')).json()['shell']['voice'], {'browser_voices': 'local_and_online'})
        self.assertIn('voice', self.bootstrap()[1]['snapshots'])
        self.assertEqual(save('everything').status_code, 400)
        for value in ('local_only', 'off', 'local_and_online', 'off'):
            with self.subTest(browser_voices=value):
                response = save(value)
                self.assertEqual((response.status_code, response.json()['browser_voices']), (200, value))
                self.assertEqual(voice(), {'browser_voices': value})
        from .voice_settings import browser_voices
        self.assertEqual(browser_voices(self.stranger.organization_id), 'local_and_online')

    def test_the_page_frame_holds_only_public_code_under_its_policy(self):
        """ADR 0224 test 5: the fixed frame document, its import map allowed by hash, and no conversation content."""
        import base64
        import hashlib
        import re
        response = Client().get(reverse('page-frame'))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        importmap = re.search(r'<script type="importmap">(.*?)</script>', body).group(1)
        self.assertEqual(set(json.loads(importmap)['imports']), {'react', 'react/jsx-runtime', 'page-kit'})
        digest = base64.b64encode(hashlib.sha256(importmap.encode()).digest()).decode()
        policy = response['Content-Security-Policy']
        self.assertTrue(policy.startswith('sandbox allow-scripts; '), policy)
        for directive in (f"'sha256-{digest}'", "connect-src 'none'", "frame-src 'none'", "frame-ancestors 'self'",
                          "form-action 'none'", "base-uri 'none'", "default-src 'none'"):
            self.assertIn(directive, policy)
        self.assertNotIn("script-src 'unsafe-inline'", policy)
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        self.assertIn('no-cache', response['Cache-Control'])
        self.assertEqual(body.count('<script'), 2)
        self.assertNotIn('Fixture Company', body)
        # The frame for a member-started HTML file keeps the network and frame rules.
        html = Client().get(reverse('html-frame'))
        self.assertEqual(html.status_code, 200)
        self.assertTrue(html['Content-Security-Policy'].startswith('sandbox allow-scripts; '))
        for directive in ("connect-src 'none'", "frame-src 'none'", "frame-ancestors 'self'", "form-action 'none'", "base-uri 'none'", "default-src 'none'"):
            self.assertIn(directive, html['Content-Security-Policy'])
        self.assertEqual(html.content.decode().count('<script'), 1)
