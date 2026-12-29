"""Node socket and encrypted content integration, with the open local keys."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import os
import time
from unittest.mock import Mock, patch
from uuid import uuid4

from .conversation_authority import ConversationAccess, ConversationKeyWindows
from .conversation_custody import ConversationKeys
from .conversation_node_authority import NodeConversationAuthority
from .conversation_service import ConversationService
from .firecracker import ProviderDenied
from .local_keys import LocalKeys
from .node_authority import SubjectAuthority
from testing.service_schema_test_support import content_database
from .test_model_node_policy import NodeModelPolicyFixture
import json
from unittest import TestCase
from .conversation_history_tools import ConversationHistoryToolExecutor


class NodeConversationTests(NodeModelPolicyFixture):
    def setUp(self):
        super().setUp()
        self.cookie = 'node-login-cookie'
        self.session = replace(self.session, session_digest=hashlib.sha256(self.cookie.encode()).hexdigest())
        self.policy = replace(self.policy, operations=('conversation:access',))
        self.install()
        self.config = {'socket': str(self.path), 'binding': {
            'node': self.binding.node, 'tenant': self.binding.tenant,
            'tenant_epoch': self.binding.tenant_epoch}, 'server_uid': os.getuid()}
        self.login = NodeConversationAuthority(self.config)
        self.custody_login = NodeConversationAuthority(self.config)
        self.content_root = self.root / 'private-content'
        self.content_root.mkdir(mode=0o700)
        self.key_binding = {'class': 'conversation-key', 'owner': {
            'tenant': self.owner['tenant'], 'subject': self.owner['subject']}, 'key_version': 1}
        # docs/editions.md decision 4: the open key path. The custody key service has its own tests.
        local = LocalKeys(self.root / 'local-keys')
        self.keys = ConversationKeys(local, local.create(str(uuid4()), self.key_binding))
        # Conversations are only in the content database; one database serves the tests of a class.
        self.content = content_database(self)
        self.capability = self.content.serve_content_database()
        self.content.current_conversations(self.owner['tenant'], authorize=lambda *args: False,
                                           resolve_key=lambda *args: None).close()
        self.service = self.new_service()

    def new_service(self):
        service = ConversationService(NodeConversationAuthority(self.config), publisher_uid=200,
            caller_uid=300, role='content', content_root=self.content_root, content_database=self.capability,
            keys={(self.owner['tenant'], self.owner['subject']): self.keys})
        self.addCleanup(service.close)
        service.bots = self.content.current_bots()
        self.addCleanup(service.bots.close)
        return service

    def call(self, action, **kwargs):
        return self.service.handle({'action': action, 'cookie': self.cookie, **kwargs}, 300)

    def test_public_install_prepare_checks_current_owner_bot_and_published_policy(self):
        self.service.skill_runtime_tools = ('tool:terminal', 'tool:file')
        self.policy = replace(self.policy, hub_skill_install=True)
        self.install(revision=2)
        bot = self.service.bots.create(self.owner, name='Installer', tools=['skill_install'])['id']
        conversation = self.call('create', bot=bot)
        request = {'conversation': conversation, 'identifier': 'skills-sh/anthropics/skills/docx'}
        prepared = self.call('skill_install_prepare', **request)
        self.assertEqual(set(prepared), {'text'})
        self.assertIn('"skills-sh/anthropics/skills/docx".', prepared['text'])
        self.assertEqual(self.call('history', conversation=conversation), [])
        # A missing executor, a current bot tool change, and a current policy revoke fail closed.
        self.service.skill_runtime_tools = ()
        with self.assertRaises(ProviderDenied):
            self.call('skill_install_prepare', **request)
        self.service.skill_runtime_tools = ('tool:terminal', 'tool:file')
        self.service.bots.update(self.owner, bot, tools=['read_file'])
        with self.assertRaises(ProviderDenied):
            self.call('skill_install_prepare', **request)
        self.service.bots.update(self.owner, bot, tools=None)
        self.assertIn('text', self.call('skill_install_prepare', **request))
        self.policy = replace(self.policy, hub_skill_install=False)
        self.install(revision=3)
        with self.assertRaises(ProviderDenied):
            self.call('skill_install_prepare', **request)
        self.policy = replace(self.policy, hub_skill_install=True)
        self.install(revision=4)
        foreign = {**self.owner, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        shared = self.service.bots.create(foreign, name='Shared installer')['id']
        self.service.bots.share(foreign, shared, self.owner['subject'])
        shared_conversation = self.call('create', bot=shared)
        with self.assertRaises(ProviderDenied):
            self.call('skill_install_prepare', **{**request, 'conversation': shared_conversation})
        self.service.suspend_bot(self.owner, bot)
        with self.assertRaises(ProviderDenied):
            self.call('skill_install_prepare', **request)
        with self.assertRaises(ProviderDenied):
            self.call('skill_install_prepare', **{**request, 'conversation': str(uuid4())})
        with self.assertRaises(ProviderDenied):
            self.call('skill_install_prepare', **request, owner=self.owner)

    def test_skill_capabilities_are_current_owner_operations_and_reject_foreign_owner(self):
        self.policy = replace(self.policy, operations=('browser:automate', 'conversation:access', 'tool:terminal'))
        self.install(revision=2)
        self.assertEqual(set(self.login.skill_capabilities(self.owner)), set(self.policy.operations))
        with self.assertRaises(ProviderDenied):
            self.login.skill_capabilities({**self.owner, 'subject': str(uuid4())})
        with self.assertRaises(ProviderDenied):
            self.login.skill_capabilities({**self.owner, 'workspace': str(uuid4())})
        with self.assertRaises(ProviderDenied):
            self.login.skill_capabilities({**self.owner, 'tenant': str(uuid4())})
        self.policy = replace(self.policy, operations=('conversation:access',))
        self.install(revision=3)
        self.assertEqual(self.login.skill_capabilities(self.owner), ('conversation:access',))
        # docs/editions.md: only an extension publishes a grant (a providers part), so the open policy names none
        # and refuses one, even a well-formed one; an extension's publication tests read its grants.
        self.assertEqual(SubjectAuthority.from_value(self.login._owner_policy(self.owner)).connector_grants, ())
        from testing.edition_test_support import as_open_edition
        from .extensions import NotOffered
        grant = {'handle': str(uuid4()), 'grant_version': 1, 'provider': 'research', 'account': '', 'scopes': []}
        with as_open_edition(), self.assertRaises(NotOffered):
            SubjectAuthority.from_value({**self.policy.value(), 'connector_grants': [grant]})
        self.policy = replace(self.policy, operations=())
        self.install(revision=8)
        with self.assertRaises(ProviderDenied):
            self.login.skill_capabilities(self.owner)


    def test_example_destination_leaves_conversation_permission_independent(self):
        # docs/editions.md: the check supports only the destinations of its providers part; an open tree none.
        from .test_node_authority import supported_destinations
        self.policy = replace(self.policy, destinations=('connector:example',))
        self.install(revision=2)
        with supported_destinations('connector:example'):
            self.assertIsNotNone(self.call('create'))
        with supported_destinations('connector:example', open_tree=True), self.assertRaises(ProviderDenied):
            self.call('create')
        self.policy = replace(self.policy, operations=())
        self.install(revision=3)
        with supported_destinations('connector:example'), self.assertRaises(ProviderDenied):
            self.call('create')


    def test_reset_pins_the_empty_current_context_across_service_restart(self):
        old = self.call('create')
        self.call('submit', conversation=old, request=str(uuid4()), text='Keep this in audit')
        current = self.call('create')
        self.assertEqual([row['conversation'] for row in self.call('active')], [current])
        self.assertEqual([row['conversation'] for row in self.call('conversations')], [current])
        with self.assertRaises(ProviderDenied):
            self.call('history', conversation=old)
        with self.assertRaises(ProviderDenied):
            self.call('submit', conversation=old, request=str(uuid4()), text='Revive old context')
        self.service = self.new_service()
        self.assertEqual([row['conversation'] for row in self.call('active')], [current])
        store = self.content.current_conversations(self.owner['tenant'], authorize=lambda *args: False,
                                                   resolve_key=lambda *args: None)
        self.assertTrue(store.owned(self.owner['subject'], old))
        self.assertIn(old, [row['conversation'] for row in store.subject_conversations(self.owner['subject'])])


    def test_wrong_identity_epoch_and_permission_are_denied(self):
        reference = self.login.lookup(self.cookie)
        # ADR 0227 section 1: one resolve serves a window.
        windows, released = ConversationKeyWindows(), Mock(side_effect=self.keys)
        self.addCleanup(windows.close)
        owner = self.owner['tenant'], self.owner['subject']
        def opened(current):
            return ConversationAccess(self.login, current, current, released, windows)
        held = opened(reference)
        kept = held.resolve_key(*owner)
        # The window keeps its 10 minutes, not the 30-second node lease of the reference.
        self.assertGreater(next(iter(windows.held.values()))[0] - time.monotonic(), 590)
        self.assertEqual(opened(reference).resolve_key(*owner), kept)
        self.assertEqual(released.call_count, 1)
        with patch('workspaces.conversation_authority.time.monotonic', return_value=time.monotonic() + 601):
            self.assertEqual(held.resolve_key(*owner), kept)
        self.assertEqual(released.call_count, 2)
        for key in ('tenant', 'subject', 'workspace'):
            changed = deepcopy(reference)
            changed['payload']['owner'][key] = str(uuid4())
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                self.custody_login.check(changed)
        for key in ('session_epoch', 'permission_revision'):
            changed = deepcopy(reference)
            changed['payload'][key] += 1
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                self.custody_login.check(changed)
        for revision, changes in enumerate(({'session_epoch': 2}, {'permission_revision': 1}), 2):
            self.session = replace(self.session, **changes)
            self.install(revision=revision)
            with self.assertRaises(ProviderDenied):
                self.login.check(reference)
            # A kept key gives no authority: the changed login fails on its next use.
            with self.assertRaises(ProviderDenied):
                held.resolve_key(*owner)
            self.assertEqual(windows.held, {})  # A failed login check ends the window.
        self.assertEqual(released.call_count, 2)
        opened(self.login.lookup(self.cookie)).resolve_key(*owner)
        self.assertEqual(released.call_count, 3)
        released.side_effect = ProviderDenied('Custody refused.')
        windows.held.clear()
        with self.assertRaises(ProviderDenied):
            held.windows.resolve({**self.login.check(self.login.lookup(self.cookie))}, released)
        self.assertEqual(len(windows.held), 0)

    def test_reference_deadline_does_not_extend_with_node_refresh(self):
        access = self.login.lookup(self.cookie)
        self.now += 30000
        self.session = replace(self.session, expires_at_ms=self.now + 30000)
        self.install(revision=2)
        with self.assertRaises(ProviderDenied):
            self.login.check(access)
        self.login.check(self.login.lookup(self.cookie))

    def test_reference_expiring_during_node_read_is_denied(self):
        reference = self.login.lookup(self.cookie)
        reference['payload']['expires_at_ms'] = self.now + 1000
        from .node_authority_runtime import read_node_authority
        def delayed(*args, **kwargs):
            result = read_node_authority(*args, **kwargs)
            self.now += 2000
            return result
        with patch('workspaces.conversation_node_authority.read_node_authority', side_effect=delayed):
            with self.assertRaisesRegex(ProviderDenied, 'expired during lookup'):
                self.login.check(reference)
        # A lookup that meets the install of a changed document waits for it (a page read
        # showed 404 or 503); a final refusal, as for a revoked login, is raised at once.
        from .firecracker import FreshnessUnavailable
        from .node_authority_runtime import read_node_login
        reads = []
        def installing(*args, **kwargs):
            reads.append(1)
            if len(reads) == 1:
                raise FreshnessUnavailable('Current node authority is unavailable during installation.')
            return read_node_login(*args, **kwargs)
        with patch('workspaces.conversation_node_authority.read_node_login', side_effect=installing), \
                patch('workspaces.node_authority_runtime._sleep'):
            self.assertEqual(self.login.lookup(self.cookie)['payload']['owner'], reference['payload']['owner'])
        self.assertEqual(len(reads), 2)
        revoked = Mock(side_effect=ProviderDenied('Current node session is unavailable.'))
        with patch('workspaces.conversation_node_authority.read_node_login', revoked), \
                patch('workspaces.node_authority_runtime._sleep'), self.assertRaises(ProviderDenied):
            self.login.lookup(self.cookie)
        self.assertEqual(revoked.call_count, 1)
        # ADR 0249 amendment: the checks of one content request reuse its node read; the next
        # request reads again, and so does a check more than REQUEST_READ_SECONDS after the read.
        # The custody service's own reads of the node are independent and are not counted here.
        import inspect
        from .conversation_node_authority import REQUEST_READ_SECONDS
        content = self.service.consumer
        reads = []
        def counted(read):
            def call(*args, **kwargs):
                if any(frame.frame.f_locals.get('self') is content for frame in inspect.stack()):
                    reads.append(read.__name__)
                return read(*args, **kwargs)
            return call
        with patch('workspaces.conversation_node_authority.read_node_login', counted(read_node_login)), \
                patch('workspaces.conversation_node_authority.read_node_authority', counted(read_node_authority)):
            conversation = self.call('create')
            self.assertEqual(self.call('history', conversation=conversation), [])
            self.assertEqual(reads, ['read_node_login'] * 2)
            with content.request_scope():
                reference = content.lookup(self.cookie)
                content.check(reference)
                later = time.monotonic() + REQUEST_READ_SECONDS
                with patch('workspaces.conversation_node_authority.time.monotonic', return_value=later):
                    content.check(reference)
            self.assertEqual(reads, ['read_node_login'] * 3 + ['read_node_authority'])
        # ADR 0249 note of 2026-11-12: one request or effect reads its owner's node policy once; a
        # read older than REQUEST_READ_SECONDS, and a read outside a scope, is made again.
        from . import node_authority_runtime
        owner = reference['payload']['owner']
        with patch.object(node_authority_runtime, 'read_node_owner',
                          wraps=node_authority_runtime.read_node_owner) as owner_reads:
            with content.owner_scope():
                first = content.hub_skills(owner)
                self.assertEqual((content.hub_skills(owner), content.hub_skill_install(owner) in (True, False)), (first, True))
                self.assertEqual(owner_reads.call_count, 1)
                later = time.monotonic() + REQUEST_READ_SECONDS
                with patch('workspaces.conversation_node_authority.time.monotonic', return_value=later):
                    content.hub_skills(owner)
                self.assertEqual(owner_reads.call_count, 2)
            content.hub_skills(owner)
            content.hub_skills(owner)
            self.assertEqual(owner_reads.call_count, 4)
        # A request thread keeps the checked records of a company. A second open runs no
        # transaction and gives a new store with its own authorization; close keeps the records.
        from .runtime_postgresql_records import CheckedServiceRecords
        tenant, transactions, real = reference['payload']['owner']['tenant'], [], CheckedServiceRecords.transaction
        def transaction(records, **kwargs):
            transactions.append(1)
            return real(records, **kwargs)
        self.service.kept_records.__dict__.clear()  # Earlier calls in this thread kept records.
        with patch.object(CheckedServiceRecords, 'transaction', transaction):
            first = self.service.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
            first.close()
            opened = len(transactions)
            second = self.service.open_conversation(tenant, authorize=lambda *args: True, resolve_key=lambda *args: None)
        self.assertGreater(opened, 0)
        self.assertEqual(len(transactions), opened)
        self.assertIsNot(second, first)
        self.assertIs(second.records, first.records)
        self.assertTrue(second.authorize())
        second.close()


    def test_reference_pair_cannot_be_swapped_and_caller_identity_is_required(self):
        reference = self.login.lookup(self.cookie)
        wrong = deepcopy(reference)
        wrong['payload']['owner']['subject'] = str(uuid4())
        with self.assertRaises(ProviderDenied):
            ConversationAccess(self.login, reference, wrong, self.keys)
        with self.assertRaises(ProviderDenied):
            self.service.handle({'action': 'create', 'cookie': self.cookie}, 301)
        # docs/editions.md: the open content service serves no custody role.
        with self.assertRaisesRegex(ProviderDenied, 'Distinct supported service roles required'):
            ConversationService(self.custody_login, publisher_uid=200, caller_uid=100, role='custody-authority',
                                initialize=True)

    def test_old_publication_actions_are_refused(self):
        # Node-backed content accepts no consumer session, snapshot or lease publication.
        for action in ('identity', 'snapshot', 'lease', 'session'):
            with self.subTest(action=action), self.assertRaises(ProviderDenied):
                self.service.handle({'action': action}, 200)


# --- Merged from workspaces/test_conversation_history_tools.py ---

class ConversationHistoryToolTests(TestCase):
    def setUp(self):
        self.calls = []
        self.executor = ConversationHistoryToolExecutor(self.content)
        self.grant = {'run': str(uuid4())}
        self.request = {'operation': 'model.respond'}

    def content(self, grant, action, **values):
        self.calls.append((grant, action, values))
        if action == 'conversation.read':
            return {'found': values['offset'] == 0}
        return {'query': values['query'], 'matches': [], 'truncated': False, 'untrusted': True}

    def call(self, arguments, name='conversation_history.search'):
        return self.executor.execute(self.grant, self.request, {
            'id': str(uuid4()), 'name': name, 'arguments': arguments})


    def test_invalid_queries_and_foreign_arguments_fail_closed(self):
        # Invalid arguments search nothing and give a refusal the model can correct.
        for arguments in ({}, {'query': ''}, {'query': 'x', 'limit': 0},
                          {'query': 'x', 'limit': 11}, {'query': 'x', 'extra': True},
                          {'query': 'x' * 257}, ['x'], {'query': 'x', 'kind': 'files'}):
            with self.subTest(arguments=arguments):
                refusal = json.loads(self.call(arguments))
                self.assertEqual((refusal['ran'], refusal['refused']), (False, 'tool-arguments-invalid'))
                self.assertIn('at most 256 bytes', refusal['guidance'])
        self.assertEqual(self.calls, [])
        # dezk-ai/dezk#363: a search reads messages and work log entries; a kind names one of them, and the default sends none.
        for arguments, sent in (({'query': ' x '}, {}), ({'query': 'x', 'kind': 'all'}, {}),
                                ({'query': 'x', 'kind': 'work', 'limit': 2}, {'kind': 'work'})):
            self.call(arguments)
            self.assertEqual(self.calls.pop()[2], {'query': 'x', 'limit': arguments.get('limit', 5), **sent})
        # The read takes the identifiers of a match, and it says plainly that a turn is not there.
        read = lambda arguments: json.loads(self.call(arguments, name='conversation_history.read'))
        match = {'conversation': str(uuid4()), 'message': str(uuid4())}
        for arguments in ({}, {'conversation': match['conversation']}, {**match, 'message': 'x'}, {**match, 'offset': -1},
                          {**match, 'offset': '0'}, {**match, 'owner': 'x'}, ['x']):
            with self.subTest(arguments=arguments):
                self.assertEqual(read(arguments)['refused'], 'tool-arguments-invalid')
        self.assertEqual(self.calls, [])
        self.assertEqual(read(match), {'found': True})
        self.assertEqual(self.calls.pop()[1:], ('conversation.read', {**match, 'offset': 0}))
        self.assertIn('no such turn', read({**match, 'offset': 7})['guidance'])
        with self.assertRaises(ProviderDenied):
            self.call({'query': 'x'}, name='conversation_history.delete')
