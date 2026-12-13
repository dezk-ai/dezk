"""ADR 0141: the attachment spool, the stored record, and the fetch tool."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from .chat_attachments import (ATTACHMENT_LIMIT, ATTACHMENTS_PER_MESSAGE, FETCH_TOOL, UNSENT_SECONDS,
                               AttachmentSpool, AttachmentToolExecutor, attachment_host_tools, attachment_note,
                               attachment_records, key_value, safe_name)
from .connector_tools import ConnectorArgumentsDenied
from .firecracker import ProviderDenied
from testing.service_schema_test_support import ContentServiceFixture
from .test_conversations import conversation_case, current


class SealedSpool:
    """A spool with a stand-in for the content service's wrapped keys."""

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.spool = AttachmentSpool(Path(self.directory.name) / 'attachments')
        self.tenant, self.subject, self.other = str(uuid4()), str(uuid4()), str(uuid4())
        self.keys = {}

    def wrap(self, record, key):
        self.keys[record['id']] = key

    def put(self, name, data, now=None, subject=None):
        return self.spool.store(self.tenant, subject or self.subject, name, data, self.wrap, now=now)

    def read(self, record, subject=None):
        return self.spool.read(self.tenant, subject or self.subject, record, self.keys[record['id']])


class AttachmentSpoolTests(SealedSpool, TestCase):


    def test_names_sizes_and_counts_are_bounded(self):
        for name in ('', 'x' * 161, 'bad\x00name', '.', '..', 7):
            with self.subTest(name=name), self.assertRaises(ProviderDenied):
                self.put(name, b'x')
        self.assertEqual(self.put('/tmp/dir/report.pdf', b'x')['name'], 'report.pdf')
        self.assertEqual(self.put('../etc/passwd', b'x')['name'], 'passwd')
        with self.assertRaisesRegex(ProviderDenied, 'too large'):
            self.put('big.bin', b'x' * (ATTACHMENT_LIMIT + 1))
        with self.assertRaisesRegex(ProviderDenied, 'empty'):
            self.put('empty.txt', b'')
        ids = [self.put(f'f{i}.txt', b'x')['id'] for i in range(ATTACHMENTS_PER_MESSAGE + 1)]
        with self.assertRaises(ProviderDenied):
            self.spool.describe(self.subject, ids)
        self.assertEqual(len(self.spool.describe(self.subject, ids[:ATTACHMENTS_PER_MESSAGE])), ATTACHMENTS_PER_MESSAGE)
        self.assertEqual(safe_name('0123456789', 'Résumé.PDF'), 'att-01234567-r-sum.pdf')
        self.assertEqual(safe_name('0123456789', 'noext'), 'att-01234567-noext')

    def test_the_oldest_files_go_first_when_a_member_passes_their_quota(self):
        from . import chat_attachments
        original = chat_attachments.SUBJECT_QUOTA
        chat_attachments.SUBJECT_QUOTA = 30
        self.addCleanup(setattr, chat_attachments, 'SUBJECT_QUOTA', original)
        first = self.put('a.txt', b'x' * 10, now=1.0)
        second = self.put('b.txt', b'x' * 10, now=2.0)
        third = self.put('c.txt', b'x' * 15, now=3.0)
        with self.assertRaises(ProviderDenied):
            self.spool.describe(self.subject, [first['id']])
        self.assertEqual(len(self.spool.describe(self.subject, [second['id'], third['id']])), 2)
        # The model worker owns the subject folder. A record whose id leaves the folder, and a record
        # or file that is a symlink, are not followed: the root edge deleted or read outside it.
        folder = self.spool.root / self.subject
        outside = Path(self.directory.name) / 'outside'
        outside.write_text('{"id": "%s", "sealed": 1, "size": 0, "created": 0}' % third['id'])
        Path(str(outside) + '.json').write_text('kept')
        (folder / f'{uuid4()}.json').write_text(json.dumps({'id': str(outside), 'size': 10**6, 'created': 0}))
        (folder / f'{uuid4()}.json').write_text(json.dumps({'id': '../../outside', 'size': 10**6, 'created': 0}))
        (folder / f'{third["id"]}.json').unlink()
        (folder / f'{third["id"]}.json').symlink_to(outside)
        self.put('d.txt', b'x' * 5, now=4.0)
        self.assertEqual((outside.exists(), Path(str(outside) + '.json').read_text()), (True, 'kept'))
        with self.assertRaises(ProviderDenied):
            self.spool.describe(self.subject, [third['id']])
        (folder / second['id']).unlink()
        (folder / second['id']).symlink_to(outside)
        with self.assertRaises(ProviderDenied):
            self.read(second)

    def test_records_are_a_closed_sorted_shape(self):
        record = self.put('notes.md', b'# notes')
        self.assertEqual(attachment_records([record]), [record])
        for bad in ([{**record, 'extra': 1}], [{**record, 'size': ATTACHMENT_LIMIT + 1}], [{**record, 'sha256': 'zz'}],
                    [{**record, 'safe': 'other'}], [record, record], 'record', [record] * (ATTACHMENTS_PER_MESSAGE + 1)):
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(ProviderDenied):
                attachment_records(bad)
        self.assertIn('notes.md (7 bytes)', attachment_note([{'name': 'notes.md', 'size': 7}]))
        self.assertIn(FETCH_TOOL, attachment_note([{'name': 'notes.md', 'size': 7}]))
        self.assertEqual(attachment_note([]), '')


    def test_the_spool_holds_no_plain_bytes_and_a_moved_or_cut_piece_fails(self):
        # ADR 0141 required test 1, with pieces of four bytes.
        from . import chat_attachments
        self.addCleanup(setattr, chat_attachments, 'PIECE', chat_attachments.PIECE)
        chat_attachments.PIECE = 4
        data = b'secret-plan-0123456789'
        record = self.put('plan.txt', data)
        path = self.spool.root / self.subject / record['id']
        sealed = path.read_bytes()
        self.assertNotIn(b'secret', sealed)
        self.assertNotIn(b'0123', sealed)
        self.assertEqual(len(sealed), 6 * (12 + 16) + len(data))
        self.assertEqual(self.read(record), data)
        piece = 12 + 4 + 16
        swapped = sealed[piece:2 * piece] + sealed[:piece] + sealed[2 * piece:]
        flipped = bytearray(sealed)
        flipped[20] ^= 1
        cut = sealed[:5 * piece]
        for name, changed in (('swapped', swapped), ('flipped', bytes(flipped)), ('cut', cut),
                              ('extended', sealed + sealed[-piece:])):
            with self.subTest(name), self.assertRaisesRegex(ProviderDenied, 'does not match'):
                path.write_bytes(changed)
                self.read(record)
        # The key is the file's own, and the file is bound to its owner.
        path.write_bytes(sealed)
        with self.assertRaisesRegex(ProviderDenied, 'does not match'):
            self.spool.read(self.tenant, self.subject, record, bytes(32))
        with self.assertRaisesRegex(ProviderDenied, 'does not match'):
            self.spool.read(str(uuid4()), self.subject, record, self.keys[record['id']])

    def test_a_file_whose_key_was_not_kept_is_not_stored(self):
        def refused(record, key):
            raise ProviderDenied('Attachment key unavailable.')
        with self.assertRaisesRegex(ProviderDenied, 'key unavailable'):
            self.spool.store(self.tenant, self.subject, 'a.txt', b'abc', refused)
        self.assertEqual(list((self.spool.root / self.subject).iterdir()), [])

    def test_an_unsent_upload_goes_after_an_hour_and_a_sent_one_stays(self):
        # ADR 0141 required test 4, the spool's part.
        unsent = self.put('draft.txt', b'draft', now=1000.0)
        sent = self.put('sent.txt', b'sent', now=1000.0)
        fresh = self.put('fresh.txt', b'fresh', now=1000.0 + UNSENT_SECONDS - 1)
        self.spool.mark_sent(self.subject, [sent['id']])
        self.spool.mark_sent(self.subject, [str(uuid4())])  # not the member's: nothing happens
        self.assertEqual(self.spool.sweep(now=1000.0 + UNSENT_SECONDS - 1), 0)
        self.assertEqual(self.spool.sweep(now=1000.0 + UNSENT_SECONDS), 1)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.spool.describe(self.subject, [unsent['id']])
        self.assertFalse((self.spool.root / self.subject / unsent['id']).exists())
        self.assertEqual(len(self.spool.describe(self.subject, [sent['id'], fresh['id']])), 2)
        # A send refuses an unsent upload that the sweep can delete before the send marks it.
        late = 1000.0 + UNSENT_SECONDS - 1 + UNSENT_SECONDS - 60  # fresh was stored at 1000 + UNSENT_SECONDS - 1
        self.assertEqual(len(self.spool.describe(self.subject, [sent['id'], fresh['id']], sending=True, now=late - 1)), 2)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.spool.describe(self.subject, [fresh['id']], sending=True, now=late)
        self.assertEqual(len(self.spool.describe(self.subject, [sent['id']], sending=True, now=10.0 ** 10)), 1)
        # A repeated mark of one upload, as a retried send, does not fail the first.
        from unittest.mock import patch
        import os
        replace = os.replace
        def repeated(source, target):
            if not marked:
                marked.append(True)
                self.spool.mark_sent(self.subject, [fresh['id']])
            replace(source, target)
        marked = []
        with patch('workspaces.chat_attachments.os.replace', side_effect=repeated):
            self.spool.mark_sent(self.subject, [fresh['id']])
        self.assertTrue(self.spool.describe(self.subject, [fresh['id']], sending=True, now=10.0 ** 10))
        self.assertEqual(self.spool.sweep(now=10.0 ** 10), 0)
        self.assertEqual(self.read(sent), b'sent')
        # A first upload whose directory another thread made in the same moment is stored.
        with patch('pathlib.Path.exists', return_value=False):
            self.put('first.txt', b'first', subject=self.other)
            self.put('second.txt', b'second', subject=self.other)

    def test_a_file_stored_before_encryption_is_removed(self):
        directory = self.spool.root / self.subject
        directory.mkdir(mode=0o700)
        legacy = str(uuid4())
        (directory / legacy).write_bytes(b'plain')
        (directory / f'{legacy}.json').write_text(json.dumps({
            'id': legacy, 'name': 'old.txt', 'safe': safe_name(legacy, 'old.txt'), 'size': 5,
            'sha256': hashlib.sha256(b'plain').hexdigest(), 'created': 0}))
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.spool.describe(self.subject, [legacy])
        self.assertEqual(self.spool.sweep(), 1)
        self.assertEqual(list(directory.iterdir()), [])


