"""ADR 0184 application guards and guest helper; not microVM qualification."""
import base64
import hashlib
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
import zipfile

from guest.workspace_files import CHUNK_LIMIT, FileError, LOCAL_OPERATIONS, encode, serve_connection, store_results
from .firecracker import Owner, ProviderDenied
from .workspace_file_contract import FileTarget
from .workspace_files import SocketFileChannel, WorkspaceFiles, file_record


def effect_record(owner, effect, **values):
    """The record that the tree makes of an effect's outcome fields (an open tree sends the fields)."""
    return file_record({'effect': effect, 'tenant': str(owner.tenant), 'member': str(owner.subject),
                        'workspace': str(owner.workspace), **values})


class Audit:
    def __init__(self):
        self.records, self.refuse, self.ack, self.on_reserve = [], False, True, lambda: None

    def reserve(self, record):
        self.records.append((record, 'reserved'))
        self.on_reserve()
        if self.refuse:
            raise ProviderDenied('Full.')
        return uuid4().hex

    def outcome(self, record, request, outcome):
        self.records.append((record, outcome))
        return self.ack

    def read(self, record):
        # ADR 0295: a delivery's read record; a refusing service refuses the delivery.
        if self.refuse:
            raise ProviderDenied('Audit reservation unavailable.')
        self.records.append((record, 'read'))
        return uuid4().hex


class Authority:
    def __init__(self, owner):
        self.target = FileTarget(owner, 1, 'fixture-only')

    def current(self, owner):
        return self.target


def _stored_results_from(root, data):
    """What the local socket gives for shown.xlsx: the changed file, None for no change, or b'' for a refusal."""
    agent, guest = socket.socketpair()
    thread = threading.Thread(target=serve_connection, args=(guest, root), kwargs={'operations': LOCAL_OPERATIONS})
    thread.start()
    with agent, agent.makefile('rb') as reader:
        def call(op, **values):
            agent.sendall(encode({'v': 1, 'id': uuid4().hex, 'op': op, **values}))
            return json.loads(reader.readline()).get('result')
        made = call('results', path='shown.xlsx', sha256=hashlib.sha256(data).hexdigest())
        received = b'' if made is None or made['size'] else None
        while made and len(received or b'') < made['size']:
            received += base64.b64decode(call('chunk', handle=made['handle'], offset=len(received), limit=CHUNK_LIMIT)['data'])
        agent.shutdown(socket.SHUT_RDWR)
    thread.join(6)
    return received


class FileSpikeTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'root'
        self.root.mkdir()
        (self.root / 'empty').touch()
        (self.root / 'large').write_bytes(b'ABCD' * (CHUNK_LIMIT // 2))
        (self.root / 'notes').write_text('Synthetic fixture only.\n')
        owner = Owner(uuid4(), uuid4(), uuid4())
        self.authority, self.audit, self.connections = Authority(owner), Audit(), 0
        self.broker = WorkspaceFiles(owner, self.authority, self.audit, self.connect)

    def connect(self, target):
        self.connections += 1
        host, guest = socket.socketpair()
        thread = threading.Thread(target=serve_connection, args=(guest, self.root), daemon=True)
        thread.start()
        channel = SocketFileChannel(host)
        self.addCleanup(lambda: thread.join(6))
        self.addCleanup(channel.close)
        return channel

    def check_stored_results(self):
        """A shown Excel file gets the results that its formulas did not store, and nothing else changes."""
        main = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        office = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'

        def book(part, cells, extra=b''):
            made = io.BytesIO()
            with zipfile.ZipFile(made, 'w') as package:
                package.writestr(zipfile.ZipInfo('xl/workbook.xml'), f'<workbook xmlns="{main}" xmlns:r="{office}"><sheets>'
                                 '<sheet name="A &amp; B" sheetId="1" r:id="rId9"/></sheets></workbook>')
                package.writestr(zipfile.ZipInfo('xl/_rels/workbook.xml.rels'), f'<Relationships><Relationship Id="rId9" Target="{part}"/></Relationships>')
                package.writestr(zipfile.ZipInfo('xl/' + part), f'<worksheet xmlns="{main}"><cols><col min="1"/></cols><sheetData><row r="1">{cells}</row></sheetData></worksheet>')
                package.writestr(zipfile.ZipInfo('xl/media/image1.png'), extra)
            return made.getvalue()
        source = ('<c r="A1"><v>2</v></c><c r="B1" s="3"><f>A1*3</f><v></v></c><c r="C1"><f>A1&amp;"&lt;"</f><v/></c>'
                  '<c r="D1"><f>NEWFN(1)</f><v></v></c><c r="E1" t="str"><f>""</f><v></v></c><c r="F1"/><c r="G1"><f>1/0</f></c>')
        done = ('<c r="A1"><v>2</v></c><c r="B1" s="1"><f>A1*3</f><v>6</v></c><c r="C1" t="str"><f>x</f><v>2&lt;</v></c>'
                '<c r="D1" t="e"><f>x</f><v>#NAME?</v></c><c r="G1" t="e"><f>1/0</f><v>#DIV/0!</v></c>')
        calculated = Path(self.tmp.name, 'calculated.xlsx')
        calculated.write_bytes(book('worksheets/sheet1.xml', done))
        with patch('guest.workspace_files.convert', return_value=str(calculated)) as convert:
            filled = store_results(book('worksheets/other.xml', source, b'picture'))
            self.assertEqual(filled, book('worksheets/other.xml', source.replace(
                '<f>A1*3</f><v></v>', '<f>A1*3</f><v>6</v>').replace(
                '<c r="C1"><f>A1&amp;"&lt;"</f><v/>', '<c r="C1" t="str"><f>A1&amp;"&lt;"</f><v>2&lt;</v>').replace(
                '<c r="G1"><f>1/0</f>', '<c r="G1" t="e"><f>1/0</f><v>#DIV/0!</v>'), b'picture'))
            convert.reset_mock()
            self.assertIsNone(store_results(book('worksheets/sheet1.xml', '<c r="A1"><f>1+1</f><v>2</v></c>')))
            convert.assert_not_called()
            whole = book('worksheets/sheet1.xml', '<c r="A1"><f>1+1</f><v>2</v></c>')
            source = book('worksheets/other.xml', source, b'picture' * CHUNK_LIMIT)
            with patch('guest.workspace_files.zipfile.ZipFile', side_effect=EOFError), self.assertRaises(FileError):
                store_results(source)
            # The agent asks on the local socket and reads the changed file in parts; a whole file has no handle.
            for data, filled in ((source, store_results(source)), (whole, None), (b'PK\x03\x04 not a package', b'')):
                (self.root / 'shown.xlsx').write_bytes(data)
                sent = _stored_results_from(self.root, data)
                self.assertEqual(sent, filled)
            (self.root / 'shown.xlsx').unlink()

    def test_round_trip_listing_writes_no_record_and_each_read_records_its_delivery(self):
        self.check_stored_results()
        result = self.broker.listing(limit=2)
        self.assertEqual([e['name'] for e in result['entries']], ['empty', 'large'])
        self.assertTrue(result['truncated'])
        # ADR 0228 rule 1: the owner's listing of their own computer is not an audit event.
        self.assertEqual(self.audit.records, [])
        self.assertEqual(self.broker.read('empty'), b'')
        large = (self.root / 'large').read_bytes()
        self.assertEqual(self.broker.read('large'), large)
        # ADR 0295: each read that sends a file's bytes writes one read record that names the
        # workspace, a digest of the path and the content digest, never the name.
        owner, path = self.broker.owner, lambda name: hashlib.sha256(name.encode()).hexdigest()
        self.assertEqual(self.audit.records, [
            (effect_record(owner, 'files.deliver', path=path(name), version=hashlib.sha256(data).hexdigest()), 'read')
            for name, data in (('empty', b''), ('large', large))])
        self.assertNotIn('large', str(self.audit.records))


    def test_a_read_without_its_delivery_record_is_refused_and_a_changed_authority_prevents_guest_io(self):
        # ADR 0295: a missing or refusing audit service refuses the delivery of the file's bytes.
        self.broker.audit = None
        with self.assertRaises(ProviderDenied):
            self.broker.read('notes')
        self.broker.audit = self.audit
        self.audit.refuse = True
        with self.assertRaises(ProviderDenied):
            self.broker.read('notes')
        self.audit.refuse = False
        count = self.connections
        self.authority.target = None
        with self.assertRaises(ProviderDenied):
            self.broker.read('notes')
        self.assertEqual(self.connections, count)
        self.assertEqual(self.audit.records, [])


    def test_corrupt_digest_offset_and_listing_are_refused(self):
        original = self.connect
        for corruption in ('digest', 'offset', 'listing', 'timestamp'):
            def connect(target, *, _corruption=corruption):
                channel = original(target)
                call = channel.call
                def corrupt(operation, **values):
                    result = call(operation, **values)
                    if _corruption == 'digest' and operation == 'open':
                        result['sha256'] = hashlib.sha256(b'wrong').hexdigest()
                    if _corruption == 'offset' and operation == 'chunk':
                        result['offset'] = True
                    if _corruption == 'timestamp' and operation == 'list':
                        result['entries'][0]['modified_ns'] = 10**100
                    if _corruption == 'listing' and operation == 'list':
                        result['entries'][0]['name'] = '../secret'
                    return result
                channel.call = corrupt
                return channel
            self.broker.connect = connect
            with self.subTest(corruption=corruption), self.assertRaises(ProviderDenied):
                self.broker.listing() if corruption in ('listing', 'timestamp') else self.broker.read('notes')
        self.assertNotIn('succeeded', [outcome for _, outcome in self.audit.records])

    def test_wire_rejects_wrong_id_duplicate_keys_extra_fields_and_oversize(self):
        responses = [encode({'v': 1, 'id': '0' * 32, 'result': {}}),
                     b'{"v":1,"v":1}\n',
                     encode({'v': 1, 'id': '0' * 32, 'result': {}, 'extra': True}),
                     b'x' * (128 * 1024 + 1)]
        for response in responses:
            host, guest = socket.socketpair()
            channel = SocketFileChannel(host)
            def peer(*, _guest=guest, _response=response):
                with _guest, _guest.makefile('rb') as reader:
                    reader.readline()
                    _guest.sendall(_response)
            thread = threading.Thread(target=peer)
            thread.start()
            try:
                with self.assertRaises(FileError):
                    channel.call('list', path='', limit=1)
            finally:
                channel.close()
                thread.join(3)
        # A reply that trickles in is cut at the whole-reply deadline, not per byte.
        host, guest = socket.socketpair()
        channel = SocketFileChannel(host)
        def trickle():
            with guest, guest.makefile('rb') as reader:
                reader.readline()
                for _ in range(30):
                    try:
                        guest.sendall(b' ')
                    except OSError:
                        return
                    time.sleep(0.1)
        thread = threading.Thread(target=trickle)
        thread.start()
        started = time.monotonic()
        try:
            with patch('workspaces.workspace_files.REPLY_SECONDS', 0.5), self.assertRaises(TimeoutError) as caught:
                channel.call('list', path='', limit=1)
            self.assertEqual(caught.exception.reason, 'guest-timeout')
            self.assertLess(time.monotonic() - started, 2)
        finally:
            channel.close()
            thread.join(4)

    def test_visible_paging_and_changed_directory_refuse_mixed_views(self):
        (self.root / '.ssh').mkdir()
        (self.root / '.ssh' / 'key').write_text('hidden sentinel')
        for index in range(130):
            (self.root / f'page-{index:03}').touch()
        first = self.broker.page()
        self.assertEqual(len(first['entries']), 128)
        self.assertFalse(any(entry['name'].startswith('.') for entry in first['entries']))
        second = self.broker.page(after=first['next'], revision=first['revision'])
        self.assertEqual(len(second['entries']), 5)
        self.assertIsNone(second['next'])
        for path in ('.ssh/key', 'folder/.config/secret'):
            with self.subTest(path=path), self.assertRaises(ProviderDenied):
                self.broker.read(path)
        (self.root / 'added').touch()
        with self.assertRaises(ProviderDenied):
            self.broker.page(after=first['next'], revision=first['revision'])

    def test_upload_creates_empty_and_multichunk_files_with_one_audit_each(self):
        self.broker.generation = 1
        (self.root / 'Docs').mkdir()
        for path, data in (('zero', b''), ('Docs/new.txt', b'abcd' * CHUNK_LIMIT)):
            with self.subTest(path=path):
                result = self.broker.upload(path, data)
                self.assertEqual(result, {'generation': 1, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
                self.assertEqual((self.root / path).read_bytes(), data)
                self.assertEqual(self.audit.records[-1][1], 'succeeded')
                self.assertEqual(self.audit.records[-1][0], effect_record(
                    self.broker.owner, 'files.upload', generation=1, path=hashlib.sha256(path.encode()).hexdigest(),
                    size=len(data), sha256=hashlib.sha256(data).hexdigest()))
        self.assertEqual(len(self.audit.records), 4)
        # CASA 5.2.1: the Files panel takes the types of a chat attachment, and audio and video, by name and bytes.
        from workspaces.workspace_file_edge import accepted_type
        for path, data in (('Docs/new.txt', b'abcd'), ('a/b.pdf', b'%PDF-1.7'), ('photo.png', b'\x89PNG\r\n\x1a\n'),
                           ('clip.mp4', b'\0\0\0\x18ftypisom'), ('song.mp3', b'ID3\x04'), ('all.zip', b'PK\x03\x04')):
            with self.subTest(accepted=path):
                self.assertTrue(accepted_type(path, bytearray(data)))
        for path, data in (('run.exe', b'MZ\x90\0'), ('tool', b'\x7fELF'), ('photo.png', b'MZ\x90\0'), ('notes.txt', b'\x7fELF\0'),
                           ('zero.txt', b''), ('Makefile', b'all:'), ('page.svg', b'<script>'), ('lib.so.txt/x', b'text')):
            with self.subTest(refused=path):
                self.assertFalse(accepted_type(path, bytearray(data)))


    def test_upload_requires_audit_and_generation_and_does_not_confirm_failed_ack(self):
        self.broker.generation = 1
        self.audit.refuse = True
        with self.assertRaises(ProviderDenied):
            self.broker.upload('new', b'abc')
        self.assertEqual(self.connections, 0)
        self.audit.refuse = False
        self.broker.generation = 2
        with self.assertRaises(ProviderDenied):
            self.broker.upload('new', b'abc')
        self.assertEqual(self.connections, 0)
        self.broker.generation = 1
        self.audit.ack = False
        with self.assertRaises(ProviderDenied):
            self.broker.upload('new', b'abc')
        self.assertEqual((self.root / 'new').read_bytes(), b'abc')


    def test_upload_host_deadline_aborts_staging_before_publication(self):
        from unittest.mock import patch
        self.broker.generation = 1
        with patch('workspaces.workspace_files.monotonic', side_effect=[0, 0, 61]):
            with self.assertRaises(ProviderDenied):
                self.broker.upload('late-upload', b'new bytes')
        self.assertFalse((self.root / 'late-upload').exists())
        self.assertEqual(self.audit.records[-1][1], 'failed')


class FileObservationTests(TestCase):
    setUp = FileSpikeTests.setUp
    connect = FileSpikeTests.connect

    def test_observation_refuses_authority_loss_and_corrupt_digest_and_writes_no_audit_record(self):
        self.broker.generation = 1
        original = self.connect
        for fault in ('authority', 'digest'):
            def connect(target, *, _fault=fault):
                channel = original(target)
                call = channel.call
                def changed(operation, **values):
                    result = call(operation, **values)
                    if operation == 'open':
                        if _fault == 'authority': self.authority.target = None
                        if _fault == 'digest': result['sha256'] = 'z' * 64
                    return result
                channel.call = changed
                return channel
            self.broker.connect = connect
            self.authority.target = FileTarget(self.broker.owner, 1, 'fixture-only')
            with self.subTest(fault=fault), self.assertRaises(ProviderDenied):
                self.broker.observe('notes')
        # ADR 0228 rule 1: an observation needs no audit service and writes no record.
        self.broker.audit = None
        self.broker.connect = original
        self.authority.target = FileTarget(self.broker.owner, 1, 'fixture-only')
        self.assertEqual(self.broker.observe('notes')['generation'], 1)
        self.assertEqual(self.audit.records, [])
