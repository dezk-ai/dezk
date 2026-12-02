"""ADR 0133, 2026-10-10: sharing an answer to a room, the room folder, and owner context."""
import base64
import json
import hashlib
from unittest import TestCase
from uuid import uuid4

from testing.service_schema_test_support import ContentServiceFixture

from .firecracker import ProviderDenied
from .room_store import BOT_WRITE_LIMIT, FOLDER_FILES, READ_CHUNK, UPLOAD_CHUNK, share_digest
from .test_room_store import RoomStoreTests, current

NOW = 1_800_000_000.0


@current
class RoomShareTests(ContentServiceFixture, TestCase):
    storage_failure = ProviderDenied
    other_store = RoomStoreTests.other_store

    def test_independent_uploads_cannot_exceed_the_owner_limit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from .room_store import UPLOADS_PER_OWNER
        for _ in range(UPLOADS_PER_OWNER - 1):
            self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], str(uuid4()), 0, b'x', now=NOW)
        other = self.other_store()
        self.addCleanup(other.close)
        barrier = Barrier(2)
        def upload(store):
            barrier.wait(timeout=5)
            try:
                store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], str(uuid4()), 0, b'x', now=NOW)
                return True
            except ProviderDenied as exc:
                if 'Unfinished room uploads exceed' not in str(exc):
                    raise
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted = list(pool.map(upload, (self.store, other)))
        self.assertEqual(sorted(accepted), [False, True])
        self.assertEqual(self.content_rows('SELECT count(*) FROM room_uploads').fetchone()[0], UPLOADS_PER_OWNER)

    def seed_file(self, *values):
        with self.store.lock, self.store.records.operation():
            return self.store._put_live(*values)

    def test_conflicting_context_owner_does_not_publish_a_file(self):
        self.store.set_context(self.tenant, self.finance, self.room, self.room_bot['id'], 'Original', now=NOW)
        self.content_rows('UPDATE room_contexts SET owner=? WHERE room=? AND room_bot=?',
            (self.sales, self.room, self.room_bot['id']))
        with self.assertRaises(ProviderDenied):
            self.store.add_context_file(self.tenant, self.finance, self.room, self.room_bot['id'], 'blocked.txt', b'x', now=NOW)
        self.assertEqual(self.store.folder(self.tenant, self.finance, self.room)['files'], [])
        self.assertEqual(self.store.contexts(self.room)[self.room_bot['id']], {'notes': 'Original', 'version': 1})
    record = RoomStoreTests.record

    def setUp(self):
        RoomStoreTests.setUp(self)
        self.room_bot = {'id': str(uuid4()), 'owner': self.finance, 'bot': str(uuid4()), 'owner_name': 'Finance',
                         'profile': [], 'profile_version': 0}
        self.members = [self.sales, self.finance]
        self.sync()

    def sync(self, members=None, bots=None, rooms=None):
        self.members = self.members if members is None else members
        self.store.sync(self.tenant, [self.record(self.members, bots=[self.room_bot] if bots is None else bots)]
                        if rooms is None else rooms, now=NOW)

    def running_turn(self, profile=None):
        if profile is not None:
            self.room_bot = {**self.room_bot, 'profile': profile, 'profile_version': self.room_bot['profile_version'] + 1}
            self.sync()
        post = self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Make the list', now=NOW,
                               ask=self.room_bot['id'], bot_name='Ledger')
        self.store.bind(post['turn'], 'a' * 64, str(uuid4()))
        self.store.woken(post['turn'], str(uuid4()), str(uuid4()))
        return post['turn']

    def folder(self, subject=None):
        return [item['name'] for item in self.store.folder(self.tenant, subject or self.sales, self.room)['files']]

    def download(self, name, subject=None):
        part = self.store.file_part(self.tenant, subject or self.sales, self.room, name, 0)
        return base64.b64decode(part['data'])

    # --- sharing an answer -------------------------------------------------

    def test_a_shared_answer_posts_only_as_previewed_and_names_its_bot(self):
        preview = self.store.share_preview(self.tenant, self.sales, self.room, 'Open issues: #1, #2')
        self.assertEqual((preview['room_name'], preview['members'], preview['text']),
                         ('Deals', ['Sales', 'Finance'], 'Open issues: #1, #2'))
        request = str(uuid4())
        shared = self.store.share(self.tenant, self.sales, self.room, request, 'Open issues: #1, #2', 'Assistant',
                                  preview['digest'], now=NOW)
        self.assertTrue(shared['posted'])
        post = self.store.history(self.tenant, self.finance, self.room)['posts'][-1]
        self.assertEqual((post['author_kind'], post['author_name'], post['shared_from'], post['text']),
                         ('member', 'Sales', 'Assistant', 'Open issues: #1, #2'))
        # A retry of the same request posts once.
        again = self.store.share(self.tenant, self.sales, self.room, request, 'Open issues: #1, #2', 'Assistant',
                                 preview['digest'], now=NOW)
        self.assertEqual(again['post']['id'], post['id'])
        self.assertEqual(len(self.store.history(self.tenant, self.sales, self.room)['posts']), 1)

    def test_a_member_change_or_other_text_after_the_preview_refuses_the_share(self):
        preview = self.store.share_preview(self.tenant, self.sales, self.room, 'Totals')
        self.sync(members=[self.sales, self.finance, self.auditor])
        changed = self.store.share(self.tenant, self.sales, self.room, str(uuid4()), 'Totals', 'Assistant',
                                   preview['digest'], now=NOW)
        self.assertEqual((changed['posted'], changed['changed'], changed['members']),
                         (False, True, ['Sales', 'Finance', 'Auditor']))
        self.assertEqual(changed['digest'], share_digest('Totals', [self.sales, self.finance, self.auditor]))
        other = self.store.share(self.tenant, self.sales, self.room, str(uuid4()), 'Other text', 'Assistant',
                                 changed['digest'], now=NOW)
        self.assertFalse(other['posted'])
        self.assertEqual(self.store.history(self.tenant, self.sales, self.room)['posts'], [])

    def test_a_non_member_or_another_company_cannot_share_and_finds_no_room(self):
        for tenant, subject in ((self.tenant, self.auditor), (self.other_tenant, self.sales)):
            with self.subTest(subject=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.share_preview(tenant, subject, self.room, 'x')
            with self.subTest(share=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.share(tenant, subject, self.room, str(uuid4()), 'x', 'Bot', 'a' * 64)

    # --- the room folder -----------------------------------------------------

    def test_a_bots_file_reaches_the_folder_with_an_answer_that_posts_at_once(self):
        turn = self.running_turn()
        written = self.store.turn_file_write(turn, 'issues.csv', 'id,title\n1,Fix\n', now=NOW)
        self.assertEqual(written['written'], 'issues.csv')
        # The room does not see it before the answer, but the turn reads its own version.
        self.assertEqual(self.folder(), [])
        self.assertTrue(self.store.turn_files(turn)['files'][0]['staged'])
        self.assertEqual(self.store.turn_file_read(turn, 'issues.csv')['text'], 'id,title\n1,Fix\n')
        post = self.store.answered(turn, 'Saved issues.csv.', now=NOW)
        self.assertEqual(post['files'], ['issues.csv'])
        self.assertEqual(self.folder(self.finance), ['issues.csv'])
        self.assertEqual(self.download('issues.csv'), b'id,title\n1,Fix\n')
        # A later turn reads it back and appends.
        later = self.running_turn()
        self.assertEqual(self.store.turn_file_read(later, 'issues.csv')['text'], 'id,title\n1,Fix\n')
        self.store.turn_file_write(later, 'issues.csv', '2,Ship\n', append=True, now=NOW)
        self.store.answered(later, 'Added one.', now=NOW)
        self.assertEqual(self.download('issues.csv'), b'id,title\n1,Fix\n2,Ship\n')
        # ADR 0292: a write with a base publishes only while the folder still holds that version.
        import hashlib
        older = hashlib.sha256(b'id,title\n1,Fix\n').hexdigest()
        current = hashlib.sha256(b'id,title\n1,Fix\n2,Ship\n').hexdigest()
        stale = self.running_turn()
        self.store.turn_file_write(stale, 'issues.csv', 'stale\n', now=NOW, base=older)
        self.store.turn_file_write(stale, 'new.csv', 'n\n', now=NOW, base='')
        late = self.store.answered(stale, 'Second.', now=NOW)
        self.assertEqual((late['files'], self.download('issues.csv')), (['new.csv'], b'id,title\n1,Fix\n2,Ship\n'))
        self.assertIn('Not saved: issues.csv. The room folder changed', late['text'])
        fresh = self.running_turn()
        self.store.turn_file_write(fresh, 'issues.csv', 'one\n', now=NOW, base=current)
        self.store.turn_file_write(fresh, 'new.csv', 'again\n', now=NOW, base='')
        post = self.store.answered(fresh, 'Fresh.', now=NOW)
        self.assertEqual(self.download('issues.csv'), b'one\n')
        self.assertIn('Not saved: new.csv', post['text'])
        checked = self.running_turn()
        for bad in ('x', 'A' * 64, 7):
            with self.subTest(base=bad), self.assertRaises(ProviderDenied):
                self.store.turn_file_write(checked, 'b.csv', 'b', now=NOW, base=bad)

    def test_a_sourced_turns_file_waits_for_the_owners_review_with_its_answer(self):
        turn = self.running_turn(profile=['mail'])
        self.store.turn_file_write(turn, 'mail.md', 'Private summary', now=NOW)
        self.store.await_consent(turn, 'Summary in mail.md', now=NOW, read=['mail'])
        self.assertEqual(self.folder(), [])
        review = self.store.history(self.tenant, self.finance, self.room)['pending'][0]
        self.assertEqual(review['files'], ['mail.md'])
        # Only the owner sees what is waiting.
        self.assertNotIn('files', self.store.history(self.tenant, self.sales, self.room)['pending'][0])
        self.store.consent(self.tenant, self.finance, turn, 'decline', now=NOW)
        self.assertEqual(self.folder(), [])
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM room_files').fetchone()[0], 0)
        approved = self.running_turn()
        self.store.turn_file_write(approved, 'mail.md', 'Summary', now=NOW)
        self.store.await_consent(approved, 'Summary in mail.md', now=NOW, read=['mail'])
        self.store.consent(self.tenant, self.finance, approved, 'approve', now=NOW)
        self.assertEqual(self.folder(), ['mail.md'])

    def test_a_failed_turn_leaves_nothing_in_the_folder(self):
        turn = self.running_turn()
        self.store.turn_file_write(turn, 'draft.txt', 'half', now=NOW)
        self.store.failed(turn, 'worker-failed', now=NOW)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM room_files').fetchone()[0], 0)
        with self.assertRaisesRegex(ProviderDenied, 'not running'):
            self.store.turn_file_write(turn, 'draft.txt', 'late', now=NOW)

    def test_reads_page_through_text_and_refuse_binary_and_unknown_files(self):
        turn = self.running_turn()
        self.store.turn_file_write(turn, 'big.txt', 'x' * (READ_CHUNK + 10), now=NOW)
        first = self.store.turn_file_read(turn, 'big.txt')
        self.assertEqual((len(first['text']), first['next_offset']), (READ_CHUNK, READ_CHUNK))
        rest = self.store.turn_file_read(turn, 'big.txt', first['next_offset'])
        self.assertEqual((len(rest['text']), rest['next_offset']), (10, None))
        self.assertIn('refused', self.store.turn_file_read(turn, 'missing.txt'))
        self.store.answered(turn, 'ok', now=NOW)
        self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], upload := str(uuid4()), 0,
                                b'%PDF-1.4 binary', now=NOW)
        data = self.store.take_upload(self.tenant, self.finance, self.room, self.room_bot['id'], upload, 15,
                                      hashlib.sha256(b'%PDF-1.4 binary').hexdigest())
        self.store.add_context_file(self.tenant, self.finance, self.room, self.room_bot['id'], 'terms.pdf', data,
                                    now=NOW, upload=upload)
        later = self.running_turn()
        self.assertIn('not text', self.store.turn_file_read(later, 'terms.pdf')['refused'])

    def test_names_sizes_and_the_folder_quota_are_bounded(self):
        turn = self.running_turn()
        for name in ('../x', 'a/b', '', 'x' * 121, 'bad\nname'):
            with self.subTest(name=name), self.assertRaises(ProviderDenied):
                self.store.turn_file_write(turn, name, 'x', now=NOW)
        self.assertIn('refused', self.store.turn_file_write(turn, 'huge.txt', 'x' * (BOT_WRITE_LIMIT + 1), now=NOW))
        for index in range(FOLDER_FILES):
            self.seed_file(self.room, self.tenant, f'f{index}.txt', b'x', 'bot', self.room_bot['id'],
                                 'Ledger', NOW)
        self.assertIn('full', self.store.turn_file_write(turn, 'one-more.txt', 'x', now=NOW)['refused'])
        # Replacing a file that is already there still fits.
        self.assertEqual(self.store.turn_file_write(turn, 'f0.txt', 'y', now=NOW)['written'], 'f0.txt')

    def test_a_file_that_no_longer_fits_when_the_answer_posts_is_named_not_saved(self):
        turn = self.running_turn()
        self.store.turn_file_write(turn, 'late.txt', 'x', now=NOW)
        for index in range(FOLDER_FILES):
            self.seed_file(self.room, self.tenant, f'f{index}.txt', b'x', 'context', self.room_bot['id'],
                                 'Finance (context)', NOW)
        post = self.store.answered(turn, 'Done.', now=NOW)
        self.assertNotIn('files', post)
        self.assertIn('Not saved to the room folder, which is full: late.txt', post['text'])

    def test_only_current_members_list_or_download_and_a_gone_room_takes_its_folder(self):
        turn = self.running_turn()
        self.store.turn_file_write(turn, 'notes.md', 'hello', now=NOW)
        self.store.answered(turn, 'ok', now=NOW)
        for tenant, subject in ((self.tenant, self.auditor), (self.other_tenant, self.sales)):
            with self.subTest(subject=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.folder(tenant, subject, self.room)
            with self.subTest(download=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.file_part(tenant, subject, self.room, 'notes.md', 0)
        self.sync(rooms=[])
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM room_files').fetchone()[0], 0)

    def test_a_preview_from_a_post_follows_that_posts_audience_and_its_review(self):
        """ADR 0145 as amended by ADR 0178: a file chip's preview names its post.
        The post must be in the room, reach the reader, and have published the
        file; a file id or name alone grants nothing, and a staged file is not read."""
        turn = self.running_turn()
        self.store.turn_file_write(turn, 'notes.md', '# Notes', now=NOW)
        answer = self.store.answered(turn, 'Saved notes.md.', now=NOW)
        part = self.store.file_part(self.tenant, self.finance, self.room, 'notes.md', 0, post=answer['id'])
        self.assertEqual((part['type'], base64.b64decode(part['data'])), ('text/markdown', b'# Notes'))
        question = self.store.history(self.tenant, self.sales, self.room)['posts'][0]
        self.assertNotIn('files', question)
        # A member who joins later reads the folder, but not through a post outside their audience.
        self.sync(members=[self.sales, self.finance, self.auditor])
        self.assertEqual(self.download('notes.md', self.auditor), b'# Notes')
        for subject, post, name in ((self.auditor, answer['id'], 'notes.md'), (self.sales, question['id'], 'notes.md'),
                                    (self.sales, str(uuid4()), 'notes.md'), (self.sales, answer['id'], 'other.md')):
            with self.subTest(subject=subject, post=post, name=name), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.file_part(self.tenant, subject, self.room, name, 0, post=post)
        # A removed member and another company find neither the room nor the file.
        self.sync(members=[self.sales, self.auditor])
        for tenant, subject in ((self.tenant, self.finance), (self.other_tenant, self.sales)):
            with self.subTest(removed=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.file_part(tenant, subject, self.room, 'notes.md', 0, post=answer['id'])
        # A post of another room does not open this room's file.
        other_room = str(uuid4())
        self.sync(rooms=[self.record(self.members, bots=[self.room_bot]),
                         self.record(self.members, bots=[self.room_bot], id=other_room, name='Other')])
        elsewhere = self.store.post(self.tenant, self.sales, other_room, str(uuid4()), 'hi', now=NOW)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.file_part(self.tenant, self.sales, self.room, 'notes.md', 0, post=elsewhere['id'])
        # A file waiting for its owner's review is not read, with or without a post.
        self.sync(members=[self.sales, self.finance])
        sourced = self.running_turn(profile=['mail'])
        self.store.turn_file_write(sourced, 'mail.md', 'Private summary', now=NOW)
        self.store.await_consent(sourced, 'Summary in mail.md', now=NOW, read=['mail'])
        for subject in (self.sales, self.finance):
            with self.subTest(staged=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.file_part(self.tenant, subject, self.room, 'mail.md', 0)
            with self.subTest(staged_post=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.file_part(self.tenant, subject, self.room, 'mail.md', 0, post=answer['id'])
        self.store.consent(self.tenant, self.finance, sourced, 'approve', now=NOW)
        reviewed = self.store.history(self.tenant, self.sales, self.room)['posts'][-1]
        self.assertEqual(reviewed['files'], ['mail.md'])
        part = self.store.file_part(self.tenant, self.sales, self.room, 'mail.md', 0, post=reviewed['id'])
        self.assertEqual(base64.b64decode(part['data']), b'Private summary')

    def test_a_bot_of_another_owner_reads_the_same_folder(self):
        other = {'id': str(uuid4()), 'owner': self.sales, 'bot': str(uuid4()), 'owner_name': 'Sales',
                 'profile': [], 'profile_version': 0}
        self.sync(bots=[self.room_bot, other])
        turn = self.running_turn()
        self.store.turn_file_write(turn, 'shared.txt', 'from Finance', now=NOW)
        self.store.answered(turn, 'ok', now=NOW)
        post = self.store.post(self.tenant, self.finance, self.room, str(uuid4()), 'Read it', now=NOW,
                               ask=other['id'], bot_name='Pipeline')
        self.store.bind(post['turn'], 'b' * 64, str(uuid4()))
        self.store.woken(post['turn'], str(uuid4()), str(uuid4()))
        self.assertEqual(self.store.turn_file_read(post['turn'], 'shared.txt')['text'], 'from Finance')

    # --- owner context ------------------------------------------------------

    def test_only_the_owner_sets_context_and_every_turn_of_that_bot_reads_it(self):
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.set_context(self.tenant, self.sales, self.room, self.room_bot['id'], 'Mine now')
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.set_context(self.other_tenant, self.finance, self.room, self.room_bot['id'], 'x')
        self.assertEqual(self.store.set_context(self.tenant, self.finance, self.room, self.room_bot['id'],
                                                'Fiscal year starts in April.', now=NOW)['version'], 1)
        seen = self.store.history(self.tenant, self.sales, self.room)['contexts']
        self.assertEqual(seen[self.room_bot['id']], {'notes': 'Fiscal year starts in April.', 'version': 1})
        turn = self.running_turn()
        prompt = self.store.prompt(self.store.turn(turn))
        self.assertIn('Notes Finance gave you for this room (every member can read them): Fiscal year starts in April.',
                      prompt)
        self.assertEqual(self.store.turn(turn)['context_version'], 1)
        with self.assertRaises(ProviderDenied):
            self.store.set_context(self.tenant, self.finance, self.room, self.room_bot['id'], 'x' * 8001)
        # Long notes and long posts still make one turn message: the oldest posts go, the question stays
        # (live run, 2026-11-16: a busy room's turns were refused "Invalid text size").
        from .conversations import MESSAGE_LIMIT
        self.store.answered(turn, 'Noted.', now=NOW)
        self.store.set_context(self.tenant, self.finance, self.room, self.room_bot['id'], 'n' * 7900, now=NOW)
        for _ in range(3):
            self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'p' * 7000, now=NOW)
        prompt = self.store.prompt(self.store.turn(self.running_turn()))
        self.assertLessEqual(len(prompt.encode('utf-8')), MESSAGE_LIMIT)
        self.assertTrue(prompt.endswith('Make the list'))

    def test_an_owner_file_arrives_in_order_matches_its_digest_and_leaves_with_the_bot(self):
        data = b'a' * (UPLOAD_CHUNK + 5)
        upload = str(uuid4())
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.upload_chunk(self.tenant, self.sales, self.room, self.room_bot['id'], upload, 0, data[:10])
        self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], upload, 0,
                                data[:UPLOAD_CHUNK], now=NOW)
        with self.assertRaisesRegex(ProviderDenied, 'out of order'):
            self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], upload, 3, b'x', now=NOW)
        self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], upload, UPLOAD_CHUNK,
                                data[UPLOAD_CHUNK:], now=NOW)
        with self.assertRaisesRegex(ProviderDenied, 'does not match'):
            self.store.take_upload(self.tenant, self.finance, self.room, self.room_bot['id'], upload, len(data),
                                   hashlib.sha256(b'other').hexdigest())
        taken = self.store.take_upload(self.tenant, self.finance, self.room, self.room_bot['id'], upload, len(data),
                                       hashlib.sha256(data).hexdigest())
        self.store.add_context_file(self.tenant, self.finance, self.room, self.room_bot['id'], 'rates.txt', taken,
                                    now=NOW, upload=upload)
        listed = self.store.folder(self.tenant, self.sales, self.room)['files'][0]
        self.assertEqual((listed['name'], listed['author_kind'], listed['author_name']),
                         ('rates.txt', 'context', 'Finance (context)'))
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM room_uploads').fetchone()[0], 0)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.remove_context_file(self.tenant, self.sales, self.room, self.room_bot['id'], 'rates.txt')
        # The bot leaving the room takes the context its owner gave it.
        self.store.set_context(self.tenant, self.finance, self.room, self.room_bot['id'], 'notes', now=NOW)
        self.sync(bots=[])
        self.assertEqual(self.folder(), [])
        self.assertEqual(self.store.contexts(self.room), {})

    def test_a_large_file_downloads_in_parts(self):
        data = bytes(range(256)) * 2000
        self.seed_file(self.room, self.tenant, 'blob.bin', data, 'context', self.room_bot['id'], 'Finance', NOW)
        first = self.store.file_part(self.tenant, self.sales, self.room, 'blob.bin', 0)
        second = self.store.file_part(self.tenant, self.sales, self.room, 'blob.bin', 1)
        self.assertEqual(first['parts'], 2)
        self.assertEqual(base64.b64decode(first['data']) + base64.b64decode(second['data']), data)
        with self.assertRaises(ProviderDenied):
            self.store.file_part(self.tenant, self.sales, self.room, 'blob.bin', 2)


    def test_context_names_remain_owned_and_staged_writes_cannot_replace_them(self):
        other = {'id': str(uuid4()), 'owner': self.sales, 'bot': str(uuid4()),
                 'owner_name': 'Sales', 'profile': [], 'profile_version': 0}
        self.sync(bots=[self.room_bot, other])
        self.store.add_context_file(self.tenant,self.finance,self.room,self.room_bot['id'],
            'owned.txt',b'original owner context',now=NOW)
        turn=self.running_turn()
        self.assertIn('refused',self.store.turn_file_write(turn,'owned.txt','overwrite',now=NOW))
        with self.assertRaises(ProviderDenied):
            self.store.add_context_file(self.tenant,self.sales,self.room,other['id'],'owned.txt',b'other',now=NOW)
        self.store.turn_file_write(turn,'late.txt','staged',now=NOW)
        self.store.add_context_file(self.tenant,self.sales,self.room,other['id'],'late.txt',b'late context',now=NOW)
        post=self.store.answered(turn,'Done',now=NOW)
        self.assertIn('managed by their owners',post['text'])
        self.assertEqual(self.download('late.txt'),b'late context')
        self.assertEqual(self.store.remove_context_file(self.tenant,self.finance,self.room,
            self.room_bot['id'],'owned.txt',now=NOW),{'removed':'owned.txt'})

    def test_utf8_text_pages_preserve_characters_split_by_the_byte_limit(self):
        text='x'*(READ_CHUNK-1)+'€😀z'
        turn=self.running_turn()
        self.store.turn_file_write(turn,'unicode.txt',text,now=NOW)
        first=self.store.turn_file_read(turn,'unicode.txt')
        second=self.store.turn_file_read(turn,'unicode.txt',first['next_offset'])
        self.assertEqual(first['text']+second['text'],text)
        self.assertIsNone(second['next_offset'])
        self.assertIn('refused',self.store.turn_file_read(turn,'unicode.txt',READ_CHUNK))

    def test_a_stray_continuation_byte_does_not_stop_paging(self):
        # A file that is not UTF-8 may put a lone continuation byte
        # at a page boundary; the next page starts there.
        data=b'x'*READ_CHUNK+b'\x80tail'
        self.store.add_context_file(self.tenant,self.finance,self.room,self.room_bot['id'],'legacy.txt',data,now=NOW)
        # Today's sniffing types such bytes as binary; a row typed as text before it still pages.
        self.content_rows("UPDATE room_files SET type='text/plain' WHERE name='legacy.txt'")
        turn=self.running_turn()
        first=self.store.turn_file_read(turn,'legacy.txt')
        self.assertEqual(first['next_offset'],READ_CHUNK)
        second=self.store.turn_file_read(turn,'legacy.txt',first['next_offset'])
        self.assertEqual(second['text'],'�tail')
        self.assertIsNone(second['next_offset'])

    def test_upload_owner_count_and_byte_budgets_refuse_without_corrupting_accepted_parts(self):
        from unittest.mock import patch
        from .room_store import UPLOADS_PER_OWNER, UPLOAD_SECONDS
        uploads=[]
        for _ in range(UPLOADS_PER_OWNER):
            upload=str(uuid4());uploads.append(upload)
            self.store.upload_chunk(self.tenant,self.finance,self.room,self.room_bot['id'],upload,0,b'x',now=NOW)
        with self.assertRaises(ProviderDenied):
            self.store.upload_chunk(self.tenant,self.finance,self.room,self.room_bot['id'],str(uuid4()),0,b'x',now=NOW)
        self.store.upload_chunk(self.tenant,self.finance,self.room,self.room_bot['id'],fresh:=str(uuid4()),0,b'ab',now=NOW+UPLOAD_SECONDS+1)
        with patch('workspaces.room_store.UPLOAD_BYTES_PER_OWNER',3),self.assertRaises(ProviderDenied):
            self.store.upload_chunk(self.tenant,self.finance,self.room,self.room_bot['id'],fresh,2,b'cd',now=NOW+UPLOAD_SECONDS+1)
        self.assertEqual(self.store.take_upload(self.tenant,self.finance,self.room,self.room_bot['id'],fresh,2,
            hashlib.sha256(b'ab').hexdigest()),b'ab')
        self.assertEqual(self.content_rows('SELECT count(*) FROM room_upload_chunks').fetchone()[0],1)

    def test_upload_company_budget_and_identifiers_are_enforced_across_owners(self):
        from unittest.mock import patch
        other = {'id': str(uuid4()), 'owner': self.sales, 'bot': str(uuid4()),
                 'owner_name': 'Sales', 'profile': [], 'profile_version': 0}
        self.sync(bots=[self.room_bot,other])
        upload=str(uuid4())
        self.store.upload_chunk(self.tenant,self.finance,self.room,self.room_bot['id'],upload,0,b'ab',now=NOW)
        for subject, bot in ((self.sales,other['id']),):
            with self.assertRaises(ProviderDenied):
                self.store.upload_chunk(self.tenant,subject,self.room,bot,upload,2,b'cd',now=NOW)
            with patch('workspaces.room_store.UPLOADS_PER_TENANT',1), self.assertRaises(ProviderDenied):
                self.store.upload_chunk(self.tenant,subject,self.room,bot,str(uuid4()),0,b'cd',now=NOW)
            with patch('workspaces.room_store.UPLOAD_BYTES_PER_TENANT',3), self.assertRaises(ProviderDenied):
                self.store.upload_chunk(self.tenant,subject,self.room,bot,str(uuid4()),0,b'cd',now=NOW)
        self.assertEqual(self.content_rows('SELECT count(*) FROM room_uploads').fetchone()[0],1)

    def test_upload_progress_failure_rolls_back_only_the_new_part(self):
        from unittest.mock import patch
        from .room_records import RoomOperation
        upload = str(uuid4())
        self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], upload, 0, b'ab', now=NOW)
        execute = self.store.records.execute
        def failed_progress(operation, parameters=()):
            if operation is RoomOperation.UPLOAD_PROGRESS:
                raise OSError('Synthetic progress storage failure.')
            return execute(operation, parameters)
        with patch.object(self.store.records, 'execute', side_effect=failed_progress), \
                self.assertRaises(self.storage_failure):
            self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], upload, 2, b'cd', now=NOW)
        self.assertEqual(self.content_rows('SELECT count(*) FROM room_upload_chunks').fetchone()[0], 1)
        self.assertEqual(self.store.take_upload(self.tenant, self.finance, self.room, self.room_bot['id'],
            upload, 2, hashlib.sha256(b'ab').hexdigest()), b'ab')
        self.assertEqual(self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'],
            upload, 2, b'cd', now=NOW), {'received': 4})
        self.assertEqual(self.store.take_upload(self.tenant, self.finance, self.room, self.room_bot['id'],
            upload, 4, hashlib.sha256(b'abcd').hexdigest()), b'abcd')