class AttachmentToolTests(SealedSpool, TestCase):
    def setUp(self):
        super().setUp()
        self.record = self.put('Plan.docx', b'PK\x03\x04plan')
        self.listed = [self.record]
        self.calls = []
        def content(grant, action, **values):
            self.calls.append((action, values))
            if action == 'attachment.key':
                # The content service answers only for the admitted message's files.
                if values['attachment'] not in [item['id'] for item in self.listed]:
                    raise ProviderDenied('Attachment not found.')
                return {'key': key_value(self.keys[values['attachment']])}
            return self.listed
        self.executor = AttachmentToolExecutor(self.spool, content)
        self.grant = {'run': str(uuid4()), 'owner': {'tenant': self.tenant, 'subject': self.subject,
                                                     'workspace': str(uuid4())}}

    def call(self, **arguments):
        return {'id': str(uuid4()), 'name': FETCH_TOOL, 'arguments': arguments}

    def test_images_are_recognized_by_content_and_bounded(self):
        # ADR 0141 amendment 2026-10-09: what a vision model sees with the message.
        import base64
        from . import chat_attachments
        png = b'\x89PNG\r\n\x1a\n' + b'p' * 10
        jpeg = self.put('photo.jpg', b'\xff\xd8\xff' + b'j' * 10)
        named_png = self.put('not-an-image.png', b'plain text')
        self.listed = [self.record, self.put('shot.png', png), jpeg, named_png]
        images = self.executor.images(self.grant)
        self.assertEqual([(item['name'], item['media_type']) for item in images],
                         [('shot.png', 'image/png'), ('photo.jpg', 'image/jpeg')])
        self.assertEqual(base64.b64decode(images[0]['data']), png)
        self.addCleanup(setattr, chat_attachments, 'IMAGE_LIMIT', chat_attachments.IMAGE_LIMIT)
        chat_attachments.IMAGE_LIMIT = 13  # the JPEG is 13 bytes, the PNG 18
        self.assertEqual([item['name'] for item in self.executor.images(self.grant)], ['photo.jpg'])
        chat_attachments.IMAGE_LIMIT = 10_000
        self.listed = [self.put(f'{index}.png', png) for index in range(6)]
        self.assertEqual(len(self.executor.images(self.grant)), chat_attachments.IMAGES_PER_MESSAGE)

    def test_the_bot_fetches_an_attached_file_by_name_and_the_host_offers_it_whole(self):
        call = self.call(name='Plan.docx')
        content = json.loads(self.executor.execute(self.grant, {}, call))
        self.assertEqual((content['attachment'], content['bytes'], content['untrusted']), ('Plan.docx', 8, True))
        offered = self.executor.take_result_file(call['id'])
        self.assertEqual((offered['name'], offered['data']), (self.record['safe'], b'PK\x03\x04plan'))
        self.assertIsNone(self.executor.take_result_file(call['id']))
        self.assertEqual([action for action, _ in self.calls], ['attachment.list', 'attachment.key'])
        self.assertEqual(self.calls[1][1], {'attachment': self.record['id']})
        # The guest-side name works too.
        again = self.call(name=self.record['safe'])
        self.executor.execute(self.grant, {}, again)
        self.assertIsNotNone(self.executor.take_result_file(again['id']))

    def test_an_unknown_or_malformed_name_is_a_repairable_refusal_that_names_the_files(self):
        for arguments in ({'name': 'other.pdf'}, {}, {'name': 7}, {'name': 'Plan.docx', 'extra': 1}):
            with self.subTest(arguments=arguments), self.assertRaises(ConnectorArgumentsDenied) as refused:
                self.executor.execute(self.grant, {}, self.call(**arguments))
            self.assertIn('Plan.docx', refused.exception.guidance)
        self.listed = []
        with self.assertRaises(ConnectorArgumentsDenied) as refused:
            self.executor.execute(self.grant, {}, self.call(name='Plan.docx'))
        self.assertIn('no attachments', refused.exception.guidance)
        with self.assertRaises(ProviderDenied):
            self.executor.execute(self.grant, {}, {'id': str(uuid4()), 'name': 'other.tool', 'arguments': {}})

    def test_the_host_tool_table_is_a_guest_called_programmatic_read_with_a_result_file(self):
        table = attachment_host_tools(self.executor)
        entry = table[FETCH_TOOL]
        self.assertEqual((entry['execution'], entry['programmatic_read'], entry['action_class']),
                         ('guest-called', True, 'connector'))
        self.assertEqual(entry['result_file'], self.executor.take_result_file)
        self.assertEqual(entry['declaration']['function']['name'], FETCH_TOOL)
        with self.assertRaises(ProviderDenied):
            attachment_host_tools(object())
        # The broker accepts the table as it checks every host tool table.
        from .model_broker import ModelBroker
        checked = ModelBroker._host_tools_checked(table)
        self.assertEqual(set(checked), {FETCH_TOOL})


