"""Content skill selections on real PostgreSQL content records (ADR 0198, an internal change: no SQLite store)."""
from contextlib import contextmanager
import hashlib
import json
import os
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from django.conf import settings
from django.test import SimpleTestCase

from .content_records_postgresql import PostgreSQLContentRecords
from .firecracker import ProviderDenied
from .runtime_postgresql_schema import forget_verified_schemas
from testing.service_schema_test_support import ServiceDatabaseFixture
from .skill_catalog_contract import PublishedSkillRevision
from .skill_records_postgresql import PostgreSQLSkillRecords
from .skill_store import MAX_RESULT_BYTES, PER_CONVERSATION, SkillRefused, SkillStore, bundle_digest
from control_plane import dezk_env


def bundle(name='pdf', **files):
    return {'name': name, 'description': 'Read and fill PDFs.', 'identifier': 'anthropics/skills/skills/' + name,
            'source': 'github', 'trust_level': 'trusted', 'scan_verdict': 'safe',
            'files': {'SKILL.md': '---\nname: ' + name + '\n---\nUse pdfplumber.', **files}}


class SkillStoreCases:

    def test_catalog_selection_pins_exact_revision_and_stays_private(self):
        for scope in ('platform', 'company'):
            with self.subTest(scope=scope):
                bot = str(uuid4())
                files = {'SKILL.md': '# pdf'}
                record = PublishedSkillRevision(scope=scope, catalog_id=str(uuid4()), revision=1,
                                                name='pdf', description='Read PDFs.', digest=bundle_digest(files),
                                                files=files, audience=(), state='published',
                                                required_capabilities=(), verified_profiles=('desktop-v1',))
                saved = self.store.bot_catalog_select(self.owner, bot, record)
                self.assertEqual((saved['revision'], saved['digest']), (1, record.digest))
                self.assertEqual(self.store.catalog_subject_refs(self.owner), [
                    {key:getattr(record,key) for key in ('scope','catalog_id','revision','digest')}])
                self.assertEqual(self.store.catalog_subject_refs(self.owner|{'tenant':str(uuid4())}), [])
                self.assertEqual(self.store.bot_catalog_refs(self.owner, bot)[0].catalog_id, record.catalog_id)
                other = {**self.owner, 'subject': str(uuid4())}
                self.assertEqual(self.store.bot_catalog_list(other, bot), [])
                with self.assertRaises(SkillRefused):
                    self.store.bot_catalog_select(self.owner, bot, record)
                replacement = PublishedSkillRevision(**{**record.__dict__, 'revision': 2})
                self.store.bot_catalog_select(self.owner, bot, replacement, replace=True)
                self.assertEqual([row['revision'] for row in self.store.bot_catalog_list(self.owner, bot)], [2])
                self.store.attach(self.owner, self.conversation, bundle('pdf'))
                with self.assertRaises(SkillRefused):
                    self.store.bot_select(self.owner, bot, self.conversation, 'pdf')
                self.store.bot_catalog_remove(self.owner, bot, 'pdf')
                self.assertEqual(self.store.bot_catalog_list(self.owner, bot), [])
                self.store.detach(self.owner,self.conversation,'pdf')

    def test_personal_conversation_lifecycle_keeps_owner_and_selection_kinds_separate(self):
        bot, target = str(uuid4()), str(uuid4())
        self.store.attach(self.owner,self.conversation,bundle('procedure'))
        self.store.bot_select(self.owner,bot,self.conversation,'procedure')
        with self.assertRaises(SkillRefused):
            self.store.personal_attach(self.owner,self.conversation,bot,'procedure','Name only.')
        self.store.detach(self.owner,self.conversation,'procedure')
        self.store.personal_attach(self.owner,self.conversation,bot,'procedure','Name only.')
        self.store.bot_personal_select(self.owner,bot,'procedure','A separate bot selection.')
        foreign=self.owner|{'tenant':str(uuid4())}
        self.assertEqual(self.store.personal_attached(foreign,self.conversation,bot),[])
        self.assertEqual(self.store.personal_attached(self.owner,self.conversation,str(uuid4())),[])
        with self.assertRaises(ProviderDenied):
            self.store.personal_detach(foreign,self.conversation,'procedure')
        self.store.personal_attach(foreign,self.conversation,bot,'procedure','Foreign owner metadata.')
        self.store.bot_personal_select(foreign,bot,'procedure','Foreign owner metadata.')
        attached=self.store.personal_attached(self.owner,self.conversation,bot)
        self.store.carry(self.owner,self.conversation,target)
        self.assertEqual(self.store.personal_attached(self.owner,target,bot),attached)
        self.store.personal_detach(self.owner,self.conversation,'procedure')
        self.assertEqual(self.store.personal_attached(self.owner,self.conversation),[])
        self.assertEqual(self.store.personal_attached(self.owner,target,bot),attached)
        self.assertEqual(self.store.personal_forget(self.owner,'procedure'),1)
        self.assertEqual(self.store.personal_attached(self.owner,target),[])
        self.assertEqual(self.store.bot_personal_list(self.owner,bot),[])
        self.assertEqual([row['name'] for row in self.store.bot_list(self.owner,bot)],['procedure'])
        self.assertEqual([row['name'] for row in self.store.personal_attached(foreign,self.conversation)],['procedure'])
        self.assertEqual([row['name'] for row in self.store.bot_personal_list(foreign,bot)],['procedure'])
        self.store.erase_member(self.owner['tenant'],self.owner['subject'])  # An internal issue
        self.assertEqual(self.store.bot_list(self.owner,bot),[])
        self.assertEqual([row['name'] for row in self.store.bot_personal_list(foreign,bot)],['procedure'])

    def test_bot_selection_survives_source_detach_and_is_private_to_owner(self):
        bot, other_conversation = str(uuid4()), str(uuid4())
        skill = bundle(**{'tool-preload.json': json.dumps({'schema': 1, 'tools': ['device.file.read']})})
        self.store.attach(self.owner, self.conversation, skill)
        selected = self.store.bot_select(self.owner, bot, self.conversation, 'pdf')
        self.assertEqual(self.store.bot_list(self.owner, bot)[0]['digest'], selected['digest'])
        # One read of a turn's skill rows gives what the separate reads give; without hub skills, no hub row.
        self.store.personal_attach(self.owner, self.conversation, bot, 'notes', 'Name only.')
        self.store.bot_personal_select(self.owner, bot, 'notes', 'Name only.')
        self.assertEqual(self.store.turn_offer(self.owner, self.conversation, bot, hub=True), {
            'attached': self.store.list(self.owner, self.conversation), 'bot': self.store.bot_list(self.owner, bot),
            'preload': (['device.file.read'], 0), 'bot_preload': self.store.bot_preload_tools(self.owner, bot, exclude={'pdf'}),
            'personal_attached': self.store.personal_attached(self.owner, self.conversation, bot),
            'bot_personal': self.store.bot_personal_list(self.owner, bot)})
        bare = self.store.turn_offer(self.owner, self.conversation, bot, hub=False)
        self.assertEqual((bare['attached'], bare['bot'], len(bare['bot_personal'])), ([], [], 1))
        self.store.personal_detach(self.owner, self.conversation, 'notes')
        self.store.bot_personal_remove(self.owner, bot, 'notes')
        self.store.detach(self.owner, self.conversation, 'pdf')
        self.assertEqual(self.store.list(self.owner, self.conversation), [])
        self.assertEqual(self.store.bot_view(self.owner, bot, 'pdf')['scope'], 'bot')
        self.assertEqual(self.store.bot_preload_tools(self.owner, bot), (['device.file.read'], 0))
        self.assertEqual(self.store.bot_preload_tools(self.owner, bot, exclude={'pdf'}), ([], 0))
        other = {**self.owner, 'subject': str(uuid4())}
        self.assertEqual(self.store.bot_list(other, bot), [])
        self.assertEqual(self.store.bot_list(self.owner, str(uuid4())), [])
        for owner, target in ((other, bot), (self.owner, str(uuid4()))):
            with self.assertRaises(ProviderDenied):
                self.store.bot_view(owner, target, 'pdf')
        with self.assertRaises(SkillRefused):
            self.store.bot_select(self.owner, bot, other_conversation, 'pdf')
        self.store.bot_remove(self.owner, bot, 'pdf')
        with self.assertRaises(ProviderDenied):
            self.store.bot_view(self.owner, bot, 'pdf')

    def test_optional_preload_sidecar_is_immutable_scoped_and_removed_on_detach(self):
        value = bundle(**{'tool-preload.json': json.dumps({'schema': 1, 'tools': ['device.file.read']})})
        self.store.attach(self.owner, self.conversation, value)
        value['files']['tool-preload.json'] = '{}'
        self.assertEqual(self.store.preload_tools(self.owner, self.conversation), (['device.file.read'], 0))
        self.assertEqual(self.store.preload_tools({**self.owner, 'subject': str(uuid4())}, self.conversation), ([], 0))
        self.store.detach(self.owner, self.conversation, 'pdf')
        self.store.attach(self.owner, self.conversation, value)
        self.assertEqual(self.store.preload_tools(self.owner, self.conversation), ([], 1))
        self.assertIn('pdfplumber', self.store.view(self.owner, self.conversation, 'pdf')['content'])

    def test_attach_list_view_and_detach_are_bound_to_the_owner_and_conversation(self):
        record = self.store.attach(self.owner, self.conversation, bundle(**{'scripts/fill.py': 'print(1)'}))
        self.assertEqual(record['name'], 'pdf')
        self.assertEqual(record['digest'], bundle_digest(bundle(**{'scripts/fill.py': 'print(1)'})['files']))
        listed = self.store.list(self.owner, self.conversation)
        self.assertEqual([item['name'] for item in listed], ['pdf'])
        self.assertNotIn('files', listed[0])
        view = self.store.view(self.owner, self.conversation, 'pdf')
        self.assertEqual((view['file'], view['linked_files'], view['untrusted'], view['next_offset']),
                         ('SKILL.md', ['scripts/fill.py'], True, None))
        self.assertIn('pdfplumber', view['content'])
        helper = self.store.view(self.owner, self.conversation, 'pdf', 'scripts/fill.py')
        self.assertEqual(helper['content'], 'print(1)')
        # Each part gives the digest of the whole file, so a copy needs no digest that the model typed.
        self.assertEqual(helper['sha256'], hashlib.sha256(b'print(1)').hexdigest())
        other = {'tenant': self.owner['tenant'], 'subject': str(uuid4())}
        self.assertEqual(self.store.list(other, self.conversation), [])
        self.assertEqual(self.store.list(self.owner, str(uuid4())), [])
        for call in ((other, self.conversation, 'pdf'), (self.owner, str(uuid4()), 'pdf'),
                     (self.owner, self.conversation, 'missing'), (self.owner, self.conversation, 'pdf', '../SKILL.md'),
                     (self.owner, self.conversation, 'pdf', 'absent.md')):
            with self.subTest(call=call), self.assertRaises(ProviderDenied):
                self.store.view(*call)
        self.assertTrue(self.store.detach(self.owner, self.conversation, 'pdf'))
        self.assertEqual(self.store.list(self.owner, self.conversation), [])
        with self.assertRaises(ProviderDenied):
            self.store.view(self.owner, self.conversation, 'pdf')
        # Detached, the name is free again and the bundle is shared by digest.
        self.store.attach(self.owner, self.conversation, bundle(**{'scripts/fill.py': 'print(1)'}))
        self.assert_bundle_count(1)

    def test_a_second_copy_is_refused_so_the_page_reminds_instead(self):
        self.store.attach(self.owner, self.conversation, bundle())
        with self.assertRaises(SkillRefused):
            self.store.attach(self.owner, self.conversation, bundle())
        for index in range(PER_CONVERSATION - 1):
            self.store.attach(self.owner, self.conversation, bundle('skill-%d' % index))
        with self.assertRaises(SkillRefused):
            self.store.attach(self.owner, self.conversation, bundle('one-too-many'))

    def test_bundle_shape_and_bounds_fail_closed(self):
        good = bundle()
        bad = [dict(good, name='Bad Name'), dict(good, files={}), dict(good, files={'SKILL.md': 'x' * (64 * 1024 + 1)}),
               dict(good, files={'SKILL.md': 'x', '../x': 'y'}), dict(good, files={'SKILL.md': 'x', '.hidden/x': 'y'}),
               dict(good, files={'SKILL.md': 'x', 'a/b/c/d/e': 'y'}), dict(good, files={'SKILL.md': b'bytes'}),
               dict(good, extra=1), {k: v for k, v in good.items() if k != 'source'}, dict(good, description=''),
               dict(good, files={'SKILL.md': 'x', **{'f%d' % i: 'x' * 5000 for i in range(60)}})]
        for value in bad:
            with self.subTest(value=str(value)[:60]), self.assertRaises(ProviderDenied):
                self.store.attach(self.owner, self.conversation, value)
        self.assertEqual(self.store.list(self.owner, self.conversation), [])

    def test_a_long_file_reads_in_parts(self):
        text = ''.join('line %05d\n' % i for i in range(3000))
        self.store.attach(self.owner, self.conversation, bundle(**{'reference.md': text}))
        first = self.store.view(self.owner, self.conversation, 'pdf', 'reference.md')
        self.assertEqual(len(first['content'].encode()), MAX_RESULT_BYTES)
        self.assertEqual(first['next_offset'], MAX_RESULT_BYTES)
        rest, offset, parts = '', 0, 0
        while offset is not None:
            part = self.store.view(self.owner, self.conversation, 'pdf', 'reference.md', offset)
            rest += part['content']; offset = part['next_offset']; parts += 1
        self.assertEqual(rest, text)
        self.assertEqual(parts, 3)
        with self.assertRaises(ProviderDenied):
            self.store.view(self.owner, self.conversation, 'pdf', 'reference.md', -1)


