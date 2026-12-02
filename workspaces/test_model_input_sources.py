"""Complete-input evidence through real broker rounds and synthetic providers."""
import builtins
from copy import deepcopy
import gc
import sys
from types import ModuleType, SimpleNamespace
import weakref
import hashlib
from unittest.mock import Mock, patch
from uuid import uuid4

from .firecracker import ProviderDenied
from .model_broker import ModelLedger
from testing.model_broker_v2_fixture import (BatchTransport, ModelBrokerV2Fixture,
                                      completed, tool_event)
from .model_input_sources import model_input_sources
from .model_protocol import encode_context


class ModelInputSourceTests(ModelBrokerV2Fixture):
    def remove_round(self, number):
        self.ledger_db.execute('DELETE FROM rounds WHERE round_number=?',(number,))
        self.ledger_db.commit()

    async def pending_call(self):
        self.call_id = str(uuid4())
        self.transport = BatchTransport([completed(tool_event(self.call_id))])
        self.subject_broker = self.broker(self.transport)
        self.first = self.request(tools=[self.declaration()])
        result = await self.subject_broker.respond_v2('trusted', self.first)
        self.assertEqual(result['outcome'], 'tool_results_required')

    def snapshot(self, **changes):
        return self.subject_broker.write_source_snapshot('trusted', self.call_id,
            policy_revisions=changes.get('policy_revisions', {'company': 1}))

    async def test_entire_actual_payload_is_covered_without_storing_more_text(self):
        self.prefix['instructions'] += '\nSynthetic bot instructions and private memory.'
        self.prefix['messages'].insert(0, {'role': 'assistant', 'content': 'Earlier private answer.'})
        await self.pending_call()
        result = self.snapshot()
        self.assertTrue(result['complete'])
        self.assertEqual(len(result['sources']), 1)
        source = result['sources'][0]
        self.assertEqual(source['content_digest'], hashlib.sha256(
            encode_context(self.transport.calls[0][0])).hexdigest())
        self.assertEqual(source['access'], {'kind': 'unknown-access'})
        self.assertEqual(source['owner'], self.owner)
        self.assertNotIn('private memory', str(result))
        self.assertEqual(self.snapshot(), result)
        self.ledger.close()
        self.ledger = self.reopen_ledger()
        self.subject_broker = self.broker(self.transport)
        self.assertEqual(self.snapshot(), result)
        self.assertEqual(len(self.transport.calls), 1)

    async def test_selected_ledger_owner_preserves_complete_input_evidence(self):
        from .model_ledger_launch import SelectedModelLedger
        await self.pending_call()
        expected = self.snapshot()
        factory, guard = Mock(), Mock()
        selected = SelectedModelLedger(self.ledger, factory, guard)
        self.subject_broker.ledger = selected
        self.assertEqual(self.snapshot(), expected)
        factory.close.assert_not_called()
        guard.close.assert_not_called()
        self.assertEqual(self.snapshot(), expected)

    def selected_owner(self, ledger=None):
        from .model_ledger_launch import SelectedModelLedger
        return SelectedModelLedger(self.ledger if ledger is None else ledger, Mock(), Mock())

    async def test_selected_owner_keeps_all_identity_and_binding_refusals(self):
        await self.pending_call()
        selected = self.selected_owner()
        changes = [{'owner': {**self.owner, key: str(uuid4())}}
                   for key in ('tenant', 'subject', 'workspace')]
        changes += [{key: 2 if key == 'generation' else str(uuid4())}
                    for key in ('run', 'message', 'generation')]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                model_input_sources(selected, self.policy_store, {**deepcopy(self.grant), **change},
                    through_round=1, policy_revisions={'company': 1})
        selected.factory.close.assert_not_called()
        selected.guard.close.assert_not_called()

    async def test_arbitrary_proxies_and_malformed_selected_owners_are_refused(self):
        from .model_ledger_launch import SelectedModelLedger
        await self.pending_call()
        class Proxy:
            def __getattr__(self, name):
                raise AssertionError('Arbitrary delegation must not run.')
        class Spoof(Proxy):
            @property
            def __class__(self):
                return ModelLedger
        # isinstance alone can trust a spoofed __class__; no actual ledger is borrowed here.
        self.assertTrue(isinstance(Spoof(), ModelLedger))
        malformed = [Proxy(), Spoof(), object.__new__(SelectedModelLedger),
                     SelectedModelLedger(object(), Mock(), Mock()),
                     SelectedModelLedger(Proxy(), Mock(), Mock()),
                     SelectedModelLedger(Spoof(), Mock(), Mock()),
                     SelectedModelLedger(self.ledger, None, Mock()),
                     SelectedModelLedger(self.ledger, Mock(), None)]
        for name in ('ledger', 'factory', 'guard'):
            owner = self.selected_owner()
            del owner.__dict__[name]
            malformed.append(owner)
        with patch.object(self.ledger, 'transaction', side_effect=AssertionError('Record access occurred.')):
            for owner in malformed:
                with self.subTest(owner_type=type(owner).__name__), self.assertRaisesRegex(
                        ProviderDenied, 'Complete model input evidence unavailable'):
                    model_input_sources(owner, self.policy_store, self.grant,
                        through_round=1, policy_revisions={'company': 1})

    async def test_missing_or_changed_selected_producer_fails_without_backend_import(self):
        from . import model_ledger_launch as producer
        await self.pending_call()
        selected = self.selected_owner()
        canonical = 'workspaces.model_ledger_launch'
        for value in (None, ModuleType(canonical), SimpleNamespace(SelectedModelLedger=type(selected))):
            with self.subTest(producer=value), patch.dict(sys.modules, {canonical: value}):
                with self.assertRaises(ProviderDenied):
                    model_input_sources(selected, self.policy_store, self.grant,
                        through_round=1, policy_revisions={'company': 1})
        # A previous instance is not the concrete class of a reloaded producer.
        with patch.object(producer, 'SelectedModelLedger', object), self.assertRaises(ProviderDenied):
            model_input_sources(selected, self.policy_store, self.grant,
                through_round=1, policy_revisions={'company': 1})

    async def test_sqlite_evidence_never_imports_the_optional_selected_producer(self):
        await self.pending_call()
        expected = self.snapshot()
        original = builtins.__import__
        def checked_import(name, *args, **kwargs):
            if 'model_ledger_launch' in name or name == 'psycopg':
                raise AssertionError('SQLite evidence imported an optional producer.')
            return original(name, *args, **kwargs)
        with patch.dict(sys.modules, {'workspaces.model_ledger_launch': None}), \
                patch('builtins.__import__', side_effect=checked_import):
            self.assertEqual(self.snapshot(), expected)
            with self.assertRaises(ProviderDenied):
                model_input_sources(object(), self.policy_store, self.grant,
                    through_round=1, policy_revisions={'company': 1})

    def test_borrowed_view_holds_its_owner_and_propagates_body_errors_without_closing(self):
        from inspect import signature
        from .model_input_ledger import ModelInputLedgerView, checked_model_input_ledger
        for error in (None, RuntimeError('body failure'), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                selected = self.selected_owner()
                factory, guard = selected.factory, selected.guard
                reference = weakref.ref(selected)
                view: ModelInputLedgerView = checked_model_input_ledger(selected)
                signature(ModelInputLedgerView.__enter__).bind(view)
                signature(ModelInputLedgerView.__exit__).bind(view, None, None, None)
                del selected
                gc.collect()
                self.assertIsNotNone(reference())
                try:
                    with view as ledger:
                        self.assertIs(ledger, self.ledger)
                        self.assertIsNotNone(reference())
                        if error is not None:
                            raise error
                except BaseException as caught:
                    self.assertIs(caught, error)
                else:
                    self.assertIsNone(error)
                factory.close.assert_not_called()
                guard.close.assert_not_called()
                self.assertIsNotNone(reference())
                del view
                gc.collect()
                self.assertIsNone(reference())
                self.assertEqual(self.ledger_db.execute('SELECT tenant FROM budget').fetchone()[0],
                                 self.owner['tenant'])

    def test_real_ledger_subclasses_keep_the_existing_borrow_contract(self):
        from .model_input_ledger import checked_model_input_ledger
        class DerivedLedger(ModelLedger):
            pass
        ledger = DerivedLedger.from_records(self.backend(self.namespace(self.owner['tenant'])), self.owner['tenant'],
                                            attempt_limit=10)
        self.addCleanup(ledger.close)
        for owner in (ledger, self.selected_owner(ledger)):
            with self.subTest(owner=type(owner).__name__), checked_model_input_ledger(owner) as checked:
                self.assertIs(checked, ledger)
        self.assertEqual(ledger.records.budget()[0], 100000)

    async def test_selected_snapshot_body_errors_keep_the_owner_usable(self):
        await self.pending_call()
        expected = self.snapshot()
        selected = self.selected_owner()
        for error in (RuntimeError('policy read failed'), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__), patch.object(
                    self.policy_store, 'find_policy_input', side_effect=error):
                with self.assertRaises(type(error)) as caught:
                    model_input_sources(selected, self.policy_store, self.grant,
                        through_round=1, policy_revisions={'company': 1})
                self.assertIs(caught.exception, error)
            selected.factory.close.assert_not_called()
            selected.guard.close.assert_not_called()
            self.assertEqual(model_input_sources(selected, self.policy_store, self.grant,
                through_round=1, policy_revisions={'company': 1}), expected)

    async def test_guest_file_result_and_all_earlier_inputs_remain_covered(self):
        await self.pending_call()
        first = self.snapshot()
        new_call = str(uuid4())
        def newer_policy(grant, metadata):
            return {**self.policy_context(grant, metadata),
                    'policy_revisions': {'company': 2}, 'current_policy_revisions': {'company': 2}}
        self.subject_broker.policy_adapter = newer_policy
        self.transport.batches.append(completed(tool_event(new_call)))
        request = self.request(2, tools=[self.declaration()], segment=[{
            'role': 'tool', 'tool_call_id': self.call_id, 'name': 'terminal',
            'content': 'Synthetic private memory.md content read in guest'}])
        result = await self.subject_broker.respond_v2('trusted', request)
        self.assertEqual(result['outcome'], 'tool_results_required')
        with self.assertRaises(ProviderDenied): self.snapshot()  # Already resolved.
        self.call_id = new_call
        snapshot = self.snapshot(policy_revisions={'company': 2})
        self.assertEqual(len(snapshot['sources']), 2)
        self.assertIn(first['sources'][0], snapshot['sources'])
        self.assertEqual({s['policy_revisions']['company'] for s in snapshot['sources']}, {1, 2})
        self.assertEqual({source['content_digest'] for source in snapshot['sources']}, {
            hashlib.sha256(encode_context(payload)).hexdigest() for payload, _ in self.transport.calls})
        # Losing an earlier round must not yield a partial complete snapshot.
        self.remove_round(1)
        with self.assertRaises(ProviderDenied): self.snapshot()

    async def test_snapshot_is_available_inside_a_host_tool_before_round_finishes(self):
        call_id, snapshots = str(uuid4()), []
        def execute(grant, request, call):
            snapshots.append(broker.write_source_snapshot('trusted', call['id'],
                                                          policy_revisions={'company': 1}))
            return 'synthetic tool result'
        _, tools = self.host_tools(execute=execute)
        transport = BatchTransport([completed(tool_event(call_id, 'browser.read'))])
        broker = self.broker(transport, host_tools=tools)
        result = await broker.respond_v2('trusted', self.request())
        self.assertEqual(result['outcome'], 'tool_results_required')
        self.assertEqual(len(snapshots), 1)
        self.assertTrue(snapshots[0]['complete'])
        with self.assertRaises(ProviderDenied):
            broker.write_source_snapshot('trusted', call_id, policy_revisions={'company': 1})

    async def test_older_input_evidence_is_preserved_under_current_policy(self):
        await self.pending_call()
        original = self.snapshot()
        self.assertEqual(self.snapshot(policy_revisions={'company': 2}), original)
        self.assertEqual(original['sources'][0]['policy_revisions'], {'company': 1})
        self.assertEqual(original['sources'][0]['access'], {'kind': 'unknown-access'})

    async def test_missing_policy_or_changed_revision_keys_fail_closed(self):
        await self.pending_call()
        with self.assertRaises(ProviderDenied): self.snapshot(policy_revisions={'different': 2})
        original = self.policy_store.find_policy_input(self.first['request'])
        with self.subTest('conflicting historical admission'):
            self.policy_store.find_policy_input = Mock(return_value={
                **original, 'current_policy_revisions': {'company': 2}})
            with self.assertRaises(ProviderDenied): self.snapshot(policy_revisions={'company': 2})
        self.policy_store.find_policy_input = Mock(return_value=None)
        with self.assertRaises(ProviderDenied): self.snapshot()

    async def test_foreign_run_or_workspace_cannot_reuse_ledger(self):
        await self.pending_call()
        for key in ('run', 'owner', 'generation', 'message'):
            grant = deepcopy(self.grant)
            grant[key] = ({**self.owner, 'workspace': str(uuid4())} if key == 'owner'
                          else 2 if key == 'generation' else str(uuid4()))
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                model_input_sources(self.ledger, self.policy_store, grant,
                    through_round=1, policy_revisions={'company': 1})

    async def test_unobserved_guest_or_duplicate_call_cannot_select_inputs(self):
        await self.pending_call()
        original = deepcopy(self.records)
        with self.assertRaises(ProviderDenied):
            self.subject_broker.write_source_snapshot('trusted', str(uuid4()), policy_revisions={'company': 1})
        self.records[0]['origin'] = 'guest-declared'
        with self.assertRaises(ProviderDenied): self.snapshot()
        self.records[:] = original + original
        with self.assertRaises(ProviderDenied): self.snapshot()

    async def test_reservation_or_invalid_digest_is_not_input_evidence(self):
        await self.pending_call()
        for column, value in [('state', 'reserved'), ('payload_digest', '')]:
            old = self.ledger_db.execute(f'SELECT {column} FROM rounds').fetchone()[0]
            self.ledger_db.execute(f'UPDATE rounds SET {column}=?', (value,))
            with self.subTest(column=column), self.assertRaises(ProviderDenied): self.snapshot()
            self.ledger_db.execute(f'UPDATE rounds SET {column}=?', (old,))

    async def test_revocation_during_read_cannot_return_snapshot(self):
        await self.pending_call()
        self.subject_broker.authorize = Mock(side_effect=[deepcopy(self.grant), ProviderDenied('Revoked')])
        with self.assertRaises(ProviderDenied): self.snapshot(policy_revisions={'company': 2})