@current
class AttachmentRecordStoreTests(ContentServiceFixture, TestCase):
    """The message carries the records; history shows names and sizes; the
    host reads the records back for the fetch tool."""

    def setUp(self):
        self.f = conversation_case(self)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.spool = AttachmentSpool(Path(self.directory.name) / 'attachments')

    def test_a_message_keeps_its_attachment_records_and_a_wake_carries_none(self):
        f = self.f
        record = self.spool.store(f.tenant, f.subject, 'budget.csv', b'a,b\n1,2\n', lambda record, key: None)
        conversation = f.store.create(f.subject)
        request = str(uuid4())
        message = f.store.submit(f.subject, conversation, request, 'Check the budget.', attachments=[record])
        self.assertEqual(f.store.submit(f.subject, conversation, request, 'Check the budget.', attachments=[record]), message)
        with self.assertRaises(ProviderDenied):
            f.store.submit(f.subject, conversation, request, 'Check the budget.')  # the record is part of the message
        self.assertEqual(f.store.attachments(f.subject, conversation, message), [record])
        turn = next(item for item in f.store.history(f.subject, conversation) if item['message'] == message)
        # The identifier opens the member's own preview at the edge (ADR 0145); no digest or spool name.
        self.assertEqual(turn['attachments'], [{'id': record['id'], 'name': 'budget.csv', 'size': 8}])
        self.assertNotIn('sha256', json.dumps(turn))
        plain = f.store.submit(f.subject, conversation, str(uuid4()), 'No files.')
        self.assertEqual(f.store.attachments(f.subject, conversation, plain), [])
        self.assertNotIn('attachments', next(item for item in f.store.history(f.subject, conversation) if item['message'] == plain))
        with self.assertRaises(ProviderDenied):
            f.store.submit(f.subject, conversation, str(uuid4()), 'Wake', origin='schedule', attachments=[record])
        # ADR 0305: a member's message can be spoken; a wake or another value is not.
        spoken = f.store.submit(f.subject, conversation, str(uuid4()), 'Read it to me.', spoken=True)
        self.assertIs(next(item for item in f.store.history(f.subject, conversation)
                           if item['message'] == spoken)['spoken'], True)
        self.assertNotIn('spoken', next(item for item in f.store.history(f.subject, conversation) if item['message'] == plain))
        for origin, value in (('schedule', True), (None, 1)):
            with self.subTest(origin=origin, value=value), self.assertRaises(ProviderDenied):
                f.store.submit(f.subject, conversation, str(uuid4()), 'Wake', origin=origin, spoken=value)
        with self.assertRaises(ProviderDenied):
            f.store.submit(f.subject, conversation, str(uuid4()), 'Bad', attachments=[{'id': 'x'}])


    def test_a_files_key_is_released_only_for_its_own_message_and_owner(self):
        # ADR 0141 required tests 2 and 3, the content service's part.
        import os
        f = self.f
        keys = {}
        def wrap(record, key):
            self.assertIs(f.store.wrap_attachment_key(f.subject, record['id'], key, record['size'], record['sha256']), True)
            keys[record['id']] = key
        sent = self.spool.store(f.tenant, f.subject, 'budget.csv', b'a,b\n1,2\n', wrap)
        unsent = self.spool.store(f.tenant, f.subject, 'draft.txt', b'draft', wrap)
        conversation = f.store.create(f.subject)
        message = f.store.submit(f.subject, conversation, str(uuid4()), 'Check it.', attachments=[sent])
        plain = f.store.submit(f.subject, conversation, str(uuid4()), 'No files.')
        key = f.store.turn_attachment_key(f.subject, conversation, message, sent['id'])
        self.assertEqual(key, keys[sent['id']])
        self.assertEqual(self.spool.read(f.tenant, f.subject, sent, key), b'a,b\n1,2\n')
        for args in ((f.subject, conversation, message, unsent['id']),       # the member's, not on this message
                     (f.subject, conversation, plain, sent['id']),           # another message
                     (f.subject, conversation, message, str(uuid4()))):      # unknown
            with self.subTest(args=args), self.assertRaisesRegex(ProviderDenied, 'not found'):
                f.store.turn_attachment_key(*args)
        with self.assertRaises(ProviderDenied):
            f.store.turn_attachment_key(f.other, conversation, message, sent['id'])
        # The member's own login opens their own file, sent or not; another member's does not.
        self.assertEqual(f.store.own_attachment_key(f.subject, unsent['id']), keys[unsent['id']])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            f.store.own_attachment_key(f.other, unsent['id'])
        # One key per file; a malformed key is refused before custody.
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting'):
            f.store.wrap_attachment_key(f.subject, sent['id'], os.urandom(32), sent['size'], sent['sha256'])
        for bad in ((b'short', 5, 'a' * 64), (os.urandom(32), 0, 'a' * 64), (os.urandom(32), 5, 'A' * 64)):
            with self.subTest(bad=bad[1:]), self.assertRaisesRegex(ProviderDenied, 'Invalid attachment key'):
                f.store.wrap_attachment_key(f.subject, str(uuid4()), *bad)
        # A wrapped key changed in the store opens nothing.
        self.content_rows('UPDATE attachment_keys SET size=size+1 WHERE attachment=?', (unsent['id'],))
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            f.store.own_attachment_key(f.subject, unsent['id'])


    def expire(self, conversation, message):
        """Finish the turn, age it past a 30-day cutoff, and expire it."""
        import time
        f = self.f
        f.store.append(f.subject, conversation, message, 0, 'Done.')
        f.store.finish(f.subject, conversation, message, 'completed')
        cutoff = time.time() - 30 * 86_400
        self.content_rows("""UPDATE tenant_activity SET recorded_at=? WHERE subject=? AND conversation=?
            AND message=? AND operation='turn.finished'""", (cutoff - 1, f.subject, conversation, message))
        return f.store.expire_terminal_turn(f.subject, conversation, message, cutoff)

    def test_expiring_a_turn_deletes_its_files_keys_and_names_them(self):
        # ADR 0141 slice 2, required test 5.
        f = self.f
        keys = {}

        def wrap(record, key):
            f.store.wrap_attachment_key(f.subject, record['id'], key, record['size'], record['sha256'])
            keys[record['id']] = key
        old = self.spool.store(f.tenant, f.subject, 'old.txt', b'old', wrap)
        shared = self.spool.store(f.tenant, f.subject, 'shared.txt', b'shared', wrap)
        kept = self.spool.store(f.tenant, f.subject, 'kept.txt', b'kept', wrap)
        conversation = f.store.create(f.subject)
        first = f.store.submit(f.subject, conversation, str(uuid4()), 'One.', attachments=[old, shared])
        second = f.store.submit(f.subject, conversation, str(uuid4()), 'Two.', attachments=[shared, kept])
        expired = self.expire(conversation, first)
        # A file another live message still carries keeps its key.
        self.assertEqual(expired['attachments'], [old['id']])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            f.store.own_attachment_key(f.subject, old['id'])
        self.assertEqual(f.store.turn_attachment_key(f.subject, conversation, second, shared['id']), keys[shared['id']])
        self.assertEqual(f.store.expired_attachment_files(), [(f.subject, old['id'])])
        row = self.content_rows('SELECT conversation, message FROM expired_attachments WHERE attachment=?',
                                 (old['id'],)).fetchone()
        self.assertEqual(tuple(row), (conversation, first))
        from workspaces.chat_attachments import remove_expired_attachment_files
        self.assertEqual(remove_expired_attachment_files(f.store, self.spool.root), 1)
        # The tombstone stays, and the next run does not scan it again.
        self.assertEqual(f.store.expired_attachment_files(), [])
        self.assertEqual(remove_expired_attachment_files(f.store, self.spool.root), 0)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.spool.read(f.tenant, f.subject, old, keys[old['id']])
        # When the last message carrying it expires, the shared file goes too.
        self.assertEqual(sorted(self.expire(conversation, second)['attachments']), sorted([shared['id'], kept['id']]))
        self.assertEqual({pair[1] for pair in f.store.expired_attachment_files()}, {shared['id'], kept['id']})
        self.assertEqual(f.store.expired_attachment_files(after=max(shared['id'], kept['id'])), [])
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM expired_attachments').fetchone()[0], 3)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM attachment_keys').fetchone()[0], 0)

    def test_the_open_expiry_run_deletes_only_the_records_past_their_period(self):
        # Owner decision of 2026-11-28: the daily run of the open edition (workspaces.open_expiry), 90 days. It also
        # erases every turn, file and other record of a deleted member whose computer is gone,
        # here f.other.
        import time
        from unittest.mock import patch
        from . import open_expiry
        from .assistant_contract import ADMIN
        f, now, day = self.f, time.time(), 86_400
        from .skill_records_postgresql import PostgreSQLSkillRecords
        from .skill_store import SkillStore
        schedules, bots, rooms = self.current_schedules(), self.current_bots(), self.current_rooms()
        skills = SkillStore.from_records(PostgreSQLSkillRecords(self.content_records()))
        self.addCleanup(bots.close)
        self.addCleanup(skills.close)
        owner = {'tenant': f.tenant, 'subject': f.subject, 'workspace': str(uuid4())}
        admin = bots.ensure_assistants(owner, [ADMIN])[ADMIN]

        def turn(age, *, finish=True, bot=None, attachments=(), subject=f.subject):
            conversation = f.store.create(subject, bot)
            message = f.store.submit(subject, conversation, str(uuid4()), 'Hello.', attachments=list(attachments))
            if finish:
                f.store.append(subject, conversation, message, 0, 'Done.')
                f.store.finish(subject, conversation, message, 'completed')
            self.content_rows('UPDATE tenant_activity SET recorded_at=? WHERE subject=? AND conversation=?',
                              (now - age * day, subject, conversation))
            return conversation, message

        def spooled(subject, name):
            return self.spool.store(f.tenant, subject, name, b'old', lambda record, key: f.store.wrap_attachment_key(
                subject, record['id'], key, record['size'], record['sha256']))
        sent, erased = spooled(f.subject, 'old.txt'), spooled(f.other, 'erased.txt')
        old = turn(91, attachments=[sent])
        turn(1, subject=f.other, attachments=[erased])
        turn(1, subject=f.other, finish=False)
        turn(91, finish=False)
        kept = turn(89)
        assistant = turn(31, bot=admin)
        for conversation in (assistant[0], kept[0]):
            bots.assistant_mark(owner, conversation, ['web'])

        def propose(spec):
            return schedules.propose(owner, kept[0], session_digest='a' * 64, permission_revision=1,
                                     run=str(uuid4()), spec=spec, now=now)
        ended, standing = propose({'due': 600, 'prompt': 'once'}), propose({'due': 600, 'prompt': 'hourly', 'every': 3600})
        schedules.cancel(owner, kept[0], ended['id'])
        schedules.fired(standing['id'], old[1], now=now - 91 * day)
        self.content_rows('UPDATE schedules SET ended_at=? WHERE id=?', (now - 91 * day, ended['id']))
        self.content_rows('UPDATE schedules SET state=?, due=?, fired_at=? WHERE id=?',
                          ('pending', now + 600, now - 91 * day, standing['id']))
        run = lambda members=(): open_expiry.expire_company(  # noqa: E731
            f.store, schedules, bots, tenant=f.tenant, days=90, now=now, spool_root=self.spool.root, members=members,
            skills=skills, rooms=rooms)
        calls = []

        def spy_on(store, name):
            call = getattr(store, name)
            return patch.object(store, name, side_effect=lambda *args: calls.append((name, args)) or call(*args))

        spies = [spy_on(store, name)
                 for store, name in ((f.store, 'notes_delete'), (bots, 'erase_member'), (schedules, 'erase_member'),
                                     (skills, 'erase_member'), (rooms, 'erase_member'))]
        for spy in spies:
            spy.start()
        self.assertEqual(run([f.other]), dict(turns=2, unfinished=1, schedules=1, schedule_links=2, members_erased=1,
                                              members_left=0, member_turns=2, attachment_files=2, marks=1, more=False,
                                              erased=[f.other]))
        for spy in spies:
            spy.stop()
        self.assertEqual(calls, [('notes_delete', (f.other,))] + [('erase_member', (f.tenant, f.other))] * 4)
        self.assertEqual([row[0] for row in self.content_rows('SELECT DISTINCT conversation FROM tenant_activity')],
                         [kept[0]])
        self.assertFalse((self.spool.root / f.subject / sent['id']).exists())
        self.assertFalse((self.spool.root / f.other / erased['id']).exists())
        self.assertEqual([row[0] for row in self.content_rows('SELECT id FROM schedules WHERE id IN (?, ?)',
                                                              (ended['id'], standing['id']))], [standing['id']])
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM schedule_turns').fetchone()[0], 0)
        self.assertEqual([page[0] for page in bots.assistant_marks_page(f.tenant)], [kept[0]])
        # A member whose erase stops at its bound, or whose records fail, stays unmarked; the next run erases them.
        third = f.other
        turn(1, subject=third), turn(1, subject=third)
        with patch.object(open_expiry, 'PAGE', 1), patch.object(open_expiry, 'MAX_PAGES', 1):
            stopped = run([third])
        with patch.object(skills, 'erase_member', side_effect=ProviderDenied('unavailable')):
            failed = run([third])
        done = run([third])
        self.assertEqual([(each['member_turns'], each['members_left'], each['erased'], each['more'])
                          for each in (stopped, failed)], [(1, 1, [], True), (1, 1, [], True)])
        self.assertEqual((done['members_erased'], done['member_turns'], done['erased']), (1, 0, [third]))
        # A second run finds nothing; an agent kind of another edition has no open period and refuses.
        self.assertEqual(run(), dict(dict.fromkeys(open_expiry.COUNTS, 0), more=False, erased=[]))
        with patch.object(bots, 'assistant_kinds', return_value={admin: 'other'}), self.assertRaises(ProviderDenied):
            run()