class BoundedViewBoundaryTests(SimpleTestCase):
    """bounded_view dropped a character split by a window edge."""

    def test_parts_reassemble_the_file_exactly(self):
        from .skill_store import bounded_view
        text = 'a' + 'é' * MAX_RESULT_BYTES + '€ done'
        parts, offset = [], 0
        while offset is not None:
            view = bounded_view({'SKILL.md': text}, name='demo', description='d', offset=offset)
            self.assertLessEqual(len(view['content'].encode('utf-8')), MAX_RESULT_BYTES)
            parts.append(view['content'])
            offset = view['next_offset']
        self.assertEqual(''.join(parts), text)


class PersonalSelectionCases:
    """ADR 0202: a bot owner's personal selections name skill folders on the computer."""

    def test_select_list_remove_and_bounds(self):
        selected = self.store.bot_personal_select(self.owner, self.bot, 'weekly-report', '  Write the\n weekly report. ')
        self.assertEqual((selected['name'], selected['description']), ('weekly-report', 'Write the weekly report.'))
        self.assertEqual([item['name'] for item in self.store.bot_personal_list(self.owner, self.bot)], ['weekly-report'])
        with self.assertRaisesRegex(SkillRefused, 'already selected'):
            self.store.bot_personal_select(self.owner, self.bot, 'weekly-report', '')
        for index in range(15):
            self.store.bot_personal_select(self.owner, self.bot, f'skill-{index}', 'x' * 500)
        self.assertEqual(len(self.store.bot_personal_list(self.owner, self.bot)[-1]['description']), 200)
        with self.assertRaisesRegex(SkillRefused, 'at most 16'):
            self.store.bot_personal_select(self.owner, self.bot, 'one-more', '')
        for name in ('Bad_Name', '../x', '', 'a' * 65, None):
            with self.subTest(name=name), self.assertRaises(ProviderDenied):
                self.store.bot_personal_select(self.owner, self.bot, name, '')
        self.assertTrue(self.store.bot_personal_remove(self.owner, self.bot, 'weekly-report'))
        with self.assertRaises(ProviderDenied):
            self.store.bot_personal_remove(self.owner, self.bot, 'weekly-report')
        self.assertEqual(self.store.bot_personal_select(self.owner, self.bot, 'one-more', '')['name'], 'one-more')

    def test_selections_belong_to_the_owner_and_bot_and_forget_removes_every_bot(self):
        other_bot, recipient = str(uuid4()), {**self.owner, 'subject': str(uuid4())}
        self.store.bot_personal_select(self.owner, self.bot, 'notes', 'Notes.')
        self.store.bot_personal_select(self.owner, other_bot, 'notes', 'Notes.')
        self.store.bot_personal_select(recipient, self.bot, 'notes', 'Recipient notes.')
        self.assertEqual(self.store.bot_personal_list({**self.owner, 'tenant': str(uuid4())}, self.bot), [])
        self.assertEqual(self.store.personal_forget(self.owner, 'notes'), 2)
        self.assertEqual(self.store.bot_personal_list(self.owner, self.bot), [])
        self.assertEqual(self.store.bot_personal_list(self.owner, other_bot), [])
        self.assertEqual([item['description'] for item in self.store.bot_personal_list(recipient, self.bot)],
                         ['Recipient notes.'])


