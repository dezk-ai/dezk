import json
import os
import re
from pathlib import Path
from unittest import TestCase, mock

from guest.hermes.bootstrap import PROHIBITED_TOOLSETS, clear_provider_environment, fixed_config

from testing.web_search_test_support import FakeSearchTransport

from .hermes_guidance import execution_guidance_text
from .web_search_contract import (DECLARATION, DEFAULT_LIMIT, MAX_LIMIT, PROVIDERS, RESULT_BYTES, TOOL_NAME,
                                  SearchArgumentsDenied, SearchFailed,
                                  SearchOutcomeUnknown, bound_result, classify, encoded, failure_result,
                                  validate_arguments, valid_url)

ROOT = Path(__file__).resolve().parent.parent


def entry(number, **fields):
    return {'url': f'https://example{number}.org/page', 'title': f'Title {number}',
            'description': f'About {number}', **fields}


class ArgumentTests(TestCase):
    def test_query_and_default_limit(self):
        self.assertEqual(validate_arguments({'query': '  current release  '}), ('current release', DEFAULT_LIMIT))
        self.assertEqual(validate_arguments({'query': 'x', 'limit': MAX_LIMIT}), ('x', MAX_LIMIT))
        # An optional field sent as null is the default.
        self.assertEqual(validate_arguments({'query': 'x', 'limit': None}), ('x', DEFAULT_LIMIT))

    def test_closed_object_and_bounds(self):
        for arguments in (None, [], {}, {'query': ''}, {'query': '   '}, {'query': 'x' * 257},
                          {'query': 'é' * 129}, {'query': 'a\x00b'}, {'query': 'a\u202eb'},
                          {'query': json.loads('"a\\ud800"')}, {'query': 'a\u2028b'}, {'query': 'a\u2029b'},
                          {'query': 'x', 'limit': 0}, {'query': 'x', 'limit': 11}, {'query': 'x', 'limit': True},
                          {'query': 'x', 'limit': '5'}, {'query': 'x', 'extra': 1}, {'query': 5}):
            with self.subTest(arguments=arguments), self.assertRaises(SearchArgumentsDenied):
                validate_arguments(arguments)

    def test_declaration_is_the_hermes_name_with_narrower_bounds(self):
        function = DECLARATION['function']
        self.assertEqual(function['name'], 'web_search')
        self.assertEqual(set(function['parameters']['properties']), {'query', 'limit'})
        self.assertIn(f'1 through {MAX_LIMIT}', function['parameters']['properties']['limit']['description'])
        self.assertEqual({key for spec in function['parameters']['properties'].values() for key in spec},
                         {'type', 'description'})
        self.assertFalse(function['parameters']['additionalProperties'])
        self.assertIn('untrusted', function['description'])
        # SearXNG runs on the host only; the guest keeps no instance address and no web toolset.
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {'SEARXNG_URL': 'https://search.internal'}, clear=True):
            clear_provider_environment()
            self.assertNotIn('SEARXNG_URL', os.environ)
        self.assertIn('web', PROHIBITED_TOOLSETS)
        config = fixed_config('http://127.0.0.1:1/v1', {'web': {'backend': 'searxng'}})
        self.assertEqual((config['web']['keyless_fallback'], config['web']['keyless_rescue']), (False, False))
        # The install's instance entry: one https origin and 1 to 16 addresses, or none.
        from .web_search_contract import searxng_instance
        origin, addresses = 'DEZK_INSTALL_SEARXNG_ORIGIN', 'DEZK_INSTALL_SEARXNG_ADDRESSES'
        self.assertIsNone(searxng_instance({addresses: '10.0.0.5'}))
        self.assertEqual(searxng_instance({origin: 'https://search.internal:8443', addresses: '10.0.0.5  fd00::1'}),
                         {'origin': 'https://search.internal:8443', 'pinned': ['10.0.0.5', 'fd00::1']})
        for value, pinned in (('http://search.internal', '10.0.0.5'), ('https://search.internal/x', '10.0.0.5'),
                              ('https://Search.internal', '10.0.0.5'), ('https://search.internal:0', '10.0.0.5'),
                              ('https://search.internal', ''), ('https://search.internal', 'host.internal'),
                              ('https://search.internal', '10.0.0.5 10.0.0.5'),
                              ('https://search.internal', ' '.join(f'10.0.0.{n}' for n in range(17)))):
            with self.subTest(origin=value, addresses=pinned), self.assertRaises(ValueError):
                searxng_instance({origin: value, addresses: pinned})


