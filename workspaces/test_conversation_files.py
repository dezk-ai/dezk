"""ADR 0189: the files a conversation's bots read or wrote are owner-only labels."""
import json
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from . import conversation_files
from .conversation_files import checked, home_path, merged
from .firecracker import ProviderDenied
from testing.service_schema_test_support import ContentServiceFixture
from .test_conversations import conversation_case, current


class HomePathTests(TestCase):
    def test_home_paths_are_normalised_and_others_dropped(self):
        for value, expected in (('notes.md', 'notes.md'), ('./out//plan.md', 'out/plan.md'),
                                ('~/Contracts/2026/a.md', 'Contracts/2026/a.md'),
                                ('/run/workspace/home/Desktop/r.csv', 'Desktop/r.csv'),
                                ('out\\win.txt', 'out/win.txt'),
                                ('/etc/passwd', None), ('/run/workspace/other', None), ('~root/x', None), ('~', None),
                                ('../escape.md', None), ('a/../../b', None), ('a/../b', None),
                                ('.ssh/id_ed25519', None), ('work/.git/config', None), ('.env', None),
                                ('a\x00b', None), ('a\nb', None), ('', None), ('.', None), ('x' * 513, None),
                                (None, None), (7, None), (['a'], None)):
            with self.subTest(value=value):
                self.assertEqual(home_path(value), expected)

    def test_merge_prefers_write_and_the_newest_time_and_bounds_the_answer(self):
        result = merged([('a.md', 'read', 10.0), ('a.md', 'write', 5.0), ('b.md', 'read', 20.0),
                         ('c.md', 'read', None), ('a.md', 'read', 30.0)])
        self.assertEqual(result, {'files': [{'path': 'a.md', 'op': 'write', 'at': 30.0},
                                            {'path': 'b.md', 'op': 'read', 'at': 20.0},
                                            {'path': 'c.md', 'op': 'read', 'at': None}], 'truncated': False})
        many = merged([(f'f{i}.md', 'read', float(i)) for i in range(70)])
        self.assertEqual((len(many['files']), many['truncated'], many['files'][0]['path']), (64, True, 'f69.md'))
        self.assertEqual(checked(many), many)
        for bad in ({'files': [{'path': '.ssh/id', 'op': 'read', 'at': 1.0}], 'truncated': False},
                    {'files': [{'path': 'a', 'op': 'delete', 'at': 1.0}], 'truncated': False},
                    {'files': [{'path': 'a', 'op': 'read', 'at': True}], 'truncated': False},
                    {'files': [{'path': 'a', 'op': 'read', 'at': 1.0}] * 2, 'truncated': False},
                    {'files': [], 'truncated': 0}, {'files': []}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                checked(bad)


@current
class ConversationFilesTests(ContentServiceFixture, TestCase):
    def setUp(self):
        self.f = conversation_case(self)

    def turn(self, calls, *, shown=(), origin='host-observed', finish=True):
        f = self.f
        message = f.submit()
        f.store.begin_agent_turn(f.subject, f.conversation, message)
        sequence = 0
        for name, arguments, *extra in calls:
            call = {'type': 'tool_call', 'id': str(uuid4()), 'name': name, 'arguments': arguments,
                    **(extra[0] if extra else {})}
            result = {'type': 'tool_result', 'tool_call_id': call['id'], 'name': name, 'content': '{"ok": true}'}
            f.store.append_agent_record(f.subject, f.conversation, message, sequence, 1, origin, call)
            sequence += 1
            if not extra:  # a bridged or preload call needs no guest result here
                f.store.append_agent_record(f.subject, f.conversation, message, sequence, 1, 'guest-declared', result)
                sequence += 1
        for name, path in shown:
            f.store.record_shown_file(f.subject, f.conversation, message, name, '', b'shown bytes', path=path)
        if finish:
            f.store.append(f.subject, f.conversation, message, 0, 'Done.')
            f.store.finish(f.subject, f.conversation, message, 'completed')
        return message

    def files(self, subject=None):
        f = self.f
        return f.store.conversation_files(subject or f.subject, f.conversation)

    def test_an_empty_conversation_and_a_turn_without_file_tools_list_nothing(self):
        self.assertEqual(self.files(), {'files': [], 'truncated': False})
        self.turn([('terminal.run', {'command': 'cat notes.md > copy.md'}), ('search_files', {'pattern': 'x', 'path': 'out'})])
        self.f.submit('no bot turn yet')
        self.assertEqual(self.files(), {'files': [], 'truncated': False})

    def test_file_tools_and_shown_files_give_one_entry_per_home_path_newest_first(self):
        self.turn([('read_file', {'path': '~/Contracts/a.md', 'offset': 1}),
                   ('read_file', {'path': '.ssh/id_ed25519'}), ('read_file', {'path': '/etc/passwd'}),
                   ('write_file', {'path': '../outside.md', 'content': 'x'}),
                   ('project_context', {}, {'preload': True})])
        self.turn([('patch', {'path': 'Contracts/a.md', 'old_string': 'a', 'new_string': 'b'}),
                   ('write_file', {'path': '/run/workspace/home/out/plan.md', 'content': 'secret body'})],
                  shown=[('chart.png', 'out/chart.png'), ('nopath.png', None)])
        result = self.files()
        self.assertFalse(result['truncated'])
        self.assertEqual({(item['path'], item['op']) for item in result['files']},
                         {('Contracts/a.md', 'write'), ('out/plan.md', 'write'), ('out/chart.png', 'read')})
        ats = [item['at'] for item in result['files']]
        self.assertEqual(ats, sorted(ats, reverse=True))
        # No file content, tool result or other argument leaves the read.
        self.assertNotIn('secret body', json.dumps(result))
        self.assertNotIn('ok', json.dumps(result))
        self.assertEqual(checked(result), result)

    def test_a_running_turn_uses_its_start_time_and_a_bridged_call_counts_by_its_name(self):
        bridged = {'name': 'read_file', 'arguments': {'path': 'deferred.md'}}
        self.turn([('read_file', bridged['arguments'], {'bridge_name': 'tool_call', 'bridge_arguments': bridged})],
                  finish=False)
        result = self.files()
        self.assertEqual([(item['path'], item['op']) for item in result['files']], [('deferred.md', 'read')])
        self.assertIsInstance(result['files'][0]['at'], float)

    def test_only_the_owner_reads_and_a_foreign_conversation_appears_not_to_exist(self):
        f = self.f
        self.turn([('write_file', {'path': 'mine.md', 'content': 'x'})])
        with self.assertRaises(ProviderDenied):
            f.store.conversation_files(f.other, f.conversation)
        with self.assertRaises(ProviderDenied):
            f.store.conversation_files(f.subject, str(uuid4()))
        foreign = f.open(str(uuid4()))
        with self.assertRaises(ProviderDenied):
            foreign.conversation_files(f.subject, f.conversation)
        f.allowed = False
        with self.assertRaises(ProviderDenied):
            self.files()

    def test_the_read_scans_the_newest_turns_only_and_says_so(self):
        with patch.object(conversation_files, 'TURN_LIMIT', 2):
            self.turn([('read_file', {'path': 'oldest.md'})])
            self.turn([('read_file', {'path': 'middle.md'})])
            self.turn([('read_file', {'path': 'newest.md'})])
            result = self.files()
        self.assertEqual(({item['path'] for item in result['files']}, result['truncated']),
                         ({'middle.md', 'newest.md'}, True))
