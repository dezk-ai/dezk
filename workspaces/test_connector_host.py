"""The connector service behind its own socket, and the authority that answers for it.

These tests run the real `ConnectorAuthority` and the configuration checks of the real
`build_service`. Nothing here provisions a guest or contacts a provider.
"""
from pathlib import Path
import tempfile
import threading
from unittest import TestCase, skipUnless

from uuid import uuid4

from .connector_host import ConnectorAuthority, authority_callbacks, build_service
from testing.edition_test_support import as_open_edition
from testing.postgresql_test_support import POSTGRESQL
from testing.provider_schema_test_support import ConnectorRecordsFixture
from .service_rpc import serve
from .firecracker import ProviderDenied

def background(factory, path):
    """Serve a core built inside its own thread.

    Each host service is a single process in deployment, and the SQLite handles a
    service opens belong to the thread that opened them. Building the core inside
    the serving thread keeps this harness faithful to that; a core built in the test
    thread and served from another would use its database across threads, which the
    real arrangement never does.
    """
    ready, holder = threading.Event(), {}

    def run():
        try:
            holder['core'] = factory()
            holder['server'] = serve(path, holder['core'])
        except BaseException as error:  # Surface a construction failure to the test.
            holder['error'] = error
            ready.set()
            return
        ready.set()
        holder['server'].serve_forever(poll_interval=0.05)
    threading.Thread(target=run, daemon=True).start()
    if not ready.wait(10) or 'error' in holder:
        raise holder.get('error', ProviderDenied('Host service did not start.'))
    return holder


class _ConnectorHostFixture:
    """The configuration of a connector table entry under a private root; an extension's suite serves its sockets.
    ``PROVIDER`` is the provider of the entry (Q37 hook): an extension's suite names its own."""
    PROVIDER = 'mcp'

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.bookkeeping = self.connector_bookkeeping()
        self.audit_socket, self.custody_socket, self.authority_socket = (
            str(self.root / name) for name in ('audit.sock', 'custody.sock', 'authority.sock'))

    def uid(self):
        import os
        return os.geteuid()

    def config(self, **overrides):
        value = {'provider': self.PROVIDER, 'socket': str(self.root / 'connector.sock'),
                 'audit': self.audit_socket, 'custody': self.custody_socket,
                 'authority': self.authority_socket,
                 'quota': {'database': str(self.root / 'quota.db'), 'limits': {self.PROVIDER: 100}},
                 'allowed_uid': self.uid()}
        value.update(overrides)
        return value


