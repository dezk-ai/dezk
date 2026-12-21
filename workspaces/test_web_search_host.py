"""The web search provider in the connector host (ADR 0080), with real sockets and doubles."""
import base64
import os
import socket
from pathlib import Path
import tempfile
import threading
import time
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

from . import connector_host
from .connector_host import ConnectorAuthority, build_service, provider_table, serve_connector_table
from .service_rpc import rpc, serve
from testing.audit_sink_test_support import MemoryAudit
from testing.edition_test_support import as_open_edition
from testing.postgresql_test_support import POSTGRESQL
from .firecracker import ProviderDenied
from testing.provider_schema_test_support import WebSearchCapFixture
from .test_connector_host import background
from testing.web_search_test_support import FakeSearchTransport

KEY = b'brave-host-key'


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class WebSearchHostTests(WebSearchCapFixture, TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.uid = os.geteuid()
        self.bookkeeping = self.connector_bookkeeping()
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.run = str(uuid4())
        self.entry = {'provider': 'brave', 'handle': str(uuid4()), 'key_version': 1, 'key_id': str(uuid4()),
                      'daily_cap': 5}
        self.custody_requests = []
        audit = self.auxiliary(lambda: MemoryAudit(self.uid), 'audit')
        custody = self.auxiliary(lambda: self, 'search-custody')
        authority = self.auxiliary(lambda: ConnectorAuthority(
            lambda owner, dispatch, capability: owner == self.owner and dispatch == self.run,
            lambda owner, request, grant: False, allowed_uid=self.uid), 'authority')
        self.transport = FakeSearchTransport([{'url': 'https://example.org/', 'title': 'Example',
                                               'description': 'An example.'}])
        self.config = {'provider': 'web-search', 'socket': str(self.root / 'web-search.sock'),
                       'audit': audit, 'custody': custody, 'authority': authority,
                       'quota': {'database': str(self.root / 'web-search-cap.db')},
                       'call_log': str(self.root / 'web-search-calls.db'),
                       'allowed_uid': self.uid,
                       'endpoints': {'registry': str(self.root / 'registry.sock'), 'registry_uid': self.uid}}
        self.google = {'provider': 'google', 'socket': str(self.root / 'google.sock'), 'audit': audit,
                       'custody': str(self.root / 'delegated.sock'), 'authority': authority,
                       'quota': {'database': str(self.root / 'google-quota.db'), 'limits': {'google': 10}},
                       'allowed_uid': self.uid}
        self.stop = threading.Event()
        self.errors = []
        self.host = None
        self.addCleanup(self.shutdown)

    def auxiliary(self, factory, name):
        path = str(self.root / f'{name}.sock')
        holder = background(factory, path)
        self.addCleanup(holder['server'].server_close)
        self.addCleanup(holder['server'].shutdown)
        return path

    def handle(self, request, uid):
        self.custody_requests.append(request)
        admitted = request.get('reason') == 'web.search.test' and request.get('member') == self.owner['subject']
        if uid != self.uid or request.get('handle') != self.entry['handle'] or not admitted:
            raise ProviderDenied('Synthetic key denied.')
        return base64.b64encode(KEY).decode()

    def build(self, config, **options):
        core = build_service(config, transport={'brave': self.transport}, **options)
        if config.get('test_uid') is not None:
            core.test_entry = lambda request: self.entry if request['member'] == self.owner['subject'] else None
        return core

    def start(self, build=None):
        # A Unix socket pathname exists from bind, and a connect refuses until listen. The socketserver server
        # listens before serve returns, so the fixture releases the caller only then.
        listening = threading.Event()

        def serve_and_signal(*args):
            server = serve(*args)
            self.server = server
            listening.set()
            return server
        patch = mock.patch.object(connector_host, 'serve', serve_and_signal)
        patch.start()
        self.addCleanup(patch.stop)

        def run():
            try:
                serve_connector_table({'web-search': self.config}, stop=self.stop, build=build or self.build,
                                      web_search_factory=self.bookkeeping)
            except Exception as exc:
                self.errors.append(exc)
        self.host = threading.Thread(target=run, daemon=True)
        self.host.start()
        deadline = time.monotonic() + 5
        while not listening.wait(.01):
            if self.errors or time.monotonic() >= deadline:
                self.fail(f'Web search host failed: {[type(error).__name__ for error in self.errors]}')

    def shutdown(self):
        self.stop.set()
        if self.host:
            self.host.join(5)
            self.assertEqual(self.errors, [])
            self.host = None

    def test_host_socket_refuses_an_unknown_operation(self):
        from .service_rpc import PooledServer
        self.start()
        self.assertIsInstance(self.server, PooledServer)
        # ADR 0259: the service takes the two web operations and nothing else.
        with self.assertRaises(ProviderDenied):
            rpc(self.config['socket'], {'action': 'call', 'owner': self.owner, 'dispatch': self.run,
                                        'operation': 'web.other', 'arguments': {'query': 'example'}}, wait=5)
        self.assertEqual((self.custody_requests, self.transport.calls), ([], []))

    def test_the_table_keeps_shared_privileges_and_a_separate_custody(self):
        # docs/editions.md: the open edition has no other connector service, so an open table that names one
        # refuses. The suite of an extension checks a table with its services.
        with as_open_edition(), self.assertRaisesRegex(ProviderDenied, 'Invalid connector provider table'):
            provider_table({'google': self.google, 'web-search': self.config})
        with self.assertRaises(ProviderDenied):
            provider_table({'web-search': {**self.config, 'writes': {}}})

    def test_configuration_is_closed(self):
        for change in ({'unexpected': True}, {'quota': {'database': 'x', 'limits': {}}}, {'endpoints': {'registry': 'x'}},
                       {'recovery': {}}, {'transport': {'origin': 'https://elsewhere.example'}}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                build_service({**self.config, **change}, bookkeeping_factory=self.bookkeeping)
        with self.assertRaisesRegex(ProviderDenied, 'bookkeeping database required'):
            build_service(self.config)
        self.config.update(test_uid=self.uid, allowed_uid=self.uid + 1)
        bound = socket.socket(socket.AF_UNIX)
        self.addCleanup(bound.close)

        def build(config, **options):
            # A socket that is bound and not listening holds the path for a moment: it must not release the caller.
            bound.bind(config['socket'])
            time.sleep(.1)
            return self.build(config, **options)
        self.start(build)
        request = {'action': 'test', 'request': str(uuid4()), 'mode': 'saved', 'daily_cap': None, 'read_page': False,
            'owner': {name: self.owner[name] for name in ('tenant', 'subject')},
            'member': self.owner['subject'], **{name: self.entry[name]
                for name in ('provider', 'handle', 'key_id', 'key_version')}}
        self.assertEqual(rpc(self.config['socket'], request, expected_uid=self.uid, wait=5)['outcome'], 'read')
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual(self.custody_requests[-1]['reason'], 'web.search.test')
