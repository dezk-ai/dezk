"""The bot store on real PostgreSQL content records (ADR 0198, an internal change: no SQLite store)."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase
from psycopg import sql

from .bot_records import ASSISTANT_MARK_BATCH_LIMIT, BotOperation
from .bot_records_postgresql import PostgreSQLBotRecords
from .bot_store import BotStore, DEFAULT_NAME, _owner_tenant, stored
from .content_records_postgresql import ConcurrentContentRecords, PostgreSQLContentRecords, tenant_lock_key
from .firecracker import ProviderDenied
from .runtime_postgresql_schema import forget_verified_schemas
from testing.service_schema_test_support import ServiceDatabaseFixture
from control_plane import dezk_env


NATIVE = (settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
          and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))


class BotDatabaseFixture(ServiceDatabaseFixture):
    fixture_service, fixture_schema = 'content-service', 'content_service'
    databases = {'default'}

    def backend(self, *, connect=None, **changes):
        return PostgreSQLBotRecords(PostgreSQLContentRecords(connect or self.connect,
            **(dict(database_identity=self.identity, store=self._content_store_identity,
                    runtime_role=self.role) | changes)))

    def bootstrap_bots(self):
        self.bootstrap_service()
        self._content_store_identity = self.store


@skipUnless(NATIVE, 'Requires isolated verified-TLS PostgreSQL.')
class BotStoreTests(BotDatabaseFixture, SimpleTestCase):

    def setUp(self):
        SimpleTestCase.setUp(self)
        self.bootstrap_bots()
        self.platform = str(uuid4())
        self.store = BotStore.from_records(self.backend(), platform_version=self.platform)
        self.addCleanup(self.store.close)
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.other = self.owner | {'subject': str(uuid4())}

    def other_store(self):
        return BotStore.from_records(self.backend(), platform_version=self.platform)

    def test_mark_retention_preserves_native_nan_equality(self):
        name = str(uuid4())
        self.store.assistant_mark(self.owner, name, [], closed=True, now=float('nan'))
        self.assertEqual(self.store.assistant_forget_marks(self.owner['tenant'], [(name, float('nan'))]), {name})

    def test_current_binding_and_extra_role_privileges_refuse_before_read(self):
        for changes in (dict(database_identity=str(uuid4())), dict(store=str(uuid4())), dict(epoch=2)):
            with self.assertRaises(ProviderDenied):
                self.backend(**changes)
        self.operator.execute(sql.SQL('GRANT DELETE ON content_service.bot_versions TO {}').format(sql.Identifier(self.role)))
        forget_verified_schemas()  # Grant drift is found when the service restarts.
        try:
            with self.assertRaises(ProviderDenied):
                self.store.list(self.owner)
        finally:
            self.operator.execute(sql.SQL('REVOKE DELETE ON content_service.bot_versions FROM {}').format(sql.Identifier(self.role)))

    def test_inactive_copy_keeps_versions_shares_and_pending_proposals(self):
        bot = self.store.create(self.owner, name='Original', instructions='First')
        self.store.update(self.owner, bot['id'], name='Renamed', instructions='Second')
        self.store.share(self.owner, bot['id'], self.other['subject'])
        proposal = self.propose(bot, 'Third')
        checked = self.store.records._records
        with patch.object(checked, 'connect', wraps=checked.connect) as opened:
            granted = self.store.grant_version(self.other, bot['id'], bot['bot_version'])
        self.assertEqual(granted['instructions'], 'First')
        self.assertEqual(opened.call_count, 1,
                         'A bot grant view must use one checked connection for all invocation checks.')
        with self.inactive_copy() as connect:
            restored = BotStore.from_records(self.backend(connect=connect), platform_version=self.platform)
            try:
                self.assertEqual(restored.version(bot['bot_version'])['instructions'], 'First')
                self.assertEqual(restored.current(self.other, bot['id'])['name'], 'Renamed')
                with self.assertRaises(ProviderDenied):
                    restored.current(self.other | {'tenant': str(uuid4())}, bot['id'])
                restored.decide_instruction_proposal(self.owner, proposal['id'], True)
                self.assertEqual(restored.current(self.owner, bot['id'])['instructions'], 'Third')
            finally:
                restored.close()
        self.assertEqual(self.store.current(self.owner, bot['id'])['instructions'], 'Second')
        self.assertEqual(self.store.instruction_proposal(self.owner, proposal['id'])['state'], 'pending')

    def test_lost_default_commit_reply_reconciles_without_another_version(self):
        records = self.store.records._records
        transaction = records.transaction
        @contextmanager
        def lost_reply(*, readonly=False):
            with transaction(readonly=readonly):
                yield
            if not readonly:
                raise OSError('Synthetic lost durable default reply.')
        with patch.object(records, 'transaction', lost_reply), self.assertRaises(OSError):
            self.store.default(self.owner)
        reopened = self.other_store()
        try:
            identifier = reopened.default(self.owner)
            self.assertEqual([row['id'] for row in reopened.list(self.owner)], [identifier])
            self.assertEqual(self.operator.execute('SELECT count(*) FROM content_service.bot_versions WHERE bot=%s', (identifier,)).fetchone()[0], 1)
        finally:
            reopened.close()

    def test_assistant_calls_are_answered_failed_expired_and_purged_once(self):
        """ADR 0209: the assistant call records on PostgreSQL, which the composed content tests run in process."""
        from . import assistant_contract as contract
        from .assistant_contract import ADMIN, AssistantContractError
        bot = self.store.ensure_assistants(self.owner, [ADMIN])[ADMIN]
        key, conversation, now = contract.company_key('control-plane-secret', self.owner['tenant']), str(uuid4()), 10**6
        def record(**changes):
            return self.store.assistant_record(self.owner, **(dict(bot=bot, conversation=conversation, run='run',
                call=str(uuid4()), name='list_records', arguments={'kind': 'members'}, outside=[], held=False,
                key=key, now_ms=now) | changes))
        answered, failed, expired = record(), record(), record(held=True)
        self.assertEqual(record(call=answered['call']), answered)
        with self.assertRaises(ProviderDenied):
            record(call=answered['call'], run='another run')
        self.assertEqual([event['call'] for event in self.store.assistant_pending(self.owner, now_ms=now)],
                         sorted(event['call'] for event in (answered, failed, expired)))
        self.assertEqual(self.store.assistant_pending(self.other, now_ms=now), [])
        answer = contract.sign_answer(key, self.owner['tenant'], self.owner['subject'], call=answered['call'],
                                      name='list_records', status='ok', content='{"rows":[]}')
        self.assertEqual(self.store.assistant_accept(self.owner, answer, now_ms=now), answer)
        self.assertEqual(self.store.assistant_accept(self.owner, answer, now_ms=now), answer)
        self.assertEqual(self.store.assistant_fail(self.owner, failed['call'], now_ms=now), 'failed')
        self.assertEqual(self.store.assistant_poll(self.owner, expired['call'],
                                                   now_ms=expired['deadline_at_ms'])['state'], 'expired')
        self.assertEqual(self.store.assistant_poll(self.owner, answered['call'], now_ms=now)['answer'], answer)
        self.assertTrue(self.store.assistant_marks(self.owner, conversation)['closed'])
        self.store.assistant_purge(now=now / 1000 + 3601)
        for event in (answered, failed, expired):
            with self.subTest(call=event['call']), self.assertRaises(AssistantContractError):
                self.store.assistant_poll(self.owner, event['call'], now_ms=now)
        # Recording a new call purges assistant calls older than an hour in the same transaction.
        old = record(now_ms=now)
        fresh = record(now_ms=now + 3601 * 1000)
        with self.assertRaises(AssistantContractError):
            self.store.assistant_poll(self.owner, old['call'], now_ms=now)
        self.assertEqual(self.store.assistant_poll(self.owner, fresh['call'], now_ms=now + 3601 * 1000)['state'], 'pending')

    def propose(self, bot, text='Answer in one line.', owner=None):
        owner = owner or self.owner
        version = self.store.current(owner, bot['id'])['bot_version']
        return self.store.propose_instructions(owner, bot['id'], version, text, 'The user asked for brevity.',
                                               str(uuid4()))

    def test_failed_definition_edit_does_not_save_its_icon(self):
        bot = self.store.create(self.owner, name='Original', icon='briefcase')
        with self.assertRaises(ProviderDenied):
            self.store.update(self.owner, bot['id'], name='', icon='chart')
        self.assertEqual(self.store.current(self.owner, bot['id'])['name'], 'Original')
        self.assertEqual(self.store.list(self.owner)[0]['icon'], 'briefcase')

    def test_disclosure_retention_keeps_foreign_or_changed_marks(self):
        conversation = str(uuid4())
        self.store.assistant_mark(self.owner, conversation, [], closed=True, now=1)
        page = self.store.assistant_marks_page(self.owner['tenant'])
        self.assertEqual(page, [(conversation, 1)])
        self.store.assistant_mark(self.owner, conversation, [], now=2)
        self.assertEqual(self.store.assistant_forget_marks(self.owner['tenant'], page), set())
        foreign = self.owner | {'tenant': str(uuid4())}
        self.assertEqual(self.store.assistant_marks_page(foreign['tenant']), [])
        self.assertEqual(self.store.assistant_forget_marks(foreign['tenant'], [(conversation, 2)]), set())
        self.assertTrue(self.store.assistant_marks(self.owner, conversation)['closed'])
        self.assertEqual(self.store.assistant_forget_marks(self.owner['tenant'], [(conversation, 2)]), {conversation})
        self.assertEqual(self.store.assistant_marks(self.owner, conversation), {'outside': [], 'closed': False})

    def test_mark_retention_preserves_duplicate_stale_foreign_and_held_results(self):
        first, second, held, foreign_name, missing = (str(uuid4()) for _ in range(5))
        foreign = self.owner | {'tenant': str(uuid4())}
        for name in (first, second, held):
            self.store.assistant_mark(self.owner, name, [], closed=True, now=1)
        self.store.assistant_mark(self.owner, held, [], closed=True, now=2)
        self.store.assistant_mark(foreign, foreign_name, [], closed=True, now=1)
        result = self.store.assistant_forget_marks(self.owner['tenant'], [
            (first, 0), (first, 1), (first, 1), (second, 1), (second, 0),
            (foreign_name, 1), (held, 1), (missing, 1)])
        self.assertIs(type(result), set)
        self.assertEqual(result, {first, second})
        self.assertTrue(self.store.assistant_marks(self.owner, held)['closed'])
        self.assertTrue(self.store.assistant_marks(foreign, foreign_name)['closed'])

    def test_mark_retention_numeric_bind_comparisons(self):
        cases = [(0.0, -0.0, True), (1.5, 1, False), (2, 2.0, True),
                 (float('inf'), float('inf'), True), (float('-inf'), float('-inf'), True),
                 (2, float('nan'), False), (float(2**53), 2**53+1, True)]
        for recorded, requested, matches in cases:
            with self.subTest(stored=recorded, requested=requested):
                name = str(uuid4())
                self.store.assistant_mark(self.owner, name, [], closed=True, now=recorded)
                self.assertEqual(self.store.assistant_forget_marks(self.owner['tenant'], [(name, requested)]),
                                 {name} if matches else set())
                self.assertEqual(self.store.assistant_marks(self.owner, name)['closed'], not matches)

    def test_mark_retention_empty_and_invalid_pages_issue_no_delete(self):
        name = str(uuid4())
        self.store.assistant_mark(self.owner, name, [], closed=True, now=1)
        with patch.object(self.store.records, 'execute', wraps=self.store.records.execute) as execute:
            self.assertEqual(self.store.assistant_forget_marks(self.owner['tenant'], []), set())
            for marks in ([(name, 1), ('invalid', 1)], [(name, None)], [(name, True)],
                          [(name, 1)]*129, ((name, 1),)):
                with self.subTest(marks=marks), self.assertRaises(ProviderDenied):
                    self.store.assistant_forget_marks(self.owner['tenant'], marks)
        self.assertFalse(any(call.args[0] == BotOperation.ASSISTANT_FORGET_MARKS_DELETE
                             for call in execute.call_args_list))
        self.assertTrue(self.store.assistant_marks(self.owner, name)['closed'])

    def test_mark_retention_rolls_back_a_statement_failure(self):
        names = [str(uuid4()) for _ in range(3)]
        for name in names:
            self.store.assistant_mark(self.owner, name, [], closed=True, now=1)
        before = self.store.assistant_marks_page(self.owner['tenant'])
        original = self.store.records.execute
        def failed(operation, parameters=()):
            rows = original(operation, parameters)
            if operation == BotOperation.ASSISTANT_FORGET_MARKS_DELETE:
                rows.fetchall()
                raise OSError('Synthetic failure after DELETE, before commit.')
            return rows
        with patch.object(self.store.records, 'execute', side_effect=failed), self.assertRaises(ProviderDenied):
            self.store.assistant_forget_marks(self.owner['tenant'], before)
        self.assertEqual(self.store.assistant_marks_page(self.owner['tenant']), before)
        self.assertTrue(all(self.store.assistant_marks(self.owner, name)['closed'] for name in names))

    def test_mark_retention_deletes_a_full_page_with_one_closed_operation(self):
        names = {str(uuid4()) for _ in range(128)}
        for name in names:
            self.store.assistant_mark(self.owner, name, [], closed=True, now=1)
        page = self.store.assistant_marks_page(self.owner['tenant'])
        with patch.object(self.store.records, 'execute', wraps=self.store.records.execute) as execute:
            self.assertEqual(self.store.assistant_forget_marks(self.owner['tenant'], page), names)
        deletes = [call for call in execute.call_args_list
                   if call.args[0] == BotOperation.ASSISTANT_FORGET_MARKS_DELETE]
        self.assertEqual(len(deletes), 1)
        self.assertEqual(self.store.assistant_marks_page(self.owner['tenant']), [])

    def test_mark_delete_padding_has_no_match_when_every_pair_is_null(self):
        name = str(uuid4())
        self.store.assistant_mark(self.owner, name, [], closed=True, now=1)
        with self.store.records.operation(), self.store.records.transaction():
            rows = self.store.records.execute(BotOperation.ASSISTANT_FORGET_MARKS_DELETE,
                                              (None,) * (3 * ASSISTANT_MARK_BATCH_LIMIT)).fetchall()
            self.assertEqual(rows, [])
        self.assertTrue(self.store.assistant_marks(self.owner, name)['closed'])

    def test_mark_retention_rolls_back_a_result_conversion_failure(self):
        name = str(uuid4())
        self.store.assistant_mark(self.owner, name, [], closed=True, now=1)
        original = self.store.records.execute
        failure = OSError('Synthetic result conversion failure.')
        class InvalidRow:
            def __getitem__(self, key):
                raise failure
        class InvalidRows:
            def __init__(self, cursor):
                self.cursor = cursor
            def fetchall(self):
                # Pin production fetch-before-conversion, not a cursor-read failure.
                self.cursor.fetchall()
                return [InvalidRow()]
        def converted(operation, parameters=()):
            rows = original(operation, parameters)
            return InvalidRows(rows) if operation == BotOperation.ASSISTANT_FORGET_MARKS_DELETE else rows
        with patch.object(self.store.records, 'execute', side_effect=converted), self.assertRaises(
                ProviderDenied) as caught:
            self.store.assistant_forget_marks(self.owner['tenant'], [(name, 1)])
        chain, error = [], caught.exception
        while error is not None and error not in chain:
            chain.append(error)
            error = error.__cause__ or error.__context__
        self.assertTrue(any(error is failure for error in chain), chain)
        self.assertTrue(self.store.assistant_marks(self.owner, name)['closed'])

    def test_independent_connections_create_only_one_default(self):
        from threading import Barrier
        other = self.other_store()
        self.addCleanup(other.close)
        barrier = Barrier(2)
        def create(store):
            barrier.wait(timeout=5)
            return store.default(self.owner)
        with ThreadPoolExecutor(max_workers=2) as pool:
            identities = list(pool.map(create, (self.store, other)))
        self.assertEqual(identities[0], identities[1])
        self.assertEqual(len(self.store.list(self.owner)), 1)
        self.assertEqual(self.operator.execute('SELECT count(*) FROM content_service.bot_versions WHERE bot=%s', (identities[0],)).fetchone()[0], 1)
        # ADR 0276 amendment of 2026-11-10: over records with a transaction for each thread, one
        # store serves threads at the same time: a read ends while another thread's operation is open.
        shared = BotStore.from_records(PostgreSQLBotRecords(ConcurrentContentRecords(self.connect,
            database_identity=self.identity, store=self._content_store_identity, runtime_role=self.role)),
            platform_version=self.platform)
        self.addCleanup(shared.close)
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            with shared.lock, shared.records.operation(readonly=True):
                self.assertEqual(pool.submit(shared.default, self.owner).result(timeout=5), identities[0])
        finally:
            pool.shutdown(wait=False)
        # A first default that loses the pinned version to another tenant's claim takes a version of its own.
        owner, execute, lied = self.owner | {'tenant': str(uuid4())}, self.store.records.execute, []
        def unclaimed_once(operation, parameters=()):
            if operation is BotOperation.DEFAULT_SELECT_2 and not lied:
                lied.append(operation)
                parameters = (str(uuid4()),)
            return execute(operation, parameters)
        with patch.object(self.store.records, 'execute', side_effect=unclaimed_once):
            created = self.store.default(owner)
        self.assertEqual(lied, [BotOperation.DEFAULT_SELECT_2])
        self.assertNotEqual(self.store.current(owner, created)['bot_version'], self.platform)

    def test_independent_edits_preserve_both_changed_fields(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        bot = self.store.create(self.owner, name='Before', instructions='Before')
        other = self.other_store()
        self.addCleanup(other.close)
        barrier = Barrier(2)
        def edit(values):
            store, change = values
            barrier.wait(timeout=5)
            return store.update(self.owner, bot['id'], **change)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(edit, ((self.store, {'name': 'After'}), (other, {'instructions': 'After'}))))
        current = self.store.current(self.owner, bot['id'])
        self.assertEqual((current['name'], current['instructions']), ('After', 'After'))
        self.assertEqual(self.operator.execute('SELECT count(*) FROM content_service.bot_versions WHERE bot=%s', (bot['id'],)).fetchone()[0], 3)

    def test_an_approved_proposal_is_a_new_version_with_the_proposed_text(self):
        """ADR 0052 amendment 2026-10-08."""
        bot = self.store.create(self.owner, name='Clerk', instructions='Be thorough.', tools=['terminal'])
        self.store.update(self.owner, bot['id'], catalog_skills=True)
        proposal = self.propose(bot)
        self.assertEqual(proposal['state'], 'pending')
        self.assertEqual(self.store.current(self.owner, bot['id'])['instructions'], 'Be thorough.')
        seen = self.store.instruction_proposal(self.owner, proposal['id'])
        self.assertEqual((seen['current'], seen['proposed'], seen['state']),
                         ('Be thorough.', 'Answer in one line.', 'pending'))
        decided = self.store.decide_instruction_proposal(self.owner, proposal['id'], True)
        current = self.store.current(self.owner, bot['id'])
        self.assertEqual((decided['state'], current['instructions'], current['tools'], current['name']),
                         ('approved', 'Answer in one line.', ['terminal'], 'Clerk'))
        self.assertEqual(decided['applied_version'], current['bot_version'])
        self.assertIs(current['catalog_skills'], True)  # Kept by the new version
        with self.assertRaisesRegex(ProviderDenied, 'no longer waiting'):
            self.store.decide_instruction_proposal(self.owner, proposal['id'], False)
        # Create proposals share the table via CREATE_PREFIX, survive instruction edits, and create on approve.
        c1 = self.store.propose_create(self.owner, bot['id'], current['bot_version'], name='Clerk',
                                       instructions='Track news.', icon='chart', reason='Import 1.',
                                       conversation=str(uuid4()))
        c2 = self.store.propose_create(self.owner, bot['id'], current['bot_version'], name='Digest',
                                       instructions='Daily summary.', icon=None, reason='Import 2.',
                                       conversation=str(uuid4()))
        self.assertEqual(self.store.instruction_proposal(self.owner, c1['id'])['state'], 'pending')
        self.assertEqual(self.store.instruction_proposal(self.owner, c2['id'])['state'], 'pending')
        c1_decided = self.store.decide_instruction_proposal(self.owner, c1['id'], True)
        self.assertEqual((c1_decided['kind'], c1_decided['state'], c1_decided['created_name'], c1_decided['icon']),
                         ('create', 'approved', 'Clerk 2', 'chart'))
        created_bot = self.store.current(self.owner, c1_decided['created_bot'])
        self.assertEqual((created_bot['name'], created_bot['instructions']), ('Clerk 2', 'Track news.'))
        self.assertEqual(self.store.decide_instruction_proposal(self.owner, c2['id'], False)['state'], 'declined')

    def test_a_declined_superseded_or_stale_proposal_changes_nothing(self):
        bot = self.store.create(self.owner, name='Clerk', instructions='Be thorough.')
        first = self.propose(bot, 'First idea.')
        second = self.propose(bot, 'Second idea.')
        self.assertEqual(self.store.instruction_proposal(self.owner, first['id'])['state'], 'superseded')
        self.assertEqual(self.store.decide_instruction_proposal(self.owner, second['id'], False)['state'],
                         'declined')
        third = self.propose(bot, 'Third idea.')
        self.store.update(self.owner, bot['id'], instructions='Edited by hand.')
        self.assertEqual(self.store.instruction_proposal(self.owner, third['id'])['state'], 'stale')
        with self.assertRaisesRegex(ProviderDenied, 'changed since this proposal'):
            self.store.decide_instruction_proposal(self.owner, third['id'], True)
        self.assertEqual(self.store.current(self.owner, bot['id'])['instructions'], 'Edited by hand.')
        # Instruction edits on the proposing bot neither supersede nor stale pending create proposals.
        create_p = self.store.propose_create(self.owner, bot['id'], self.store.current(self.owner, bot['id'])['bot_version'],
                                             name='Sidekick', instructions='Help.', icon='inbox', reason='Import.',
                                             conversation=str(uuid4()))
        self.propose(bot, 'Fourth idea.')
        self.assertEqual(self.store.instruction_proposal(self.owner, create_p['id'])['state'], 'pending')
        self.store.update(self.owner, bot['id'], instructions='Edited again.')
        self.assertEqual(self.store.instruction_proposal(self.owner, create_p['id'])['state'], 'pending')

    def test_only_the_bots_creator_receives_or_decides_proposals(self):
        bot = self.store.create(self.other, name='Shared', instructions='Theirs.')
        self.store.share(self.other, bot['id'], self.owner['subject'])
        version = self.store.current(self.owner, bot['id'])['bot_version']
        with self.assertRaisesRegex(ProviderDenied, 'Agent not found'):
            self.store.propose_instructions(self.owner, bot['id'], version, 'Mine now.', 'x', str(uuid4()))
        own = self.store.create(self.owner, name='Own', instructions='Mine.')
        proposal = self.propose(own)
        with self.assertRaisesRegex(ProviderDenied, 'Proposal not found'):
            self.store.instruction_proposal(self.other, proposal['id'])
        with self.assertRaisesRegex(ProviderDenied, 'Proposal not found'):
            self.store.decide_instruction_proposal(self.other, proposal['id'], True)
        with self.assertRaisesRegex(ProviderDenied, 'Agent not found'):
            self.store.propose_create(self.owner, bot['id'], version, name='Hijack', instructions='x',
                                      reason='x', conversation=str(uuid4()))
        own_create = self.store.propose_create(self.owner, own['id'], self.store.current(self.owner, own['id'])['bot_version'],
                                               name='Private', instructions='x', reason='x', conversation=str(uuid4()))
        with self.assertRaisesRegex(ProviderDenied, 'Proposal not found'):
            self.store.decide_instruction_proposal(self.other, own_create['id'], True)

    def test_an_appended_rule_follows_the_current_instructions(self):
        """Iteration 669: the bot copied platform guidance into a replacement."""
        bot = self.store.create(self.owner, name='Clerk', instructions='Be thorough.\n')
        version = self.store.current(self.owner, bot['id'])['bot_version']
        proposal = self.store.propose_instructions(self.owner, bot['id'], version, '  End with: Checked.  ',
                                                   'Asked.', str(uuid4()), mode='append')
        self.assertEqual(self.store.instruction_proposal(self.owner, proposal['id'])['proposed'],
                         'Be thorough.\n\nEnd with: Checked.')
        empty = self.store.create(self.owner, name='Blank', instructions='')
        version = self.store.current(self.owner, empty['id'])['bot_version']
        proposal = self.store.propose_instructions(self.owner, empty['id'], version, 'End with: Checked.',
                                                   'Asked.', str(uuid4()), mode='append')
        self.assertEqual(self.store.instruction_proposal(self.owner, proposal['id'])['proposed'], 'End with: Checked.')
        with self.assertRaisesRegex(ProviderDenied, 'mode'):
            self.store.propose_instructions(self.owner, empty['id'], version, 'x', 'r', str(uuid4()), mode='merge')

    def test_a_decided_proposal_is_announced_once_to_the_next_turn(self):
        bot = self.store.create(self.owner, name='Clerk', instructions='Be brief.')
        version = self.store.current(self.owner, bot['id'])['bot_version']
        conversation, first, second = (str(uuid4()) for _ in range(3))
        proposal = self.store.propose_instructions(self.owner, bot['id'], version, 'Sign off.', 'r', conversation,
                                                   mode='append')
        self.assertEqual(self.store.proposal_outcomes(self.owner, conversation, first, announce=True), {})
        self.store.decide_instruction_proposal(self.owner, proposal['id'], True)
        self.assertEqual(self.store.proposal_outcomes(self.owner, conversation, first, announce=False), {})
        self.assertEqual(self.store.proposal_outcomes(self.owner, conversation, first, announce=True),
                         {first: ['approved']})
        self.assertEqual(self.store.proposal_outcomes(self.owner, conversation, second, announce=True),
                         {first: ['approved']})
        self.assertEqual(self.store.proposal_outcomes(self.other, conversation, second, announce=True), {})
        self.assertEqual(self.store.proposal_outcomes(self.owner, str(uuid4()), second, announce=True), {})
        # ADR 0276 amendment of 2026-11-10: the announce writes only when a decided proposal waits, and
        # then waits only for writers of the owner's tenant; an existing default is read without a write.
        default, outcomes = self.store.default(self.owner), {first: ['approved']}
        for tenant, decided, waits in ((str(uuid4()), True, False), (self.owner['tenant'], False, False),
                                       (self.owner['tenant'], True, True)):
            if decided:
                version = self.store.current(self.owner, bot['id'])['bot_version']
                self.store.decide_instruction_proposal(self.owner, self.store.propose_instructions(
                    self.owner, bot['id'], version, str(uuid4()), 'r', conversation, mode='append')['id'], True)
            with self.subTest(tenant=tenant == self.owner['tenant'], decided=decided), self.operator.transaction():
                self.operator.execute('SELECT singleton FROM content_service.configuration FOR SHARE')
                self.operator.execute('SELECT pg_advisory_xact_lock(%s)', (tenant_lock_key(tenant),))
                if waits:
                    with self.assertRaises(ProviderDenied):
                        self.store.proposal_outcomes(self.owner, conversation, str(uuid4()), announce=True)
                else:
                    outcomes = outcomes | ({second: ['approved']} if decided else {})
                    self.assertEqual(self.store.proposal_outcomes(self.owner, conversation, second, announce=True),
                                     outcomes)
                self.assertEqual(self.store.default(self.owner), default)
                if tenant != self.owner['tenant']:  # A first default waits only for its own tenant too.
                    self.assertIsNotNone(self.store.default(self.owner | {'tenant': str(uuid4())}))
        # A write inside one tenant's operation must be a write of that tenant.
        nested = stored(tenant=_owner_tenant)(lambda store, owner, write: write(owner))
        nested(self.store, self.owner, lambda owner: self.store.proposal_outcomes(owner, conversation, second,
                                                                                    announce=True))
        with self.assertRaisesRegex(ProviderDenied, 'tenant of its operation'):
            nested(self.store, self.owner, lambda owner: self.store.create(owner, name='Nested'))
        create_p = self.store.propose_create(
            self.owner, bot['id'], self.store.current(self.owner, bot['id'])['bot_version'],
            name='Created', instructions='Hello.', reason='r', conversation=conversation)
        self.store.decide_instruction_proposal(self.owner, create_p['id'], True)
        third = str(uuid4())
        self.assertEqual(self.store.proposal_outcomes(self.owner, conversation, third, announce=True)[third],
                         ['create-approved'])

    def test_a_proposal_must_change_the_text_within_its_bounds(self):
        bot = self.store.create(self.owner, name='Clerk', instructions='Same.')
        version = self.store.current(self.owner, bot['id'])['bot_version']
        for text, error in (('Same.', 'unchanged'), ('   ', 'empty'), ('x' * 9000, 'too long'),
                            ('bad\x00', 'control characters')):
            with self.subTest(error=error), self.assertRaisesRegex(ProviderDenied, error):
                self.store.propose_instructions(self.owner, bot['id'], version, text, 'r', str(uuid4()))
        with self.assertRaisesRegex(ProviderDenied, 'changed since'):
            self.store.propose_instructions(self.owner, bot['id'], str(uuid4()), 'New.', 'r', str(uuid4()))
        with self.assertRaisesRegex(ProviderDenied, 'reason'):
            self.store.propose_instructions(self.owner, bot['id'], version, 'New.', 'r' * 600, str(uuid4()))
        with self.assertRaisesRegex(ProviderDenied, 'control characters'):
            self.store.propose_create(self.owner, bot['id'], version, name='Bad', instructions='\x1f{"name":"x"}',
                                      reason='r', conversation=str(uuid4()))
        # Expired create proposals do not lock the owner out of the 16-pending cap,
        # and a create proposal can still be declined after its proposing bot is deleted.
        from .bot_store import MAX_PENDING_CREATE_PROPOSALS, PROPOSAL_SECONDS
        old_time = 1000.0
        for idx in range(MAX_PENDING_CREATE_PROPOSALS):
            self.store.propose_create(self.owner, bot['id'], version, name=f'Old {idx}',
                                      instructions='Old.', reason='r', conversation=str(uuid4()), now=old_time)
        fresh = self.store.propose_create(self.owner, bot['id'], version, name='Fresh',
                                          instructions='Fresh.', reason='r', conversation=str(uuid4()),
                                          now=old_time + PROPOSAL_SECONDS + 10)
        self.store.suspend(self.owner, bot['id'], now=old_time + PROPOSAL_SECONDS + 10)
        with self.assertRaisesRegex(ProviderDenied, 'suspended'):
            self.store.decide_instruction_proposal(
                self.owner, fresh['id'], True, now=old_time + PROPOSAL_SECONDS + 11)
        self.store.resume(self.owner, bot['id'])
        self.store.delete(self.owner, bot['id'])
        with self.assertRaises(ProviderDenied):
            self.store.decide_instruction_proposal(
                self.owner, fresh['id'], True, now=old_time + PROPOSAL_SECONDS + 11)
        self.assertEqual(self.store.decide_instruction_proposal(
            self.owner, fresh['id'], False, now=old_time + PROPOSAL_SECONDS + 11)['state'], 'declined')

    def test_migration_inventory_includes_invokable_shared_bots_without_content(self):
        own = self.store.create(self.owner, name='Owned', instructions='private instructions')
        shared = self.store.create(self.other, name='Shared', instructions='other private instructions')
        self.store.share(self.other, shared['id'], self.owner['subject'])
        rows, complete = self.store.migration_inventory(self.owner['tenant'], self.owner['subject'])
        self.assertTrue(complete)
        self.assertEqual({row['id']: row['owner'] for row in rows},
                         {own['id']: self.owner['subject'], shared['id']: self.other['subject']})
        self.assertNotIn('instructions', rows[0])
        self.assertEqual(self.store.migration_inventory(self.owner['tenant'], str(uuid4())), ([], True))

    def test_default_bot_is_created_once_with_the_platform_version_and_cannot_be_deleted(self):
        default = self.store.default(self.owner, platform_version=self.platform)
        self.assertEqual(self.store.default(self.owner, platform_version=self.platform), default)
        self.assertEqual(self.store.current(self.owner, default)['bot_version'], self.platform)
        self.assertEqual(self.store.version(self.platform)['name'], DEFAULT_NAME)
        self.assertEqual([bot['name'] for bot in self.store.list(self.owner)], [DEFAULT_NAME])
        with self.assertRaisesRegex(ProviderDenied, 'default agent cannot be deleted'):
            self.store.delete(self.owner, default)
        # Another owner's default is its own, with a version of its own; the
        # platform's pinned version still stands for it, so a record carrying
        # the pinned version resolves for either owner's default.
        other_default = self.store.default(self.other, platform_version=self.platform)
        self.assertNotEqual(other_default, default)
        self.assertEqual(self.store.list(self.other)[0]['id'], other_default)
        self.assertNotEqual(self.store.current(self.other, other_default)['bot_version'], self.platform)
        self.assertTrue(self.store.belongs(self.other, other_default, self.platform))
        self.assertTrue(self.store.belongs(self.owner, default, self.platform))
        for owner, bot in ((self.owner, default), (self.other, other_default)):
            self.assertEqual(self.store.grant_version(owner, bot, self.platform), self.store.version(self.platform))
        # The content service keeps each member's default identifier after the first answer.
        from .conversation_service import ConversationService
        service = object.__new__(ConversationService)
        service.bots, service.platform_bot_version, service.default_bots = self.store, self.platform, {}
        service.default_bots_lock = __import__('threading').Lock()
        with patch.object(self.store, 'default', wraps=self.store.default) as asked:
            self.assertEqual([service.default_bot(self.owner) for _ in range(3)], [default] * 3)
            self.assertEqual(service.default_bot(self.other), other_default)
        self.assertEqual(asked.call_count, 2)
        # Erase blanks a deleted member's agents and leaves the shared pinned version alone.
        own = self.store.create(self.owner, name='Tax helper', instructions='Private client notes.')
        shared = self.store.create(self.owner, name='Team helper', instructions='Team steps.')
        self.store.share(self.owner, shared['id'], self.other['subject'])
        theirs = self.store.create(self.other, name='Other helper')
        self.store.share(self.other, theirs['id'], self.owner['subject'])
        self.store.propose_instructions(self.owner, own['id'], own['bot_version'], 'Draft.', 'Why.', str(uuid4()))
        self.assertEqual(self.store.erase_member(self.owner['tenant'], self.owner['subject']), (2, 1))
        self.assertNotEqual(self.store.default(self.owner, platform_version=self.platform), default)
        self.assertEqual(self.store.version(self.platform)['name'], DEFAULT_NAME)
        self.assertEqual((self.store.version(own['bot_version'])['name'], self.store.version(own['bot_version'])['instructions']),
                         ('Deleted agent', ''))
        self.assertEqual(self.store.name_of(self.owner['tenant'], own['id']), 'Deleted agent')
        self.assertEqual(self.store.state(self.owner, own['id']), 'deleted')
        self.assertEqual(self.store.version(shared['bot_version'])['instructions'], 'Team steps.')
        self.assertEqual(self.store.grant_version(self.other, other_default, self.platform)['name'], DEFAULT_NAME)
        self.assertNotIn(theirs['id'], [bot['id'] for bot in self.store.list(self.owner)])

    def test_every_edit_is_a_new_version_and_earlier_versions_still_resolve(self):
        created = self.store.create(self.owner, name='Editor', instructions='Be terse.', tools=['terminal.run'])
        first = created['bot_version']
        updated = self.store.update(self.owner, created['id'], instructions='Be verbose.')
        self.assertNotEqual(updated['bot_version'], first)
        self.assertEqual(self.store.current(self.owner, created['id'])['instructions'], 'Be verbose.')
        self.assertEqual(self.store.version(first)['instructions'], 'Be terse.')
        self.assertEqual(self.store.version(first)['tools'], ['terminal.run'])
        self.assertTrue(self.store.belongs(self.owner, created['id'], first))
        self.assertTrue(self.store.belongs(self.owner, created['id'], updated['bot_version']))
        self.assertFalse(self.store.belongs(self.owner, created['id'], str(uuid4())))
        with patch.object(self.store.records, 'execute', wraps=self.store.records.execute) as reads:
            granted = self.store.grant_version(self.owner, created['id'], first)
        self.assertEqual(granted, self.store.version(first))
        # The bot row once; belongs() above already read the version row, which is kept.
        self.assertEqual(reads.call_count, 1)
        # The version of another bot of the same owner is not this bot's.
        sibling = self.store.create(self.owner, name='Sibling')['bot_version']
        for owner, version in ((self.owner, str(uuid4())), (self.owner, sibling),
                               (self.owner | {'tenant': str(uuid4())}, first)):
            with self.subTest(owner=owner, version=version), self.assertRaisesRegex(ProviderDenied, 'Agent version unavailable'):
                self.store.grant_version(owner, created['id'], version)
        self.assertFalse(self.store.belongs(self.other, created['id'], first))  # not this owner's bot
        # A version has no skills that it always loads any more, and a list does not show them.
        self.assertNotIn('always_load', self.store.version(updated['bot_version']))
        self.assertNotIn('always_load', {b['id']: b for b in self.store.list(self.owner)}[created['id']])
        # Catalog skills are off for a new version until the owner turns them on; a later edit keeps them.
        self.assertIs(self.store.version(first)['catalog_skills'], False)
        self.store.update(self.owner, created['id'], catalog_skills=True)
        self.store.update(self.owner, created['id'], instructions='Be terse.')
        self.assertIs(self.store.current(self.owner, created['id'])['catalog_skills'], True)
        self.assertIs({b['id']: b['catalog_skills'] for b in self.store.list(self.owner)}[created['id']], True)
        with self.assertRaisesRegex(ProviderDenied, 'catalog skills'):
            self.store.update(self.owner, created['id'], catalog_skills='yes')
        # ADR 0178: the activity labels give the current name of a bot of the tenant, and no bot of another tenant.
        foreign = self.store.create({key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                                    name='Foreign', instructions='private')
        current = self.store.activity_labels(self.owner['tenant'], [created['id'], foreign['id']])
        self.assertEqual(current, {created['id']: {'name': self.store.current(self.owner, created['id'])['name'],
                                                   'model': None, 'icon': None}})

    def test_bounds_on_name_instructions_and_tools(self):
        with self.assertRaises(ProviderDenied):
            self.store.create(self.owner, name='')
        with self.assertRaises(ProviderDenied):
            self.store.create(self.owner, name='x' * 81)
        with self.assertRaisesRegex(ProviderDenied, 'too long'):
            self.store.create(self.owner, name='big', instructions='y' * 8193)
        with self.assertRaisesRegex(ProviderDenied, 'control characters'):
            self.store.create(self.owner, name='ctl', instructions='a\x00b')
        with self.assertRaises(ProviderDenied):
            self.store.create(self.owner, name='tools', tools=['ok', 42])
        bot = self.store.create(self.owner, name='fine', instructions='line\n\ttab', tools=['b', 'a', 'a'])
        self.assertEqual(self.store.current(self.owner, bot['id'])['tools'], ['a', 'b'])
        # A name another of the owner's agents has gets a number; a rename to one is refused.
        self.assertEqual([self.store.create(self.owner, name=name)['name'] for name in ('Fine', ' fine ', 'FINE 2')],
                         ['Fine 2', 'fine 3', 'FINE 2 2'])
        self.assertEqual(self.store.create(self.other, name='fine')['name'], 'fine')
        second = self.store.create(self.owner, name='Second')
        with self.assertRaisesRegex(ProviderDenied, 'already have an agent named fine'):
            self.store.update(self.owner, second['id'], name='fine')
        self.assertEqual(self.store.update(self.owner, bot['id'], name='FINE')['name'], 'FINE')
        self.store.delete(self.owner, second['id'])
        self.assertEqual(self.store.create(self.owner, name='Second')['name'], 'Second')
        long = 'x' * 80
        self.store.create(self.owner, name=long)
        self.assertEqual(self.store.create(self.owner, name=long)['name'], 'x' * 78 + ' 2')

    def test_icon_is_the_bots_own_from_the_page_set_and_changes_in_place(self):
        bot = self.store.create(self.owner, name='Chief of Staff', icon='briefcase')
        self.assertEqual(bot['icon'], 'briefcase')
        listed = {b['id']: b for b in self.store.list(self.owner)}
        self.assertEqual(listed[bot['id']]['icon'], 'briefcase')
        default = self.store.default(self.owner, platform_version=self.platform)
        self.assertIsNone({b['id']: b['icon'] for b in self.store.list(self.owner)}[default])  # the default has none
        version = self.store.update(self.owner, bot['id'], icon='inbox')['bot_version']
        self.assertEqual({b['id']: b['icon'] for b in self.store.list(self.owner)}[bot['id']], 'inbox')
        # The Chief Security Officer's padlock is one of the page's icons.
        self.assertEqual(self.store.create(self.owner, name='Chief Security Officer', icon='lock')['icon'], 'lock')
        # The further ready-made agents' icons are in the page's set too.
        for icon in ('idcard', 'trend', 'cart', 'plane', 'book', 'table', 'code', 'apps'):
            self.assertEqual(self.store.create(self.owner, name=icon, icon=icon)['icon'], icon)
        self.assertEqual(self.store.current(self.owner, bot['id'])['bot_version'], version)
        with self.assertRaisesRegex(ProviderDenied, 'icon'):
            self.store.create(self.owner, name='x', icon='<img>')
        with self.assertRaisesRegex(ProviderDenied, 'icon'):
            self.store.update(self.owner, bot['id'], icon='rocket')
        self.assertIsNone(self.store.create(self.owner, name='plain', icon='')['icon'])
        # The own browser session is the bot's choice too, off at first, for the default bot as well.
        self.assertEqual({b['own_browser'] for b in self.store.list(self.owner)}, {False})
        self.assertEqual(self.store.run_facts(self.owner, bot['id']), (None, False, bot['name']))
        for chosen in (bot['id'], default):
            self.assertEqual(self.store.set_own_browser(self.owner, chosen, True), {'id': chosen, 'own_browser': True})
        self.assertEqual({b['id'] for b in self.store.list(self.owner) if b['own_browser']}, {bot['id'], default})
        with patch.object(self.store.records, 'execute', wraps=self.store.records.execute) as reads:
            self.assertEqual(self.store.run_facts(self.owner, bot['id']), (None, True, bot['name']))
        self.assertEqual(reads.call_count, 1)  # a turn reads the choice with the bot row it read before
        self.assertEqual(self.store.current(self.owner, bot['id'])['bot_version'], version)
        with self.assertRaisesRegex(ProviderDenied, 'browser choice'):
            self.store.set_own_browser(self.owner, bot['id'], 'yes')
        self.store.set_own_browser(self.owner, bot['id'], False)
        self.assertEqual(self.store.run_facts(self.owner, bot['id']), (None, False, bot['name']))
        # ADR 0316: the spend limit of the bot's background jobs is its owner's choice too; None is the default.
        spends = lambda: {b['id']: b['job_spend_micros'] for b in self.store.list(self.owner)}
        self.assertEqual((set(spends().values()), self.store.job_spend(self.owner, default)), ({None}, None))
        self.assertEqual(self.store.set_job_spend(self.owner, bot['id'], 20_000_000),
                         {'id': bot['id'], 'job_spend_micros': 20_000_000})
        self.assertEqual((spends()[bot['id']], spends()[default]), (20_000_000, None))
        self.assertEqual(self.store.job_spend(self.owner, bot['id']), 20_000_000)
        for wrong in (0, 20_000_001, True, 1.5, '1'):
            with self.assertRaisesRegex(ProviderDenied, 'job spend limit'):
                self.store.set_job_spend(self.owner, bot['id'], wrong)
        self.store.set_job_spend(self.owner, bot['id'], None)
        self.assertIsNone(self.store.job_spend(self.owner, bot['id']))

    def test_suspend_refuses_current_and_delete_hides_but_keeps_versions(self):
        bot = self.store.create(self.owner, name='Temp')
        self.store.suspend(self.owner, bot['id'])
        self.assertEqual(self.store.state(self.owner, bot['id']), 'suspended')
        with self.assertRaisesRegex(ProviderDenied, 'Agent is suspended'):
            self.store.grant_version(self.owner, bot['id'], bot['bot_version'])
        with self.assertRaisesRegex(ProviderDenied, 'suspended'):
            self.store.current(self.owner, bot['id'])
        self.assertTrue(self.store.list(self.owner)[0]['suspended'])
        self.store.resume(self.owner, bot['id'])
        self.assertEqual(self.store.current(self.owner, bot['id'])['bot_version'], bot['bot_version'])
        # ADR 0260: deleting an agent erases its messages, as sender and as target. Others stay.
        def message(sender, target, owner=self.owner):
            # agent_messages has a foreign key to the tenant's namespace.
            self.operator.execute('INSERT INTO content_service.conversation_namespaces(tenant) VALUES (%s) '
                                  'ON CONFLICT DO NOTHING', (owner['tenant'],))
            self.operator.execute(
                'INSERT INTO content_service.agent_messages (tenant,id,subject,sender_bot,sender_version,target_bot,'
                "conversation,message,state,created,nonce,ciphertext) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending',1,'',"
                "'')", (owner['tenant'], str(uuid4()), owner['subject'], sender, str(uuid4()), target,
                        str(uuid4()), str(uuid4())))
        def messages():
            return self.operator.execute('SELECT sender_bot,target_bot FROM content_service.agent_messages '
                                         'ORDER BY sender_bot').fetchall()
        kept = (str(uuid4()), str(uuid4()))
        message(bot['id'], str(uuid4()))
        message(str(uuid4()), bot['id'])
        message(*kept)
        message(*kept, owner=self.other)
        self.store.delete(self.owner, bot['id'])
        self.assertEqual([tuple(row) for row in messages()], [kept, kept])
        self.store.erase_member(self.other['tenant'], self.other['subject'])
        self.assertEqual([tuple(row) for row in messages()], [kept])
        self.assertEqual(self.store.list(self.owner), [])
        self.assertEqual(self.store.state(self.owner, bot['id']), 'deleted')
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.current(self.owner, bot['id'])
        self.assertEqual(self.store.version(bot['bot_version'])['name'], 'Temp')  # history still resolves it
        self.assertTrue(self.store.belongs(self.owner, bot['id'], bot['bot_version']))
        with self.assertRaises(ProviderDenied):
            self.store.grant_version(self.owner, bot['id'], bot['bot_version'])

    def test_sharing_transfers_the_definition_only_and_revocation_ends_invocation(self):
        """ADR 0010 row 3 at the record: a recipient sees and invokes the
        definition, changes nothing, and loses it when the share is revoked."""
        bot = self.store.create(self.owner, name='Auditor', instructions='Check the ledger.', tools=['browser.find'])
        self.assertEqual(self.store.list(self.other), [])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.current(self.other, bot['id'])
        self.store.share(self.owner, bot['id'], self.other['subject'])
        self.assertEqual(self.store.shares(self.owner, bot['id']), [self.other['subject']])
        listed = self.store.list(self.other)
        self.assertEqual([(b['name'], b['shared'], b['owner'], b['default']) for b in listed],
                         [('Auditor', True, self.owner['subject'], False)])
        self.assertEqual(self.store.current(self.other, bot['id'])['instructions'], 'Check the ledger.')
        self.assertTrue(self.store.belongs(self.other, bot['id'], bot['bot_version']))
        # A recipient's turn follows the browser choice of the bot's owner.
        self.store.set_own_browser(self.owner, bot['id'], True)
        self.assertEqual(self.store.run_facts(self.other, bot['id']), (None, True, 'Auditor'))
        # The spend limit of the owner's jobs is not the recipient's, and the recipient does not see it.
        self.store.set_job_spend(self.owner, bot['id'], 20_000_000)
        self.assertIsNone(self.store.job_spend(self.other, bot['id']))
        self.assertIsNone(self.store.list(self.other)[0]['job_spend_micros'])
        # A grant check reads the bot row and the share row once each; belongs() above read the
        # version row, which is kept.
        with patch.object(self.store.records, 'execute', wraps=self.store.records.execute) as reads:
            granted = self.store.grant_version(self.other, bot['id'], bot['bot_version'])
        self.assertEqual(granted, self.store.version(bot['bot_version']))
        self.assertEqual(reads.call_count, 2)
        # The recipient may not edit, delete, suspend or re-share it, nor share their own default.
        for operation in (lambda: self.store.update(self.other, bot['id'], name='Mine'),
                          lambda: self.store.set_own_browser(self.other, bot['id'], True),
                          lambda: self.store.set_job_spend(self.other, bot['id'], 1),
                          lambda: self.store.delete(self.other, bot['id']),
                          lambda: self.store.suspend(self.other, bot['id']),
                          lambda: self.store.share(self.other, bot['id'], str(uuid4()))):
            with self.assertRaisesRegex(ProviderDenied, 'not found'):
                operation()
        with self.assertRaisesRegex(ProviderDenied, 'not shared'):
            self.store.share(self.owner, self.store.default(self.owner, platform_version=self.platform), self.other['subject'])
        with self.assertRaisesRegex(ProviderDenied, 'not shared'):
            self.store.share(self.owner, bot['id'], self.owner['subject'])
        # A tenant boundary: the same subject in another tenant is not a recipient.
        foreign = {**self.other, 'tenant': str(uuid4())}
        self.assertEqual(self.store.list(foreign), [])
        with self.assertRaises(ProviderDenied):
            self.store.current(foreign, bot['id'])
        # The owner's edit reaches the recipient's next invocation as the new version.
        edited = self.store.update(self.owner, bot['id'], instructions='Check the ledger twice.')
        self.assertEqual(self.store.current(self.other, bot['id'])['bot_version'], edited['bot_version'])
        self.assertTrue(self.store.belongs(self.other, bot['id'], bot['bot_version']))  # the earlier grant still resolves
        # Revocation: gone from the list, current refused, an earlier version no longer the recipient's.
        self.store.unshare(self.owner, bot['id'], self.other['subject'])
        self.assertEqual(self.store.shares(self.owner, bot['id']), [])
        self.assertEqual(self.store.list(self.other), [])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.current(self.other, bot['id'])
        self.assertFalse(self.store.belongs(self.other, bot['id'], edited['bot_version']))
        with self.assertRaisesRegex(ProviderDenied, 'Agent version unavailable'):
            self.store.grant_version(self.other, bot['id'], edited['bot_version'])
        self.assertEqual(self.store.version(bot['bot_version'])['name'], 'Auditor')  # history still resolves by version
        # Sharing again restores it; the owner's deletion ends it for everyone.
        self.store.share(self.owner, bot['id'], self.other['subject'])
        self.assertEqual(len(self.store.list(self.other)), 1)
        self.store.delete(self.owner, bot['id'])
        self.assertEqual(self.store.list(self.other), [])
        with self.assertRaises(ProviderDenied):
            self.store.current(self.other, bot['id'])