class ConnectorAuthorityTests(TestCase):
    def setUp(self):
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.dispatch, self.request_id = str(uuid4()), str(uuid4())
        self.grant = {'handle': str(uuid4()), 'grant_version': 1}
        self.seen = []
        self.core = ConnectorAuthority(self.dispatch_active, lambda o, r, g: True, allowed_uid=100)

    def dispatch_active(self, owner, dispatch, capability):
        self.seen.append((owner, dispatch, capability))
        return capability == 'connector:read:drive.read'

    def dispatch_request(self, **overrides):
        return {'action': 'dispatch', 'owner': self.owner, 'dispatch': self.dispatch,
                'capability': 'connector:read:drive.read', **overrides}

    def test_a_dispatch_question_is_answered_only_for_a_connector_read_or_write(self):
        self.assertIs(self.core.handle(self.dispatch_request(), 100), True)
        self.assertEqual(self.seen[0][2], 'connector:read:drive.read')
        self.assertIs(self.core.handle(self.dispatch_request(capability='connector:read:gmail.read'), 100), False)
        # The amendment of ADR 0127: an MCP write asks with its own
        # capability, which the answering service may refuse.
        self.assertIs(self.core.handle(self.dispatch_request(capability='connector:write:docs.create'), 100), False)
        self.assertEqual(self.seen[-1][2], 'connector:write:docs.create')
        for capability in ('connector:x', 'shell', '', 5):
            with self.subTest(capability=capability), self.assertRaises(ProviderDenied):
                self.core.handle(self.dispatch_request(capability=capability), 100)

    def test_a_revocation_question_validates_its_grant(self):
        good = {'action': 'revoke', 'owner': self.owner, 'request': self.request_id, 'grant': self.grant}
        self.assertIs(self.core.handle(good, 100), True)
        for grant in ({'handle': 'x', 'grant_version': 1}, {'handle': self.grant['handle']},
                      {'handle': self.grant['handle'], 'grant_version': 0}, 'grant'):
            with self.subTest(grant=grant), self.assertRaises(ProviderDenied):
                self.core.handle({**good, 'grant': grant}, 100)

    def test_malformed_requests_and_foreign_callers_are_refused(self):
        with self.assertRaisesRegex(ProviderDenied, 'caller denied'):
            self.core.handle(self.dispatch_request(), 101)
        for request in ({'action': 'other'}, {}, 'dispatch', {'action': 'proxy-accounts', 'owner': self.owner, 'generation': 3},
                        {**self.dispatch_request(), 'extra': 1},
                        self.dispatch_request(owner={'tenant': self.owner['tenant']}),
                        self.dispatch_request(dispatch='not-a-uuid')):
            with self.subTest(request=str(request)[:40]), self.assertRaises(ProviderDenied):
                self.core.handle(request, 100)
        with self.assertRaises(ProviderDenied):
            ConnectorAuthority(None, lambda o, r, g: True)
        # An extension's choice field never takes the name of a field of the request (docs/editions.md).
        for name in ('action', 'owner', 'generation', 'grant', 'scope', 'dispatch', 'turn'):
            with self.subTest(choice=name), self.assertRaises(ProviderDenied):
                ConnectorAuthority(self.dispatch_active, lambda o, r, g: True, proxy_fields={name: bool})
        # Nor does a further field of the answer's grant take the name of one of its own fields.
        for name in ('handle', 'grant_version'):
            with self.subTest(grant_field=name), self.assertRaises(ProviderDenied):
                ConnectorAuthority(self.dispatch_active, lambda o, r, g: True, grant_fields={name: bool})
        with self.assertRaises(ProviderDenied):
            authority_callbacks('')
        # ADR 0230: the route proxy's question is closed, and a service built
        # without a proxy answer refuses it.
        grant = dict(self.grant)
        answers = [{'dispatch': self.dispatch, 'grant': grant, 'read_only': True},
                   {'dispatch': self.dispatch, 'grant': grant, 'read_only': False},
                   {'dispatch': self.dispatch, 'grant': grant}, None, {'dispatch': 'x', 'grant': grant},
                   {'dispatch': self.dispatch, 'grant': None}, {'dispatch': self.dispatch, 'grant': grant},
                   {'dispatch': self.dispatch, 'grant': None},
                   {'dispatch': self.dispatch, 'grant': {**self.grant, 'account': 'ann@example.com'}}]
        core = ConnectorAuthority(self.dispatch_active, lambda o, r, g: True, allowed_uid=100,
                                  proxy_authority=lambda owner, generation, grant, scope, **choice: answers.pop(0))
        proxy = {'action': 'proxy', 'owner': self.owner, 'generation': 3, 'grant': 'google', 'scope': 'gmail.readonly'}
        # ADR 0260: the flag crosses to the route proxy, and only as True.
        self.assertEqual(core.handle(proxy, 100), {'dispatch': self.dispatch, 'grant': grant, 'read_only': True})
        with self.assertRaisesRegex(ProviderDenied, 'Invalid connector authority'):
            core.handle(proxy, 100)
        self.assertEqual(core.handle(proxy, 100), {'dispatch': self.dispatch, 'grant': grant})
        self.assertIsNone(core.handle(proxy, 100))
        with self.assertRaisesRegex(ProviderDenied, 'Invalid connector authority'):
            core.handle(proxy, 100)
        # A null grant, for an MCP server with no credential, gets the dispatch alone, and only that.
        self.assertEqual(core.handle({**proxy, 'grant': None, 'scope': None}, 100),
                         {'dispatch': self.dispatch, 'grant': None})
        with self.assertRaisesRegex(ProviderDenied, 'Invalid connector authority'):
            core.handle({**proxy, 'grant': None, 'scope': None}, 100)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid connector authority'):
            core.handle(proxy, 100)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid connector authority'):
            core.handle(proxy, 100)  # A grant field that no extension gave.
        for change in ({'generation': 0}, {'generation': '3'}, {'grant': 'Google!'}, {'scope': 'a b'},
                       {'extra': 1}, {'owner': {'tenant': self.owner['tenant']}},
                       # A further field that no extension gave: the open edition has no connection choice.
                       {'account': 'work'}, {'grant_version': 2}, {'grant_version': True},
                       {'account': 'work', 'grant_version': 2},
                       # ADR 0263: a named dispatch comes with generation 0 and no other.
                       {'dispatch': self.dispatch}, {'generation': 0, 'dispatch': 'x'}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                core.handle({**proxy, **change}, 100)
        with self.assertRaises(ProviderDenied):
            self.core.handle(proxy, 100)
        with self.assertRaises(ProviderDenied):
            core.handle(proxy, 101)

        from unittest.mock import patch
        from .connector_host import _wrap_web_search_transports
        from .edition import EditionRefused
        base_transports = {'brave': object(), 'tavily': object()}
        with as_open_edition():
            self.assertIs(_wrap_web_search_transports(base_transports), base_transports)
        wrapped_marker = {'brave': object(), 'tavily': object()}
        extension_part = type('Part', (), {'wrap_web_search_transports': staticmethod(lambda table: wrapped_marker)})()
        with patch('workspaces.extensions.provided', return_value=extension_part):
            self.assertIs(_wrap_web_search_transports(base_transports), wrapped_marker)
        with patch('workspaces.extensions.provided', return_value=object()):
            with self.assertRaises(EditionRefused):
                _wrap_web_search_transports(base_transports)

        # Verify pooled RPC thread sizing, HostCalls concurrency bound, and HTTPSUpstream keep-alive pooling.
        import queue
        import socket
        import ssl
        import time
        from .connector_host import MCP_UI_HEADROOM_THREADS, WEB_SEARCH_SERVER_THREADS, _server_threads
        from .connector_host_mcp import HostCalls
        from .connector_proxy_service import HTTPSUpstream
        from .service_rpc import PooledServer
        self.assertEqual(_server_threads({'provider': 'web-search'}, 0), WEB_SEARCH_SERVER_THREADS)
        self.assertEqual(_server_threads({'provider': 'mcp'}, 0), 1 + MCP_UI_HEADROOM_THREADS)
        self.assertEqual(_server_threads({'provider': 'mcp'}, 6), 6 + MCP_UI_HEADROOM_THREADS)
        self.assertIsNone(_server_threads({'provider': 'other'}, 4))
        self.assertTrue(issubclass(PooledServer, object))

        with self.assertRaises(ProviderDenied):
            HostCalls(max_concurrent=0)
        with self.assertRaises(ProviderDenied):
            HostCalls(max_concurrent=True)
        limited = HostCalls(max_concurrent=1)
        limited.accepted = queue.Queue()
        entered, release = threading.Event(), threading.Event()
        def run_limited_worker():
            limited.accepted.get()(lambda *_a, **_kw: None)
        t_worker = threading.Thread(target=run_limited_worker, daemon=True)
        t_worker.start()
        holder = []
        def first_call():
            def work(_proxy):
                entered.set()
                release.wait(2)
                return 'ok'
            holder.append(limited.submit(self.owner, self.dispatch, work))
        t_first = threading.Thread(target=first_call, daemon=True)
        t_first.start()
        self.assertTrue(entered.wait(2))
        with patch.object(limited._slots, 'acquire', return_value=False):
            with self.assertRaises(ProviderDenied) as busy_err:
                limited.submit(self.owner, self.dispatch, lambda _proxy: 'nope')
            self.assertEqual(busy_err.exception.diagnostic['code'], 'service-unavailable')
        release.set()
        t_first.join(2)
        t_worker.join(2)
        self.assertEqual(holder, ['ok'])

        parallel = HostCalls(max_concurrent=2)
        parallel.accepted = queue.Queue()
        barrier = threading.Barrier(2)
        def run_parallel_worker():
            parallel.accepted.get()(lambda *_a, **_kw: None)
        w_threads = [threading.Thread(target=run_parallel_worker, daemon=True) for _ in range(2)]
        for wt in w_threads:
            wt.start()
        p_out = []
        def call_with_barrier():
            p_out.append(parallel.submit(self.owner, self.dispatch, lambda _proxy: (barrier.wait(2), 'done')[1]))
        c_threads = [threading.Thread(target=call_with_barrier, daemon=True) for _ in range(2)]
        for ct in c_threads:
            ct.start()
        for ct in c_threads + w_threads:
            ct.join(2)
        self.assertEqual(p_out, ['done', 'done'])

        now_box = [100.0]
        created, peers, will_close_next = [], [], [False]

        class KeepAliveConn:
            def __init__(self, host, port, *, context, timeout):
                client_sock, peer_sock = socket.socketpair()
                self.sock, self.peer, self.closed = client_sock, peer_sock, False
                peers.append(peer_sock)
                created.append(self)

            def request(self, method, target, body, headers):
                self.last_target = target

            def getresponse(self):
                wc = will_close_next[0]
                class Resp:
                    status = 200
                    will_close = wc
                    def __init__(self):
                        self.parts = [b'ok', b'']
                        self._closed = False
                    def getheaders(self):
                        return [('Content-Type', 'text/plain')]
                    def read1(self, _n):
                        chunk = self.parts.pop(0)
                        if not chunk:
                            self._closed = True
                        return chunk
                    def isclosed(self):
                        return self._closed
                return Resp()

            def close(self):
                if not self.closed:
                    self.closed = True
                    try:
                        self.sock.close()
                    except OSError:
                        pass

        pool = HTTPSUpstream('mcp.example.test', context=ssl.create_default_context(), timeout=5,
                             connection=KeepAliveConn, pool_size=2, idle_seconds=10.0, max_age_seconds=30.0,
                             clock=lambda: now_box[0])
        try:
            # Two sequential keep-alive exchanges reuse one connection.
            self.assertEqual(b''.join(pool.request('POST', '/1', (), b'{}', limit=64)[2]), b'ok')
            self.assertEqual(b''.join(pool.request('POST', '/2', (), b'{}', limit=64)[2]), b'ok')
            self.assertEqual((len(created), created[0].closed), (1, False))
            # will_close=True closes the connection instead of pooling it.
            will_close_next[0] = True
            self.assertEqual(b''.join(pool.request('POST', '/3', (), b'{}', limit=64)[2]), b'ok')
            self.assertTrue(created[0].closed)
            will_close_next[0] = False
            # Early chunks.close() before EOF closes the connection.
            chunks = pool.request('POST', '/4', (), b'{}', limit=64)[2]
            chunks.close()
            self.assertEqual(len(created), 2)
            self.assertTrue(created[1].closed)
            # idle_seconds expiry replaces pooled connection.
            self.assertEqual(b''.join(pool.request('POST', '/5', (), b'{}', limit=64)[2]), b'ok')
            now_box[0] += 11.0
            self.assertEqual(b''.join(pool.request('POST', '/6', (), b'{}', limit=64)[2]), b'ok')
            self.assertTrue(created[2].closed)
            self.assertEqual(len(created), 4)
            # max_age_seconds expiry prevents returning old connection to pool.
            conn_age_start = now_box[0]
            chunks_age = pool.request('POST', '/7', (), b'{}', limit=64)[2]
            now_box[0] = conn_age_start + 31.0
            self.assertEqual(b''.join(chunks_age), b'ok')
            self.assertTrue(created[3].closed)
            # Peer-closed socket is detected by select() and replaced.
            self.assertEqual(b''.join(pool.request('POST', '/8', (), b'{}', limit=64)[2]), b'ok')
            created[4].peer.close()
            self.assertEqual(b''.join(pool.request('POST', '/9', (), b'{}', limit=64)[2]), b'ok')
            self.assertTrue(created[4].closed)
            self.assertEqual(len(created), 6)
            # close() closes idle pooled connections.
            pool.close()
            self.assertTrue(created[5].closed)
        finally:
            pool.close()
            for p in peers:
                try:
                    p.close()
                except OSError:
                    pass


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class ConnectorHostCallLogTests(ConnectorRecordsFixture, _ConnectorHostFixture, TestCase):

    def test_an_invalid_call_log_setting_is_refused_before_anything_opens(self):
        for bad in ({'call_log': ''}, {'call_log': 7}, {'call_log_export_uid': 7}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                build_service(self.config(**bad), bookkeeping_factory=self.bookkeeping)
        # docs/editions.md: the Google connector service comes from an extension; the open edition builds none.
        with as_open_edition(), self.assertRaisesRegex(ProviderDenied, 'Unsupported connector provider'):
            build_service(self.config(provider='google'), bookkeeping_factory=self.bookkeeping)