class ResultTests(TestCase):

    def test_limit_and_invalid_urls(self):
        bad = ['http://plain.org/', 'https:///nohost', 'https://user:pw@host.org/', 'javascript:alert(1)',
               'https://exa mple.org/', 'https://xn--e1afmkfd.xn--p1ai/ok', 'https://пример.рф/', 'ftp://x.org',
               'https://localhost/', 'https://host.org:99999/', 'https://h.org/' + 'a' * 2048, None, 5,
               'https://169.254.169.254/latest', 'https://10.0.0.1/', 'https://8.8.8.8/', 'https://[::1]/',
               'https://a.org:0/', 'https://1.2.3/', 'https://0x7f.1/',
               'https://0x7f.0x0.0x0.0x1/', 'https://2130706433/',
               'https://127.0.0.1./', 'https://017700000001./', 'https://0x7f.1./', 'https://localhost./',
               'https://169.254.169.254./', 'https://a.localhost/', 'https://a..org/']
        entries = [{'url': url, 'title': 't'} for url in bad] + [entry(n) for n in range(1, 12)]
        result = bound_result('brave', entries, 3)
        urls = [item['url'] for item in result['data']['web']]
        self.assertEqual(urls, ['https://xn--e1afmkfd.xn--p1ai/ok', 'https://example1.org/page',
                                'https://example2.org/page'])

    # Every bypass the reviews named, by kind; each URL is dropped from the result.
    REFUSED_URLS = {
        'scheme and shape': ['http://plain.org/', 'https:///nohost', 'javascript:alert(1)', 'ftp://x.org',
                             'https://exa mple.org/', 'https://h.org/' + 'a' * 2048, None, 5],
        'userinfo': ['https://user:pw@host.org/', 'https://user@host.org/', 'https://@host.org/'],
        'port': ['https://host.org:99999/', 'https://a.org:0/'],
        'unicode host': ['https://пример.рф/', 'https://exämple.org/'],
        'uppercase host': ['https://Example.org/'],
        'trailing dot': ['https://example.org./', 'https://127.0.0.1./', 'https://localhost./',
                         'https://169.254.169.254./', 'https://0x7f.1./'],
        'percent-encoding': ['https://%31%32%37.0.0.1/', 'https://127.0.0.1%2e/', 'https://127.0.0.1%2E%2E/',
                             'https://exa%6dple.org/'],
        'decimal': ['https://2130706433/', 'https://127.0.0.1/', 'https://8.8.8.8/', 'https://1.2.3/'],
        'octal': ['https://017700000001/', 'https://0177.0.0.1/', 'https://017700000001./'],
        'hex': ['https://0x7f.1/', 'https://0x7f.0x0.0x0.0x1/', 'https://0x7f000001/'],
        'ipv6': ['https://[::1]/', 'https://[::ffff:127.0.0.1]/', 'https://[fe80::1]/'],
        'metadata and private': ['https://169.254.169.254/latest', 'https://10.0.0.1/', 'https://192.168.1.1/'],
        'localhost and internal names': ['https://localhost/', 'https://a.localhost/', 'https://localhost.localdomain/',
                                         'https://printer.local/', 'https://db.internal/',
                                         'https://1.0.0.127.in-addr.arpa/', 'https://router.home.arpa/',
                                         'https://nas.lan/', 'https://router.home/', 'https://intranet.corp/',
                                         'https://x.mail/', 'https://a.intranet/', 'https://a.private/'],
        'labels': ['https://a..org/', 'https://-a.org/', 'https://a-.org/', 'https://a.o/', 'https://a.c0m/',
                   'https://' + 'a' * 64 + '.org/', 'https://org/', 'https://a_b.org/'],
    }
    ACCEPTED_URLS = ['https://example.org/notes', 'https://docs.python.org/3/library/ipaddress.html',
                     'https://en.wikipedia.org/wiki/Mercury_(planet)', 'https://xn--e1afmkfd.xn--p1ai/ok',
                     'https://a-b.co.uk:8443/path?q=1#top', 'https://123.example.com/', 'https://a.io/']


    def test_cleaning(self):
        dirty = entry(1, title='<b>Bold</b> &amp; <script>x</script>\u202edone\n\tnow',
                      description='a' * 600 + '<i>')
        item = bound_result('brave', [dirty], 1)['data']['web'][0]
        self.assertEqual(item['title'], 'Bold & done now')
        self.assertLessEqual(len(item['description'].encode()), 512)
        self.assertNotIn('<', item['description'])
        escaped = bound_result('brave', [entry(1, title='&lt;img src=x onerror=alert(1)&gt;hi')], 1)['data']['web'][0]
        self.assertEqual(escaped['title'], 'hi')
        script = bound_result('brave', [entry(1, title='&lt;script&gt;alert(1)&lt;/script&gt;Hi')], 1)['data']['web'][0]
        self.assertEqual(script['title'], 'Hi')
        # Accepted over-stripping: escaped text shaped like a tag is dropped.
        generic = bound_result('brave', [entry(1, title='Vec&lt;String&gt; in Rust')], 1)['data']['web'][0]
        self.assertEqual(generic['title'], 'Vec in Rust')


    def test_sixteen_kib_bound_drops_trailing_entries(self):
        long = [entry(n, url=f'https://example{n}.org/' + 'p' * 1900, description='d' * 512, title='t' * 256)
                for n in range(10)]
        result = bound_result('brave', long, 10)
        self.assertLessEqual(len(encoded(result).encode('utf-8')), RESULT_BYTES)
        self.assertTrue(result['truncated'])
        self.assertLess(len(result['data']['web']), 10)

    def test_empty_and_unknown_provider(self):
        self.assertEqual(bound_result('brave', [], 5)['outcome'], 'empty')
        for broken in ('not a list', ({'url': 'https://example.org/'},), {'error': 'x'}, None):
            with self.subTest(broken=broken), self.assertRaises(SearchFailed) as raised:
                bound_result('brave', broken, 5)
            self.assertEqual(classify(raised.exception), 'provider-failed')
        self.assertEqual(bound_result('tavily', [], 5)['outcome'], 'empty')
        with self.assertRaises(ValueError):
            bound_result('keenable', [], 5)
        with self.assertRaises(ValueError):
            bound_result('brave', [], 11)

    def test_failure_results_hold_no_provider_text(self):
        for outcome in ('denied', 'throttled', 'credential-expired', 'provider-failed', 'unknown', 'search-limit'):
            result = failure_result(outcome)
            self.assertEqual(set(result), {'success', 'outcome', 'untrusted', 'error'})
            self.assertIs(result['success'], False)
        for outcome in ('read', 'empty', 'provider said: no'):
            with self.assertRaises(ValueError):
                failure_result(outcome)


class TransportSeamTests(TestCase):
    def test_fake_transport_and_closed_failures(self):
        fake = FakeSearchTransport([entry(1)])
        self.assertEqual(fake.search('q', 5, b'key'), [entry(1)])
        self.assertEqual(fake.calls, [('q', 5)])
        with self.assertRaises(SearchFailed) as raised:
            FakeSearchTransport(fail='throttled').search('q', 5, b'key')
        self.assertEqual(classify(raised.exception), 'throttled')
        with self.assertRaises(SearchOutcomeUnknown) as lost:
            FakeSearchTransport(unknown=True).search('q', 5, b'key')
        self.assertEqual(classify(lost.exception), 'unknown')
        self.assertEqual(classify(RuntimeError('provider text')), 'provider-failed')
        with self.assertRaises(SearchFailed) as missing:
            FakeSearchTransport().search('q', 5, b'')
        self.assertEqual(missing.exception.label, 'credential-expired')
        with self.assertRaises(ValueError):
            SearchFailed('provider text')
        with self.assertRaises(ValueError):
            FakeSearchTransport(fail='bogus')
