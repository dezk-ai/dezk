"""Composed model and content path with the open local keys; the model provider is a fake."""
from dataclasses import replace
import hashlib
import os
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from .bot_effects import BotEffectsService
from .content_delivery import ContentDeliveryBroker
from .content_node_policy import NodeContentPolicyAdapter
from .conversation_custody import ConversationKeys
from .firecracker import ProviderDenied
from testing.edition_test_support import as_open_edition
from .local_keys import LocalKeys
from testing.model_broker_v2_fixture import BatchTransport, completed, text_event
from .model_node_policy import NodeModelPolicyAdapter
from .node_bot_runtime import NodeBotRun, NodeEffectAuthority, NodeEffectConsumer, NodeModelSession
from .policy_fixture_records import fixture_content_audit, fixture_policy_store
from testing.service_schema_test_support import content_database
from .test_node_dispatch import NodeDispatchFixture


class NodeDispatchEffectsFixture(NodeDispatchFixture):
    def setUp(self):
        super().setUp()
        self.cookie = 'node-dispatch-browser'
        self.session = replace(self.session, session_digest=hashlib.sha256(self.cookie.encode()).hexdigest(),
                               timezone='America/New_York')
        self.install(revision=2)
        self.login_config = {'socket': str(self.path), 'binding': {
            'node': self.binding.node, 'tenant': self.binding.tenant,
            'tenant_epoch': self.binding.tenant_epoch}, 'server_uid': os.getuid()}
        consumer = NodeEffectConsumer(self.login_config, client=self.client, role='content',
            placement=self.placements['content'], wall=lambda: self.now / 1000)
        authority = NodeEffectAuthority(consumer, publisher_uid=200, controller_uid=500, reader_uid=400)
        self.services = {}
        self.key_binding = {'class': 'conversation-key', 'owner': {
            'tenant': self.owner['tenant'], 'subject': self.owner['subject']}, 'key_version': 1}
        # docs/editions.md decision 4: the open key path.
        local = LocalKeys(self.root / 'local-keys')
        self.keys = ConversationKeys(local, local.create(str(uuid4()), self.key_binding))
        self.delivery_policy = fixture_policy_store(capacity=128)
        self.addCleanup(self.delivery_policy.close)
        self.delivery_audit = fixture_content_audit(100)
        self.addCleanup(self.delivery_audit.close)
        reader = NodeContentPolicyAdapter({**self.login_config, 'ceiling': ['conversation:deliver']},
                                          wall=lambda: self.now / 1000)
        delivery = ContentDeliveryBroker(self.delivery_policy, reader,
            lambda req: self.delivery_audit.handle(req, 100), wall=lambda: self.now / 1000)
        content_root = self.root / 'content'
        content_root.mkdir(mode=0o700)
        # Conversations are only in the content database; one database serves the tests of a class.
        capability = content_database(self).serve_content_database()
        self.services['content'] = BotEffectsService(authority, {
            'caller_uid': 300, 'broker_uid': 400, 'content_root': str(content_root),
            'content_database': capability,
            'bot_version': self.grant['bot_version'], 'instructions': 'Answer in plain text.'},
            keys={(self.owner['tenant'], self.owner['subject']): self.keys},
            initialize=True, delivery_broker=delivery)
        self.addCleanup(self.services['content'].content.close)
        conversation = self.user('create')
        message = self.user('submit', conversation=conversation, request=str(uuid4()), text='hello')
        self.claim['context'].update(conversation=conversation, message=message, session_digest=self.session.session_digest)
        self.run = NodeBotRun(self.claim, client=self.client, current=lambda claim: self.active, wall=lambda: self.now / 1000)
        self.grant = self.run.publish(run_deadline=1120)
        self.targets = {role: {'id': role} for role in self.placements}
        self.model = NodeModelSession(self.grant, self.targets,
            lambda target, req: self.services[target['id']].handle(req, 400), dispatch=self.client,
            statement={'published': True, 'version': self.grant['statement_version'], 'guidance': 'Be helpful.'})
        self.model_policy = NodeModelPolicyAdapter(self.path, binding=self.binding, server_uid=os.getuid(),
            admission=self.grant, ceiling=('model:respond',), wall=lambda: self.now / 1000)

    def user(self, action, **values):
        return self.services['content'].handle({'action': action, 'cookie': self.cookie, **values}, 300)