class AttachmentPreloadTests(TestCase):
    """ADR 0141 amendment 2026-10-09: the host fetches a message's files first."""

    def test_the_context_names_each_attached_file_once(self):
        from .bot_effects import BotEffectsService
        hints = BotEffectsService.attachment_hints({'preload_tools': ['web.search']},
                                                   [{'name': 'a.pdf'}, {'name': 'a.pdf'}, {'name': 'b.txt'}])
        self.assertEqual(hints, {'preload_tools': ['web.search'], 'attachments': ['a.pdf', 'b.txt']})
        self.assertEqual(BotEffectsService.attachment_hints({'preload_tools': ['web.search']}, []),
                         {'preload_tools': ['web.search']})

    def test_the_session_accepts_only_bounded_distinct_file_names(self):
        from .model_session import ModelSession
        grant = {'generation': 3}
        base = {'base_cursor': 2, 'generation': 3, 'prefix': {'messages': []}, 'records': [],
                'transcript_start': 0, 'transcript_end': 0, 'next_sequence': 0}

        class Session:
            def __init__(self, value):
                self.value = value

            def content(self, grant, action, schema):
                return dict(self.value)

        self.assertEqual(ModelSession.agent_context(Session({**base, 'attachments': ['résumé.pdf']}), grant)
                         ['attachments'], ['résumé.pdf'])
        for bad in ([], ['a'] * 2, ['x/../y'], [''], ['n'] * (ATTACHMENTS_PER_MESSAGE + 1), 'a.pdf', [3]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ProviderDenied, 'attachments'):
                ModelSession.agent_context(Session({**base, 'attachments': bad}), grant)
