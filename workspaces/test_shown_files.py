"""ADR 0145: files a bot shows in the chat, from the type check to the store."""
import base64
import hashlib
import json
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from .bot_gateway import BotGateway
from .firecracker import ProviderDenied
from .page_packages import PAGE_TYPE, RUNTIME, PageCompiler, kept, prepare
from .shown_files import (DECK_NOTE, PPTX, SHOWN_LIMIT, SHOWN_PER_TURN, STORE_CHUNK, UPLOAD_CHUNK, ShownUploads, show, sniff)
from testing.service_schema_test_support import ContentServiceFixture
from .test_conversations import current


def read_part(store, subject, conversation, message, file, part):
    cipher, index, meta = store.shown_open(subject, conversation, message, file)
    return {**meta, 'part': part, 'data': store.shown_read(
        cipher, subject, conversation, message, index, meta, part)}


class SniffTests(TestCase):
    def test_the_bytes_decide_the_type_before_the_name(self):
        cases = {
            ('chart.png', b'\x89PNG\r\n\x1a\n....'): 'image/png',
            ('photo.jpg', b'\xff\xd8\xff\xe0....'): 'image/jpeg',
            ('a.gif', b'GIF89a....'): 'image/gif',
            ('a.webp', b'RIFF\x00\x00\x00\x00WEBPVP8 '): 'image/webp',
            ('report.pdf', b'%PDF-1.7\n'): 'application/pdf',
            # Test 6: HTML whose name says PNG is HTML, and an SVG is an SVG.
            ('chart.png', b'<!DOCTYPE html><script>alert(1)</script>'): 'text/html',
            ('notes.txt', b'\n  <html><body>x</body></html>'): 'text/html',
            ('logo.png', b'<?xml version="1.0"?><svg onload="alert(1)"/>'): 'image/svg+xml',
            ('notes.md', b'# Title'): 'text/markdown',
            ('data.csv', b'a,b\n1,2\n'): 'text/csv',
            ('data.json', b'{"a": 1}'): 'application/json',
            ('broken.json', b'{"a": '): 'text/plain',
            ('main.py', b'print(1)\n'): 'text/plain',
            ('blob.bin', b'\x00\x01\x02'): 'application/octet-stream',
            ('latin.txt', b'caf\xe9'): 'application/octet-stream',
            # A ZIP package is a Word or Excel file only by its name.
            ('Report.DOCX', b'PK\x03\x04\x14\x00'): 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            ('budget.xlsx', b'PK\x03\x04\x14\x00'): 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            ('macros.xlsm', b'PK\x03\x04\x14\x00'): 'application/octet-stream',
            # Presentations by their name, for a rendered preview.
            ('slides.pptx', b'PK\x03\x04\x14\x00'): 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
            ('slides.odp', b'PK\x03\x04\x14\x00'): 'application/vnd.oasis.opendocument.presentation',
            ('slides.ppt', b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1\x00'): 'application/vnd.ms-powerpoint',
            ('archive.zip', b'PK\x03\x04\x14\x00'): 'application/octet-stream',
            ('page.docx', b'<html><script>alert(1)</script></html>'): 'text/html',
            ('old.doc', b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1\x00'): 'application/octet-stream',
            # A legacy workbook only by its name; media, AVIF, BMP and ICON by
            # their bytes, with a short signature that also needs its name; TSV and MDX by name.
            ('ledger.XLS', b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1\x00'): 'application/vnd.ms-excel',
            ('photo.avif', b'\x00\x00\x00\x1cftypavif'): 'image/avif',
            ('clip.mp4', b'\x00\x00\x00\x18ftypisom'): 'video/mp4',
            ('clip.mov', b'\x00\x00\x00\x14ftypqt  '): 'video/quicktime',
            ('song.m4a', b'\x00\x00\x00\x20ftypM4A '): 'audio/mp4',
            ('talk.aac', b'\x00\x00\x00\x18ftypmp42'): 'audio/mp4',
            ('clip.webm', b'\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01webm'): 'video/webm',
            ('voice.weba', b'\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01webm'): 'audio/webm',
            ('clip.ogv', b'OggS\x00\x02'): 'video/ogg',
            ('voice.opus', b'OggS\x00\x02' + b'\x00' * 22 + b'\x01\x13OpusHead'): 'audio/ogg',
            # An Ogg file is video by its stream's codec header, whatever its name.
            ('clip.ogg', b'OggS\x00\x02' + b'\x00' * 22 + b'\x01\x2a\x80theora\x03\x02'): 'video/ogg',
            ('tone.wav', b'RIFF\x24\x00\x00\x00WAVEfmt '): 'audio/wav',
            ('tone.flac', b'fLaC\x00\x00\x00\x22'): 'audio/flac',
            ('song.bin', b'ID3\x04\x00'): 'audio/mpeg',
            ('song.mp3', b'\xff\xfb\x90\x64'): 'audio/mpeg',
            ('song.dat', b'\xff\xfb\x90\x64'): 'application/octet-stream',
            ('chart.bmp', b'BM\x36\x00\x0c\x00'): 'image/bmp',
            ('favicon.ico', b'\x00\x00\x01\x00\x01\x00'): 'image/x-icon',
            ('notes.txt', b'BM is a short word'): 'text/plain',
            ('data.tsv', b'a\tb\n1\t2\n'): 'text/tab-separated-values',
            ('page.mdx', b'# Title'): 'text/markdown',
            ('Dockerfile', b'FROM ubuntu\n'): 'text/plain',
            # ADR 0224: a page only when its package was checked and kept with its module.
            ('q3.page.json', json.dumps({'page': 1, 'source': 'x', 'data': {}, 'module': 'y',
                                         'runtime': RUNTIME}).encode()): PAGE_TYPE,
            ('q3.page.json', json.dumps({'page': 1, 'source': 'x', 'data': {}}).encode()): 'application/json',
            ('q3.json', json.dumps({'page': 1, 'source': 'x', 'data': {}, 'module': 'y',
                                    'runtime': RUNTIME}).encode()): 'application/json',
        }
        for (name, data), expected in cases.items():
            with self.subTest(name=name, data=data[:12]):
                self.assertEqual(sniff(name, data), expected)


class UploadTests(TestCase):
    def test_chunks_arrive_in_order_and_finish_checks_the_digest(self):
        uploads = ShownUploads(lambda: 0.0)
        data = os.urandom(UPLOAD_CHUNK + 10)
        run = str(uuid4())
        uploads.begin(run, 'a.bin', None, len(data), hashlib.sha256(data).hexdigest())
        uploads.chunk(run, 0, base64.b64encode(data[:UPLOAD_CHUNK]).decode())
        uploads.chunk(run, UPLOAD_CHUNK, base64.b64encode(data[UPLOAD_CHUNK:]).decode())
        self.assertEqual(uploads.take(run), ('a.bin', 'a.bin', data, None, None))
        # A gap, an overrun, or a wrong digest drops the upload.
        uploads.begin(run, 'a.bin', 'Chart', 4, hashlib.sha256(b'abcd').hexdigest())
        with self.assertRaises(ProviderDenied):
            uploads.chunk(run, 2, base64.b64encode(b'cd').decode())
        with self.assertRaises(ProviderDenied):
            uploads.take(run)
        uploads.begin(run, 'a.bin', None, 4, hashlib.sha256(b'abcd').hexdigest())
        uploads.chunk(run, 0, base64.b64encode(b'abce').decode())
        with self.assertRaisesRegex(ProviderDenied, 'digest'):
            uploads.take(run)
        with self.assertRaises(ProviderDenied):
            uploads.begin(run, 'a.bin', None, SHOWN_LIMIT + 1, 'a' * 64)
        # The service holds a bounded number of uploads.
        uploads = ShownUploads(lambda: 0.0)
        for _ in range(ShownUploads.PENDING_LIMIT):
            self.assertEqual(uploads.begin(str(uuid4()), 'a', None, 1, 'a' * 64), {'ready': True})
        self.assertEqual(uploads.begin(str(uuid4()), 'a', None, 1, 'a' * 64), {'refused': 'busy'})

    def test_the_tool_result_carries_the_summary_and_none_of_the_content(self):
        """Test 3."""
        calls = []
        def content(grant, action, **values):
            calls.append((action, values))
            if action == 'file.finish':
                return {'id': str(uuid4()), 'name': 'secret.txt', 'title': 'secret.txt',
                        'type': 'text/plain', 'size': len(data)}
            return {'ready': True}
        data = b'TOP-SECRET-CONTENT' * 5000
        result = show(content, {}, 'secret.txt', None, data)
        self.assertEqual(result['outcome'], 'shown')
        self.assertNotIn('TOP-SECRET', json.dumps(result))
        self.assertEqual([action for action, _ in calls],
                         ['file.begin'] + ['file.chunk'] * -(-len(data) // UPLOAD_CHUNK) + ['file.finish'])
        self.assertEqual(show(content, {}, 'big.bin', None, b'x' * (SHOWN_LIMIT + 1))['reason'], 'too-large')
        limited = show(lambda grant, action, **values: {'refused': 'limit'}, {}, 'a.txt', None, b'x')
        self.assertEqual(limited['reason'], 'limit')
        # A limit the record step finds at finish is the same refusal, not a failed call.
        late = show(lambda grant, action, **values: {'refused': 'limit'} if action == 'file.finish' else {'ready': True},
                    {}, 'ninth.txt', None, b'x')
        self.assertEqual(late, limited)
        self.assertIn('at most eight files', late['guidance'])
        # A presentation's result asks the bot to show its PDF as well.
        deck = show(lambda grant, action, **values: {'id': str(uuid4()), 'name': 'q3.pptx', 'title': 'q3.pptx',
                    'type': PPTX, 'size': 4} if action == 'file.finish' else {'ready': True}, {}, 'q3.pptx', None, b'PK\x03\x04')
        self.assertEqual((deck['outcome'], deck['note']), ('shown', DECK_NOTE))
        self.assertIn('soffice --headless --convert-to pdf', deck['note'])


@current
class StoreTests(ContentServiceFixture, TestCase):
    def setUp(self):
        self.tenant, self.subject, self.other = (str(uuid4()) for _ in range(3))
        self.keys = {self.subject: os.urandom(32), self.other: os.urandom(32)}
        self.store = self.current_conversations(self.tenant, resolve_key=lambda tenant, subject: self.keys[subject])
        self.conversation = self.store.create(self.subject)
        self.message = self.store.submit(self.subject, self.conversation, str(uuid4()), 'Show me the chart.')

    def test_a_shown_file_is_turn_content_read_back_part_by_part(self):
        data = os.urandom(STORE_CHUNK + 100)
        shown = self.store.record_shown_file(self.subject, self.conversation, self.message,
                                             'chart.bin', 'Q3 chart', data)
        self.assertEqual(set(shown), {'id', 'name', 'title', 'type', 'size'})
        self.assertEqual((shown['type'], shown['size']), ('application/octet-stream', len(data)))
        parts = [read_part(self.store, self.subject, self.conversation, self.message, shown['id'], part)
                 for part in (0, 1)]
        self.assertEqual(b''.join(base64.b64decode(part['data']) for part in parts), data)
        self.assertEqual(parts[0]['sha256'], hashlib.sha256(data).hexdigest())
        # The bytes are encrypted at rest.
        rows = self.content_rows("SELECT ciphertext FROM content WHERE kind='shown-part'").fetchall()
        self.assertFalse(any(data[:64] in row[0] for row in rows))
        # The history carries the summary for the page.
        turn = self.store.history(self.subject, self.conversation)[-1]
        self.assertEqual([{k: v for k, v in item.items() if k != 'created'} for item in turn['shown']], [shown])
        self.assertIsInstance(turn['shown'][0]['created'], float)
        # The computer's PDF of a shown deck names the deck; slides of no deck, a second set, or a
        # PDF that names a file that is not a deck are refused.
        deck = self.store.record_shown_file(self.subject, self.conversation, self.message, 'q3.pptx', None, b'PK\x03\x04')
        for of in (str(uuid4()), shown['id']):
            with self.subTest(of=of), self.assertRaisesRegex(ProviderDenied, 'no shown deck'):
                self.store.record_shown_file(self.subject, self.conversation, self.message, 'q3.pdf', None,
                                             b'%PDF-1.4', of=of)
        slides = self.store.record_shown_file(self.subject, self.conversation, self.message, 'q3.pdf', None,
                                              b'%PDF-1.4', of=deck['id'])
        self.assertEqual(self.store.history(self.subject, self.conversation)[-1]['shown'][-1]['of'], deck['id'])
        with self.assertRaisesRegex(ProviderDenied, 'no shown deck'):
            self.store.record_shown_file(self.subject, self.conversation, self.message, 'q3.pdf', None,
                                         b'%PDF-1.4', of=deck['id'])
        self.assertEqual(read_part(self.store, self.subject, self.conversation, self.message, slides['id'], 0)['sha256'],
                         hashlib.sha256(b'%PDF-1.4').hexdigest())
        # Unknown identifiers, parts past the end, and another member's view do not exist.
        for subject, file, part in ((self.subject, str(uuid4()), 0), (self.subject, shown['id'], 2),
                                    (self.other, shown['id'], 0)):
            with self.subTest(subject=subject, part=part), self.assertRaises(ProviderDenied):
                read_part(self.store, subject, self.conversation, self.message, file, part)

    def test_a_turn_shows_at_most_eight_files_and_none_after_it_ends(self):
        for index in range(SHOWN_PER_TURN):
            self.store.record_shown_file(self.subject, self.conversation, self.message, f'{index}.txt', None, b'x')
        self.assertEqual(self.store.record_shown_file(self.subject, self.conversation, self.message,
                                                      'ninth.txt', None, b'x'), {'refused': 'limit'})
        self.store.finish(self.subject, self.conversation, self.message, 'failed')
        with self.assertRaisesRegex(ProviderDenied, 'ended'):
            self.store.record_shown_file(self.subject, self.conversation, self.message, 'late.txt', None, b'x')

    def test_expiring_the_turn_deletes_its_shown_files(self):
        """Test 10: retention deletes a turn's content, its files with it."""
        shown = self.store.record_shown_file(self.subject, self.conversation, self.message, 'a.txt', None, b'x')
        # ADR 0290: a conversation summary may hold the turn's content, so it expires with the turn.
        self.store.store_summary(self.subject, self.conversation, self.message, '## Goal\nShip Cedar.')
        self.assertEqual(self.store.summary(self.subject, self.conversation),
                         {'through': self.message, 'text': '## Goal\nShip Cedar.'})
        with self.store.transaction():
            self.store._expire_turn_content(self.subject, self.conversation, self.message)
        self.assertEqual(self.content_rows("SELECT COUNT(*) FROM content WHERE kind IN ('shown', 'shown-part')").fetchone()[0], 0)
        self.assertIsNone(self.store.summary(self.subject, self.conversation))
        with self.assertRaises(ProviderDenied):
            read_part(self.store, self.subject, self.conversation, self.message, shown['id'], 0)

    def test_the_gateway_reassembles_and_checks_the_file(self):
        data = os.urandom(2 * STORE_CHUNK + 7)
        shown = self.store.record_shown_file(self.subject, self.conversation, self.message, 'a.bin', None, data)
        def content(request):
            self.assertEqual(request['action'], 'shown_file')
            return read_part(self.store, self.subject, request['conversation'], request['message'],
                                         request['file'], request['part'])
        gateway = BotGateway(content=content, dispatch=None, history=None)
        meta, body = gateway.shown_file('cookie', self.conversation, self.message, shown['id'])
        self.assertEqual((body, meta['name']), (data, 'a.bin'))
        # ADR 0178: the first answer's read is named on every later part.
        sent = []
        def handled(request):
            sent.append(request.get('read'))
            return {**content({k: v for k, v in request.items() if k != 'read'}), 'read': 'f' * 32}
        BotGateway(content=handled, dispatch=None, history=None).shown_file('cookie', self.conversation, self.message, shown['id'])
        self.assertEqual(sent, [None, 'f' * 32, 'f' * 32])
        tampered = lambda request: {**content(request), 'data': base64.b64encode(b'x').decode()}
        with self.assertRaisesRegex(ProviderDenied, 'record'):
            BotGateway(content=tampered, dispatch=None, history=None).shown_file(
                'cookie', self.conversation, self.message, shown['id'])


class FileShowTests(TestCase):
    """Test 1: file.show streams a workspace file whose digest matches."""

    def setUp(self):
        from .shown_files import FileShowToolExecutor
        self.kept = []
        def content(grant, action, **values):
            self.kept.append((action, values))
            if action == 'file.finish':
                name = [item for item in self.kept if item[0] == 'file.begin'][-1][1]['name']
                kind = {'pptx': PPTX, 'pdf': 'application/pdf'}.get(name.rsplit('.', 1)[-1], 'image/png')
                return {'id': str(uuid4()), 'name': name, 'title': 'Q3', 'type': kind, 'size': 3}
            return {'ready': True}
        self.executor = FileShowToolExecutor(content)

    def call(self, arguments=None):
        return {'id': str(uuid4()), 'name': 'file.show', 'arguments': arguments or {'path': 'Desktop/chart.png', 'title': 'Q3'}}

    def stream(self, call, data, *, digest=None, slides=None):
        transfer = str(uuid4())
        step = self.executor.step({}, call, 'begin', {'transfer': transfer, 'size': len(data),
                                                     'sha256': digest or hashlib.sha256(data).hexdigest()})
        if step['final']:
            return json.loads(self.executor.execute({}, {}, call))
        self.assertEqual(step, {'final': False, 'next_offset': 0})
        self.assertEqual(self.executor.step({}, call, 'chunk', {
            'transfer': transfer, 'offset': 0, 'data': base64.b64encode(data).decode(),
            'sha256': hashlib.sha256(data).hexdigest()}), {'final': False, 'next_offset': len(data)})
        if slides is not None:
            # The computer's PDF of the deck follows the deck's bytes.
            self.assertEqual(self.executor.step({}, call, 'slides_begin', {
                'transfer': transfer, 'size': len(slides), 'sha256': hashlib.sha256(slides).hexdigest()}),
                {'final': False, 'next_offset': 0})
            self.assertEqual(self.executor.step({}, call, 'slides_chunk', {
                'transfer': transfer, 'offset': 0, 'data': base64.b64encode(slides).decode(),
                'sha256': hashlib.sha256(slides).hexdigest()}), {'final': False, 'next_offset': len(slides)})
        self.assertEqual(self.executor.step({}, call, 'finish', {'transfer': transfer}), {'final': True})
        return json.loads(self.executor.execute({}, {}, call))

    def test_a_workspace_file_is_kept_and_the_result_has_no_content(self):
        result = self.stream(self.call({'path': 'Desktop/chart.png', 'title': 'Q3', 'answer': 'Done.'}), b'png')
        self.assertEqual((result['outcome'], result['name']), ('shown', 'chart.png'))
        self.assertEqual(self.kept[0], ('file.begin', {'name': 'chart.png', 'title': 'Q3', 'size': 3,
                                                       'sha256': hashlib.sha256(b'png').hexdigest(),
                                                       'path': 'Desktop/chart.png'}))
        self.assertNotIn('data', result)
        # A deck keeps the computer's PDF as content that names it; the model is not asked to make one.
        self.kept.clear()
        deck = self.stream(self.call({'path': 'out/deck.pptx'}), b'pk', slides=b'%PDF-1.4 slides')
        begins = [values for action, values in self.kept if action == 'file.begin']
        self.assertEqual(begins[1], {'name': 'deck.pdf', 'title': 'deck.pdf', 'size': 15, 'of': deck['id'],
                                     'sha256': hashlib.sha256(b'%PDF-1.4 slides').hexdigest()})
        self.assertNotIn('soffice', deck['note'])
        self.kept.clear()
        self.assertIn('soffice', self.stream(self.call({'path': 'out/deck.pptx'}), b'pk', slides=b'not a pdf')['note'])
        self.assertEqual(len([action for action, _ in self.kept if action == 'file.begin']), 1)
        with self.assertRaisesRegex(ProviderDenied, 'slides'):
            self.stream(self.call({'path': 'Desktop/chart.png'}), b'png', slides=b'%PDF-1.4')

    def test_bounds_bad_arguments_and_unavailable_sources_show_nothing(self):
        self.assertEqual(self.stream(self.call(), b'x' * (SHOWN_LIMIT + 1))['reason'], 'too-large')
        self.assertEqual(self.stream(self.call(), b'')['reason'], 'empty')
        self.assertEqual(self.stream(self.call({'source': 'a.txt'}), b'x')['reason'], 'invalid-arguments')
        self.assertEqual(self.stream(self.call({'path': 'a.txt', 'answer': 1}), b'x')['reason'], 'invalid-arguments')
        missing = self.call({'path': '/etc/passwd'})
        self.assertEqual(self.executor.step({}, missing, 'source-error', {'reason': 'source-unavailable'}),
                         {'final': True})
        self.assertEqual(json.loads(self.executor.execute({}, {}, missing))['reason'], 'source-unavailable')
        self.assertEqual(self.kept, [])
        # A digest mismatch or a bad chunk is refused.
        with self.assertRaisesRegex(ProviderDenied, 'digest'):
            self.stream(self.call(), b'abc', digest='0' * 64)
        call, transfer = self.call(), str(uuid4())
        self.executor.step({}, call, 'begin', {'transfer': transfer, 'size': 3, 'sha256': hashlib.sha256(b'abc').hexdigest()})
        with self.assertRaises(ProviderDenied):
            self.executor.step({}, call, 'chunk', {'transfer': transfer, 'offset': 1,
                                                   'data': base64.b64encode(b'bc').decode(),
                                                   'sha256': hashlib.sha256(b'bc').hexdigest()})
        with self.assertRaisesRegex(ProviderDenied, 'not completed'):
            self.executor.execute({}, {}, self.call())


PAGE_SOURCE = """import {useState} from 'react';
import {Page, Select, Table, usePageData} from 'page-kit';
type Row = {region: string; revenue: number};
export default function Revenue() {
  const {rows} = usePageData<{rows: Row[]}>();
  const [region, setRegion] = useState('All');
  return <Page title="Revenue"><Select label="Region" value={region} options={['All', 'EU']} onChange={setRegion}/>
    <Table rows={region === 'All' ? rows : rows.filter(r => r.region === region)}
      columns={[{key: 'region'}, {key: 'revenue', align: 'end'}]}/></Page>;
}
"""


def page_package(source=PAGE_SOURCE, **fields):
    return json.dumps({'page': 1, 'title': 'Revenue', 'source': source,
                       'data': {'rows': [{'region': 'EU', 'revenue': 5}]}, **fields}).encode()


class PageTests(TestCase):
    """ADR 0224: file.show checks and compiles a page package with the staged compiler."""

    def show(self, data, name='revenue.page.json'):
        calls = []
        def content(grant, action, **values):
            calls.append((action, values))
            if action == 'file.finish':
                return {'id': str(uuid4()), 'name': name, 'title': 'Revenue', 'type': PAGE_TYPE, 'size': 1}
            return {'ready': True}
        result = show(content, {}, name, None, data)
        sent = b''.join(base64.b64decode(values['data']) for action, values in calls if action == 'file.chunk')
        return result, sent

    def test_a_page_is_checked_compiled_and_kept_with_its_module(self):
        """Tests 1 and 2: a checked page keeps its module; a type error keeps nothing and names its place."""
        result, sent = self.show(page_package())
        self.assertEqual(result['outcome'], 'shown')
        self.assertIn('interactive page', result['note'])
        page = kept(sent)
        self.assertEqual((page['runtime'], page['data'], page['source']),
                         (RUNTIME, {'rows': [{'region': 'EU', 'revenue': 5}]}, PAGE_SOURCE))
        self.assertIn('from "react/jsx-runtime"', page['module'])
        self.assertNotIn('<Page', page['module'])
        self.assertEqual(sniff('revenue.page.json', sent), PAGE_TYPE)
        result, sent = self.show(page_package(PAGE_SOURCE.replace("{key: 'region'}", "{key: 'regoin'}")))
        self.assertEqual((result['reason'], sent), ('page-check-failed', b''))
        self.assertEqual(len(result['diagnostics']), 1)
        self.assertRegex(result['diagnostics'][0], r"^page\.tsx\(9,\d+\): TS\d+ .*regoin")
        self.assertIn("export type Tone = 'neutral'", result['page_kit'])
        # Review of the casual-language live check: tsc's indented line names the missing property.
        chart = ("import {BarChart} from 'page-kit';\nconst series = [{name: 'EU', values: [1]}];\n"
                 "export default function Chart() { return <BarChart labels={['Aug']} series={series}/>; }\n")
        result, _ = self.show(page_package(chart))
        self.assertRegex(result['diagnostics'][0], r"^page\.tsx\(3,\d+\): TS2322 .* Property 'label' is missing")
        # The compiler reads no host file: a reference outside its folder does not resolve.
        result, _ = self.show(page_package('/// <reference path="/etc/hostname" />\n' + PAGE_SOURCE))
        self.assertIn("Could not resolve the path '/etc/hostname'", result['diagnostics'][0])
        self.assertNotIn('/tmp', json.dumps(result))
        # Review of an internal merge request: the default export must be a component that takes no props.
        for source in ('export const x = 1;', 'export default 123;',
                       'export default function P({name}: {name: string}) { return <p>{name}</p>; }'):
            with self.subTest(source=source):
                result, sent = self.show(page_package(source))
                self.assertEqual((result['reason'], sent), ('page-check-failed', b''))
                self.assertIn('export default a React component that takes no props', result['diagnostics'][0])

    def test_bad_packages_and_an_unavailable_compiler_show_nothing(self):
        """Tests 3 and 4."""
        for data in (page_package(module='x'), page_package(extra=1), page_package('//' + 'x' * (256 * 1024)),
                     json.dumps({'page': 1, 'source': PAGE_SOURCE, 'data': [1]}).encode(),
                     json.dumps({'page': 2, 'source': PAGE_SOURCE, 'data': {}}).encode(), b'[1]', b'{"page": 1,',
                     # Review of an internal merge request: an unpaired surrogate is refused, not raised.
                     b'{"page": 1, "source": "\\ud800", "data": {}}', b'{"page": 1, "source": "x", "data": {"\\udfff": 1}}'):
            with self.subTest(data=data[:40]):
                result, sent = self.show(data)
                self.assertEqual((result['outcome'], result['reason'], sent), ('refused', 'invalid-page', b''))
        big = json.dumps({'page': 1, 'source': PAGE_SOURCE, 'data': {'x': 'y' * (4 * 1024 * 1024)}}).encode()
        self.assertIn('MiB or less', self.show(big)[0]['guidance'])
        with TemporaryDirectory() as empty:
            self.assertEqual(prepare(page_package(), PageCompiler(empty))[1]['reason'], 'page-unavailable')
        def stalled(*_args, **options):
            raise __import__('subprocess').TimeoutExpired('tsc', options['timeout'])
        self.assertEqual(prepare(page_package(), PageCompiler(run=stalled))[1]['reason'], 'page-unavailable')
