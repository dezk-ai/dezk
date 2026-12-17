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


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class ConnectorHostCallLogTests(ConnectorRecordsFixture, _ConnectorHostFixture, TestCase):

    def test_an_invalid_call_log_setting_is_refused_before_anything_opens(self):
        for bad in ({'call_log': ''}, {'call_log': 7}, {'call_log_export_uid': 7}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                build_service(self.config(**bad), bookkeeping_factory=self.bookkeeping)
        # docs/editions.md: the Google connector service comes from an extension; the open edition builds none.
        with as_open_edition(), self.assertRaisesRegex(ProviderDenied, 'Unsupported connector provider'):
            build_service(self.config(provider='google'), bookkeeping_factory=self.bookkeeping)