class NodeDispatchEffectsTests(NodeDispatchEffectsFixture):



    def node_worker_config(self):
        return {'binding': self.grant, 'targets': self.targets, 'model_protocol_version': 2,
            'node_dispatch': {**self.login_config, 'socket': str(self.dispatch_path)},
            'node_policy': {**self.login_config, 'ceiling': ['model:respond']},
            'company_statement': {'published': True, 'version': 1, 'guidance': 'Be helpful.'},
            'uid': os.getuid(), 'gid': os.getgid()}

    def test_worker_factory_and_reviewer_reuse_keep_one_authority(self):
        from .node_bot_runtime import configured_model_session
        from scripts.reusable_reviewer import configuration
        config = configuration(self.node_worker_config())
        session = configured_model_session(config, self.model.call, statement=config['company_statement'])
        with patch.object(session.dispatch, 'check', wraps=session.dispatch.check) as read:
            self.assertEqual(session.authorize(session, fresh=True)['run'], self.grant['run'])
            self.assertEqual(read.call_count, 1)
        self.run.retire()
        with self.assertRaises(ProviderDenied):
            session.authorize(session, fresh=True)

    def test_worker_factory_rejects_missing_or_mixed_authority(self):
        from .node_bot_runtime import configured_model_session
        config = self.node_worker_config()
        cases = [dict(config, node_dispatch=None), dict(config, managed_policy={}),
                 {key: value for key, value in config.items() if key != 'node_dispatch'},
                 # A legacy binding without node dispatch no longer selects a session.
                 {**{key: value for key, value in config.items() if key != 'node_dispatch'},
                  'binding': {**config['binding'], 'schema': 1}},
                 {key: value for key, value in config.items() if key != 'node_policy'},
                 dict(config, node_dispatch={**config['node_dispatch'], 'socket': 'relative.sock'})]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ProviderDenied):
                configured_model_session(case, self.model.call, statement=config['company_statement'])

    def test_effect_factory_has_no_publication_database_and_rejects_mixed_modes(self):
        from .node_bot_runtime import configured_effect_authority
        config = {'node_dispatch': {**self.login_config, 'socket': str(self.dispatch_path)},
            'node_sessions': self.login_config, 'role': 'content',
            'consumer_id': self.placements['content']['id'],
            'incarnation': self.placements['content']['incarnation'],
            'publisher_uid': 200, 'controller_uid': 500, 'reader_uid': 400,
            'effects': {'delivery': {'node_policy': {**self.login_config, 'ceiling': ['conversation:deliver']}}}}
        authority = configured_effect_authority(config)
        self.assertEqual(authority.dispatch_record(self.grant['run'])['payload']['run'], self.grant['run'])
        # docs/editions.md decision 2e: an activity journal of the effects is of an extension. The open edition
        # refuses one, a configuration that names one (also its database form), and each generation action.
        activity = {'directory': '/nonexistent', 'service': 'managed-content-effects', 'operator_uid': 900}
        describe = lambda: self.services['content'].handle({'action': 'generation.describe', 'incarnation': str(uuid4()),
                                                            'challenge': str(uuid4())}, 900)
        journal = lambda: BotEffectsService(authority, {'caller_uid': 100}, activity_journal=object())
        named = lambda: BotEffectsService(authority, {'caller_uid': 100, 'fleet_activity': activity})
        selected = lambda: BotEffectsService(authority, {'caller_uid': 100,
                                                         'fleet_activity': {**activity, 'database': '/nonexistent'}})
        refusal = r'^An effect activity journal is not offered in this edition\.$'
        for refused, text in ((journal, refusal), (named, refusal), (selected, refusal),
                              (describe, r'^This is not offered in this edition\.$')):
            with as_open_edition(), self.assertRaisesRegex(ProviderDenied, text):
                refused()
            with self.assertRaises(ProviderDenied):
                refused()
        self.assertFalse(hasattr(authority.consumer, 'db'))
        for change in ({'database': 'legacy.db'}, {'public_key': 'legacy'}, {'node_dispatch': None},
                       {'role': 'dispatcher'}, {'node_sessions': None}, {'role': 'custody'}, {'effects': None}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                configured_effect_authority({**config, **change})
        with self.assertRaises(ProviderDenied):
            authority.handle({'action': 'session', 'record': {}}, 200)
