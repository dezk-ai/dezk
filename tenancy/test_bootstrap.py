"""The standalone client's bootstrap and shell (ADR 0084 standalone entry)."""
import json

from control_plane.content_security import PERMISSIONS_POLICY, policy
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from workspaces.models import Workspace
from .bootstrap_view import SNAPSHOTS, current_bundle
from .announcements import owner_context
from .models import Membership, Organization, PolicyProfile, User
from testing.membership_test_fixtures import assign_roles, cutover_roles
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
                # ADR 0305: the microphone for this site only; CASA F6: no other device or sensor, and no
                # cross-origin read of the page.
                self.assertEqual(shell['Permissions-Policy'], PERMISSIONS_POLICY)
                self.assertTrue(PERMISSIONS_POLICY.startswith('microphone=(self), camera=(), '))
                self.assertEqual(shell['Cross-Origin-Resource-Policy'], 'same-origin')
                # CASA F6: a JSON answer carries the same policies, without the page's CSP.
                answer = self.bootstrap()[0]
                self.assertEqual([answer.get(name) for name in (
                    'Permissions-Policy', 'Cross-Origin-Resource-Policy', 'Content-Security-Policy')],
                    [PERMISSIONS_POLICY, 'same-origin', None])
                # CASA F4: frames reach this site, blob: and the install's app origin, not any HTTPS origin.
                self.assertIn("frame-src 'self' blob:;", shell['Content-Security-Policy'])
                from unittest.mock import patch
                for origin, frames in (('https://apps.example.test/', "frame-src 'self' blob: https://apps.example.test"),
                                       ('https://apps.example.test:8443', "frame-src 'self' blob:")):
                    with patch.dict('os.environ', {'DEZK_APP_ORIGIN': origin}):
                        self.assertIn(frames + ';', policy())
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
        self.assertIsNone(self.bootstrap()[1]['shell']['model_selection_available'])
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
        self.assertTrue(self.bootstrap()[1]['shell']['model_selection_available'])
        # Non-admin members still see model availability so ChatStage shows starters instead of a no-model notice.
        plain_user = User.objects.create_user(username='plain-member', email='plain@example.test')
        plain_member = cutover_roles(Membership.objects.create(
            organization=self.company, user=plain_user, status=Membership.Status.ACTIVE,
        ))
        self.client.force_login(plain_user)
        session = self.client.session
        session['company_membership'] = str(plain_member.pk)
        session.save()
        plain_shell = self.bootstrap()[1]['shell']
        self.assertIsNone(plain_shell['model_selection_detail'])
        self.assertTrue(plain_shell['model_selection_available'])

    def test_the_shell_follows_the_deployment_and_company_settings(self):
        self.assertFalse(self.bootstrap()[1]['shell']['alerts'])
        with override_settings(ALERT_NOTIFIER_SOCKET='/private/alerts.sock'):
            self.assertTrue(self.bootstrap()[1]['shell']['alerts'])
        # ADR 0224 test 8: pages run only with a network rule other than "No egress", the
        # unmediated routes and interactive pages controls on, and no lockdown.
        from django.utils import timezone
        from .models import Connector, HostnamePolicyDocument, PolicyTeamMembership, RegulatedProfileRevision, Team
        from .security_control_contract import DEFAULTS
        pages = lambda: self.bootstrap()[1]['shell']['pages']
        page_links = lambda: self.bootstrap()[1]['shell']['page_links']
        self.assertFalse(pages())
        self.assertEqual(page_links()['mode'], 'blocked')
        self.assertFalse(page_links()['copy_allowed'])
        admin = cutover_roles(assign_roles(self.member, Membership.Role.SECURITY_ADMIN))
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=admin, revision=1, mode='none')
        self.assertFalse(pages())
        self.assertEqual(page_links()['mode'], 'blocked')
        self.assertFalse(page_links()['copy_allowed'])
        # Connector hosts are included only when enabled, offered to this member, and on https.
        eng_team = Team.objects.create(organization=self.company, name='Eng', revision=1)
        other_team = Team.objects.create(organization=self.company, name='Other', revision=1)
        PolicyTeamMembership.objects.create(team=eng_team, subject=self.member, revision=1, starts_at=timezone.now())
        Connector.objects.create(organization=self.company, revision=1, label='git-reviews', kind=Connector.Kind.MCP,
                                 origin='https://git.example.test', audience=[str(eng_team.pk)], enabled=True, created_by=admin)
        Connector.objects.create(organization=self.company, revision=1, label='secret', kind=Connector.Kind.MCP,
                                 origin='https://other.example.test', audience=[str(other_team.pk)], enabled=True, created_by=admin)
        Connector.objects.create(organization=self.company, revision=1, label='disabled', kind=Connector.Kind.MCP,
                                 origin='https://off.example.test', audience='everyone', enabled=False, created_by=admin)
        HostnamePolicyDocument.objects.create(
            organization=self.company, created_by=admin, revision=2, mode='team-only',
            company_defaults=['docs.example.test'],
            team_grants=dict(sorted({str(eng_team.pk): ['eng.example.test'], str(other_team.pk): ['other-grant.example.test']}.items())),
            company_locks=['blocked.example.test'],
            company_restrictions=['restricted.example.test'],
        )
        self.assertTrue(pages())
        with self.subTest('page_links_team_only'):
            policy = page_links()
            self.assertEqual(policy['mode'], 'allowlist')
            self.assertTrue(policy['copy_allowed'])
            self.assertIn('eng.example.test', policy['allow'])
            self.assertIn('git.example.test', policy['allow'])
            self.assertNotIn('docs.example.test', policy['allow'])
            self.assertNotIn('other.example.test', policy['allow'])
            self.assertNotIn('other-grant.example.test', policy['allow'])
            self.assertNotIn('off.example.test', policy['allow'])
            self.assertIn('blocked.example.test', policy['deny'])
            self.assertIn('restricted.example.test', policy['deny'])
        HostnamePolicyDocument.objects.create(
            organization=self.company, created_by=admin, revision=3, mode='defaults-plus-team',
            company_defaults=['docs.example.test'],
            team_grants={str(eng_team.pk): ['eng.example.test']},
            company_locks=['blocked.example.test'],
        )
        with self.subTest('page_links_defaults_plus_team'):
            policy = page_links()
            self.assertEqual(policy['mode'], 'allowlist')
            self.assertIn('docs.example.test', policy['allow'])
            self.assertIn('eng.example.test', policy['allow'])
            self.assertIn('git.example.test', policy['allow'])
            self.assertIn('blocked.example.test', policy['deny'])
        HostnamePolicyDocument.objects.create(
            organization=self.company, created_by=admin, revision=4, mode='allow-all',
            company_defaults=['docs.example.test'],
            team_grants={str(eng_team.pk): ['eng.example.test']},
            company_locks=['blocked.example.test'],
        )
        with self.subTest('page_links_allow_all'):
            policy = page_links()
            self.assertEqual(policy['mode'], 'allow-all')
            self.assertTrue(policy['copy_allowed'])
            self.assertIn('docs.example.test', policy['allow'])
            self.assertIn('eng.example.test', policy['allow'])
            self.assertIn('git.example.test', policy['allow'])
            self.assertIn('blocked.example.test', policy['deny'])
        HostnamePolicyDocument.objects.create(
            organization=self.company, created_by=admin, revision=5, mode='team-only',
            company_defaults=['docs.example.test'],
        )
        for revision, change in enumerate(({'interactive_pages': False}, {'unmediated_routes': False}), 1):
            with self.subTest(change=change):
                RegulatedProfileRevision.objects.create(organization=self.company, revision=revision, state='off',
                                                        controls={**DEFAULTS, **change}, reason='Fixture', created_by=admin)
                self.assertFalse(pages())
                self.assertEqual(page_links()['mode'], 'blocked')
                self.assertFalse(page_links()['copy_allowed'])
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
        self.assertEqual(voice(), {'browser_voices': 'local_and_online', 'dictation': True,
                                   'dictation_engine': 'local',
                                   'provider_voice': False, 'voice_name': '', 'voice_choices': [],
                                   'wake_word': True, 'streaming_dictation': False})
        plain = Client()
        plain.force_login(Membership.objects.create(user=User.objects.create_user(username='bob'),
                                                    organization=self.company).user)
        self.assertEqual(save('off', plain).status_code, 404)
        self.assertEqual(plain.get(reverse('api-bootstrap')).json()['shell']['voice'],
                         {'browser_voices': 'local_and_online', 'dictation': True,
                          'dictation_engine': 'local',
                          'provider_voice': False, 'voice_name': '', 'voice_choices': [],
                          'wake_word': True, 'streaming_dictation': False})
        self.assertIn('voice', self.bootstrap()[1]['snapshots'])
        with override_settings(DEZK_MANAGED_AI_GATEWAY_URL='https://managed-ai-dev.local:8444/v1/'):
            self.assertEqual(self.bootstrap()[1]['snapshots']['voice']['provider_urls'],
                             {'dezk-managed-ai': 'https://managed-ai-dev.local:8444'})
        with override_settings(DEZK_MANAGED_AI_GATEWAY_URL=''):
            self.assertNotIn('provider_urls', self.bootstrap()[1]['snapshots']['voice'])
        self.assertEqual(save('everything').status_code, 400)
        for value in ('local_only', 'off', 'local_and_online', 'off'):
            with self.subTest(browser_voices=value):
                response = save(value)
                self.assertEqual((response.status_code, response.json()['browser_voices']), (200, value))
                self.assertEqual(voice(), {'browser_voices': value, 'dictation': True,
                                           'dictation_engine': 'local',
                                           'provider_voice': False, 'voice_name': '', 'voice_choices': [],
                                           'wake_word': True, 'streaming_dictation': False})
        from .voice_settings import browser_voices
        self.assertEqual(browser_voices(self.stranger.organization_id), 'local_and_online')
        self.check_dictation(plain, voice)

    def check_dictation(self, plain, voice):
        """ADR 0305 sections 1 and 3: dictation is off by default; an administrator turns it on with an OpenAI API or
        OpenAI-compatible company key; the route refuses before it reads a clip when dictation is off, bounds the clip,
        reserves audit before the registry call and records the outcome without audio or text."""
        from unittest import mock
        from workspaces.model_endpoint import OPENAI_API_BASE
        from .models import ModelAccessPolicy, ModelKey, ModelProviderKey
        from workspaces.speech_transcription import FAILURES
        from . import voice_settings
        from .voice_settings import dictation_endpoint
        admin = Membership.objects.get(pk=self.member.pk)
        settings_of = lambda **body: self.client.post(reverse('company-voice-settings'), json.dumps(body),
                                                      content_type='application/json')
        dictation = lambda enabled, key, base_url='', model='whisper-1': settings_of(
            dictation=enabled, key=key, base_url=base_url, model=model)
        clip = b'\x1a\x45\xdf\xa3' + b'opus' * 64
        send = lambda client=self.client, body=clip, kind='audio/webm', seconds='3.2': client.post(
            reverse('speech-transcribe'), body, content_type=kind, HTTP_X_CLIP_SECONDS=seconds, HTTP_X_CLIP_LANGUAGE='en')
        keys = {}
        for provider, name in (('openai-api', 'OpenAI'), ('openai', 'Speech box'), ('anthropic', 'Claude')):
            keys[provider] = ModelKey.objects.create(organization=self.company, provider=provider, name=name)
            ModelProviderKey.objects.create(organization=self.company, provider=provider, named_key=keys[provider],
                                            provider_workspace='w', key_id=provider, registered_by=admin,
                                            key_version={'openai-api': 1, 'openai': 2, 'anthropic': 3}[provider])
        foreign = ModelKey.objects.create(organization=self.stranger.organization, provider='openai-api', name='Theirs')
        records, answers = [], []
        registry = mock.patch('tenancy.voice_settings._registry', side_effect=lambda request: answers.pop(0)(request))
        # The outcome fields of each record, before the tree composes them (audit_sink.composed): an edition with a
        # composer makes its own record of the same fields.
        # The emitter must receive each composed record, the reservation as required and before the registry call.
        from tenancy import audit_sink
        real, made, emitted = audit_sink.composed, [], []
        compose = mock.patch('tenancy.audit_sink.composed', side_effect=lambda kind, fields, composer: (
            records.append({'kind': kind, **fields}), made.append(real(kind, fields, composer)))[0] or made[-1])
        emit = mock.patch('tenancy.audit_sink.emit',
                          side_effect=lambda record, required=False: emitted.append((record, required, called.call_count)))
        with registry as called, compose, emit:
            # On-device TinyASR by default: the server route refuses before it reads the clip, reserves nothing and calls no provider.
            initial_send = send()
            self.assertEqual((initial_send.status_code, initial_send.json()['error']),
                             (404, 'Dictation now runs on your device. Reload Dezk and try again.'))
            snapshot = self.bootstrap()[1]['snapshots']['voice']
            self.assertEqual((snapshot['dictation'], snapshot['dictation_engine'],
                              [key['name'] for key in snapshot['keys']]),
                             (True, 'local', ['OpenAI', 'Speech box']))
            for body, problem in (({'dictation': True, 'key': str(keys['anthropic'].pk), 'base_url': '', 'model': 'm'}, 'kind'),
                                  ({'dictation': True, 'key': str(foreign.pk), 'base_url': '', 'model': 'm'}, 'other company'),
                                  ({'dictation': True, 'key': str(keys['openai'].pk), 'base_url': '', 'model': 'm'}, 'no URL'),
                                  ({'dictation': True, 'key': str(keys['openai'].pk), 'base_url': 'http://speech.example.com',
                                    'model': 'm'}, 'plain http by name'),
                                  ({'dictation': True, 'key': str(keys['openai'].pk), 'base_url': OPENAI_API_BASE,
                                    'model': 'm'}, 'API origin with a compatible key'),
                                  ({'dictation': True, 'key': str(keys['openai-api'].pk), 'base_url': '', 'model': 'a b'}, 'model'),
                                  ({'dictation': 'yes', 'key': None, 'base_url': '', 'model': ''}, 'switch'),
                                  ({'dictation': True}, 'partial')):
                with self.subTest(problem=problem):
                    self.assertEqual(settings_of(**body).status_code, 400)
            self.assertEqual(plain.post(reverse('company-voice-settings'), json.dumps(
                {'dictation': True, 'key': str(keys['openai-api'].pk), 'base_url': '', 'model': 'm'}),
                content_type='application/json').status_code, 404)
            # An OpenAI-compatible server keeps its path prefix, as Groq's documented URL needs.
            response = dictation(True, str(keys['openai'].pk), 'https://api.groq.com/openai/v1', 'whisper-large-v3')
            self.assertEqual((response.status_code, response.json()['base_url']), (200, 'https://api.groq.com/openai/v1'))
            self.assertEqual(voice()['streaming_dictation'], False)
            # Deepgram Nova enables streaming dictation with an openai-compatible key; ElevenLabs Scribe stays batch.
            dg = dictation(True, str(keys['openai'].pk), 'https://api.deepgram.com', 'nova-3')
            self.assertEqual((dg.status_code, dg.json()['base_url'], voice()['streaming_dictation']),
                             (200, 'https://api.deepgram.com', True))
            el = dictation(True, str(keys['openai'].pk), 'https://api.elevenlabs.io', 'scribe_v2')
            self.assertEqual((el.status_code, el.json()['base_url'], voice()['streaming_dictation']),
                             (200, 'https://api.elevenlabs.io', False))
            response = dictation(True, str(keys['openai-api'].pk), 'https://ignored.example.com', 'gpt-4o-mini-transcribe')
            self.assertEqual((response.status_code, response.json()['base_url'], response.json()['working']),
                             (200, OPENAI_API_BASE, True))
            self.assertEqual(voice()['dictation'], True)
            self.assertEqual(voice()['wake_word'], True)
            self.assertEqual(voice()['streaming_dictation'], True)
            self.assertEqual(plain.get(reverse('api-bootstrap')).json()['shell']['voice']['dictation'], True)
            self.assertEqual(plain.get(reverse('api-bootstrap')).json()['shell']['voice']['wake_word'], True)
            self.assertEqual(plain.get(reverse('api-bootstrap')).json()['shell']['voice']['streaming_dictation'], True)
            # ADR 0312: an administrator can disable wake-word standby for the company, and re-allow it.
            self.assertEqual(settings_of(wake_word='yes').status_code, 400)
            self.assertEqual(plain.post(reverse('company-voice-settings'), json.dumps({'wake_word': False}),
                                        content_type='application/json').status_code, 404)
            self.assertEqual((settings_of(wake_word=False).status_code, voice()['wake_word']), (200, False))
            self.assertEqual((settings_of(wake_word=True).status_code, voice()['wake_word']), (200, True))
            # ADR 0305 amendment (2027-01-02): on-device TinyASR dictation needs no key and disables host audio routes.
            self.assertEqual(settings_of(dictation_engine='local').status_code, 400)
            self.assertEqual(settings_of(dictation=True, dictation_engine='local', key=str(keys['openai-api'].pk)).status_code, 400)
            self.assertEqual(settings_of(dictation=True, dictation_engine='bogus', key=None, base_url='', model='').status_code, 400)
            local_res = settings_of(dictation=True, dictation_engine='local')
            self.assertEqual((local_res.status_code, local_res.json()['dictation_engine'],
                              local_res.json()['working'], local_res.json()['streaming_dictation']),
                             (200, 'local', True, False))
            local_shell = plain.get(reverse('api-bootstrap')).json()['shell']['voice']
            self.assertEqual((local_shell['dictation'], local_shell['dictation_engine'],
                              local_shell['streaming_dictation'], local_shell['wake_word']),
                             (True, 'local', False, True))
            local_send = send()
            self.assertEqual((local_send.status_code, local_send.json()['error']),
                             (404, 'Dictation now runs on your device. Reload Dezk and try again.'))
            self.assertEqual((records, called.call_count), ([], 0))
            self.assertEqual(settings_of(dictation=False, dictation_engine='local').status_code, 200)
            self.assertEqual(plain.get(reverse('api-bootstrap')).json()['shell']['voice']['dictation_engine'], 'off')
            # Switching back to provider restores the OpenAI endpoint cleanly.
            back = settings_of(dictation=True, dictation_engine='provider',
                               key=str(keys['openai-api'].pk), base_url='', model='gpt-4o-mini-transcribe')
            self.assertEqual((back.status_code, back.json()['dictation_engine'],
                              back.json()['working'], back.json()['streaming_dictation']),
                             (200, 'provider', True, True))
            # The clip is bounded and must be the container it says, all before any audit or registry call.
            for args, status in (({'kind': 'audio/ogg'}, 415), ({'seconds': '121.5'}, 413), ({'seconds': 'nan'}, 413),
                                 ({'seconds': 'x'}, 400), ({'body': b'RIFF....WAVE'}, 400),
                                 ({'kind': 'audio/wav', 'body': clip}, 400),
                                 ({'body': clip[:4] + bytes(4 * 1024 * 1024)}, 413)):
                with self.subTest(args=list(args)):
                    self.assertEqual(send(**args).status_code, status)
            self.assertEqual((records, called.call_count), ([], 0))
            # A 16 kHz mono WAV clip (used by voice barge-in with pre-roll) is accepted with RIFF/WAVE validation.
            wav_clip = b'RIFF\x24\x00\x00\x00WAVEfmt ' + b'\x00' * 32
            answers.append(lambda request: {'outcome': 'succeeded', 'text': 'Hold on.'})
            wav_response = send(body=wav_clip, kind='audio/wav', seconds='1.5')
            self.assertEqual((wav_response.status_code, wav_response.json()), (200, {'text': 'Hold on.'}))
            self.assertEqual(called.call_args.args[0]['container'], 'wav')
            records.clear(); made.clear(); emitted.clear(); called.reset_mock()
            # One clip: reserve, then the registry with the endpoint and key reference, then the outcome.
            answers.append(lambda request: {'outcome': 'succeeded', 'text': 'Book the room for Friday.'})
            response = send()
            self.assertEqual((response.status_code, response.json()), (200, {'text': 'Book the room for Friday.'}))
            request = called.call_args.args[0]
            version = ModelProviderKey.objects.get(named_key=keys['openai-api'])
            self.assertEqual((request['action'], request['tenant'], request['container'], request['language']),
                             ('transcribe', str(self.company.pk), 'webm', 'en'))
            self.assertEqual(request['endpoint'], {'provider': 'openai-api', 'base_url': OPENAI_API_BASE,
                                                   'model': 'gpt-4o-mini-transcribe',
                                                   'key': {'handle': str(version.handle), 'provider_workspace': 'w',
                                                           'key_id': 'openai-api', 'key_version': 1}})
            self.assertNotIn('headers', request)
            self.assertEqual([record['outcome'] for record in records], ['reserved', 'succeeded'])
            self.assertEqual(emitted, [(made[0], True, 0), (made[1], False, 1)])
            self.assertEqual((records[1]['kind'], records[1]['clip_seconds'], records[1]['text_chars'], records[1]['member']),
                             ('speech.transcribe', 4, 25, str(self.member.pk)))
            self.assertNotIn('Friday', json.dumps(records))
            self.assertNotIn('opus', json.dumps(records))
            # An extension names further headers for the provider's request of this member.
            answers.append(lambda request: {'outcome': 'succeeded', 'text': 'Book the room for Friday.'})
            with mock.patch('workspaces.extensions.contribute', return_value={'X-Further': 'one'}) as asked:
                self.assertEqual(send().status_code, 200)
            asked.assert_called_once_with('provider.headers', organization=str(self.company.pk),
                                          subject=str(self.member.pk), provider='openai-api',
                                          base_url=OPENAI_API_BASE)
            self.assertEqual(called.call_args.args[0]['headers'], {'X-Further': 'one'})
            # A failure class answers a plain sentence and records the class; a registry that does not answer is unknown.
            records.clear()
            answers.append(lambda request: {'outcome': 'failed', 'failure': 'key-refused'})
            response = send()
            self.assertEqual((response.status_code, 'company key' in response.json()['error']), (424, True))
            answers.append(lambda request: (_ for _ in ()).throw(OSError('down')))
            self.assertEqual(send().status_code, 424)
            self.assertEqual([(record['outcome'], record.get('failure')) for record in records],
                             [('reserved', None), ('failed', 'key-refused'), ('reserved', None), ('unknown', None)])
            # Each failure class of the registry has its own sentence, for a clip and for the company voice.
            for texts in (voice_settings.FAILURE_TEXT, voice_settings.SPEAK_FAILURE_TEXT):
                self.assertEqual((set(texts), len(set(texts.values()))), (set(FAILURES), len(FAILURES)))
                self.assertIn('out of credit', texts['credit-exhausted'])
            # Each record of a clip names the same fields, so an edition's composer reads one shape.
            self.assertEqual({frozenset(record) for record in records}, {frozenset(records[0])})
            self.assertIn('text_chars', records[0])
            # An edition's allowance part: a malformed part refuses before any reservation; only a literal True admits
            # the clip; a clip that reached no provider gives its seconds back.
            class Allowance:
                def __init__(self, answer):
                    self.answer, self.calls = answer, []
                def reserve(self, organization_id, seconds):
                    self.calls.append(('reserve', seconds)); return self.answer
                def release(self, organization_id, seconds):
                    self.calls.append(('release', seconds))
            from workspaces import extensions
            original = extensions.provided
            only = lambda value: mock.patch('workspaces.extensions.provided', side_effect=lambda name, *args, **options:
                                            value if name == 'speech_records' else original(name, *args, **options))
            records.clear()
            with only(object()):
                self.assertEqual(send().status_code, 503)
            self.assertEqual(records, [])
            for answer in ('yes', False):
                part = Allowance(answer)
                with self.subTest(answer=answer), only(part):
                    self.assertEqual(send().status_code, 429)
            self.assertEqual([(record['outcome'], record.get('failure')) for record in records],
                             [('reserved', None), ('refused', 'allowance')] * 2)
            part = Allowance(True)
            answers.append(lambda request: {'outcome': 'failed', 'failure': 'busy'})
            with only(part):
                self.assertEqual(send().status_code, 424)
            self.assertEqual(part.calls, [('reserve', 4), ('release', 4)])
            # Streaming dictation reserves across two requests: an edition's reserve_stream / release_stream tracks
            # and consumes the reservation atomically in shared storage so duplicate finishes across workers refund once;
            # editions without both methods fall back to reservation_day / release_day or release.
            from datetime import date
            from workspaces.speech_stream import MAX_STREAM_SECONDS
            from . import voice_settings as vs
            class StreamAllowance(Allowance):
                def __init__(self, answer):
                    super().__init__(answer)
                    self.rows = {}
                    self.fail_next_release = False
                def reserve_stream(self, organization_id, seconds, request_id, ttl_seconds):
                    self.calls.append(('reserve_stream', seconds, ttl_seconds))
                    if self.answer is True:
                        self.rows[request_id] = False
                    return self.answer
                def release_stream(self, organization_id, request_id, unused_seconds):
                    if self.fail_next_release:
                        self.fail_next_release = False
                        raise RuntimeError('transient db failure')
                    if request_id not in self.rows:
                        state = 'missing'
                    elif self.rows[request_id]:
                        state = 'duplicate'
                    else:
                        self.rows[request_id] = True
                        state = 'consumed'
                    self.calls.append(('release_stream', unused_seconds, state))
                    return state
            edge = {'HTTP_X_DEZK_SPEECH_EDGE': '1'}
            stream_part = StreamAllowance(True)
            answers.append(lambda request: {'outcome': 'succeeded', 'client_secret': 'ek_test', 'expires_at': 1800000000})
            records.clear()
            with only(stream_part):
                started = self.client.post(reverse('speech-stream-session'), json.dumps({}),
                                           content_type='application/json', **edge)
                self.assertEqual(started.status_code, 200)
                stream_token = started.json()['token']
                finish_body = json.dumps({'token': stream_token, 'seconds': 2.2, 'audio_bytes': 64000,
                                          'text_chars': 12, 'outcome': 'succeeded'})
                # A transient DB failure in release_stream does not poison the per-worker guard, so a retry
                # routed to the same worker still consumes the reservation and emits the completion audit record.
                stream_part.fail_next_release = True
                with self.assertRaises(RuntimeError):
                    self.client.post(reverse('speech-stream-finish'), finish_body,
                                     content_type='application/json', **edge)
                self.assertEqual(self.client.post(reverse('speech-stream-finish'), finish_body,
                                                  content_type='application/json', **edge).status_code, 200)
                # Duplicate finish on the same worker or a second worker returns 'duplicate' and subtracts nothing.
                self.assertEqual(self.client.post(reverse('speech-stream-finish'), finish_body,
                                                  content_type='application/json', **edge).status_code, 200)
                vs._FINISHED_STREAMS.clear()
                self.assertEqual(self.client.post(reverse('speech-stream-finish'), finish_body,
                                                  content_type='application/json', **edge).status_code, 200)
            self.assertEqual(stream_part.calls, [
                ('reserve_stream', MAX_STREAM_SECONDS, MAX_STREAM_SECONDS + 180),
                ('release_stream', MAX_STREAM_SECONDS - 3, 'consumed'),
                ('release_stream', MAX_STREAM_SECONDS - 3, 'duplicate'),
                ('release_stream', MAX_STREAM_SECONDS - 3, 'duplicate'),
            ])
            self.assertEqual([r['outcome'] for r in records], ['reserved', 'succeeded'])
            # A registry transport exception during session startup also refunds the full stream reservation.
            stream_part.calls.clear()
            records.clear()
            def _boom(_request):
                raise OSError('socket closed')
            answers.append(_boom)
            with only(stream_part):
                failed_start = self.client.post(reverse('speech-stream-session'), json.dumps({}),
                                                content_type='application/json', **edge)
                self.assertEqual(failed_start.status_code, 424)
            self.assertEqual(stream_part.calls, [
                ('reserve_stream', MAX_STREAM_SECONDS, MAX_STREAM_SECONDS + 180),
                ('release_stream', MAX_STREAM_SECONDS, 'consumed'),
            ])
            self.assertEqual([r['outcome'] for r in records], ['reserved', 'unknown'])
            # Missing/expired reservation still emits the completion audit record without refunding.
            records.clear()
            stream_part.rows.clear()
            vs._FINISHED_STREAMS.clear()
            with only(stream_part):
                self.assertEqual(self.client.post(reverse('speech-stream-finish'), finish_body,
                                                  content_type='application/json', **edge).status_code, 200)
            self.assertEqual([r['outcome'] for r in records], ['succeeded'])
            class DayAllowance(Allowance):
                def reservation_day(self):
                    self.calls.append(('reservation_day',))
                    return date(2000, 1, 1)
                def release_day(self, organization_id, seconds, day):
                    self.calls.append(('release_day', seconds, day))
            day_part = DayAllowance(True)
            answers.append(lambda request: {'outcome': 'succeeded', 'client_secret': 'ek_day', 'expires_at': 1800000000})
            with only(day_part):
                started = self.client.post(reverse('speech-stream-session'), json.dumps({}),
                                           content_type='application/json', **edge)
                self.assertEqual(started.status_code, 200)
                self.assertEqual(self.client.post(reverse('speech-stream-finish'), json.dumps({
                    'token': started.json()['token'], 'seconds': 2.2, 'audio_bytes': 64000,
                    'text_chars': 12, 'outcome': 'succeeded'}),
                    content_type='application/json', **edge).status_code, 200)
            self.assertEqual(day_part.calls, [
                ('reserve', MAX_STREAM_SECONDS),
                ('reservation_day',),
                ('release_day', MAX_STREAM_SECONDS - 3, date(2000, 1, 1)),
            ])
            fallback_part = Allowance(True)
            answers.append(lambda request: {'outcome': 'succeeded', 'client_secret': 'ek_test2', 'expires_at': 1800000000})
            with only(fallback_part):
                started = self.client.post(reverse('speech-stream-session'), json.dumps({}),
                                           content_type='application/json', **edge)
                self.assertEqual(started.status_code, 200)
                self.assertEqual(self.client.post(reverse('speech-stream-finish'), json.dumps({
                    'token': started.json()['token'], 'seconds': 0, 'audio_bytes': 0,
                    'text_chars': 0, 'outcome': 'succeeded'}),
                    content_type='application/json', **edge).status_code, 200)
            self.assertEqual(fallback_part.calls, [('reserve', MAX_STREAM_SECONDS), ('release', MAX_STREAM_SECONDS)])
            # An audit sink that refuses the reservation stops the clip before the registry.
            calls = called.call_count
            with mock.patch('tenancy.audit_sink.emit', side_effect=__import__('tenancy.audit_sink', fromlist=['x']).AuditUnavailable):
                self.assertEqual(send().status_code, 503)
            self.assertEqual(called.call_count, calls)
            # A member of another company sends nothing to this company's endpoint; a company origin policy that does
            # not permit the endpoint turns dictation off for the route and the shell.
            stranger = Client()
            stranger.force_login(self.stranger.user)
            self.assertEqual(send(stranger).status_code, 404)
            self.assertIsNone(dictation_endpoint(self.stranger.organization_id))
            ModelAccessPolicy.objects.create(organization=self.company, revision=1, created_by=admin,
                                             allowed_origins=['https://models.example.com'])
            self.assertEqual((send().status_code, voice()['dictation']), (404, False))
            self.assertEqual(called.call_count, calls)
            # Turning dictation off keeps the endpoint for later and refuses at once.
            ModelAccessPolicy.objects.create(organization=self.company, revision=2, created_by=admin)
            response = dictation(False, str(keys['openai-api'].pk), '', 'gpt-4o-mini-transcribe')
            self.assertEqual((response.status_code, response.json()['dictation'], response.json()['model']),
                             (200, False, 'gpt-4o-mini-transcribe'))
            self.assertEqual(send().status_code, 404)
            self.assertEqual(called.call_count, calls)
            self.check_provider_voice(plain, voice, keys, foreign, called, answers, records, emitted, only, Allowance)

    def check_provider_voice(self, plain, voice, keys, foreign, called, answers, records, emitted, only, Allowance):
        """ADR 0305 slice 2: the company voice is off by default; an administrator turns it on with the rules of the
        dictation key and a voice. Only the chat edge reaches the route: it refuses before anything when the voice is
        off, bounds the part, reserves audit and the estimated spoken seconds before the registry call, and records the
        outcome without text or audio."""
        import uuid
        from workspaces.model_endpoint import OPENAI_API_BASE
        from .models import ModelProviderKey
        from .voice_settings import voice_endpoint
        settings_of = lambda **body: self.client.post(reverse('company-voice-settings'), json.dumps(body),
                                                      content_type='application/json')
        company_voice = lambda enabled, key, base_url='', model='tts-1', name='nova': settings_of(
            provider_voice=enabled, voice_key=key, voice_base_url=base_url, voice_model=model, voice_name=name)
        conversation, message = str(uuid.uuid4()), str(uuid.uuid4())
        part = {'conversation': conversation, 'message': message, 'part': 0, 'text': 'The invoices are ready.'}
        edge = {'HTTP_X_DEZK_SPEECH_EDGE': '1'}
        speak = lambda client=self.client, body=part, headers=edge: client.post(
            reverse('speech-speak'), json.dumps(body), content_type='application/json', **headers)
        self.assertEqual(self.bootstrap()[1]['snapshots']['voice']['provider_voice'], False)
        self.assertEqual(speak().status_code, 404)
        for body, problem in (({'provider_voice': True, 'voice_key': str(keys['anthropic'].pk), 'voice_base_url': '',
                                'voice_model': 'tts-1', 'voice_name': 'nova'}, 'kind'),
                              ({'provider_voice': True, 'voice_key': str(foreign.pk), 'voice_base_url': '',
                                'voice_model': 'tts-1', 'voice_name': 'nova'}, 'other company'),
                              ({'provider_voice': True, 'voice_key': str(keys['openai-api'].pk), 'voice_base_url': '',
                                'voice_model': 'tts-1', 'voice_name': ''}, 'no voice'),
                              ({'provider_voice': True, 'voice_key': str(keys['openai-api'].pk), 'voice_base_url': '',
                                'voice_model': 'tts-1', 'voice_name': 'a voice'}, 'voice name'),
                              ({'provider_voice': True}, 'partial')):
            with self.subTest(problem=problem):
                self.assertEqual(settings_of(**body).status_code, 400)
        self.assertEqual(plain.post(reverse('company-voice-settings'), json.dumps(
            {'provider_voice': True, 'voice_key': str(keys['openai-api'].pk), 'voice_base_url': '', 'voice_model': 'tts-1',
             'voice_name': 'nova'}), content_type='application/json').status_code, 404)
        response = company_voice(True, str(keys['openai-api'].pk), 'https://ignored.example.com')
        self.assertEqual((response.status_code, response.json()['voice_base_url'], response.json()['voice_working'],
                          response.json()['voice_name']), (200, OPENAI_API_BASE, True, 'nova'))
        self.assertEqual((voice()['provider_voice'], voice()['dictation']), (True, False))
        self.assertEqual(plain.get(reverse('api-bootstrap')).json()['shell']['voice']['provider_voice'], True)
        # Only the chat edge reaches the route; a part is bounded and names its reply, all before any record.
        calls = called.call_count
        for body, headers, status in ((part, {}, 404), ({**part, 'text': 'x' * 401}, edge, 400),
                                      ({**part, 'text': ' '}, edge, 400), ({**part, 'conversation': 'x'}, edge, 400),
                                      ({**part, 'part': -1}, edge, 400), ({**part, 'extra': 1}, edge, 400),
                                      ({**part, 'voice': 'unknown-voice'}, edge, 400),
                                      ({**part, 'voice': 'marin'}, edge, 400)):
            with self.subTest(body=list(body), headers=headers):
                self.assertEqual(speak(body=body, headers=headers).status_code, status)
        # tts-1 exposes its 9 built-in OpenAI voices; a member may override with an allowed voice style.
        shell_voice = voice()
        self.assertEqual(shell_voice['voice_name'], 'nova')
        self.assertIn('alloy', shell_voice['voice_choices'])
        self.assertNotIn('marin', shell_voice['voice_choices'])
        records.clear()
        self.assertEqual((records, called.call_count), ([], calls))
        audio = b'ID3' + b'\x00' * 32
        answers.append(lambda request: {'outcome': 'succeeded', 'audio': audio})
        emitted.clear()
        response = speak()
        self.assertEqual((response.status_code, response['Content-Type'], response.content), (200, 'audio/mpeg', audio))
        request = called.call_args.args[0]
        version = ModelProviderKey.objects.get(named_key=keys['openai-api'])
        self.assertEqual(request, {'action': 'speak', 'tenant': str(self.company.pk), 'text': 'The invoices are ready.',
                                   'voice': 'nova', 'endpoint': {
                                       'provider': 'openai-api', 'base_url': OPENAI_API_BASE, 'model': 'tts-1',
                                       'key': {'handle': str(version.handle), 'provider_workspace': 'w',
                                               'key_id': 'openai-api', 'key_version': 1}}})
        self.assertEqual([(record['kind'], record['outcome']) for record in records],
                         [('speech.speak', 'reserved'), ('speech.speak', 'succeeded')])
        self.assertEqual([required for _, required, _ in emitted], [True, False])
        self.assertEqual((records[1]['conversation'], records[1]['message'], records[1]['text_chars'],
                          records[1]['spoken_seconds'], records[1]['audio_bytes'], records[1]['voice']),
                         (conversation, message, 23, 2, len(audio), 'nova'))
        self.assertNotIn('invoices', json.dumps(records))
        self.assertEqual({frozenset(record) for record in records}, {frozenset(records[0])})
        # Member voice style override passes through to the registry and audit record when in the allowlist.
        records.clear()
        answers.append(lambda request: {'outcome': 'succeeded', 'audio': audio})
        override_resp = speak(body={**part, 'voice': 'shimmer'})
        self.assertEqual(override_resp.status_code, 200)
        self.assertEqual(called.call_args.args[0]['voice'], 'shimmer')
        self.assertEqual(records[1]['voice'], 'shimmer')
        # Fixed-phrase voice preview uses server-generated text, validates voice allowlist, and audits cleanly.
        records.clear()
        answers.append(lambda request: {'outcome': 'succeeded', 'audio': audio})
        preview_resp = speak(body={'preview': True, 'voice': 'shimmer'})
        self.assertEqual((preview_resp.status_code, preview_resp['Content-Type']), (200, 'audio/mpeg'))
        self.assertEqual(called.call_args.args[0]['text'], 'Hello, this is Shimmer.')
        self.assertEqual(called.call_args.args[0]['voice'], 'shimmer')
        self.assertEqual({frozenset(record) for record in records}, {frozenset(records[0])})
        for bad_preview in ({'preview': False}, {'preview': True, 'text': 'Say this.'},
                            {'preview': True, 'voice': 'marin'},
                            {'greeting': False}, {'greeting': True, 'text': 'Say this.'},
                            {'greeting': True, 'voice': 'marin'}):
            self.assertEqual(speak(body=bad_preview).status_code, 400)
        answers.append(lambda request: {'outcome': 'succeeded', 'audio': audio})
        greeting_resp = speak(body={'greeting': True, 'voice': 'shimmer'})
        self.assertEqual((greeting_resp.status_code, greeting_resp['Content-Type']), (200, 'audio/mpeg'))
        self.assertEqual((called.call_args.args[0]['text'], called.call_args.args[0]['voice']),
                         ('How can I help you today?', 'shimmer'))
        # ElevenLabs & Deepgram company voices expose their curated member voice allowlists and friendly preview text.
        el_voice = company_voice(True, str(keys['openai'].pk), 'https://api.elevenlabs.io',
                                 'eleven_flash_v2_5', '21m00Tcm4TlvDq8ikWAM')
        self.assertEqual((el_voice.status_code, 'EXAVITQu4vr4xnSDxMaL' in voice()['voice_choices']), (200, True))
        answers.append(lambda request: {'outcome': 'succeeded', 'audio': audio})
        self.assertEqual(speak(body={'preview': True, 'voice': '21m00Tcm4TlvDq8ikWAM'}).status_code, 200)
        self.assertEqual(called.call_args.args[0]['text'], 'Hello, this is Rachel.')
        dg_voice = company_voice(True, str(keys['openai'].pk), 'https://api.deepgram.com',
                                 'aura-2', 'aura-2-thalia-en')
        self.assertEqual((dg_voice.status_code, 'aura-2-apollo-en' in voice()['voice_choices']), (200, True))
        answers.append(lambda request: {'outcome': 'succeeded', 'audio': audio})
        self.assertEqual(speak(body={'preview': True, 'voice': 'aura-2-thalia-en'}).status_code, 200)
        self.assertEqual(called.call_args.args[0]['text'], 'Hello, this is Thalia.')
        self.assertEqual(company_voice(True, str(keys['openai-api'].pk), '').status_code, 200)
        # A failure class answers a plain sentence; the allowance counts estimated spoken seconds and gives them back
        # when no provider call took place.
        records.clear()
        answers.append(lambda request: {'outcome': 'failed', 'failure': 'key-refused'})
        response = speak()
        self.assertEqual((response.status_code, 'company key' in response.json()['error']), (424, True))
        part_allowance = Allowance(False)
        with only(part_allowance):
            self.assertEqual(speak().status_code, 429)
        allowed = Allowance(True)
        answers.append(lambda request: {'outcome': 'failed', 'failure': 'busy'})
        with only(allowed):
            self.assertEqual(speak().status_code, 424)
        self.assertEqual((part_allowance.calls, allowed.calls), ([('reserve', 2)], [('reserve', 2), ('release', 2)]))
        self.assertEqual([(record['outcome'], record['failure']) for record in records],
                         [('reserved', None), ('failed', 'key-refused'), ('reserved', None), ('refused', 'allowance'),
                          ('reserved', None), ('failed', 'busy')])
        # A member of another company has no company voice; turning it off keeps the endpoint and refuses at once.
        stranger = Client()
        stranger.force_login(self.stranger.user)
        calls = called.call_count
        self.assertEqual(speak(stranger).status_code, 404)
        self.assertIsNone(voice_endpoint(self.stranger.organization_id))
        response = company_voice(False, str(keys['openai-api'].pk))
        self.assertEqual((response.status_code, response.json()['provider_voice'], response.json()['voice_model']),
                         (200, False, 'tts-1'))
        self.assertEqual((speak().status_code, called.call_count, voice()['provider_voice']), (404, calls, False))

    def test_the_page_frame_holds_only_public_code_under_its_policy(self):
        """ADR 0224 test 5: the fixed frame document with one classic script, and no conversation content."""
        import re
        response = Client().get(reverse('page-frame'))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        policy = response['Content-Security-Policy']
        self.assertTrue(policy.startswith('sandbox allow-scripts; '), policy)
        for directive in ("connect-src 'none'", "frame-src 'none'", "frame-ancestors 'self'",
                          "form-action 'none'", "base-uri 'none'", "default-src 'none'"):
            self.assertIn(directive, policy)
        self.assertIn("script-src 'self' http://testserver blob:; ", policy)
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        self.assertIn('no-cache', response['Cache-Control'])
        self.assertEqual(body.count('<script'), 1)
        self.assertNotIn('Fixture Company', body)
        # The frame for a member-started HTML file keeps the network and frame rules.
        html = Client().get(reverse('html-frame'))
        self.assertEqual(html.status_code, 200)
        self.assertTrue(html['Content-Security-Policy'].startswith('sandbox allow-scripts; '))
        for directive in ("connect-src 'none'", "frame-src 'none'", "frame-ancestors 'self'", "form-action 'none'", "base-uri 'none'", "default-src 'none'"):
            self.assertIn(directive, html['Content-Security-Policy'])
        self.assertEqual(html.content.decode().count('<script'), 1)
        # CASA F3: only the assets that these frames name, read from their documents, are shared with another
        # origin. A module script would load with CORS, so no frame has one, and no asset gets a CORS header.
        from control_plane.content_security import asset_name, asset_sharing
        documents = body + html.content.decode() + Client().get(reverse('desktop-frame')).content.decode()
        self.assertNotRegex(documents, r'<script[^>]* type=|crossorigin')
        plain = set(re.findall(r'<script src="([^"]+)"|<link rel="stylesheet" href="([^"]+)"', documents))
        plain = {url for pair in plain for url in pair if url}
        self.assertEqual(len(plain), 5)
        kind = lambda url: 'text/css' if url.endswith('.css') else 'text/javascript'
        for url in plain:
            self.assertEqual(asset_sharing(200, kind(url), asset_name(url)),
                             {'Cross-Origin-Resource-Policy': 'cross-origin'}, url)
        # The page's own scripts, and an error, stay this site's only.
        for status, name in ((200, 'tenancy/app.js'), (200, 'tenancy/downloads-page.js'),
                             (404, 'tenancy/html-frame.js')):
            self.assertEqual(asset_sharing(status, 'text/javascript', name),
                             {'Cross-Origin-Resource-Policy': 'same-origin'})
