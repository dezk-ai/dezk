"""ADR 0188 guest manage operations and the file broker that gives outcomes to the audit sink; application guards,
not microVM qualification."""
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import guest.workspace_files as guest_files
from guest.workspace_files import FileError, Files, serve_connection
from .firecracker import Owner, ProviderDenied
from .test_workspace_files import Audit, Authority
from .workspace_file_contract import FileTarget
from .workspace_files import FileChangeRefused, SocketFileChannel, WorkspaceFiles


class GuestManageTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'home'
        self.root.mkdir()
        (self.root / 'Docs').mkdir()
        (self.root / 'Docs' / 'a.txt').write_text('synthetic a')
        (self.root / 'Docs' / '.hidden').write_text('synthetic hidden')
        (self.root / 'Docs' / 'Inner').mkdir()
        (self.root / 'Docs' / 'Inner' / 'b.txt').write_text('synthetic b')
        (self.root / 'notes.md').write_text('synthetic notes')
        self.outside = Path(self.tmp.name) / 'outside'
        self.outside.mkdir()
        (self.outside / 'keep.txt').write_text('outside sentinel')
        (self.root / 'link').symlink_to(self.outside)
        os.mkfifo(self.root / 'pipe')
        self.now = [100.0]
        self.files = Files(self.root, clock=lambda: self.now[0])
        self.addCleanup(self.files.close)

    def refused(self, code, operation, **values):
        with self.assertRaises(FileError) as caught:
            self.files.call(operation, values)
        self.assertEqual(caught.exception.code, code)

    def test_mkdir_creates_a_private_folder_and_refuses_every_existing_kind(self):
        self.assertEqual(self.files.call('mkdir', {'path': 'Docs/New'}), {})
        self.assertEqual((self.root / 'Docs' / 'New').stat().st_mode & 0o777, 0o700)
        for existing in ('Docs/New', 'notes.md', 'link', 'pipe'):
            self.refused('exists', 'mkdir', path=existing)
        self.refused('not-found', 'mkdir', path='Missing/New')
        for path in ('.trash', 'Docs/.secret', '../escape', '/abs', 'Docs//x', '', 'link/inside'):
            with self.subTest(path=path), self.assertRaises(FileError):
                self.files.call('mkdir', {'path': path})
        self.assertFalse((self.outside / 'inside').exists())

    def test_move_and_rename_never_replace_and_refuse_links_special_files_and_self_nesting(self):
        self.files.call('move', {'path': 'notes.md', 'destination': 'Docs/renamed.md'})
        self.assertEqual((self.root / 'Docs' / 'renamed.md').read_text(), 'synthetic notes')
        self.files.call('move', {'path': 'Docs/Inner', 'destination': 'Inner'})
        self.assertEqual((self.root / 'Inner' / 'b.txt').read_text(), 'synthetic b')
        for destination in ('Docs/a.txt', 'Docs', 'link', 'pipe'):
            self.refused('exists', 'move', path='Inner', destination=destination)
        self.assertEqual((self.root / 'Docs' / 'a.txt').read_text(), 'synthetic a')
        self.refused('invalid-request', 'move', path='Docs', destination='Docs/Deeper')
        self.refused('invalid-request', 'move', path='Docs', destination='Docs')
        self.refused('invalid-request', 'move', path='link', destination='moved-link')
        self.refused('invalid-request', 'move', path='pipe', destination='moved-pipe')
        self.refused('not-found', 'move', path='missing', destination='other')
        self.refused('not-found', 'move', path='Inner', destination='Missing/Inner')
        for destination in ('.trash/x', 'Docs/.x', '../x', 'link/x'):
            with self.subTest(destination=destination), self.assertRaises(FileError):
                self.files.call('move', {'path': 'Inner', 'destination': destination})
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ['keep.txt'])


    def test_restore_refuses_a_missing_original_folder(self):
        trashed = self.files.call('trash', {'path': 'Docs/a.txt'})
        self.files.call('trash', {'path': 'Docs'})
        self.refused('not-found', 'restore', entry=trashed['id'])

    def test_trash_refuses_links_special_files_and_bounds_before_moving_anything(self):
        self.refused('invalid-request', 'trash', path='link')
        self.refused('invalid-request', 'trash', path='pipe')
        self.refused('not-found', 'trash', path='missing')
        with patch.object(guest_files, 'ITEM_LIMIT', 3):
            self.refused('limit', 'trash', path='Docs')
        with patch.object(guest_files, 'DEPTH_LIMIT', 1):
            self.refused('limit', 'trash', path='Docs')
        clock = iter([0.0, 10.0, 10.0, 10.0, 10.0])
        self.files.clock = lambda: next(clock, 10.0)
        self.refused('limit', 'trash', path='Docs')
        self.assertTrue((self.root / 'Docs' / 'Inner' / 'b.txt').exists())
        self.assertEqual(self.files.call('trash_list', {}), {'entries': [], 'more': False})


    def test_operations_have_closed_fields_and_wait_for_a_held_read(self):
        for operation, values in (('mkdir', {'path': 'x', 'extra': 1}), ('move', {'path': 'x'}), ('trash_list', {'path': ''}),
                                  ('empty', {'entry': '0' * 32}), ('restore', {}), ('purge', {'entry': 1}), ('restore', {'id': '0' * 32})):
            with self.subTest(operation=operation), self.assertRaises(FileError):
                self.files.call(operation, values)
        self.files.call('open', {'path': 'notes.md'})
        self.refused('limit', 'mkdir', path='New')
        self.assertFalse((self.root / 'New').exists())


class BrokerManageTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'notes.md').write_text('synthetic notes')
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.authority, self.audit, self.connections = Authority(self.owner), Audit(), 0
        self.broker = WorkspaceFiles(self.owner, self.authority, self.audit, self.connect, generation=1)
        self.channel = None

    def connect(self, target):
        self.connections += 1
        host, guest = socket.socketpair()
        thread = threading.Thread(target=serve_connection, args=(guest, self.root), daemon=True)
        thread.start()
        self.channel = SocketFileChannel(host)
        self.addCleanup(lambda: thread.join(6))
        self.addCleanup(self.channel.close)
        return self.channel

    def outcomes(self):
        return [outcome for _, outcome in self.audit.records]


    def test_a_known_refusal_records_failed_and_names_its_code(self):
        with self.assertRaises(FileChangeRefused) as caught:
            self.broker.manage('mkdir', path='notes.md')
        self.assertEqual(caught.exception.code, 'exists')
        self.assertEqual(self.outcomes(), ['reserved', 'failed'])
        self.audit.ack = False
        with self.assertRaises(ProviderDenied) as caught:
            self.broker.manage('mkdir', path='notes.md')
        self.assertNotIsInstance(caught.exception, FileChangeRefused)

    def test_invalid_requests_and_stale_generations_never_connect(self):
        for operation, values in (('mkdir', {'path': '.trash'}), ('move', {'path': 'a', 'destination': 'a/b'}),
                                  ('move', {'path': 'a', 'destination': '../b'}), ('restore', {'id': 'x'}),
                                  ('trash', {'path': ''}), ('chmod', {'path': 'a'}), ('trash', {'path': 'a', 'extra': 1})):
            with self.subTest(operation=operation), self.assertRaises(ProviderDenied):
                self.broker.manage(operation, **values)
        self.broker.generation = 2
        with self.assertRaises(ProviderDenied):
            self.broker.manage('mkdir', path='New')
        self.broker.generation = None
        with self.assertRaises(ProviderDenied):
            self.broker.manage('mkdir', path='New')
        self.assertEqual(self.connections, 0)
        self.assertFalse((self.root / 'New').exists())
        self.assertEqual(self.audit.records, [])

    def test_audit_refusal_and_lost_replies(self):
        self.audit.refuse = True
        with self.assertRaises(ProviderDenied):
            self.broker.manage('mkdir', path='New')
        self.assertEqual(self.connections, 0)
        self.audit.refuse = False
        self.audit.records.clear()
        # A reply lost after the guest effect records unknown and is never retried.
        original = SocketFileChannel.call
        def lost(channel, operation, **values):
            original(channel, operation, **values)
            raise FileError('unavailable')
        with patch.object(SocketFileChannel, 'call', lost), self.assertRaises(ProviderDenied) as caught:
            self.broker.manage('mkdir', path='New')
        self.assertNotIsInstance(caught.exception, FileChangeRefused)
        self.assertTrue((self.root / 'New').is_dir())
        self.assertEqual(self.outcomes(), ['reserved', 'unknown'])
        self.assertEqual(self.connections, 1)
        # An invalid reply is also unknown for a write.
        self.audit.records.clear()
        with patch.object(SocketFileChannel, 'call', lambda channel, operation, **values: {'id': 'zz', 'items': 0}), \
                self.assertRaises(ProviderDenied):
            self.broker.manage('trash', path='New')
        self.assertEqual(self.outcomes(), ['reserved', 'unknown'])
        self.audit.records.clear()
        with patch.object(SocketFileChannel, 'call', lambda channel, operation, **values: {'entries': [], 'more': 1}), \
                self.assertRaises(ProviderDenied):
            self.broker.manage('trash_list')
        # ADR 0228 rule 1: the owner's list of their own trash writes no record.
        self.assertEqual(self.outcomes(), [])