class SkillTransactionCases:
    """A failed public mutation leaves its whole record set unchanged."""

    def test_failed_attachment_rolls_back_its_new_bundle(self):
        from .skill_records import SkillOperation
        execute = self.store.records.execute

        def fail_attachment(operation, parameters=()):
            if operation is SkillOperation.CONVERSATION_INSERT:
                raise OSError('Injected attachment failure.')
            return execute(operation, parameters)

        with patch.object(self.store.records, 'execute', side_effect=fail_attachment):
            with self.assertRaises(self.storage_failure):
                self.store.attach(self.owner, self.conversation, bundle())
        self.assertEqual(self.store.list(self.owner, self.conversation), [])
        self.assert_bundle_count(0)
        self.store.attach(self.owner, self.conversation, bundle())
        self.assertEqual(len(self.store.list(self.owner, self.conversation)), 1)

    def test_failed_mixed_carry_rolls_back_earlier_copies(self):
        from .skill_records import SkillOperation
        bot, target = str(uuid4()), str(uuid4())
        self.store.attach(self.owner, self.conversation, bundle())
        self.store.personal_attach(self.owner, self.conversation, bot, 'mine', 'My skill.')
        execute = self.store.records.execute

        def fail_personal(operation, parameters=()):
            if operation is SkillOperation.CONVERSATION_PERSONAL_INSERT:
                raise OSError('Injected personal attachment failure.')
            return execute(operation, parameters)

        with patch.object(self.store.records, 'execute', side_effect=fail_personal):
            with self.assertRaises(self.storage_failure):
                self.store.carry(self.owner, self.conversation, target)
        self.assertEqual(self.store.list(self.owner, target), [])
        self.assertEqual(self.store.personal_attached(self.owner, target), [])
        self.assertEqual(len(self.store.carry(self.owner, self.conversation, target)), 2)

    def test_independent_store_connections_cannot_exceed_attachment_capacity(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        for index in range(PER_CONVERSATION - 1):
            self.store.attach(self.owner, self.conversation, bundle(f'skill-{index}'))
        other = self.other_store()
        self.addCleanup(other.close)
        barrier = Barrier(2)

        def attach(store, name):
            barrier.wait(timeout=5)
            try:
                store.attach(self.owner, self.conversation, bundle(name))
                return True
            except SkillRefused:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(attach, self.store, 'last-one')
            second = pool.submit(attach, other, 'last-two')
            self.assertEqual(sorted([first.result(), second.result()]), [False, True])
        self.assertEqual(len(self.store.list(self.owner, self.conversation)), PER_CONVERSATION)


class ContentPostgreSQLFixture(ServiceDatabaseFixture):
    fixture_service = 'content-service'
    fixture_schema = 'content_service'
    databases = {'default'}

    def backend(self, **changes):
        if 'service_store' in changes:
            changes['store'] = changes.pop('service_store')
        checked = PostgreSQLContentRecords(self.connect, **(dict(database_identity=self.identity,
            store=self.store_identity, runtime_role=self.role) | changes))
        return PostgreSQLSkillRecords(checked)

    def setUp(self):
        SimpleTestCase.setUp(self)
        self.bootstrap_service()
        self.store_identity = self.store
        self.service_store = self.store_identity
        self.store = SkillStore.from_records(self.backend())
        self.addCleanup(self.store.close)
        self.owner = {'tenant': str(uuid4()), 'subject': str(uuid4())}
        self.conversation, self.bot = str(uuid4()), str(uuid4())


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
    and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'), 'Requires isolated verified-TLS PostgreSQL.')
class SkillStoreTests(ContentPostgreSQLFixture, SkillStoreCases, PersonalSelectionCases, SkillTransactionCases,
                      SimpleTestCase):
    def test_common_runtime_transaction_arms_its_bound(self):
        from .test_runtime_postgresql_startup import assert_armed_runtime_bound
        checked = PostgreSQLContentRecords(self.connect, database_identity=self.identity,
            store=self.store_identity, runtime_role=self.role)
        self.addCleanup(checked.close)
        with checked.transaction(readonly=True):
            assert_armed_runtime_bound(self, checked._connection)

    storage_failure = ProviderDenied

    def other_store(self):
        return SkillStore.from_records(self.backend())

    def assert_bundle_count(self, expected):
        self.assertEqual(self.operator.execute('SELECT count(*) FROM content_service.skill_bundles').fetchone()[0], expected)

    def test_independent_store_connections_cannot_exceed_attachment_capacity(self):
        SkillTransactionCases.test_independent_store_connections_cannot_exceed_attachment_capacity(self)
        self.assertEqual(self.store.list(self.owner|{'tenant':str(uuid4())},self.conversation),[])
        # ADR 0276: over records with a transaction for each thread, one store serves threads at
        # the same time: a read ends while another thread's operation is open.
        from concurrent.futures import ThreadPoolExecutor
        from .content_records_postgresql import ConcurrentContentRecords
        shared = SkillStore.from_records(PostgreSQLSkillRecords(ConcurrentContentRecords(self.connect,
            database_identity=self.identity, store=self.store_identity, runtime_role=self.role)))
        self.addCleanup(shared.close)
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            with shared.lock, shared.records.operation(readonly=True):
                listed = pool.submit(shared.list, self.owner, self.conversation).result(timeout=5)
        finally:
            pool.shutdown(wait=False)
        self.assertEqual(len(listed), PER_CONVERSATION)

    def test_wrong_binding_and_extra_role_privileges_fail_closed(self):
        for changes in (dict(database_identity=str(uuid4())), dict(service_store=str(uuid4())), dict(epoch=2)):
            with self.assertRaises(ProviderDenied):
                self.backend(**changes)
        self.operator.execute(sql.SQL('GRANT DELETE ON content_service.skill_bundles TO {}').format(sql.Identifier(self.role)))
        forget_verified_schemas()  # Grant drift is found when the service restarts.
        try:
            with self.assertRaises(ProviderDenied):
                self.store.list(self.owner, self.conversation)
        finally:
            self.operator.execute(sql.SQL('REVOKE DELETE ON content_service.skill_bundles FROM {}').format(sql.Identifier(self.role)))

    def test_inactive_copy_preserves_bundle_pins_and_ended_selections(self):
        self.store.attach(self.owner, self.conversation, bundle())
        selected = self.store.bot_select(self.owner, self.bot, self.conversation, 'pdf')
        self.store.detach(self.owner, self.conversation, 'pdf')
        with self.inactive_copy() as connect:
            restored = SkillStore.from_records(PostgreSQLSkillRecords(PostgreSQLContentRecords(
                connect, database_identity=self.identity, store=self.store_identity, runtime_role=self.role)))
            try:
                self.assertEqual(restored.list(self.owner, self.conversation), [])
                self.assertEqual(restored.bot_list(self.owner, self.bot)[0]['digest'], selected['digest'])
                self.assertIn('pdfplumber', restored.bot_view(self.owner, self.bot, 'pdf')['content'])
                self.assertEqual(restored.bot_list(self.owner | {'tenant': str(uuid4())}, self.bot), [])
                restored.bot_remove(self.owner, self.bot, 'pdf')
                self.assertEqual(restored.bot_list(self.owner, self.bot), [])
            finally:
                restored.close()
        self.assertEqual(self.store.bot_list(self.owner, self.bot)[0]['digest'], selected['digest'])

    def test_runtime_cannot_reopen_ended_selection_or_rewrite_bundle(self):
        self.store.attach(self.owner, self.conversation, bundle())
        self.store.detach(self.owner, self.conversation, 'pdf')
        with self.connect() as db:
            for statement in (
                'UPDATE content_service.skill_selections SET ended_at=NULL',
                'UPDATE content_service.skill_selections SET ended_at=ended_at+1',
                "UPDATE content_service.skill_bundles SET files='{}'",
            ):
                with self.subTest(statement=statement), self.assertRaises(psycopg.Error):
                    db.execute(statement)
        self.assertEqual(self.store.list(self.owner, self.conversation), [])
        self.store.attach(self.owner, self.conversation, bundle())
        self.assertIn('pdfplumber', self.store.view(self.owner, self.conversation, 'pdf')['content'])

    def test_lost_durable_reply_does_not_repeat_attachment_on_reopen(self):
        records = self.store.records._records
        transaction = records.transaction

        @contextmanager
        def lost_reply(*, readonly=False):
            with transaction(readonly=readonly):
                yield
            if not readonly:
                raise OSError('Synthetic lost reply after durable content commit.')

        with patch.object(records, 'transaction', lost_reply):
            with self.assertRaises(OSError):
                self.store.attach(self.owner, self.conversation, bundle())
        reopened = self.other_store()
        try:
            self.assertEqual([row['name'] for row in reopened.list(self.owner, self.conversation)], ['pdf'])
            with self.assertRaises(SkillRefused):
                reopened.attach(self.owner, self.conversation, bundle())
        finally:
            reopened.close()
        self.assert_bundle_count(1)
