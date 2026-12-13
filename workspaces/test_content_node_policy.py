"""Real local node service and delivery broker; content writes are test doubles."""
from copy import deepcopy
from dataclasses import replace
import os
from uuid import uuid4
from unittest.mock import Mock

from .content_delivery import (
    ContentDeliveryBroker, _marks_advanced, configured_content_delivery_broker)
from .content_node_policy import NodeContentPolicyAdapter
from .firecracker import ProviderDenied
from testing.policy_fixture_records import FixtureDeliveryLedger, fixture_content_audit
from .test_model_node_policy import NodeModelPolicyFixture


class NodeContentPolicyTests(NodeModelPolicyFixture):
    def setUp(self):
        super().setUp()
        # A request read holds on a lapse for 5 s, in one-second steps; these tests judge the denial past it.
        from unittest.mock import patch
        from . import content_node_policy
        patcher = patch.object(content_node_policy, 'REQUEST_FRESHNESS_WAIT_SECONDS', 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.policy = replace(self.policy, operations=('conversation:deliver',))
        self.config = {'socket': str(self.path), 'binding': {
            'node': self.binding.node, 'tenant': self.binding.tenant,
            'tenant_epoch': self.binding.tenant_epoch},
            'server_uid': os.getuid(), 'ceiling': ['conversation:deliver']}
        self.reader = NodeContentPolicyAdapter(self.config, wall=lambda: self.now / 1000)
        self.delivery_audit = fixture_content_audit(os.getuid())
        self.addCleanup(self.delivery_audit.close)
        self.write = Mock(return_value=0)
        self.audit_hook = lambda: None
        def audit(request):
            result = self.delivery_audit.handle(request, os.getuid())
            if request['action'] == 'reserve':
                self.audit_hook()
            return result
        self.delivery = ContentDeliveryBroker(self.policy_store, self.reader, audit,
            wall=lambda: self.now / 1000)
        self.ledger = FixtureDeliveryLedger()

    def deliver(self, grant=None):
        return self.delivery.append(self.grant if grant is None else grant, 0, 'answer',
            recheck=lambda: True, effect=self.write, ledger=self.ledger,
            recover=lambda: {'found': False, 'result': None})

    def test_node_authorizes_audited_write(self):
        self.install(revision=4, restriction=3)
        self.assertEqual(self.deliver(), 0)
        self.write.assert_called_once()
        # ADR 0275: the turn's reservation stays open until its finish; the write's entry is confirmed.
        self.assertEqual([row['outcome'] for row in self.delivery_audit.records.events.values()],
                         ['reserved'])
        self.assertEqual([entry['outcome'] for entries in self.ledger.entries.values() for entry in entries.values()],
                         ['confirmed'])
        # The policy's revision is the restriction mark, not the document's
        # publisher cycle count. ADR 0275 amendment of 2026-11-12: the input is built in memory, with no row.
        _, value = self.delivery._input(self.grant, 'conversation.append', 0,
                                        {'message': self.grant['message'], 'sequence': 0, 'text': 'answer'})
        self.assertEqual(value['policy_revisions'], {'node': 3})
        self.assertEqual(self.policy_store.records.policy_count(), 0)


    def test_a_republished_document_between_admission_and_write_is_the_same_policy(self):
        """The document's revision moves with every publisher cycle; a write
        whose admission straddled one met "Current content delivery policy
        changed" (seed 40 on iteration 54, 2026-09-19). The same restriction
        mark is the same policy. A new mark that keeps this session and its
        policy is another session's narrowing (ADR 0073: an admitted run's
        checks are answered through a barrier; a login reaching its limit
        failed the advice_drafting turn on iteration 92, 2026-09-21) and the
        write proceeds; a mark behind the retained one is a stale document."""
        self.install(revision=1, restriction=1)
        self.audit_hook = lambda: self.install(revision=2, restriction=1)
        self.assertEqual(self.deliver(), 0)
        self.write.assert_called_once()
        self.audit_hook = lambda: self.install(revision=3, restriction=2)
        # The hook runs at a turn's reservation, so each later write is the first of a new turn.
        self.assertEqual(self.delivery.append(dict(self.grant, message=str(uuid4())), 1, 'answer', recheck=lambda: True,
                                              effect=self.write, ledger=self.ledger,
                                              recover=lambda: {'found': False, 'result': None}), 0)
        self.assertEqual(self.write.call_count, 2)
        # A mark behind the required one never reaches the policy comparison:
        # the node store refuses the document itself.
        self.audit_hook = lambda: self.install(revision=4, restriction=1)
        with self.assertRaisesRegex(ProviderDenied, 'misses a required restriction'):
            self.delivery.append(dict(self.grant, message=str(uuid4())), 2, 'answer', recheck=lambda: True,
                                 effect=self.write, ledger=self.ledger, recover=lambda: {'found': False, 'result': None})
        self.assertEqual(self.write.call_count, 2)


    def test_marks_advance_forward_only_with_the_same_policy_keys(self):
        retained = {'restriction_revision': 3, 'current_restriction_revision': 3,
                    'policy_revisions': {'node': 3}, 'current_policy_revisions': {'node': 3}}
        self.assertTrue(_marks_advanced(retained, retained))
        self.assertTrue(_marks_advanced(retained, {**retained, 'restriction_revision': 4,
                                                   'current_restriction_revision': 4,
                                                   'policy_revisions': {'node': 4},
                                                   'current_policy_revisions': {'node': 4}}))
        self.assertFalse(_marks_advanced(retained, {**retained, 'current_restriction_revision': 2}))
        self.assertFalse(_marks_advanced(retained, {**retained, 'policy_revisions': {'node': 2}}))
        self.assertFalse(_marks_advanced(retained, {**retained, 'policy_revisions': {'workspace': 3}}))


    def test_pending_node_restriction_denies_before_write(self):
        self.install()
        self.audit_hook = lambda: self.node.require_revision(2)
        with self.assertRaises(ProviderDenied):
            self.deliver()
        self.write.assert_not_called()


    def test_wrong_identity_and_session_revisions_deny(self):
        self.install()
        for key in ('tenant', 'subject', 'workspace'):
            grant = deepcopy(self.grant)
            grant['owner'][key] = self.binding.node
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                self.deliver(grant)
        for key, value in [('session_digest', 'b' * 64), ('session_epoch', 2),
                           ('permission_revision', 1), ('expires_at', 1000),
                           ('run_deadline', 1000), ('run_deadline', float('nan'))]:
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                self.deliver({**self.grant, key: value})
        self.write.assert_not_called()

    def test_unsupported_policy_requirements_deny(self):
        original = self.policy
        for revision, changes in enumerate(({'destinations': ('private',)},
                {'obligations': ('review:required',)}, {'resource_ceilings': (('tokens', 10),)}), 1):
            self.policy = replace(original, **changes)
            self.install(revision=revision)
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                self.deliver()
        self.write.assert_not_called()


    def test_config_requires_the_content_database_and_rejects_mixed_fixture_authority(self):
        from unittest.mock import patch
        # The tree chooses the sink; these configurations name the audit service of a commercial tree.
        self.enterContext(patch('workspaces.edition.open_tree', return_value=False))
        config = {'policy_database': str(self.root / 'configured.sqlite3'),
            'audit_socket': str(self.root / 'audit.sock'), 'audit_uid': os.getuid(),
            'capacity': 32, 'node_policy': self.config}
        # ADR 0198: without the content database there is no SQLite delivery policy.
        with self.assertRaisesRegex(ProviderDenied, 'Content delivery database required'):
            configured_content_delivery_broker(config)
        self.assertFalse((self.root / 'configured.sqlite3').exists())
        for changes in ({'restriction_revision': 0, 'policy_revisions': {}},
                        {'node_policy': None},
                        {'node_policy': {**self.config, 'server_uid': True}}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                configured_content_delivery_broker({**config, **changes}, content_database={})
        # docs/editions.md decision 5: an open-edition delivery names no audit socket and records through NullAudit;
        # an open configuration that still names an audit socket is refused like any mixed configuration.
        # The tree chooses the sink: a commercial tree refuses an open configuration, and an open tree a
        # configuration with an audit socket.
        from .edition import NullAudit
        built = []
        with patch('workspaces.content_database.open_content_delivery_policy', return_value=Mock()), \
                patch('workspaces.content_delivery.ContentDeliveryBroker',
                      side_effect=lambda policy, adapter, audit, wall: built.append(audit) or Mock()):
            opened = {key: value for key, value in config.items() if key not in ('audit_socket', 'audit_uid')}
            with patch('workspaces.edition.open_tree', return_value=True):
                configured_content_delivery_broker({**opened, 'edition': 'open'}, content_database={})
                self.assertIsInstance(built[-1], NullAudit)
                for refused in ({**config, 'edition': 'open'}, config):
                    with self.assertRaises(ProviderDenied):
                        configured_content_delivery_broker(refused, content_database={})
            with self.assertRaises(ProviderDenied):
                configured_content_delivery_broker({**opened, 'edition': 'open'}, content_database={})
            configured_content_delivery_broker(config, content_database={})
            self.assertNotIsInstance(built[-1], NullAudit)
