"""ADR 0080 amendment 2026-10-24: the company web search entry, its key, and the registry answer."""
import time
from unittest import skipUnless
from unittest.mock import patch
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from workspaces.connector_endpoint_registry import ConnectorEndpointRegistry, django_web_search, web_search_checked
from testing.postgresql_test_support import POSTGRESQL
from workspaces.firecracker import ProviderDenied
from testing.provider_schema_test_support import WebSearchCapFixture
from .models import (HostnamePolicyDocument, Membership, Organization, PolicyTeamMembership, RegulatedProfileRevision,
                     Team, User, WebSearchKey)
from .security_control_contract import DEFAULTS
from .sign_in import AUTH_AT
from testing.membership_test_fixtures import assign_roles, cutover_roles
from . import web_search
from .edition_text import text

SOCKET = '/nonexistent/web-search-custody.sock'
KEY = 'BSA-test-key-0123456789'


class FakeCustody:
    def __init__(self):
        self.calls = []
        self.refuse = False
        self.lost = set()  # actions whose reply is lost
        self.unreachable = False

    def __call__(self, operation):
        self.calls.append(operation)
        if operation['action'] in self.lost:
            # custody.rpc reports a lost reply as ProviderDenied, with its phase.
            denied = ProviderDenied('Host service unavailable.')
            denied.rpc_phase = 'receive'
            raise denied
        if self.unreachable:
            denied = ProviderDenied('Host service unavailable.')
            denied.rpc_phase = 'connect'
            raise denied
        if self.refuse:
            # custody.rpc: the service answered with a denial.
            denied = ProviderDenied('Host service denied the operation.')
            denied.rpc_phase = 'response'
            raise denied
        return {'handle': operation['handle'], 'binding': operation['binding']}


def controls(company, admin, **values):
    revision = 1 + (RegulatedProfileRevision.objects.filter(organization=company).count())
    RegulatedProfileRevision.objects.create(organization=company, revision=revision, state='off', created_by=admin,
                                            reason='Test', controls={**DEFAULTS, **values})


class _WebSearchFixture(WebSearchCapFixture):
    """Two companies, a search key service and its fake custody; the search key custody tests of the commercial edition share it."""

    def setUp(self):
        self.company = Organization.objects.create(name='Search Co', slug='search-co')
        self.admin = cutover_roles(Membership.objects.create(organization=self.company, role=Membership.Role.SECURITY_ADMIN,
                                               user=User.objects.create_user(username='search-admin')))
        self.member = Membership.objects.create(organization=self.company,
                                                user=User.objects.create_user(username='search-member'))
        self.security = cutover_roles(Membership.objects.create(organization=self.company, role=Membership.Role.SECURITY_ADMIN,
                                                  user=User.objects.create_user(username='search-security')))
        self.other = Organization.objects.create(name='Other Co', slug='other-search')
        self.foreign = cutover_roles(Membership.objects.create(organization=self.other, role=Membership.Role.SECURITY_ADMIN,
                                                 user=User.objects.create_user(username='search-foreign')))
        self.team = Team.objects.create(organization=self.company, name='Research', revision=1)
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=self.security, revision=1,
                                              mode='team-only')
        self.custody = FakeCustody()
        patcher = patch('tenancy.web_search.custody', self.custody)
        patcher.start()
        self.addCleanup(patcher.stop)
        from testing.audit_sink_test_support import MemoryAudit
        from workspaces.web_search_service import WebSearchService
        from testing.web_search_test_support import FakeSearchTransport
        audit = MemoryAudit(100)
        cap = self.web_search_cap()
        self.key_transport = FakeSearchTransport()
        def resolve(request):
            self.assertEqual(request['action'], 'resolve')
            created = next(value for value in self.custody.calls
                if value['action'] == 'create' and value['handle'] == request['handle'])
            return created['secret']
        self.key_service = WebSearchService(audit=lambda request: audit.handle(request, 100),
            authorize=lambda *_: False, entry=lambda *_: None,
            custody=resolve,
            cap=cap, transports={'brave': self.key_transport,
                'tavily': FakeSearchTransport(provider='tavily'),
                'dezk': FakeSearchTransport(provider='dezk'),
                'searxng': FakeSearchTransport(provider='searxng')}, allowed_uid=100, test_uid=200,
            test_entry=web_search.key_test_entry)
        self.test_requests = []
        def key_test_rpc(path, request, **kwargs):
            self.assertEqual(path, '/nonexistent/search-test.sock')
            self.assertEqual(kwargs['expected_uid'], 100)
            self.test_requests.append(request)
            return self.key_service.handle(request, 200)
        patcher = patch('tenancy.web_search.rpc', key_test_rpc)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ready(self, **settings):
        controls(self.company, self.security, web_search=True)
        web_search.register_key(self.admin, KEY)
        return web_search.save_settings(self.admin, enabled=True, audience=settings.get('audience', 'everyone'),
                                        daily_cap=settings.get('daily_cap', 500))

    def answer(self, member=None, tenant=None):
        member = member or self.member
        return web_search.offered(tenant or self.company.pk, member.pk)

    def sign_in(self, member):
        self.client.force_login(member.user)
        session = self.client.session
        session[AUTH_AT] = time.time()
        session.save()


