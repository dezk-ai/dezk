"""Brave, Tavily, Exa, Perplexity, Parallel and SearXNG transports against a local TLS fake; no live provider is called."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
import tempfile
import threading
from unittest import TestCase
from urllib.parse import parse_qs, urlsplit

from testing.mcp_server_test_support import local_pki
from .web_search_contract import SearchFailed, SearchOutcomeUnknown, bound_result
from .web_search_transport import (BraveTransport, DezkSearchTransport, ExaTransport, ParallelTransport,
                                   PerplexityTransport, SearXNGTransport, TavilyTransport)

KEY = b'brave-test-key-0123'
# The key each transport takes: SearXNG has none.
KEYS = {BraveTransport: KEY, TavilyTransport: b'tavily-test-key-01', ExaTransport: b'exa-test-key-0123',
        PerplexityTransport: b'pplx-test-key-0123', ParallelTransport: b'parallel-test-key-01',
        DezkSearchTransport: b'dezk_gw_test_key_01', SearXNGTransport: None}
# The fake listens on 127.0.0.1 and its certificate names that address, so the
# origin is the address itself and no host name lookup varies by runner.
LOOPBACK = ['127.0.0.1']


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        self.server.state['body'] = self.rfile.read(length)
        self.do_GET()

    def do_GET(self):
        state = self.server.state
        state['requests'].append({'path': self.path, 'headers': dict(self.headers),
                                  'body': state.get('body', b'')})
        state['body'] = b''
        mode = state['mode']
        if mode == 'hang':
            state['release'].wait(5)
            return
        status, body, headers = state['reply']
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class WebSearchTransportTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        certificate, key = local_pki(Path(cls.directory.name))
        cls.ca = str(certificate)
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        cls.server.daemon_threads = True
        cls.server.state = {'requests': [], 'mode': 'reply', 'reply': (200, {}, {}), 'release': threading.Event()}
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(certificate), str(key))
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        cls.thread.start()
        cls.origin = f'https://127.0.0.1:{cls.server.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.server.state['release'].set()
        cls.server.shutdown()
        cls.server.server_close()
        cls.directory.cleanup()

    def setUp(self):
        self.state = self.server.state
        self.state.update(requests=[], mode='reply', reply=(200, {}, {}))

    def transport(self, kind=BraveTransport, **changes):
        return kind({'origin': self.origin, 'ca': self.ca, 'pinned': LOOPBACK, 'timeout': 1, **changes})

    def each(self):
        """Every transport with its key, as one subTest each."""
        for kind, key in KEYS.items():
            with self.subTest(provider=kind.provider):
                self.state.update(requests=[], mode='reply', reply=(200, {}, {}))
                yield kind, key

    def test_brave_and_perplexity_searches_send_the_key_and_map_results(self):
        self.state['reply'] = (200, {'type': 'search', 'web': {'results': [
            {'url': 'https://example.org/a', 'title': '<b>A</b>', 'description': 'about a', 'age': '1d',
             'thumbnail': {'src': 'https://img.example/x'}},
            {'url': 'https://example.org/b', 'title': 'B', 'description': 'about b'}]},
            'ads': [{'url': 'https://ad.example'}]}, {})
        entries = self.transport().search('current release', 5, KEY)
        self.assertEqual(entries, [
            {'url': 'https://example.org/a', 'title': '<b>A</b>', 'description': 'about a'},
            {'url': 'https://example.org/b', 'title': 'B', 'description': 'about b'}])
        request = self.state['requests'][0]
        self.assertEqual(urlsplit(request['path']).path, '/res/v1/web/search')
        self.assertEqual(parse_qs(urlsplit(request['path']).query), {'q': ['current release'], 'count': ['5']})
        self.assertEqual(request['headers']['X-Subscription-Token'], KEY.decode())
        self.assertEqual(request['headers']['Accept'], 'application/json')
        result = bound_result('brave', entries, 5)
        self.assertEqual(result['data']['web'][0], {'title': 'A', 'url': 'https://example.org/a',
                                                    'description': 'about a', 'position': 1})
        # The pinned Hermes Perplexity body; `snippet` is the description; no page reads.
        self.state['reply'] = (200, {'id': 'r1', 'server_time': None, 'results': [
            {'title': 'A', 'url': 'https://example.org/a', 'snippet': 'about a', 'date': '2026-11-01',
             'last_updated': None}]}, {})
        perplexity = self.transport(PerplexityTransport)
        self.assertEqual(perplexity.search('current release', 4, b'pplx-test-key-0123'),
                         [{'url': 'https://example.org/a', 'title': 'A', 'description': 'about a'}])
        request = self.state['requests'][-1]
        self.assertEqual((request['path'], request['headers']['Authorization']), ('/search', 'Bearer pplx-test-key-0123'))
        self.assertEqual(json.loads(request['body']), {'query': 'current release', 'max_results': 4,
                                                       'search_context_size': 'low'})
        self.assertFalse(callable(getattr(perplexity, 'extract', None)))
        # Dezk Managed AI search posts to /v1/search with a dezk_gw_ Bearer token and maps data.web.
        self.state['reply'] = (200, {'outcome': 'read', 'data': {'web': [
            {'url': 'https://example.org/d', 'title': 'D', 'description': 'about d'}]}}, {})
        dezk = self.transport(DezkSearchTransport)
        self.assertEqual(dezk.search('current release', 3, b'dezk_gw_test_key_01'),
                         [{'url': 'https://example.org/d', 'title': 'D', 'description': 'about d'}])
        request = self.state['requests'][-1]
        self.assertEqual((request['path'], request['headers']['Authorization']),
                         ('/v1/search', 'Bearer dezk_gw_test_key_01'))
        self.assertEqual(json.loads(request['body']), {'query': 'current release', 'limit': 3})
        dezk.search('current release', 3, b'dezk_gw_test_key_01', headers={'X-Further': 'one'})
        request = self.state['requests'][-1]
        self.assertEqual((request['headers']['X-Further'], request['headers']['Authorization']),
                         ('one', 'Bearer dezk_gw_test_key_01'))
        with self.assertRaises(SearchFailed) as raised:
            dezk.search('current release', 3, b'sk-not-dezk-key')
        self.assertEqual(raised.exception.label, 'credential-expired')
        self.assertFalse(callable(getattr(dezk, 'extract', None)))

    def test_tavily_exa_and_parallel_send_the_key_and_map_searches_and_pages(self):
        before = dict(os.environ)
        self.state['reply'] = (200, {'query': 'current release', 'results': [
            {'url': 'https://example.org/a', 'title': '<b>A</b>', 'content': 'about a', 'score': 0.9,
             'raw_content': 'secret page'},
            {'url': 'https://example.org/b', 'title': 'B', 'content': 'about b'}],
            'answer': 'do not return this'}, {})
        entries = self.transport(TavilyTransport).search('current release', 5, b'tavily-test-key-01')
        self.assertEqual(os.environ, before)
        self.assertEqual(entries, [
            {'url': 'https://example.org/a', 'title': '<b>A</b>', 'description': 'about a'},
            {'url': 'https://example.org/b', 'title': 'B', 'description': 'about b'}])
        request = self.state['requests'][0]
        self.assertEqual(request['path'], '/search')
        self.assertEqual(json.loads(request['body']), {'query': 'current release', 'max_results': 5,
                                                       'include_raw_content': False, 'include_images': False})
        self.assertEqual(request['headers']['Authorization'], 'Bearer tavily-test-key-01')
        self.assertNotIn('X-Tavily-Access-Mode', request['headers'])
        result = bound_result('tavily', entries, 5)
        self.assertEqual(result['data']['web'][0]['description'], 'about a')
        self.assertNotIn('secret page', json.dumps(result))
        self.assertNotIn('do not return this', json.dumps(result))
        # ADR 0259: Tavily fetches the page, and its raw_content is the page text.
        self.state['reply'] = (200, {'results': [
            {'url': 'https://example.org/a', 'title': 'A', 'raw_content': 'whole page', 'images': ['unused']}],
            'failed_results': []}, {})
        self.assertEqual(self.transport(TavilyTransport).extract(['https://example.org/a'], b'tavily-test-key-01'),
                         [{'url': 'https://example.org/a', 'title': 'A', 'content': 'whole page'}])
        request = self.state['requests'][-1]
        self.assertEqual(request['path'], '/extract')
        self.assertEqual(json.loads(request['body']), {'urls': ['https://example.org/a'], 'include_images': False})
        self.assertEqual(request['headers']['Authorization'], 'Bearer tavily-test-key-01')
        # Exa over HTTP, as the pinned Hermes SDK calls: highlights become the description,
        # and its page text is the extract content. The key travels only in x-api-key.
        exa = self.transport(ExaTransport)
        self.state['reply'] = (200, {'requestId': 'r1', 'costDollars': {'total': 0.007}, 'results': [
            {'url': 'https://example.org/a', 'title': '<b>A</b>', 'highlights': ['first part.', 7, 'second part.'],
             'text': 'secret page', 'id': 'x'},
            {'url': 'https://example.org/b', 'title': 'B', 'highlights': 'not a list'}]}, {})
        self.assertEqual(exa.search('current release', 3, b'exa-test-key-0123'), [
            {'url': 'https://example.org/a', 'title': '<b>A</b>', 'description': 'first part. second part.'},
            {'url': 'https://example.org/b', 'title': 'B', 'description': None}])
        request = self.state['requests'][-1]
        self.assertEqual((request['path'], request['headers']['x-api-key']), ('/search', 'exa-test-key-0123'))
        self.assertNotIn('Authorization', request['headers'])
        self.assertEqual(json.loads(request['body']), {'query': 'current release', 'numResults': 3, 'type': 'auto',
                                                       'contents': {'highlights': True}})
        self.state['reply'] = (200, {'results': [{'url': 'https://example.org/a', 'title': 'A', 'text': 'whole page'}],
                                     'statuses': [{'id': 'https://example.org/a', 'status': 'success'}]}, {})
        self.assertEqual(exa.extract(['https://example.org/a'], b'exa-test-key-0123'),
                         [{'url': 'https://example.org/a', 'title': 'A', 'content': 'whole page'}])
        request = self.state['requests'][-1]
        self.assertEqual(json.loads(request['body']), {'urls': ['https://example.org/a'], 'text': {'maxCharacters': 15000}})
        self.state['reply'] = (402, {'error': 'out of credits'}, {})
        with self.assertRaises(SearchFailed) as raised:
            exa.search('q', 1, b'exa-test-key-0123')
        self.assertEqual(raised.exception.label, 'credential-expired')
        # Parallel's documented v1 API; excerpts become the description, and extract
        # prefers full content and falls back to the excerpts.
        parallel = self.transport(ParallelTransport)
        self.state['reply'] = (200, {'search_id': 's1', 'results': [
            {'url': 'https://example.org/a', 'title': 'A', 'publish_date': None, 'excerpts': ['one.', 'two.']}],
            'usage': [{'name': 'sku_search', 'count': 1}]}, {})
        self.assertEqual(parallel.search('current release', 2, b'parallel-test-key-01'),
                         [{'url': 'https://example.org/a', 'title': 'A', 'description': 'one. two.'}])
        request = self.state['requests'][-1]
        self.assertEqual((request['path'], request['headers']['x-api-key']), ('/v1/search', 'parallel-test-key-01'))
        self.assertEqual(json.loads(request['body']), {'objective': 'current release', 'search_queries': ['current release'],
                                                       'mode': 'advanced', 'advanced_settings': {'max_results': 2}})
        self.state['reply'] = (200, {'extract_id': 'e1', 'results': [
            {'url': 'https://example.org/a', 'title': 'A', 'excerpts': [], 'full_content': 'whole page'},
            {'url': 'https://example.org/b', 'title': 'B', 'excerpts': ['part one', 'part two'], 'full_content': None}],
            'errors': [{'url': 'https://example.org/c', 'error_type': 'fetch', 'content': 'upstream text'}]}, {})
        self.assertEqual(parallel.extract(['https://example.org/a', 'https://example.org/b', 'https://example.org/c'],
                                          b'parallel-test-key-01'),
                         [{'url': 'https://example.org/a', 'title': 'A', 'content': 'whole page'},
                          {'url': 'https://example.org/b', 'title': 'B', 'content': 'part one\n\npart two'}])
        self.assertEqual(json.loads(self.state['requests'][-1]['body'])['advanced_settings'],
                         {'full_content': {'max_chars_per_result': 15000}})

    def test_a_searxng_search_sends_no_key_and_sorts_by_score(self):
        """The pinned Hermes request; the instance is on a configured private address."""
        before = dict(os.environ)
        self.state['reply'] = (200, {'query': 'current release', 'number_of_results': 3, 'results': [
            {'url': 'https://example.org/low', 'title': 'Low', 'content': 'low', 'score': 0.5, 'engine': 'x'},
            {'url': 'https://example.org/none', 'title': 'None', 'content': 'no score'},
            {'url': 'https://example.org/high', 'title': '<b>High</b>', 'content': 'high', 'score': 2,
             'img_src': 'https://img.example/x'},
            {'url': 'https://example.org/text', 'title': 'Text', 'content': 'text score', 'score': 'nan'},
            'not an entry'], 'infoboxes': [{'content': 'do not return this'}]}, {})
        entries = self.transport(SearXNGTransport).search('current release', 2, None)
        self.assertEqual(os.environ, before)
        self.assertEqual(entries, [
            {'url': 'https://example.org/high', 'title': '<b>High</b>', 'description': 'high'},
            {'url': 'https://example.org/low', 'title': 'Low', 'description': 'low'}])
        request = self.state['requests'][0]
        self.assertEqual(urlsplit(request['path']).path, '/search')
        self.assertEqual(parse_qs(urlsplit(request['path']).query),
                         {'q': ['current release'], 'format': ['json'], 'pageno': ['1']})
        self.assertFalse({'Authorization', 'X-Subscription-Token'} & set(request['headers']))
        result = bound_result('searxng', entries, 2)
        self.assertEqual([item['title'] for item in result['data']['web']], ['High', 'Low'])
        self.assertNotIn('do not return this', json.dumps(result))
        self.assertFalse(callable(getattr(SearXNGTransport, 'extract', None)))
        with self.assertRaises(SearchFailed) as raised:
            self.transport(SearXNGTransport).search('q', 5, KEY)
        self.assertEqual(raised.exception.label, 'denied')
        self.assertEqual(len(self.state['requests']), 1)

    def test_no_results_are_empty(self):
        replies = {BraveTransport: {'type': 'search'}, TavilyTransport: {'query': 'q'},
                   ExaTransport: {'requestId': 'r', 'results': []}, PerplexityTransport: {'id': 'r', 'results': []},
                   ParallelTransport: {'search_id': 's', 'results': []},
                   DezkSearchTransport: {'data': {'web': []}},
                   SearXNGTransport: {'query': 'q', 'results': []}}
        for kind, key in self.each():
            self.state['reply'] = (200, replies[kind], {})
            self.assertEqual(self.transport(kind).search('q', 5, key), [])
        self.state['reply'] = (200, {'query': 'q'}, {})
        self.assertEqual(self.transport(SearXNGTransport).search('q', 5, None), [])

    def test_a_redirect_is_never_followed(self):
        for kind, key in self.each():
            self.state['reply'] = (301, b'', {'Location': self.origin + '/other'})
            with self.assertRaises(SearchFailed):
                self.transport(kind).search('q', 5, key)
            self.assertEqual(len(self.state['requests']), 1)

    def test_unusable_bodies_are_provider_failed(self):
        shapes = {BraveTransport: {'web': {'results': 'x'}}, TavilyTransport: {'results': 'x'},
                  ExaTransport: {'results': 'x'}, PerplexityTransport: {'results': 'x'}, ParallelTransport: {'results': 'x'},
                  DezkSearchTransport: {'data': {'web': 'x'}},
                  SearXNGTransport: {'results': 'x'}}
        for kind, key in self.each():
            for body in (b'not json', b'[]', b'<html>SearXNG</html>', json.dumps(shapes[kind]).encode(),
                         b'{' + b' ' * (1024 * 1024 + 1) + b'}'):
                self.state['reply'] = (200, body, {})
                with self.subTest(body=body[:20]), self.assertRaises(SearchFailed) as raised:
                    self.transport(kind).search('q', 5, key)
                self.assertEqual(raised.exception.label, 'provider-failed')
        for status, label in ((403, 'credential-expired'), (429, 'throttled'), (500, 'provider-failed')):
            self.state['reply'] = (status, b'{"error": "instance text"}', {})
            with self.assertRaises(SearchFailed) as raised:
                self.transport(SearXNGTransport).search('q', 5, None)
            self.assertEqual(raised.exception.label, label)
            self.assertNotIn('instance text', str(raised.exception))

    def test_a_private_address_is_refused_without_a_pin(self):
        for kind in KEYS:
            with self.subTest(provider=kind.provider), self.assertRaises(ValueError):
                kind({'origin': self.origin, 'ca': self.ca})
        for kind, key in self.each():
            if kind is SearXNGTransport:
                continue
            transport = kind({'ca': self.ca})
            transport.host, transport.port = '127.0.0.1', self.server.server_address[1]
            with self.assertRaises(SearchFailed) as raised:
                transport.search('q', 5, key)
            self.assertEqual(raised.exception.label, 'provider-failed')
            self.assertEqual(self.state['requests'], [])
        # The shared range 100.64.0.0/10 is not global either; a public address passes.
        from unittest import mock
        from . import pinned_connection
        import socket
        for address, refused in (('100.64.0.1', True), ('10.0.0.1', True), ('169.254.169.254', True), ('8.8.8.8', False)):
            with mock.patch.object(pinned_connection, '_resolved', return_value=[(socket.AF_INET, address)]):
                if refused:
                    with self.assertRaises(pinned_connection.TransportFailed):
                        pinned_connection.destinations('search.example')
                else:
                    self.assertEqual(pinned_connection.destinations('search.example'), [(socket.AF_INET, address)])

    def test_an_untrusted_certificate_is_refused_before_sending(self):
        for kind, key in self.each():
            transport = kind({'origin': self.origin, 'pinned': LOOPBACK, 'timeout': 1})
            with self.assertRaises(SearchFailed) as raised:
                transport.search('q', 5, key)
            self.assertEqual(raised.exception.label, 'provider-failed')
            self.assertEqual(self.state['requests'], [])

    def test_a_lost_reply_is_unknown(self):
        for kind, key in self.each():
            self.state['mode'] = 'hang'
            self.state['release'].clear()
            transport = self.transport(kind)
            # Below the configurable 1 s, so the three waits fit the new-test budget.
            transport.timeout = 0.2
            try:
                with self.assertRaises(SearchOutcomeUnknown):
                    transport.search('q', 5, key)
            finally:
                self.state['release'].set()

    def test_bad_keys_and_arguments_never_reach_the_provider(self):
        for kind in (BraveTransport, TavilyTransport, ExaTransport, PerplexityTransport, ParallelTransport):
            for key in (b'', b'bad key', b'line\r\nbreak', 'text', b'x' * 513):
                with self.subTest(provider=kind.provider, key=key), self.assertRaises(SearchFailed) as raised:
                    self.transport(kind).search('q', 5, key)
                self.assertEqual(raised.exception.label, 'credential-expired')
        for kind, key in self.each():
            for query, limit in (('', 5), ('q', 0), ('q', 11), ('x' * 257, 5)):
                with self.assertRaises(SearchFailed):
                    self.transport(kind).search(query, limit, key)
            self.assertEqual(self.state['requests'], [])

    def test_configuration_is_closed(self):
        for kind in KEYS:
            for config in ({'origin': 'http://localhost', 'pinned': ['127.0.0.1']}, {'extra': 1},
                           {'timeout': 0}, {'pinned': 'x'}, {'origin': self.origin + '/path', 'pinned': ['127.0.0.1']}):
                with self.subTest(provider=kind.provider, config=config), self.assertRaises(ValueError):
                    kind(config)
        self.assertEqual(BraveTransport().host, 'api.search.brave.com')
        self.assertEqual(TavilyTransport().host, 'api.tavily.com')
        self.assertEqual(ExaTransport().host, 'api.exa.ai')
        self.assertEqual(PerplexityTransport().host, 'api.perplexity.ai')
        self.assertEqual(ParallelTransport().host, 'api.parallel.ai')
        # SearXNG has no fixed origin: the operator's entry names one with its addresses.
        for config in (None, {}, {'pinned': ['127.0.0.1']}, {'origin': self.origin}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                SearXNGTransport(config)

    def test_a_resolved_address_outside_the_pin_set_is_refused(self):
        from unittest import mock
        from . import pinned_connection
        import socket
        # A rebinding answer that adds an address the operator did not configure.
        resolved = [(socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')]
        for kind, key in self.each():
            with mock.patch.object(pinned_connection, '_resolved', return_value=resolved):
                with self.assertRaises(SearchFailed) as raised:
                    self.transport(kind).search('q', 5, key)
            self.assertEqual(raised.exception.label, 'provider-failed')
            self.assertEqual(self.state['requests'], [])
