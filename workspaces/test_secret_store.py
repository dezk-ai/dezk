"""The open secret store of docs/editions.md decision 4a: custody request checks over private files."""

import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from unittest import TestCase, skipUnless
from uuid import uuid4

from .anthropic_model import AnthropicCredentialResolver
from .firecracker import ProviderDenied
from .secret_store import OpenSecretRecords, OpenSecretStore, secret_store_config, start_secret_store
from .service_rpc import canonical, rpc, serve
from control_plane import dezk_env
from testing.edition_test_support import open_edition


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class OpenSecretStoreTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=dezk_env.get('DEZK_SHORT_TMP', '/tmp'))
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)

    def private(self, name):
        path = self.base / name
        path.mkdir(mode=0o700)
        return path

    def test_open_store_keeps_the_custody_checks_over_files_and_serves_an_unchanged_caller(self):
        self.check_delegated_tokens_in_process()
        self.check_model_key_over_its_socket()
        self.check_sign_in_seed_answers_only_a_step()
        self.check_key_classes_are_closed()

    def check_key_classes_are_closed(self):
        # docs/editions.md: the key protocol holds the open key classes, and an extension adds its own beside them.
        # A binding, a key service and a store of a class that the edition does not have refuse, and the key
        # source has only its three calls. The open edition has no extension, so it has only the open classes, and
        # each further call of its key source refuses as a denial.
        from .key_protocol import (FURTHER_CALL_BASES, FurtherKeyCalls, KEY_BINDING_PROFILES, KEY_CLASSES,
                                   PLUGIN_KEY_CLASSES, binding_checked)
        from .key_service import KeyServiceCore
        from .local_keys import LocalKeys
        open_classes = {'workspace-key', 'conversation-key', 'delegated-token', 'model-provider-key',
                        'search-provider-key', 'site-login'}
        added = set(PLUGIN_KEY_CLASSES)
        self.assertEqual((set(KEY_BINDING_PROFILES), added & open_classes), (open_classes | added, set()))
        self.assertLessEqual(open_classes, set(KEY_CLASSES))
        self.assertLessEqual(set(KEY_CLASSES), set(KEY_BINDING_PROFILES))
        self.assertEqual(({name for name in vars(LocalKeys) if not name.startswith('_')}, LocalKeys.__bases__),
                         ({'create', 'resolve', 'retire'}, (FurtherKeyCalls,)))
        # The refused further calls are the public calls of the extension's client bases; the open edition has none.
        further = [name for name in vars(FurtherKeyCalls) if not name.startswith('_')]
        self.assertEqual(set(further), {name for base in FURTHER_CALL_BASES for name, value in vars(base).items()
                                        if not name.startswith('_') and callable(value)})
        self.further_key_call_checks(added, open_classes, further)
        # The key classes that an extension adds (``added``), each with a binding of its own shape.
        self.extension_key_class_checks(added)
        # A key class that the edition does not have refuses in the key protocol, the key service and the store.
        # A binding of a class that the edition does not have refuses as that class, and a binding that has the shape
        # of another class refuses as that class too (no cross-class confusion).
        tenant, subject = str(uuid4()), str(uuid4())
        for checked_as, shape in (
                ('other-key', {'owner': {'tenant': tenant}, 'key_version': 1}),
                ('workspace-key', {'owner': {'tenant': tenant, 'subject': subject, 'workspace': str(uuid4())},
                                   'disk_generation': 1}),
                ('site-login', {'owner': {'tenant': tenant, 'subject': subject}, 'key_version': 1,
                                'item': str(uuid4()), 'field': 'seed'})):
            with self.subTest(checked_as=checked_as), \
                    self.assertRaisesRegex(ProviderDenied, r'^Unsupported key class\.$'):
                binding_checked({'class': 'other-key', **shape}, checked_as)
        with self.assertRaisesRegex(ProviderDenied, r'^Unsupported custody profile\.$'):
            KeyServiceCore(None, None, None, None, key_class='other-key', records=object())
        with self.assertRaises(TypeError):  # R3-W3: the diagnostic token reads are not an option of the core
            KeyServiceCore(None, None, None, None, key_class='delegated-token', records=object(), diagnostic_resolves=True)
        # R3-W3: a bare key service core reads a delegated token only for a dispatch and has no further action,
        # in each edition, before it asks its authority.
        from .secret_store import OpenKeyAudit, PlainValues
        self.assertEqual(dict(KeyServiceCore.FURTHER_ACTIONS), {})
        records, asked = OpenSecretRecords(self.private('core'), 'delegated-token'), []
        core = KeyServiceCore(str(records.root), OpenKeyAudit(records.identity), asked.append, PlainValues(),
                              allowed_uid=100, key_class='delegated-token', registrar_uid=200, records=records)
        # The core keeps no further state of its key store, so a store that holds one refuses before the service
        # starts.
        from contextlib import nullcontext
        further = type('FurtherRecords', (), {
            'transaction': lambda self, readonly=False: nullcontext(),
            'state': lambda self: {**records.state(), 'further_state': str(uuid4())}})()
        with self.assertRaisesRegex(ProviderDenied, r'^This key store is not offered in this edition\.$'):
            KeyServiceCore(str(records.root), OpenKeyAudit(records.identity), asked.append, PlainValues(),
                           allowed_uid=100, key_class='delegated-token', registrar_uid=200, records=further)
        token = {'handle': str(uuid4()), 'dispatch': str(uuid4()),
                 'binding': {'class': 'delegated-token', 'owner': {'tenant': str(uuid4()), 'subject': str(uuid4())},
                             'grant_version': 1, 'provider': 'docs'}}
        for request, text in (({'action': 'resolve', **token, 'intent': 'revoke'}, 'Unsupported delegated-token intent'),
                              ({'action': 'replace', **token, 'old_digest': 'ab' * 32, 'secret': 'c2VjcmV0'},
                               'Resolver denied')):
            with self.subTest(action=request['action']), self.assertRaisesRegex(ProviderDenied, rf'^{text}\.$'):
                core.handle(request, 100)
        self.assertEqual(asked, [])
        records.close()
        self.assertTrue(issubclass(LocalKeys, FurtherKeyCalls))
        with self.assertRaisesRegex(ProviderDenied, 'does not keep this key class'):
            OpenSecretRecords(self.private('other'), 'other-key')

    def check_sign_in_seed_answers_only_a_step(self):
        # The open `site-login` store keeps a sign-in authenticator seed and answers the page a time step.
        from .sign_in_seed_contract import SIGN_IN_REASON, totp
        asked = []
        store = OpenSecretStore(OpenSecretRecords(self.private('seeds'), 'site-login'),
                                lambda request: asked.append(request) or {}, resolver_uid=0, registrar_uid=200)
        self.addCleanup(store.close)
        seed, handle = os.urandom(20), str(uuid4())
        envelope = {'handle': handle, 'binding': {'class': 'site-login', 'key_version': 1, 'item': str(uuid4()), 'field': 'seed',
                                                  'owner': {name: str(uuid4()) for name in ('tenant', 'subject')}}}
        store.handle({'action': 'create', **envelope, 'secret': base64.b64encode(seed).decode()}, 200)
        code, _ = totp(seed, time.time())
        check = {'action': 'resolve', **envelope, 'reason': SIGN_IN_REASON, 'request': str(uuid4()), 'after': -1}
        self.assertIsNotNone(store.handle({**check, 'code': code}, 200)['step'])
        self.assertIsNone(store.handle({**check, 'code': str((int(code) + 1) % 10 ** 6).zfill(6)}, 200)['step'])
        self.assertNotIn(code, str(asked))
        with self.assertRaises(ProviderDenied):  # Only the page checks a code.
            store.handle({**check, 'code': code}, 0)
        # R5-W: the other secret fields of a site login and their reasons are of an extension. The open
        # edition refuses their bindings, their resolve requests and their authority requests.
        from .sign_in_seed_authority import SiteLoginCustodyAuthority
        # N16-M1: the caller gives the secret question; with none the authority refuses to start.
        for missing in (None, True):
            with self.assertRaisesRegex(ProviderDenied, r'^Invalid site login custody authority callback\.$'):
                SiteLoginCustodyAuthority(0, authorized=missing)
        authority = SiteLoginCustodyAuthority(0, authorized=lambda *args, **kwargs: True)
        run = {'dispatch': str(uuid4()), 'bot': str(uuid4())}
        for field, reason in self.site_login_reads():
            binding = {**envelope['binding'], 'field': field}
            request = {'action': 'resolve', 'handle': handle, 'binding': binding, 'reason': reason, **run}
            asked_authority = {'operation': 'resolve', 'binding': binding, 'handle': handle, 'reason': reason, **run}
            with self.subTest(field=field, reason=reason):
                self.site_login_field_checks(store, authority, binding, request, asked_authority, field)
        self.assertEqual(secret_store_config('site-login', root=self.base / 's', socket=self.base / 's.sock',
                                             authority=self.base / 'a.sock', resolver_uid=0,
                                             registrar_uid=200)['key_class'], 'site-login')

    def further_key_call_checks(self, added, open_classes, further):
        """The open edition has no extension, so it has only the open classes and no key service, and each further
        call or request field of its disk keys refuses as a denial."""
        from .extensions import NOT_OFFERED
        from .key_protocol import KEY_CLASSES
        from .local_keys import LocalKeys
        self.assertEqual((added, set(KEY_CLASSES)), (set(), open_classes))
        local = LocalKeys(self.private('local'))
        named = ('further_call', 'other_call')
        calls = [lambda name=name: getattr(local, name)({}, {}, {}) for name in (*further, *named)]
        # R3-W3: a further request field of the open disk keys refuses.
        envelope = {'handle': str(uuid4()), 'binding': {'class': 'workspace-key'}}
        calls += [lambda: local.create(envelope['handle'], envelope['binding'], restore={}),
                  lambda: local.resolve(envelope, envelope['binding'], inspection={}),
                  lambda: local.retire(envelope, envelope['binding'], restore={}),
                  lambda: local.resolve(envelope, envelope['binding'], other=None)]
        for call in calls:
            with self.subTest(call=call), self.assertRaises(ProviderDenied) as refused:
                call()
            self.assertEqual((type(refused.exception), str(refused.exception)), (ProviderDenied, NOT_OFFERED))

    def extension_key_class_checks(self, added):
        """The open edition has no key class of an extension."""
        self.assertEqual(added, set())

    def site_login_reads(self):
        """The fields of a site login and the reasons of their reads: the open edition reads only the seed for a
        sign-in step, so it has no other reason."""
        return (('password', 'other.read'), ('token', 'other.read'), ('seed', 'other.read'))

    def site_login_field_checks(self, store, authority, binding, request, asked_authority, field):
        """The open edition refuses the bindings, the resolve requests and the authority requests of the saved site
        sign-ins; only the seed binding is valid."""
        from .key_protocol import binding_checked, site_login_request
        if field != 'seed':
            with self.assertRaisesRegex(ProviderDenied, r'^Invalid site login binding\.$'):
                binding_checked(binding, 'site-login')
            with self.assertRaisesRegex(ProviderDenied, r'^Invalid site login binding\.$'):
                store.handle({'action': 'create', 'handle': str(uuid4()), 'binding': binding,
                              'secret': base64.b64encode(b'secret').decode()}, 200)
        with self.assertRaisesRegex(ProviderDenied, r'^Invalid site login operation\.$'):
            site_login_request(request, binding, 'resolve', 0, 0)
        with self.assertRaisesRegex(ProviderDenied, r'^Invalid site login custody authority request\.$'):
            authority.handle(asked_authority, 0)


    def check_delegated_tokens_in_process(self):
        root, dispatch, asked = self.private('tokens'), str(uuid4()), []

        def authority(request):
            asked.append(request)
            if request['operation'] == 'resolve' and request.get('dispatch') != dispatch:
                raise ProviderDenied('No active dispatch for this subject.')
            return {'generation': 1, 'dispatch': dispatch}

        # The open delegated-token store keeps only a member's pasted plain MCP key.
        binding = {'class': 'delegated-token', 'provider': 'docs', 'grant_version': 1,
                   'owner': {name: str(uuid4()) for name in ('tenant', 'subject')}}
        handle, secret = str(uuid4()), base64.b64encode(b'plain-mcp-key-' + uuid4().hex.encode()).decode()
        envelope = {'handle': handle, 'binding': binding}

        def opened():
            return OpenSecretStore(OpenSecretRecords(root, 'delegated-token'), authority,
                                   resolver_uid=100, registrar_uid=200)

        store = opened()
        from .mcp_bearer import SECRET_PREFIX
        from .secret_store import SIGN_IN_PREFIX
        self.assertTrue(SECRET_PREFIX.startswith(SIGN_IN_PREFIX))
        encoded = lambda value: base64.b64encode(value).decode()
        for name, request in [*((provider, {'action': 'create', 'handle': str(uuid4()), 'secret': secret,
                                            'binding': {**binding, 'provider': provider}})
                                for provider in ('google', 'google-admin', 'microsoft', 'gitlab', 'Docs', None)),
                              *((name, {'action': 'create', 'handle': str(uuid4()), 'binding': binding, 'secret': value})
                                for name, value in (('sign-in', encoded(SECRET_PREFIX + b'{"access_token": "a"}')),
                                                    ('client-secret JSON', encoded(b'{"client_secret":"s"}')),
                                                    ('short', encoded(b'key')), ('space', encoded(b'plain key value')),
                                                    ('not base64', '!!!!'), ('no secret', None))),
                              ('revocation read', {'action': 'resolve', **envelope, 'dispatch': dispatch,
                                                   'intent': 'revocation'}),
                              # R7-K: a field that the key service does not read for a pasted key.
                              *((field, {'action': action, **envelope, 'dispatch': dispatch, field: {}})
                                for field in ('restore', 'reconciliation', 'other') for action in ('resolve', 'retire'))]:
            with self.subTest(refused=name), self.assertRaisesRegex(ProviderDenied, 'pasted MCP keys'):
                store.handle(request, 200 if request['action'] == 'create' else 100)
        self.assertEqual(asked, [])
        store.handle({'action': 'create', **envelope, 'secret': secret}, 200)
        # The registrar cannot resolve, and the authority is not asked.
        before = len(asked)
        with self.assertRaises(ProviderDenied):
            store.handle({'action': 'resolve', **envelope, 'dispatch': dispatch}, 200)
        self.assertEqual(len(asked), before)
        refused = [({'action': 'resolve', **envelope, 'dispatch': str(uuid4())}, 100),
                   ({'action': 'resolve', 'handle': handle, 'dispatch': dispatch,
                     'binding': {**binding, 'owner': {**binding['owner'], 'subject': str(uuid4())}}}, 100),
                   ({'action': 'resolve', **envelope, 'dispatch': dispatch, 'intent': 'diagnostic',
                     'diagnostic_owner': {**binding['owner'], 'workspace': str(uuid4())}}, 100),
                   ({'action': 'further_action', **envelope}, 100), ({'action': 'further_status'}, 100),
                   ({'action': 'ping'}, 200)]
        for request, uid in refused:
            with self.subTest(request=request['action'], uid=uid), self.assertRaises(ProviderDenied):
                store.handle(request, uid)
        self.assertTrue(store.handle({'action': 'ping'}, 100))
        self.assertEqual(store.handle({'action': 'resolve', **envelope, 'dispatch': dispatch}, 100), secret)
        # A pasted key is never refreshed, so the open store refuses a replacement before the key service and the
        # authority (R3-W3).
        replace = {'action': 'replace', **envelope, 'dispatch': dispatch, 'secret': encoded(b'rotated-plain-key'),
                   'old_digest': hashlib.sha256(base64.b64decode(secret)).hexdigest()}
        before = len(asked)
        with self.assertRaisesRegex(ProviderDenied, 'does not answer this request'):
            store.handle(replace, 100)
        self.assertEqual(len(asked), before)
        record = root / 'keys' / f'{handle}.json'
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(record.read_bytes())['secret'], secret)
        with self.assertRaisesRegex(ProviderDenied, 'Another secret store'):
            OpenSecretRecords(root, 'delegated-token')
        store.handle({'action': 'retire', **envelope}, 200)
        self.assertEqual(json.loads(record.read_bytes()),
                         {'binding': canonical(binding), 'secret': None, 'retired': True})
        store.close()
        # A retirement survives a restart: no resolve and no second create of the handle.
        store = opened()
        for request in ({'action': 'resolve', **envelope, 'dispatch': dispatch},
                        {'action': 'create', **envelope, 'secret': secret}):
            with self.subTest(after_restart=request['action']), self.assertRaises(ProviderDenied):
                store.handle(request, 100)
        store.close()
        shared = self.private('shared')
        shared.chmod(0o750)
        for key_class, path in (('model-provider-key', root), ('workspace-key', root),
                                ('delegated-token', shared)):
            with self.subTest(key_class=key_class, path=path.name), self.assertRaises(ProviderDenied):
                OpenSecretRecords(path, key_class)

    def check_model_key_over_its_socket(self):
        uid, gid, tenant = os.getuid(), os.getgid(), str(uuid4())
        rounds = []

        class Authority:
            def handle(self, request, _uid):
                rounds.append(request)
                if request['operation'] == 'resolve' and request.get('reason') != 'model.respond':
                    raise ProviderDenied('No active provider round for this tenant.')
                return {'authority_revision': 7}

        authority = serve(self.base / 'authority.sock', Authority())
        threading.Thread(target=authority.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        self.addCleanup(authority.server_close)
        self.addCleanup(authority.shutdown)
        config = secret_store_config('model-provider-key', root=self.private('model'),
                                     socket=self.base / 'model.sock', authority=self.base / 'authority.sock',
                                     resolver_uid=uid)
        process, target = start_secret_store(config, uid, gid)
        self.addCleanup(process.join, 5)
        self.addCleanup(process.terminate)
        deadline = time.monotonic() + 30
        while not Path(target['socket']).exists():
            self.assertTrue(process.is_alive() and time.monotonic() < deadline)
            time.sleep(0.02)
        self.assertEqual(target, {'socket': str(self.base / 'model.sock'), 'uid': uid})
        handle = str(uuid4())
        binding = {'class': 'model-provider-key', 'owner': {'tenant': tenant}, 'provider': 'anthropic',
                   'provider_workspace': 'wrkspc_a', 'key_id': 'apikey_a', 'key_version': 2}
        rpc(target['socket'], {'action': 'create', 'handle': handle, 'binding': binding,
                               'secret': base64.b64encode(b'sk-ant-open').decode()}, expected_uid=uid)
        # The model worker's resolver is the real one, with only its socket changed.
        resolver = AnthropicCredentialResolver(
            {'tenant': tenant, 'handle': handle, 'provider_workspace': 'wrkspc_a', 'key_id': 'apikey_a',
             'key_version': 2}, lambda request: rpc(target['socket'], request, expected_uid=target['uid']))
        credential = resolver({'owner': {'tenant': tenant}, 'run': str(uuid4()), 'generation': 1},
                              {'request': str(uuid4()), 'round': 1})
        self.assertEqual(credential['api_key'], 'sk-ant-open')
        self.assertEqual([call['operation'] for call in rounds], ['create', 'create', 'resolve', 'resolve', 'resolve'])