@override_settings(WEB_SEARCH_CUSTODY_SOCKET=SOCKET, WEB_SEARCH_ENABLED=True,
    WEB_SEARCH_SERVICE_SOCKET='/nonexistent/search-test.sock', WEB_SEARCH_SERVICE_UID=100)
@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class WebSearchTests(_WebSearchFixture, TestCase):

    def test_an_unreachable_custody_retires_the_reservation_at_once(self):
        self.custody.unreachable = True
        with self.assertRaises(ProviderDenied):
            web_search.register_key(self.admin, KEY)
        record, = WebSearchKey.objects.all()
        self.assertEqual(record.state, WebSearchKey.State.RETIRED)
        self.assertEqual([call['action'] for call in self.custody.calls], ['create'])

    def test_unconfirmed_retires_stop_after_the_attempt_bound(self):
        self.custody.refuse = True
        with self.assertRaises(ProviderDenied):
            web_search.register_key(self.admin, KEY)
        record, = WebSearchKey.objects.all()
        for _ in range(web_search.RETIRE_ATTEMPTS + 2):
            web_search.retire_pending(self.admin)
        record.refresh_from_db()
        self.assertEqual((record.state, record.retire_attempts),
                         (WebSearchKey.State.RETIRING, web_search.RETIRE_ATTEMPTS))
        retires = [call for call in self.custody.calls if call['action'] == 'retire']
        self.assertEqual(len(retires), web_search.RETIRE_ATTEMPTS)


    def test_bad_keys_and_members_without_the_catalog_capability_are_refused(self):
        for value in ('', 'short', 'has space inside the key', 'x' * 600):
            with self.subTest(value=value[:10]), self.assertRaises(ValidationError):
                web_search.register_key(self.admin, value)
        with self.assertRaises(ValidationError):
            web_search.register_key(self.member, KEY)
        with self.assertRaises(ValidationError):
            web_search.save_settings(self.member, enabled=False, audience='everyone', daily_cap=5)
        self.assertEqual(self.custody.calls, [])
        from django.db import IntegrityError
        with patch.object(WebSearchKey.objects, 'create', side_effect=IntegrityError('Reservation conflict.')):
            with self.assertRaisesMessage(ValidationError, 'Another key change is in progress'):
                web_search.register_key(self.admin, KEY)
        self.assertEqual(self.custody.calls, [])
        self.assertEqual(self.key_transport.calls, [])

    def test_settings_need_a_key_to_turn_on_and_bound_the_cap(self):
        with self.assertRaises(ValidationError):
            web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=500)
        web_search.register_key(self.admin, KEY, daily_cap=1)
        # A validated save can raise an exhausted cap without turning search Off.
        before = len(self.key_transport.calls)
        with self.assertRaises(ValidationError):
            web_search.test_saved_key(self.admin, enabled=True)
        self.assertEqual(len(self.key_transport.calls), before)
        self.assertIsNone(self.test_requests[-1]['daily_cap'])
        self.key_transport.unknown = True
        with self.assertRaises(ValidationError):
            web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=10)
        self.assertEqual(web_search.entry(self.company.pk).daily_cap, 1)
        self.assertEqual(self.key_service.cap.used(str(self.company.pk)), 2)
        self.key_transport.unknown = False
        row = web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=10)
        self.assertEqual((row.enabled, row.daily_cap), (True, 10))
        self.assertEqual(len(self.key_transport.calls), before + 2)
        self.assertEqual(self.test_requests[-1]['daily_cap'], 10)
        self.assertEqual(self.answer()['daily_cap'], 10)
        for cap in (0, 10001, '12a', True, None):
            with self.subTest(cap=cap), self.assertRaises(ValidationError):
                web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=cap)
        row = web_search.save_settings(self.admin, enabled=True, audience=[str(self.team.pk)], daily_cap='20')
        self.assertEqual((row.enabled, row.audience, row.daily_cap), (True, [str(self.team.pk)], 20))
        foreign_team = Team.objects.create(organization=self.other, name='Elsewhere', revision=1)
        with self.assertRaises(ValidationError):
            web_search.save_settings(self.admin, enabled=True, audience=[str(foreign_team.pk)], daily_cap=20)

    def test_offered_only_when_every_condition_holds(self):
        self.assertIsNone(self.answer())
        row = self.ready()
        key = web_search.current_key(self.company.pk)
        self.assertEqual(self.answer(), {'provider': 'brave', 'handle': str(key.handle), 'key_version': 1,
                                         'key_id': str(key.key_id), 'daily_cap': 500})
        # The Security control off.
        controls(self.company, self.security, web_search=False)
        self.assertIsNone(self.answer())
        controls(self.company, self.security, web_search=True)
        self.assertIsNotNone(self.answer())
        # The network mode none, then no saved policy.
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=self.security, revision=2, mode='none')
        self.assertIsNone(self.answer())
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=self.security, revision=3,
                                              mode='allow-all')
        self.assertIsNotNone(self.answer())
        # The entry off.
        web_search.save_settings(self.admin, enabled=False, audience='everyone', daily_cap=500)
        self.assertIsNone(self.answer())
        web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=500)
        # A member outside the audience, then inside it.
        web_search.save_settings(self.admin, enabled=True, audience=[str(self.team.pk)], daily_cap=500)
        self.assertIsNone(self.answer())
        PolicyTeamMembership.objects.create(team=self.team, subject=self.member, revision=1,
                                            starts_at=timezone.now() - timezone.timedelta(minutes=1))
        self.assertIsNotNone(self.answer())
        # A suspended member.
        Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.SUSPENDED)
        self.assertIsNone(self.answer())
        Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.ACTIVE)
        # No current key: removing it also turns the entry off.
        web_search.remove_key(self.admin)
        self.assertIsNone(self.answer())
        row.refresh_from_db()
        self.assertFalse(row.enabled)


    def test_another_company_subject_or_tenant_gets_none(self):
        self.ready()
        self.assertIsNone(self.answer(member=self.foreign))
        self.assertIsNone(self.answer(tenant=self.other.pk))
        self.assertIsNone(web_search.offered(uuid4(), self.member.pk))

    def test_registry_serves_the_checked_answer(self):
        self.ready()
        registry = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[7],
                                             web_search=django_web_search())
        request = {'action': 'web_search', 'tenant': str(self.company.pk), 'subject': str(self.member.pk)}
        answer = registry.handle(request, 7)
        self.assertEqual(answer['provider'], 'brave')
        UUID(answer['handle'])
        self.assertIsNone(registry.handle({**request, 'subject': str(self.foreign.pk)}, 7))
        with self.assertRaises(ProviderDenied):
            registry.handle(request, 8)
        with self.assertRaises(ProviderDenied):
            registry.handle({**request, 'extra': 1}, 7)
        self.assertIsNone(ConnectorEndpointRegistry(lambda t, p: None, allowed_uids=[7]).handle(request, 7))

    def test_answer_checker_is_closed(self):
        tenant = str(self.company.pk)
        good = {'provider': 'brave', 'handle': str(uuid4()), 'key_version': 1, 'key_id': str(uuid4()), 'daily_cap': 5}
        for provider in ('brave', 'tavily'):
            self.assertEqual(web_search_checked({**good, 'provider': provider}, tenant), {**good, 'provider': provider})
        self.assertIsNone(web_search_checked(None, tenant))
        for bad in ({**good, 'provider': 'bing'}, {**good, 'key_version': 0}, {**good, 'daily_cap': 10001},
                    {**good, 'secret': 'x'}, {**good, 'handle': 'not-a-uuid'}, [], 'x'):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                web_search_checked(bad, tenant)

    def test_page_actions_answer_with_the_catalog_and_never_the_key(self):
        self.sign_in(self.admin)
        json_headers = {'HTTP_ACCEPT': 'application/json'}
        answer = self.client.post(reverse('web-search-key'), {'api_key': KEY, 'enabled': 'on', 'audience': 'everyone', 'daily_cap': '500'}, **json_headers).json()
        self.assertTrue(answer['result']['ok'])
        self.assertEqual(answer['result']['label'], 'web-search')
        card = answer['catalog']['web_search']
        self.assertTrue(card['has_key'])
        self.assertNotIn(KEY, str(answer))
        answer = self.client.post(reverse('web-search-save'), {'enabled': 'on', 'audience': 'everyone',
                                                               'daily_cap': '50'}, **json_headers).json()
        self.assertTrue(answer['result']['ok'])
        self.assertEqual(answer['catalog']['web_search']['daily_cap'], 50)
        self.assertTrue(answer['catalog']['web_search']['enabled'])
        unchanged = web_search.entry(self.company.pk).updated_at
        tested = self.client.post(reverse('web-search-key-test'), {'enabled': 'on', 'provider': 'brave'}, **json_headers).json()
        self.assertTrue(tested['result']['ok'])
        # The result in plain words, with today's use against the daily limit.
        self.assertRegex(tested['result']['text'], r'^Brave Search: The provider accepted the key in \d+\.\d s, but the test '
                         r'search found no result\. Today: \d+ of 50 searches used, \d+ left\. Nothing was changed\.$')
        from .web_search_views import key_test_text
        search = {'results': 1, 'title': 'T', 'url': 'https://example.org/', 'ms': 812}
        self.assertEqual(key_test_text({'outcome': 'read', 'search': search, 'used': 3, 'cap': 50,
                                        'extract': {'outcome': 'read', 'title': 'Example', 'ms': 1250}}),
                         ('Search worked in 0.8 s. First result: https://example.org/ . Reading the page “Example” worked '
                          'in 1.2 s. Today: 3 of 50 searches used, 47 left. Nothing was changed.', True))
        self.assertEqual(key_test_text({'outcome': 'read', 'search': search, 'used': 50, 'cap': 50,
                                        'extract': {'outcome': 'throttled', 'title': '', 'ms': 0}})[1], False)
        self.assertEqual(web_search.entry(self.company.pk).updated_at, unchanged)
        count = len(self.key_transport.calls)
        refused = self.client.post(reverse('web-search-key'), {'api_key': KEY + 'off', 'daily_cap': 50}, **json_headers).json()
        self.assertFalse(refused['result']['ok'])
        self.assertEqual(len(self.key_transport.calls), count)
        answer = self.client.post(reverse('web-search-key-remove'), {}, **json_headers).json()
        self.assertTrue(answer['result']['ok'])
        self.assertFalse(answer['catalog']['web_search']['has_key'])
        self.assertFalse(answer['catalog']['web_search']['enabled'])

    def test_page_actions_are_hidden_from_members_and_when_unavailable(self):
        self.sign_in(self.member)
        self.assertEqual(self.client.post(reverse('web-search-key'), {'api_key': KEY, 'enabled': 'on', 'audience': 'everyone', 'daily_cap': '500'}).status_code, 404)
        self.sign_in(self.admin)
        with override_settings(WEB_SEARCH_ENABLED=False):
            self.assertEqual(self.client.post(reverse('web-search-key'), {'api_key': KEY, 'enabled': 'on', 'audience': 'everyone', 'daily_cap': '500'}).status_code, 404)
            from .connector_catalog_view import web_search_snapshot
            self.assertIsNone(web_search_snapshot(self.admin))
        self.assertEqual(self.custody.calls, [])

    def test_each_change_names_the_administrator_who_made_it(self):
        first, _ = web_search.register_key(self.admin, KEY)
        web_search.register_key(self.security, KEY + 'x')
        first.refresh_from_db()
        # The retire names the administrator who replaced the key, not who added it.
        self.assertEqual((first.registered_by_id, first.retired_by_id, first.key_version, first.state),
                         (self.admin.pk, self.security.pk, 1, 'retired'))
        row = web_search.save_settings(self.admin, enabled=True, audience=[str(self.team.pk)], daily_cap=20)
        self.assertEqual((row.updated_by_id, row.enabled, len(row.audience), row.daily_cap), (self.admin.pk, True, 1, 20))

    def test_tavily_and_searxng_leave_the_brave_key_current(self):
        controls(self.company, self.security, web_search=True)
        brave, _retired = web_search.register_key(self.admin, KEY)
        web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=500)
        tavily, _retired = web_search.register_key(self.admin, 'tvly-test-key-0123456789', provider='tavily')
        with self.assertRaises(ValidationError):
            web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=500, provider='keenable')
        row = web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=40, provider='tavily')
        self.assertEqual(row.provider, 'tavily')
        offer = self.answer()
        self.assertEqual((offer['provider'], offer['handle'], offer['daily_cap']), ('tavily', str(tavily.handle), 40))
        self.assertEqual(web_search.current_key(self.company.pk, 'brave').pk, brave.pk)
        self.assertIsNone(web_search.current_key(self.other.pk, 'tavily'))
        state = web_search.page_state(self.admin)
        self.assertEqual(state['notice'], 'Web search sends each query to Tavily. ' + text('search.kept'))
        self.assertIn('app.tavily.com', state['help'])
        self.assertEqual([item['name'] for item in state['providers']], ['brave', 'tavily', 'exa', 'perplexity', 'parallel', 'dezk'])
        self.assertEqual({item['name']: item['has_key'] for item in state['providers']},
                         {'brave': True, 'tavily': True, 'exa': False, 'perplexity': False, 'parallel': False, 'dezk': False})
        dezk_item = next(item for item in state['providers'] if item['name'] == 'dezk')
        self.assertIn('Dezk Managed AI', dezk_item['notice'])
        self.assertEqual((dezk_item['managed_key'], dezk_item['manage_tab']), (False, 'models'))
        self.assertIn('console.dezk.ai/managed-ai/portal/', dezk_item['help'])
        with override_settings(DEZK_MANAGED_AI_GATEWAY_URL='https://gateway.example.test'):
            own_help = next(item for item in web_search.page_state(self.admin)['providers'] if item['name'] == 'dezk')['help']
        self.assertIn('ask the operator of your gateway', own_help)
        self.assertNotIn('console.dezk.ai', own_help)
        dezk_key, _ = web_search.register_key(self.admin, 'dezk_gw_0000000000000000', provider='dezk')
        dezk_row = web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=40, provider='dezk')
        self.assertEqual(dezk_row.provider, 'dezk')
        for gateway, step in (('', 'Reconnect with console.dezk.ai'),
                              ('https://gateway.example.test', 'paste a key that the operator of your gateway')):
            with patch.object(self.key_service.transports['dezk'], 'fail', 'credential-expired'), \
                    override_settings(DEZK_MANAGED_AI_GATEWAY_URL=gateway), \
                    self.assertRaisesRegex(ValidationError, 'Use for Web search.*' + step):
                web_search.test_saved_key(self.admin, enabled=True, provider='dezk')
        self.assertEqual(self.answer()['handle'], str(dezk_key.handle))
        web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=40, provider='tavily')
        # The Exa and Parallel notices say what each provider's terms allow.
        exa = next(item for item in state['providers'] if item['name'] == 'exa')
        self.assertIn("Exa's terms let it use the queries", exa['notice'])
        self.assertIn('dashboard.exa.ai', exa['help'])
        parallel = next(item for item in state['providers'] if item['name'] == 'parallel')
        self.assertIn("Parallel's terms let it use the queries and the results to train", parallel['notice'])
        self.assertIn('If your agents read such data, choose another provider.', parallel['notice'])
        with self.assertRaisesRegex(ValidationError, 'Add an API key'):
            web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=40, provider='exa')
        before = web_search.entry(self.company.pk).updated_at
        self.assertEqual(web_search.test_saved_key(self.admin, provider='brave', enabled=True)['outcome'], 'empty')
        self.assertEqual(web_search.entry(self.company.pk).provider, 'tavily')
        self.assertEqual(web_search.entry(self.company.pk).updated_at, before)
        self.assertIn('keenable', [item['name'] for item in state['unavailable']])
        self.assertIn('openai-native', [item['name'] for item in state['unavailable']])
        self.assertTrue(web_search.remove_key(self.admin, provider='tavily'))
        self.assertIsNone(web_search.current_key(self.company.pk, 'tavily'))
        self.assertEqual(web_search.current_key(self.company.pk, 'brave').state, WebSearchKey.State.ACTIVE)
        self.assertFalse(web_search.entry(self.company.pk).enabled)
        self.assertEqual(web_search.entry(self.company.pk).provider, 'tavily')
        # SearXNG only where the install has an instance, with no key; Brave's key stays current.
        self.assertIn('searxng', [item['name'] for item in state['unavailable']])
        with self.assertRaisesRegex(ValidationError, 'available web search provider'):
            web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=40, provider='searxng')
        with override_settings(WEB_SEARCH_SEARXNG_ORIGIN='https://search.internal'):
            state = web_search.page_state(self.admin)
            self.assertEqual([(item['name'], item['keyless']) for item in state['providers']],
                             [('brave', False), ('tavily', False), ('exa', False), ('perplexity', False),
                              ('parallel', False), ('dezk', False), ('searxng', True)])
            self.assertNotIn('searxng', [item['name'] for item in state['unavailable']])
            with self.assertRaisesRegex(ValidationError, 'needs no key'):
                web_search.register_key(self.admin, 'searx-key-0123456789', provider='searxng')
            row = web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=40,
                                           provider='searxng')
            self.assertEqual((row.provider, row.enabled), ('searxng', True))
            self.assertEqual({name: self.test_requests[-1][name] for name in ('provider', 'handle', 'key_id', 'key_version')},
                             {'provider': 'searxng', 'handle': None, 'key_id': None, 'key_version': None})
            self.assertEqual(self.answer(), {'provider': 'searxng', 'handle': None, 'key_version': None,
                                             'key_id': None, 'daily_cap': 40})
            self.assertIn("this install's SearXNG instance", web_search.page_state(self.admin)['notice'])
            self.assertEqual(web_search.test_saved_key(self.admin, enabled=True)['outcome'], 'empty')
            self.assertFalse(WebSearchKey.objects.filter(provider='searxng').exists())
        self.assertIsNone(self.answer())
        row = web_search.save_settings(self.admin, enabled=True, audience='everyone', daily_cap=40, provider='brave')
        self.assertEqual(self.answer()['handle'], str(brave.handle))


    def test_validation_failure_and_later_off_preserve_the_working_key(self):
        original, _ = web_search.register_key(self.admin, KEY, only_first=True)
        before = web_search.entry(self.company.pk).updated_at
        with self.assertRaisesMessage(ValidationError, 'already has a web search setting'):
            web_search.register_key(self.admin, KEY + 'automatic', only_first=True)
        self.assertEqual(list(WebSearchKey.objects.values_list('pk', flat=True)), [original.pk])
        for outcome in ('credential-expired', 'throttled', 'provider-failed'):
            with self.subTest(outcome=outcome):
                self.key_transport.fail = outcome
                with self.assertRaises(ValidationError):
                    web_search.register_key(self.admin, KEY + outcome, daily_cap=20)
                self.assertEqual(web_search.current_key(self.company.pk).pk, original.pk)
                self.assertEqual(web_search.entry(self.company.pk).updated_at, before)
        self.key_transport.fail = None
        self.key_transport.unknown = True
        with self.assertRaises(ValidationError):
            web_search.register_key(self.admin, KEY + 'unknown')
        self.assertEqual(web_search.current_key(self.company.pk).pk, original.pk)
        self.key_transport.unknown = False
        def later_off(query, limit, key):
            web_search.save_settings(self.admin, enabled=False, audience='everyone', daily_cap=500)
            return []
        with patch.object(self.key_transport, 'search', later_off), self.assertRaises(ValidationError):
            web_search.register_key(self.admin, KEY + 'stale')
        self.assertFalse(web_search.entry(self.company.pk).enabled)
        self.assertEqual(web_search.current_key(self.company.pk).pk, original.pk)
        self.assertFalse(WebSearchKey.objects.filter(state=WebSearchKey.State.RETIRING, retired_by__isnull=True).exists())

    def test_test_saved_key_obeys_identity_policy_and_never_changes_settings(self):
        key, _ = web_search.register_key(self.admin, KEY)
        row = web_search.save_settings(self.admin, enabled=False, audience=[str(self.team.pk)], daily_cap=17)
        before = (row.enabled, row.provider, row.audience, row.daily_cap, row.updated_at)
        calls = len(self.key_transport.calls)
        self.assertEqual(web_search.test_saved_key(self.admin, enabled=True)['outcome'], 'empty')
        self.assertEqual(len(self.key_transport.calls), calls + 1)
        row.refresh_from_db()
        self.assertEqual((row.enabled, row.provider, row.audience, row.daily_cap, row.updated_at), before)
        request = self.test_requests[-1]
        self.assertIsNone(web_search.key_test_entry({**request, 'member': str(self.foreign.pk),
            'owner': {'tenant': str(self.company.pk), 'subject': str(self.foreign.pk)}}))
        with self.assertRaises(ProviderDenied):
            web_search.key_test_entry({**request, 'owner': {**request['owner'], 'subject': str(self.member.pk)}})
        with self.assertRaises(ValidationError):
            web_search.test_saved_key(self.admin, enabled=False)
        controls(self.company, self.security, web_search=False)
        with self.assertRaises(ValidationError):
            web_search.test_saved_key(self.admin, enabled=True)
        self.assertEqual(len(self.key_transport.calls), calls + 1)
        controls(self.company, self.security, web_search=True)
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=self.security, revision=2, mode='none')
        with self.assertRaises(ValidationError):
            web_search.test_saved_key(self.admin, enabled=True)
        Membership.objects.filter(pk=self.admin.pk).update(status=Membership.Status.SUSPENDED)
        with self.assertRaises(ValidationError):
            web_search.test_saved_key(self.admin, enabled=True)

    def test_a_newer_candidate_or_removal_prevents_an_older_save_from_activating(self):
        original, _ = web_search.register_key(self.admin, KEY)
        normal = self.key_transport.search
        winner = []
        def racing_save(query, limit, key):
            with patch.object(self.key_transport, 'search', normal):
                winner.append(web_search.register_key(self.security, KEY + 'newer')[0])
            return []
        with patch.object(self.key_transport, 'search', racing_save), self.assertRaises(ValidationError):
            web_search.register_key(self.admin, KEY + 'older')
        self.assertEqual(web_search.current_key(self.company.pk).pk, winner[0].pk)
        original.refresh_from_db()
        self.assertEqual(original.state, WebSearchKey.State.RETIRED)
        def newer_refused(query, limit, key):
            with patch.object(self.key_transport, 'search', normal), \
                    patch.object(self.key_transport, 'fail', 'credential-expired'), self.assertRaises(ValidationError):
                web_search.register_key(self.security, KEY + 'newer-refused')
            return []
        with patch.object(self.key_transport, 'search', newer_refused), self.assertRaises(ValidationError):
            web_search.register_key(self.admin, KEY + 'superseded-even-by-refusal')
        self.assertEqual(web_search.current_key(self.company.pk).pk, winner[0].pk)
        def removal(query, limit, key):
            web_search.remove_key(self.security)
            return []
        with patch.object(self.key_transport, 'search', removal), self.assertRaises(ValidationError):
            web_search.register_key(self.admin, KEY + 'removed')
        self.assertIsNone(web_search.current_key(self.company.pk))
        self.assertFalse(web_search.entry(self.company.pk).enabled)
        retained, _ = web_search.register_key(self.admin, KEY + 'before-role-loss')
        def lose_role(query, limit, key):
            assign_roles(self.admin, Membership.Role.MEMBER)
            return []
        with patch.object(self.key_transport, 'search', lose_role), self.assertRaises(ValidationError):
            web_search.register_key(self.admin, KEY + 'after-role-loss')
        self.assertEqual(web_search.current_key(self.company.pk).pk, retained.pk)
