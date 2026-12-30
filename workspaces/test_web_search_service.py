"""The web search service: proxy search URLs, the call log export and the key test (ADR 0080, ADR 0230 slice 6)."""
import base64
from unittest.mock import patch
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from uuid import uuid4

from testing.audit_sink_test_support import MemoryAudit
from testing.postgresql_test_support import POSTGRESQL
from .firecracker import ProviderDenied
from testing.web_search_test_support import FakeSearchTransport
from testing.provider_schema_test_support import WebSearchCapFixture
from .web_search_service import WebSearchService, entry_checked

WORKER, WEB = 100, 200
KEY = b'brave-company-key'


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class WebSearchServiceTests(WebSearchCapFixture, TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'private').mkdir(mode=0o700)
        self.audit_service = MemoryAudit(WORKER)
        self.owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        self.dispatch = str(uuid4())
        self.entry_value = {'provider': 'brave', 'handle': str(uuid4()), 'key_version': 2, 'key_id': str(uuid4()),
                            'daily_cap': 500}
        self.custody_calls = []
        self.authorized = True
        self.transport = FakeSearchTransport([
            {'url': f'https://example{n}.org/', 'title': f'<b>T{n}</b>', 'description': 'd', 'extra': 'x'}
            for n in range(12)])
        self.cap = self.web_search_cap()
        self.log = self.connector_call_log()
        self.service = self.make()

    def make(self, **changes):
        options = dict(audit=self.audit, custody=self.custody, authorize=lambda *_: self.authorized,
                       entry=lambda *_: self.entry_value, cap=self.cap, transports={'brave': self.transport},
                       call_log=self.log, export_uid=WEB, allowed_uid=WORKER)
        options.update(changes)
        return WebSearchService(**options)

    def audit(self, request):
        return self.audit_service.handle(request, WORKER)

    def custody(self, request):
        self.custody_calls.append(request)
        return base64.b64encode(KEY).decode()

    def events(self):
        return [(json.loads(row['metadata']), row['outcome']) for row in
                self.audit_service.records.event_page(0, 5000)]

    def rows(self):
        return self.log.calls(self.owner['tenant'])

    def test_only_the_worker_calls_and_only_the_web_identity_lists(self):
        # ADR 0259: the worker's web call reserves audit, resolves the key once and logs one row.
        call = {'action': 'call', 'owner': self.owner, 'dispatch': self.dispatch, 'operation': 'web.search',
                'arguments': {'query': 'q'}}
        with self.assertRaises(ProviderDenied):
            self.service.handle(call, WEB)
        self.assertEqual((self.events(), self.rows(), self.transport.calls), ([], [], []))
        result = self.service.handle(call, WORKER)
        self.assertEqual((result['outcome'], result['result']['data']['web'][0]['title']), ('read', 'T0'))
        self.assertEqual(self.events()[-1][1], 'read')
        self.assertEqual((self.custody_calls[-1]['reason'], self.cap.used(self.owner['tenant'])), ('web.search', 1))
        self.assertEqual(len(self.rows()), 1)
        # The further headers of a turn reach only a transport that takes them; another provider never gets them.
        further, sent = {'X-Further': 'one'}, []
        self.assertEqual(self.service.handle({**call, 'headers': further}, WORKER)['outcome'], 'read')
        taking = SimpleNamespace(takes_headers=True, search=lambda query, limit, key, headers=None: sent.append(headers) or [])
        with patch.object(self.service, 'transports', {'brave': taking}):
            self.service.handle({**call, 'headers': further}, WORKER)
            self.service.handle(call, WORKER)
            for bad in ({'Authorization': 'x'}, {'X-Api-Key': 'x'}, {'X-Further': 'a\r\nb'}, 'x',
                        {f'X-Further-{n}': 'x' for n in range(5)}):
                with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                    self.service.handle({**call, 'headers': bad}, WORKER)
        self.assertEqual(sent, [further, None])
        used = self.cap.used(self.owner['tenant'])
        self.authorized = False
        self.assertEqual(self.service.handle(call, WORKER), {'outcome': 'denied'})
        self.authorized = True
        self.assertEqual((self.events()[-1][1], self.cap.used(self.owner['tenant'])), ('denied', used))
        # `web_extract`: Brave has no extract, and Tavily gives the Hermes page shape with a cut text.
        pages = {'action': 'call', 'owner': self.owner, 'dispatch': self.dispatch, 'operation': 'web.extract',
                 'arguments': {'urls': ['https://example.org/a', 'https://example.org/b'], 'char_limit': 2000}}
        with patch.object(self.service, 'transports', {'brave': object()}):
            self.assertEqual(self.service.handle(pages, WORKER), {'outcome': 'denied'})
        self.transport.entries = [{'url': 'https://example.org/a', 'title': 'A', 'content': 'x' * 9000 + 'END'}]
        read = self.service.handle(pages, WORKER)
        first, second = read['result']['data']['results']
        self.assertTrue(read['result']['truncated'])
        self.assertTrue(first['content'].endswith('END'))
        self.assertLessEqual(len(first['content']), 2000)
        self.assertEqual((first['error'], second['content']), (None, ''))
        self.assertIn('not found', second['error'])
        self.assertEqual(self.events()[-1][0]['operation'], 'web.extract')
        before = len(self.rows())
        # ADR 0230 slice 6: the worker reads the result URLs of its run's route proxy searches.
        self.log.record(owner=self.owner, dispatch=self.dispatch, provider='brave', operation='GET /res/v1/web/search',
                        arguments={'results': ['https://example1.org/']}, outcome='read', audit_event=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.service.handle({'action': 'calls', 'tenant': self.owner['tenant'], 'subjects': None,
                                 'limit': 10, 'after': 0}, WORKER)
        page = self.service.handle({'action': 'calls', 'tenant': self.owner['tenant'], 'subjects': None,
                                    'limit': 10, 'after': 0}, WEB)
        self.assertEqual(len(page['records']), before + 1)
        # A SearXNG entry names no key, so custody is never asked; its failure calls no other provider.
        searxng = FakeSearchTransport([{'url': 'https://example.org/s', 'title': 'S', 'description': 'd'}],
                                      provider='searxng')
        service = self.make(transports={'brave': self.transport, 'searxng': searxng})
        self.entry_value = {'provider': 'searxng', 'handle': None, 'key_version': None, 'key_id': None,
                            'daily_cap': 500}
        custody, brave = len(self.custody_calls), len(self.transport.calls)
        result = service.handle(call, WORKER)
        self.assertEqual((result['outcome'], result['result']['provider']), ('read', 'searxng'))
        searxng.fail = 'provider-failed'
        self.assertEqual(service.handle(call, WORKER), {'outcome': 'provider-failed'})
        self.assertEqual((len(self.custody_calls), len(self.transport.calls), len(searxng.calls)), (custody, brave, 2))
        self.assertEqual(self.make().handle(call, WORKER), {'outcome': 'denied'})
        # A worker call refuses a malformed reservation before any effect, and an annotation or outcome that the audit
        # sink does not accept (audit_accepted) refuses the reply.
        custody, calls = len(self.custody_calls), len(self.transport.calls)
        for reply in (False, None, 'not-a-uuid'):
            with self.subTest(reply=reply), self.assertRaises(ProviderDenied):
                self.make(audit=lambda value, *, _reply=reply: _reply).handle(call, WORKER)
        self.assertEqual((len(self.custody_calls), len(self.transport.calls)), (custody, calls))
        for action in ('annotate', 'finish'):
            def audit(value, action=action):
                return False if value['action'] == action else self.audit(value)
            with self.subTest(action=action), self.assertRaises(ProviderDenied):
                self.make(audit=audit).handle(call, WORKER)
        # A refused throttled label is the refusal; the call gets no second label.
        self.entry_value = {'provider': 'brave', 'handle': str(uuid4()), 'key_version': 2, 'key_id': str(uuid4()),
                            'daily_cap': 1}
        labels = []
        def audit(value):
            if value['action'] == 'annotate':
                labels.append(value)
                return False
            return self.audit(value)
        with self.assertRaises(ProviderDenied):
            self.make(audit=audit).handle(call, WORKER)
        self.assertEqual(len(labels), 1)

    def test_entry_shape_is_closed(self):
        self.assertIsNone(entry_checked(None))
        for change in ({'provider': 'keenable'}, {'key_version': 0}, {'daily_cap': 0}, {'daily_cap': 10001},
                       {'handle': 'x'}, {'extra': 1}, {'provider': 'searxng'}, {'handle': None}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                entry_checked({**self.entry_value, **change})
        keyless = {'provider': 'searxng', 'handle': None, 'key_version': None, 'key_id': None, 'daily_cap': 5}
        self.assertEqual(entry_checked(keyless), keyless)
        for name in ('handle', 'key_id', 'key_version'):
            with self.subTest(keyless=name), self.assertRaises(ProviderDenied):
                entry_checked({**keyless, name: self.entry_value[name]})

    def test_key_diagnostics_are_one_bounded_request_with_exact_audit_and_quota(self):
        from .web_search_contract import KEY_TEST_QUERY, KEY_TEST_LIMIT
        request = {'action': 'test', 'request': str(uuid4()), 'mode': 'saved', 'daily_cap': None, 'read_page': False,
            'owner': {name: self.owner[name] for name in ('tenant', 'subject')},
            'member': self.owner['subject'], **{name: self.entry_value[name]
                for name in ('provider', 'handle', 'key_id', 'key_version')}}
        service = self.make(test_uid=WEB, test_entry=lambda value: self.entry_value)
        for label in ('read', 'empty', 'credential-expired', 'throttled', 'provider-failed', 'unknown'):
            with self.subTest(label=label):
                self.transport.entries = [{'url': 'https://example.org', 'title': 'SECRET BODY'}] if label == 'read' else []
                self.transport.fail = label if label in ('credential-expired', 'throttled', 'provider-failed') else None
                self.transport.unknown = label == 'unknown'
                before = self.cap.used(self.owner['tenant'])
                calls = len(self.transport.calls)
                result = service.handle(request, WEB)
                self.assertEqual(result['outcome'], label)
                if label in ('read', 'empty'):
                    # The admin sees the first result; the audit and the call log never do.
                    found = label == 'read'
                    self.assertEqual(result['search'] | {'ms': 0}, {'results': int(found), 'ms': 0,
                        'title': 'SECRET BODY' if found else '', 'url': 'https://example.org' if found else ''})
                    self.assertEqual((result['extract'], result['cap'], result['used']),
                                     (None, 500, self.cap.used(self.owner['tenant'])))
                else:
                    self.assertEqual(result, {'outcome': label})
                self.assertEqual(self.transport.calls[calls:], [(KEY_TEST_QUERY, KEY_TEST_LIMIT)])
                self.assertEqual(self.cap.used(self.owner['tenant']) - before, 0 if label == 'credential-expired' else 1)
                self.assertEqual(self.custody_calls[-1]['reason'], 'web.search.test')
                self.assertNotIn(KEY.decode(), str(result) + str(self.events()))
                self.assertNotIn('SECRET BODY', str(self.events()))
                self.assertEqual(self.events()[-1][1], 'read' if label in ('read', 'empty') else ('unknown' if label == 'unknown' else 'denied'))
        # Test saved key also reads the first result page once, and spends one more search.
        self.transport.fail = None
        self.transport.unknown = False
        self.transport.entries = [{'url': 'https://example.org', 'title': 'SECRET BODY', 'content': 'SECRET PAGE'}]
        before, calls = self.cap.used(self.owner['tenant']), len(self.transport.calls)
        result = service.handle({**request, 'read_page': True}, WEB)
        self.assertEqual(self.transport.calls[calls:], [(KEY_TEST_QUERY, KEY_TEST_LIMIT), (('https://example.org',),)])
        self.assertEqual(result['extract'] | {'ms': 0}, {'outcome': 'read', 'title': 'SECRET BODY', 'ms': 0})
        self.assertEqual((self.cap.used(self.owner['tenant']) - before, result['used']), (2, before + 2))
        self.assertLessEqual(service.record('extract-outcome', {'outcome': 'read'}).items(), self.events()[-1][0].items())
        self.assertNotIn('SECRET', str(self.events()))
        self.transport.fail = 'credential-expired'
        with patch.object(self.transport, 'search', return_value=self.transport.entries):
            before = self.cap.used(self.owner['tenant'])
            refused = service.handle({**request, 'read_page': True}, WEB)
        self.assertEqual((refused['extract']['outcome'], self.cap.used(self.owner['tenant']) - before),
                         ('credential-expired', 1))
        self.transport.fail = None
        request['daily_cap'] = 10
        with patch.object(self.transport, 'search', return_value={'unexpected': KEY.decode()}):
            self.assertEqual(service.handle(request, WEB), {'outcome': 'provider-failed'})
        self.assertEqual(self.events()[-1][0]['daily_cap'], 10)
        self.assertEqual(self.rows(), [])
        # Test the instance names no key and asks custody nothing (SearXNGTransport has no extract).
        keyless = {'provider': 'searxng', 'handle': None, 'key_version': None, 'key_id': None, 'daily_cap': 500}
        searxng = FakeSearchTransport([{'url': 'https://example.org/s', 'title': 'S'}], provider='searxng')
        service = self.make(transports={'searxng': searxng}, test_uid=WEB, test_entry=lambda value: keyless)
        custody = len(self.custody_calls)
        tested = service.handle({**request, **keyless, 'daily_cap': None, 'read_page': False}, WEB)
        self.assertEqual((tested['outcome'], tested['search']['url'], tested['extract']),
                         ('read', 'https://example.org/s', None))
        self.assertEqual((len(self.custody_calls), searxng.calls), (custody, [(KEY_TEST_QUERY, KEY_TEST_LIMIT)]))
        with self.assertRaises(ProviderDenied):
            service.handle({**request, **keyless, 'mode': 'candidate'}, WEB)

    def test_key_diagnostics_refuse_bad_identity_authority_and_lost_audit(self):
        request = {'action': 'test', 'request': str(uuid4()), 'mode': 'candidate', 'daily_cap': None, 'read_page': False,
            'owner': {name: self.owner[name] for name in ('tenant', 'subject')},
            'member': self.owner['subject'], **{name: self.entry_value[name]
                for name in ('provider', 'handle', 'key_id', 'key_version')}}
        service = self.make(test_uid=WEB, test_entry=lambda value: self.entry_value)
        for change in ({'provider': []}, {'provider': {}}, {'extra': True}, {'read_page': 1},
                *({'daily_cap': cap} for cap in (0, 10001, True, '10', [])),
                {'owner': {**request['owner'], 'subject': str(uuid4())}}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                service.handle({**request, **change}, WEB)
        with self.assertRaises(ProviderDenied):
            service.handle(request, WORKER)
        original_audit = service.audit
        for reply in (False, None, 'not-a-uuid'):
            service.audit = lambda value, *, _reply=reply: _reply
            with self.assertRaises(ProviderDenied):
                service.handle(request, WEB)
            self.assertEqual(self.custody_calls, [])
            self.assertEqual(self.transport.calls, [])
            self.assertEqual(self.cap.used(self.owner['tenant']), 0)
        service.audit = original_audit
        def refuse_audit(value):
            raise ProviderDenied('Audit capacity unavailable.')
        service.audit = refuse_audit
        with self.assertRaises(ProviderDenied):
            service.handle(request, WEB)
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.cap.used(self.owner['tenant']), 0)
        service.audit = original_audit
        responses = iter([self.entry_value, OSError('No authority connection.')])
        def authority(value):
            result = next(responses)
            if isinstance(result, Exception):
                raise result
            return result
        service.test_entry = authority
        self.assertEqual(service.handle(request, WEB), {'outcome': 'denied'})
        self.assertEqual(self.cap.used(self.owner['tenant']), 0)
        self.assertEqual(self.transport.calls, [])
        service.test_entry = lambda value: self.entry_value
        original = service.audit
        for action in ('annotate', 'finish'):
            for acknowledgement in ('lost', False, None):
                def audit(value, *, _action=action, _acknowledgement=acknowledgement):
                    if value['action'] == _action:
                        if _acknowledgement == 'lost':
                            raise ProviderDenied('Lost audit reply.')
                        return _acknowledgement
                    return original(value)
                service.audit = audit
                with self.assertRaises(ProviderDenied):
                    service.handle(request, WEB)
        self.assertEqual(len(self.transport.calls), 6)
