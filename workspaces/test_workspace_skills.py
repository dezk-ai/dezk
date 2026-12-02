"""ADR 0202 personal skills in the guest file service, the broker, and the Files edge.

Application guards with a fake guest socketpair on a temporary folder; not microVM qualification."""
import base64
import hashlib
import os
from pathlib import Path
import socket
import tempfile
import threading
from unittest import TestCase
from uuid import uuid4

from guest.workspace_files import FileError, Files, serve_connection
from .firecracker import Owner, ProviderDenied
from .test_workspace_files import Audit, Authority, effect_record
from .workspace_files import FileChangeRefused, SkillTextRefused, SocketFileChannel, WorkspaceFiles


def skill(name, description='Synthetic steps for a test.', body='Do the synthetic thing.\n'):
    return f'---\nname: {name}\ndescription: {description}\n---\n\n{body}'


def b64(text):
    return base64.b64encode(text.encode()).decode('ascii')


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class GuestSkillTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home, self.root = base / 'home', base / 'skills'
        self.home.mkdir()
        self.root.mkdir()
        self.outside = base / 'outside'
        self.outside.mkdir()
        (self.outside / 'SKILL.md').write_text(skill('outside'))
        self.files = Files(self.home, skills_root=self.root)
        self.addCleanup(self.files.close)

    def call(self, operation, **values):
        return self.files.call(operation, values)

    def refused(self, code, operation, **values):
        with self.assertRaises(FileError) as caught:
            self.call(operation, **values)
        self.assertEqual(caught.exception.code, code)


    def test_edit_refuses_a_skill_that_would_pass_256_kib(self):
        text = skill('grow')
        self.call('skill_save', name='grow', data=b64(text), digest='')
        (self.root / 'grow' / 'data.bin').write_bytes(b'x' * (256 * 1024 - 100))
        self.refused('too-large', 'skill_save', name='grow', data=b64(skill('grow', body='y' * 200)), digest=sha(text))
        self.assertEqual((self.root / 'grow' / 'SKILL.md').read_text(), text)


    def test_operations_have_closed_fields(self):
        for operation, values in (('skills_list', {'name': 'x'}), ('skill_read', {}),
                                  ('skill_save', {'name': 'x', 'data': b64(skill('x'))}),
                                  ('skill_delete', {'name': 'x', 'digest': '', 'path': 'x'})):
            with self.subTest(operation=operation), self.assertRaises(FileError):
                self.files.call(operation, values)


class SkillBrokerTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home, self.root = base / 'home', base / 'skills'
        self.home.mkdir()
        self.root.mkdir()
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.audit, self.connections, self.reply = Audit(), 0, None
        self.broker = WorkspaceFiles(self.owner, Authority(self.owner), self.audit, self.connect)

    def connect(self, target):
        self.connections += 1
        if self.reply is not None:
            reply = self.reply
            class Channel:
                def call(self, operation, **values):
                    return reply(operation, values)
                def close(self):
                    pass
            return Channel()
        host, guest = socket.socketpair()
        thread = threading.Thread(target=serve_connection, args=(guest, self.home, self.root), daemon=True)
        thread.start()
        channel = SocketFileChannel(host)
        self.addCleanup(lambda: thread.join(6))
        self.addCleanup(channel.close)
        return channel

    def test_save_and_delete_are_audited_without_the_text_and_list_and_read_are_not(self):
        text = skill('daily-notes', description='"Synthetic: write the day notes."')
        saved = self.broker.skills('save', name='daily-notes', text=text, digest='', source='panel')
        self.assertEqual(saved, {'name': 'daily-notes', 'digest': sha(text)})
        listed = self.broker.skills('list')
        self.assertEqual(listed, {'count': 1, 'limit': 32, 'skills': [
            {'name': 'daily-notes', 'description': 'Synthetic: write the day notes.', 'size': len(text),
             'digest': sha(text), 'state': 'ok'}]})
        read = self.broker.skills('read', name='daily-notes')
        self.assertEqual(read, {'name': 'daily-notes', 'description': 'Synthetic: write the day notes.',
                                'text': text, 'digest': sha(text), 'size': len(text)})
        self.assertEqual(self.broker.skills('delete', name='daily-notes', digest=sha(text)), {'removed': True})
        # ADR 0228 rule 1: the owner's list and read of their own skills write no record.
        save = effect_record(self.owner, 'skills.save', generation=1, name='daily-notes', digest=sha(text),
                             source='panel')
        delete = effect_record(self.owner, 'skills.delete', generation=1, name='daily-notes', digest=sha(text))
        self.assertEqual(self.audit.records, [(save, 'reserved'), (save, 'succeeded'),
                                              (delete, 'reserved'), (delete, 'succeeded')])
        self.assertTrue(all('Synthetic' not in str(record) for record, _ in self.audit.records))

    def test_the_host_refuses_bad_text_with_a_plain_message_before_audit_and_guest(self):
        cases = (('Bad_Name', skill('Bad_Name'), 'lowercase letters'),
                 ('no-front', 'Just text.\n', 'front matter'),
                 ('other', skill('another'), 'Use one name'),
                 ('empty-description', '---\nname: empty-description\ndescription: ""\n---\nText\n', 'description is empty'),
                 ('too-big', skill('too-big', body='x' * (64 * 1024)), '64 KiB'),
                 ('control', skill('control', body='bell \x07'), 'control characters'),
                 ('blank', '   ', 'Write the skill text'))
        for name, text, message in cases:
            with self.subTest(name=name), self.assertRaisesRegex(SkillTextRefused, message):
                self.broker.skills('save', name=name, text=text, digest='', source='learn')
        self.assertEqual((self.audit.records, self.connections), ([], 0))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_known_guest_refusals_are_recorded_refused_and_raise_their_code(self):
        text = skill('twice')
        self.broker.skills('save', name='twice', text=text, digest='', source='panel')
        with self.assertRaises(FileChangeRefused) as caught:
            self.broker.skills('save', name='twice', text=text, digest='', source='panel')
        self.assertEqual(caught.exception.code, 'exists')
        with self.assertRaises(FileChangeRefused) as caught:
            self.broker.skills('save', name='twice', text=skill('twice', body='New.'), digest='0' * 64, source='panel')
        self.assertEqual(caught.exception.code, 'changed')
        with self.assertRaises(FileChangeRefused) as caught:
            self.broker.skills('read', name='missing')
        self.assertEqual(caught.exception.code, 'not-found')
        # A refused read of the owner's own skill raises its code with no record (ADR 0228 rule 1).
        self.assertEqual([outcome for _, outcome in self.audit.records][2:],
                         ['reserved', 'refused', 'reserved', 'refused'])
        self.assertEqual((self.root / 'twice' / 'SKILL.md').read_text(), text)

    def test_a_lost_or_invalid_write_reply_is_unknown_and_never_retried(self):
        def lost(operation, values):
            raise FileError('unavailable')
        def wrong(operation, values):
            return {'name': values['name'], 'digest': '0' * 64}
        for reply in (lost, wrong):
            self.reply, before = reply, self.connections
            with self.subTest(reply=reply.__name__), self.assertRaisesRegex(ProviderDenied, 'not confirmed'):
                self.broker.skills('save', name='lost', text=skill('lost'), digest='', source='panel')
            self.assertEqual(self.connections, before + 1)
            self.assertEqual(self.audit.records[-1][1], 'unknown')

    def test_untrusted_list_replies_are_refused(self):
        good = {'name': 'a', 'size': 1, 'digest': '', 'state': 'ok', 'head': ''}
        for result in ({'skills': [good], 'count': 0, 'limit': 32},
                       {'skills': [good, good], 'count': 2, 'limit': 32},
                       {'skills': [{**good, 'name': '../a'}], 'count': 1, 'limit': 32},
                       {'skills': [{**good, 'state': 'trusted'}], 'count': 1, 'limit': 32},
                       {'skills': [{**good, 'extra': 1}], 'count': 1, 'limit': 32},
                       {'skills': [good], 'count': 1, 'limit': 33},
                       {'skills': [{**good, 'head': base64.b64encode(b'x' * 2000).decode()}], 'count': 1, 'limit': 32}):
            self.reply = lambda operation, values, result=result: result
            with self.subTest(result=result), self.assertRaises(ProviderDenied):
                self.broker.skills('list')

    def test_a_cut_front_matter_still_gives_a_description(self):
        text = '---\nname: long-head\ndescription: Synthetic long head.\nnotes: ' + 'n' * 3000 + '\n---\nBody\n'
        (self.root / 'long-head').mkdir()
        (self.root / 'long-head' / 'SKILL.md').write_text(text)
        entry = self.broker.skills('list')['skills'][0]
        self.assertEqual((entry['description'], entry['state']), ('Synthetic long head.', 'ok'))

    def test_a_skill_whose_front_matter_breaks_the_rules_is_listed_invalid(self):
        (self.root / 'renamed').mkdir()
        (self.root / 'renamed' / 'SKILL.md').write_text(skill('other-name'))
        self.assertEqual(self.broker.skills('list')['skills'][0]['state'], 'invalid')

    def test_closed_operations_and_fields_refuse_before_audit(self):
        for operation, values in (('list', {'name': 'x'}), ('copy', {}), ('read', {}),
                                  ('save', {'name': 'x', 'text': skill('x'), 'digest': '', 'source': 'model'}),
                                  ('delete', {'name': '../x', 'digest': ''}), ('delete', {'name': 'x', 'digest': 'z'})):
            with self.subTest(operation=operation), self.assertRaises(ProviderDenied):
                self.broker.skills(operation, **values)
        self.assertEqual((self.audit.records, self.connections), ([], 0))