@current
class RoomFileToolTests(ContentServiceFixture, TestCase):
    """The bot's folder tools: bound to the run's own room turn, never named by the model."""

    def setUp(self):
        RoomShareTests.setUp(self)
        from types import SimpleNamespace
        from .bot_effects import BotEffectsService
        self.effects = SimpleNamespace(content=SimpleNamespace(wall=lambda: NOW))
        self.effect = lambda turn, action, **values: BotEffectsService.room_file_effect(
            self.effects, self.store, turn, action, {'action': action, **values})

    record = RoomStoreTests.record
    sync = RoomShareTests.sync
    running_turn = RoomShareTests.running_turn

    def test_the_effect_reads_and_writes_only_the_runs_room_and_refuses_a_run_outside_a_room(self):
        turn = self.store.turn(self.running_turn())
        written = self.effect(turn, 'room.files.write', name='a.txt', content='hi', append=False)
        self.assertEqual(written['written'], 'a.txt')
        self.assertEqual(self.effect(turn, 'room.files.read', name='a.txt', offset=0)['text'], 'hi')
        self.assertEqual([item['name'] for item in self.effect(turn, 'room.files.list')['files']], ['a.txt'])
        with self.assertRaisesRegex(ProviderDenied, 'Room folder unavailable'):
            self.effect(None, 'room.files.list')

    def test_the_executor_refuses_foreign_arguments_without_running_and_routes_each_tool(self):
        import json
        from .room_file_tools import RoomFileToolExecutor, room_file_host_tools
        calls = []
        executor = RoomFileToolExecutor(lambda grant, action, **values: calls.append((action, values)) or {'ok': True})
        refused = json.loads(executor.execute({}, {}, {'name': 'room.files.write',
                                                       'arguments': {'name': 'a', 'room': 'other'}}))
        self.assertEqual((refused['missing'], refused['not_taken']), (['content'], ['room']))
        self.assertEqual(calls, [])
        executor.execute({}, {}, {'name': 'room.files.read', 'arguments': {'name': 'a.txt'}})
        executor.execute({}, {}, {'name': 'room.files.write', 'arguments': {'name': 'a.txt', 'content': 'x'}})
        self.assertEqual(calls, [('room.files.read', {'name': 'a.txt', 'offset': 0}),
                                 ('room.files.write', {'name': 'a.txt', 'content': 'x', 'append': False})])
        tools = room_file_host_tools(executor)
        self.assertEqual(sorted(tools), ['room.files.list', 'room.files.read', 'room.files.write'])
        # ADR 0292: room.skill.run sends the helper and the prefixed files, and stages each changed
        # file with the base it sent; a new file expects none. Only the summary is the tool's result.
        import base64
        import hashlib
        from .room_file_tools import RoomSkillToolExecutor, room_skill_host_tools
        staged = []
        index = 'a' * 64

        def content(grant, action, **values):
            if action == 'room.skill.helper':
                return {'code': 'print(1)', 'sha256': 'c' * 64, 'prefix': 'crm-', 'helper': 'crm.py'}
            if action == 'room.files.list':
                return {'files': [{'name': 'crm-index.md', 'sha256': index, 'staged': False},
                                  {'name': 'notes.txt', 'sha256': 'b' * 64, 'staged': False}]}
            if action == 'room.files.read':
                return {'text': 'row\n', 'next_offset': None}
            staged.append((action, values))
            return {'written': values['name']}
        runner = RoomSkillToolExecutor(content)
        self.assertEqual(sorted(room_skill_host_tools(runner)), ['room.skill.run'])
        call = {'id': 'c1', 'name': 'room.skill.run', 'arguments': {'skill': 'crm-room', 'helper': 'crm.py', 'args': ['add'],
                                                                    'stdin': [{'account': 'Acme'}]}}
        meta = runner.room_skill_step({}, call, 'begin', {'transfer': 't'})
        data = base64.b64decode(runner.room_skill_step({}, call, 'chunk', {'transfer': 't', 'offset': 0,
                                                                           'limit': meta['size']})['data'])
        self.assertEqual(json.loads(data)['files'], {'crm-index.md': 'row\n'})
        self.assertEqual(json.loads(data)['stdin'], '[{"account": "Acme"}]')  # JSON stdin given as a value
        output = json.dumps({'exit_code': 0, 'stdout': 'added', 'stderr': '', 'not_saved': [],
                             'files': {'crm-index.md': 'row\nnew\n', 'crm-acct-x.md': 'x' * 50000}}).encode()
        runner.room_skill_step({}, call, 'output', {'transfer': 't', 'size': len(output),
                                                    'sha256': hashlib.sha256(output).hexdigest()})
        runner.room_skill_step({}, call, 'output_chunk', {'transfer': 't', 'offset': 0,
                                                          'data': base64.b64encode(output).decode(),
                                                          'sha256': hashlib.sha256(output).hexdigest()})
        self.assertTrue(runner.room_skill_step({}, call, 'finish', {'transfer': 't'})['final'])
        self.assertEqual([(values['name'], values['append'], values['base']) for _, values in staged],
                         [('crm-acct-x.md', False, ''), ('crm-acct-x.md', True, ''), ('crm-index.md', False, index)])
        summary = json.loads(runner.execute({}, {}, call))
        self.assertEqual((summary['saved_with_answer'], summary['stdout']), (['crm-acct-x.md', 'crm-index.md'], 'added'))
        self.assertIn('refused', json.loads(runner.execute({}, {}, call)))
        with self.assertRaises(ProviderDenied):
            runner.room_skill_step({}, {**call, 'id': 'c2'}, 'chunk', {'transfer': 't', 'offset': 0, 'limit': 1})
        self.assertEqual({entry['action_class'] for entry in tools.values()}, {'automation'})


    def test_the_worker_builds_folder_tools_only_when_the_launcher_enables_them(self):
        from types import SimpleNamespace
        from .worker_assembly import room_file_tools
        session, mode = SimpleNamespace(content=lambda *args, **kwargs: None), SimpleNamespace(protocol_version=2)
        self.assertIsNone(room_file_tools({}, session=session, mode=mode))
        self.assertEqual(sorted(room_file_tools({'host_room_file_tools': True}, session=session, mode=mode)),
                         ['room.files.list', 'room.files.read', 'room.files.write', 'room.skill.run'])
        with self.assertRaises(ProviderDenied):
            room_file_tools({'host_room_file_tools': 'yes'}, session=session, mode=mode)
