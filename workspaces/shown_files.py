"""Files a bot shows the member in the chat (ADR 0145).

A shown file is conversation content of the turn that showed it: the model
worker sends its bytes to the content service in bounded chunks, and the
content service encrypts it under the owner's conversation key with the
answer. The host decides its type from the bytes and the name, never from
the bot. The chat edge serves it only to the conversation's owner, as an
attachment with a sandbox policy; the page renders it by that type.

The type check, the bounds and the owner check are application guards in the
content service and the chat edge, not a platform boundary.
"""
import base64
import hashlib
import json
import uuid
import posixpath

from .errors import ProviderDenied
from .page_packages import PAGE_TYPE, is_page_name, kept, prepare

SHOWN_LIMIT = 20 * 1024 * 1024           # One shown file.
SHOWN_PER_TURN = 8
UPLOAD_CHUNK = 40 * 1024                 # Raw bytes per worker call; the service reads 64 KiB request lines.
STORE_CHUNK = 384 * 1024                 # Raw bytes per stored part and per edge read.
NAME_LIMIT = 160
TITLE_LIMIT = 200
# Word and Excel files, which the page previews from their bytes in a worker.
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
# Presentations. They download; the bot that shows one is asked to show its PDF too.
PPTX = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
PPT = 'application/vnd.ms-powerpoint'
ODP = 'application/vnd.oasis.opendocument.presentation'
PRESENTATIONS = (PPTX, PPT, ODP)
PDF = 'application/pdf'
SLIDES_NOTE = ('The member sees this presentation with its slides and a download control in the chat. '
               'Do not paste its content into the answer.')
DECK_NOTE = ('The member sees this presentation with a download control, but slides do not preview in the chat. '
             'Now also show a PDF of it: run `soffice --headless --convert-to pdf --outdir "<folder>" "<deck>"`, '
             'quoting both paths, '
             'and call file.show with the PDF, so the member sees the slides. Do not paste its content into the answer.')
_OFFICE_EXTENSIONS = {'docx': DOCX, 'xlsx': XLSX, 'pptx': PPTX, 'odp': ODP}
# A legacy Excel workbook, which the same worker reads.
XLS = 'application/vnd.ms-excel'
# Images, video and audio that the browser shows or plays itself.
MEDIA = ('image/avif', 'image/bmp', 'image/x-icon', 'video/mp4', 'video/quicktime', 'video/webm', 'video/ogg',
         'audio/mpeg', 'audio/mp4', 'audio/aac', 'audio/wav', 'audio/flac', 'audio/ogg', 'audio/webm')
TYPES = ('image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/svg+xml', 'application/pdf',
         'text/html', 'text/markdown', 'text/csv', 'text/tab-separated-values', 'application/json', 'text/plain',
         'application/octet-stream', DOCX, XLSX, XLS, PPTX, PPT, ODP, PAGE_TYPE, *MEDIA)
META_FIELDS = frozenset({'id', 'name', 'title', 'type', 'size', 'sha256', 'parts'})
# ADR 0178 and the ADR 0145 amendment: a record kept from 2026-10-18 also names the
# file's workspace path, which groups its versions, and when it was kept.
# The PDF that the computer rendered from a shown deck names the deck's id as `of`.
OPTIONAL_FIELDS = frozenset({'path', 'created', 'of'})
PATH_LIMIT = 512
WORKSPACE_HOME = '/run/workspace/home/'

_TEXT_EXTENSIONS = {'md': 'text/markdown', 'markdown': 'text/markdown', 'mdx': 'text/markdown',
                    'csv': 'text/csv', 'tsv': 'text/tab-separated-values', 'json': 'application/json'}
# ISO base media brands (the `ftyp` box at offset 4) that name an AVIF image, a QuickTime
# movie or an MPEG-4 audio file; any other brand is MPEG-4 video, or audio by its name.
_AVIF_BRANDS = (b'avif', b'avis')
_AUDIO_BRANDS = (b'M4A ', b'M4B ')
_AUDIO_EXTENSIONS = ('m4a', 'm4b', 'aac')
_OGG_VIDEO = (b'\x80theora', b'\x80daala')
_OGG_HEADERS = 8192


def _media(extension, data):
    """The image, video or audio type that the bytes say, or None.
    A signature too short to tell a file apart from text also needs its name."""
    if len(data) >= 12 and data[4:8] == b'ftyp':
        brand = data[8:12]
        if brand in _AVIF_BRANDS:
            return 'image/avif'
        if brand == b'qt  ':
            return 'video/quicktime'
        return 'audio/mp4' if brand in _AUDIO_BRANDS or extension in _AUDIO_EXTENSIONS else 'video/mp4'
    if data.startswith(b'\x1a\x45\xdf\xa3') and b'webm' in data[:64]:
        return 'audio/webm' if extension == 'weba' else 'video/webm'
    if data.startswith(b'OggS'):
        # OggS names the container. Every stream's first page comes first, and a video
        # stream's first packet starts with its codec's header: Theora or Daala.
        video = extension == 'ogv' or any(header in data[:_OGG_HEADERS] for header in _OGG_VIDEO)
        return 'video/ogg' if video else 'audio/ogg'
    if len(data) >= 12 and data.startswith(b'RIFF') and data[8:12] == b'WAVE':
        return 'audio/wav'
    if data.startswith(b'fLaC'):
        return 'audio/flac'
    if data.startswith(b'ID3'):
        return 'audio/mpeg'
    if len(data) >= 2 and data[0] == 0xff and data[1] & 0xe0 == 0xe0:
        # An MPEG audio or ADTS frame: two bytes, so the name must agree.
        return {'mp3': 'audio/mpeg', 'aac': 'audio/aac'}.get(extension)
    if data.startswith(b'BM') and extension == 'bmp':
        return 'image/bmp'
    if data.startswith(b'\x00\x00\x01\x00') and extension == 'ico':
        return 'image/x-icon'
    return None


def display_name(value):
    """The file name as shown: bounded, printable, no path."""
    if type(value) is not str:
        raise ProviderDenied('Invalid shown file name.')
    name = value.replace('\\', '/').rsplit('/', 1)[-1].strip()
    if (not name or len(name) > NAME_LIMIT or name in ('.', '..')
            or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise ProviderDenied('Invalid shown file name.')
    return name


def workspace_path(value):
    """The file's path relative to the workspace home, as the bot named it:
    the versions of one file share it. It is a label, not an access check; the
    guest resolved the file. None when the name is not a plain home path."""
    if type(value) is not str or not value or '\0' in value:
        return None
    path = value.replace('\\', '/')
    if path.startswith(WORKSPACE_HOME):
        path = path[len(WORKSPACE_HOME):]
    elif path.startswith('~/'):
        path = path[2:]
    elif path.startswith('/'):
        return None
    path = posixpath.normpath('/' + path).lstrip('/')
    if (not path or path == '.' or len(path) > PATH_LIMIT
            or any(ord(c) < 32 or ord(c) == 127 for c in path)):
        return None
    return path


def display_title(value, name):
    if value is None or value == '':
        return name
    if type(value) is not str or len(value) > TITLE_LIMIT or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ProviderDenied('Invalid shown file title.')
    return value.strip() or name


def sniff(name, data):
    """The file's type from its bytes first and its name second.

    A file whose bytes are HTML is HTML whatever its name says, and an SVG is
    an SVG; the page renders each only in its sandboxed form. A ZIP package
    named .docx or .xlsx is a Word or Excel file, and an OLE
    package named .xls a legacy workbook."""
    if type(data) is not bytes:
        raise ProviderDenied('Invalid shown file.')
    extension = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if len(data) >= 12 and data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    if data.startswith(b'%PDF-'):
        return 'application/pdf'
    if data.startswith(b'PK\x03\x04'):
        # A ZIP package is a Word or Excel file only by its name; the page's parser decides
        # whether it can be shown. Any other package is a download.
        return _OFFICE_EXTENSIONS.get(extension, 'application/octet-stream')
    if data.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
        # An OLE package: a workbook or a presentation only by its name; a .doc stays a download.
        return {'xls': XLS, 'ppt': PPT}.get(extension, 'application/octet-stream')
    media = _media(extension, data)
    if media is not None:
        return media
    if b'\x00' in data[:8192]:
        return 'application/octet-stream'
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return 'application/octet-stream'
    head = text.lstrip('﻿ \t\r\n')[:4096].lower()
    if head.startswith(('<!doctype html', '<html', '<head', '<body', '<script', '<iframe')) or (
            head.startswith('<') and any(tag in head for tag in ('<html', '<body', '<script', '<iframe'))):
        return 'text/html'
    if '<svg' in head and head.startswith(('<svg', '<?xml', '<!--', '<!doctype svg')):
        return 'image/svg+xml'
    if is_page_name(name) and kept(data) is not None:
        # ADR 0224: a checked page package; the page runs it only in its page frame.
        return PAGE_TYPE
    kind = _TEXT_EXTENSIONS.get(extension, 'text/plain')
    if kind == 'application/json':
        try:
            json.loads(text)
        except ValueError:
            kind = 'text/plain'
    return kind


def meta_checked(value):
    if (type(value) is not dict or set(value) - OPTIONAL_FIELDS != META_FIELDS or value['type'] not in TYPES
            or type(value['size']) is not int or not 1 <= value['size'] <= SHOWN_LIMIT
            or type(value['parts']) is not int or value['parts'] != -(-value['size'] // STORE_CHUNK)
            or type(value['sha256']) is not str or len(value['sha256']) != 64):
        raise ProviderDenied('Invalid shown file record.')
    display_name(value['name'])
    display_title(value['title'], value['name'])
    if 'path' in value and workspace_path(value['path']) != value['path']:
        raise ProviderDenied('Invalid shown file record.')
    if 'created' in value and (type(value['created']) not in (int, float) or value['created'] < 0):
        raise ProviderDenied('Invalid shown file record.')
    if 'of' in value and (value['type'] != PDF or not uuid_text(value['of'])):
        raise ProviderDenied('Invalid shown file record.')
    return value


def uuid_text(value):
    """A canonical lowercase UUID string, as the record ids are."""
    try:
        return type(value) is str and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def summary(meta):
    """What the tool result carries: never the content."""
    return {key: meta[key] for key in ('id', 'name', 'title', 'type', 'size')}


def history_summary(meta):
    """What the history carries: the summary, and the path and time when kept."""
    return {**summary(meta), **{key: meta[key] for key in ('path', 'created', 'of') if key in meta}}


def _refused(answer):
    """A content service refusal as the tool result the model reads."""
    reason = answer.get('refused') if type(answer) is dict else None
    return {'outcome': 'refused', 'reason': reason if type(reason) is str else 'unavailable',
            'guidance': 'Nothing was shown. A turn can show at most eight files.'
            if reason == 'limit' else 'Nothing was shown.'}


def keep_slides(content, grant, name, title, slides, deck):
    """Keep the PDF of a shown deck as the turn's content that names the deck. True when kept."""
    if sniff('slides.pdf', slides) != PDF or len(slides) > SHOWN_LIMIT:
        return False
    stem = name.rsplit('.', 1)[0] if '.' in name else name
    slides_name = display_name(stem + '.pdf')
    begun = content(grant, 'file.begin', name=slides_name, title=display_title(title, slides_name),
                    size=len(slides), sha256=hashlib.sha256(slides).hexdigest(), of=deck)
    if type(begun) is not dict or 'refused' in begun:
        return False
    for offset in range(0, len(slides), UPLOAD_CHUNK):
        content(grant, 'file.chunk', offset=offset,
                data=base64.b64encode(slides[offset:offset + UPLOAD_CHUNK]).decode('ascii'))
    kept = content(grant, 'file.finish')
    return type(kept) is dict and set(kept) == {'id', 'name', 'title', 'type', 'size'}


def show(content, grant, name, title, data, path=None, slides=None):
    """Send one file to the turn's content through the session's checked
    content calls: begin, bounded chunks, finish. Returns the service's answer:
    the file's summary, or a refusal the model can read."""
    name = display_name(name)
    if type(data) is not bytes or not data:
        return {'outcome': 'refused', 'reason': 'empty', 'guidance': 'Nothing was shown. The file is empty.'}
    page = is_page_name(name) and len(data) <= SHOWN_LIMIT
    if page:
        # ADR 0224: check and compile the page module first; a failed check keeps nothing.
        data, refusal = prepare(data)
        if refusal is not None:
            return refusal
    if len(data) > SHOWN_LIMIT:
        return {'outcome': 'refused', 'reason': 'too-large',
                'guidance': f'Nothing was shown. Files up to {SHOWN_LIMIT // (1024 * 1024)} MiB can be shown.'}
    begun = content(grant, 'file.begin', name=name, title=display_title(title, name),
                    size=len(data), sha256=hashlib.sha256(data).hexdigest(), **({'path': path} if path else {}))
    if type(begun) is not dict or 'refused' in begun:
        return _refused(begun)
    for offset in range(0, len(data), UPLOAD_CHUNK):
        content(grant, 'file.chunk', offset=offset,
                data=base64.b64encode(data[offset:offset + UPLOAD_CHUNK]).decode('ascii'))
    shown = content(grant, 'file.finish')
    if type(shown) is dict and set(shown) == {'refused'}:
        # The record step also refuses a file past the turn's limit; the bot reads the reason.
        return _refused(shown)
    if type(shown) is not dict or set(shown) != {'id', 'name', 'title', 'type', 'size'}:
        raise ProviderDenied('Shown file was not kept.')
    if shown['type'] in PRESENTATIONS:
        # The computer rendered the shown bytes; the PDF is kept with the deck, and the pane
        # and a share show its slides without a running computer.
        # Without it, the model makes one.
        if slides is not None and keep_slides(content, grant, name, title, slides, shown['id']):
            return {'outcome': 'shown', **shown, 'note': SLIDES_NOTE}
        return {'outcome': 'shown', **shown, 'note': DECK_NOTE}
    if page:
        return {'outcome': 'shown', **shown,
                'note': 'The member sees this interactive page in the chat. Do not paste its content into the answer. '
                        'To change it, edit the package and show it again.'}
    return {'outcome': 'shown', **shown,
            'note': 'The member sees this file in the chat with a preview and a download control. '
                    'Do not paste its content into the answer.'}


class ShownUploads:
    """The content service's uploads in progress: at most one per run, and a
    bound on all of them, held in memory until finish encrypts them."""

    PENDING_LIMIT = 4

    def __init__(self, clock):
        import threading
        self.clock, self.lock, self.pending = clock, threading.Lock(), {}

    def begin(self, run, name, title, size, sha256, path=None, of=None):
        name = display_name(name)
        title = display_title(title, name)
        if path is not None and workspace_path(path) != path:
            raise ProviderDenied('Invalid shown file path.')
        if of is not None and (path is not None or not uuid_text(of)):
            raise ProviderDenied('Invalid shown file deck.')
        if (type(size) is not int or not 1 <= size <= SHOWN_LIMIT or type(sha256) is not str
                or len(sha256) != 64 or any(c not in '0123456789abcdef' for c in sha256)):
            raise ProviderDenied('Invalid shown file.')
        with self.lock:
            now = self.clock()
            for key in [key for key, item in self.pending.items() if now - item['started'] > 300]:
                del self.pending[key]
            if run not in self.pending and len(self.pending) >= self.PENDING_LIMIT:
                return {'refused': 'busy'}
            self.pending[run] = {'name': name, 'title': title, 'size': size, 'sha256': sha256, 'path': path,
                                 'of': of, 'data': bytearray(), 'started': now}
        return {'ready': True}

    def chunk(self, run, offset, data):
        if type(offset) is not int or type(data) is not str or len(data) > (UPLOAD_CHUNK + 2) // 3 * 4:
            raise ProviderDenied('Invalid shown file chunk.')
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise ProviderDenied('Invalid shown file chunk.') from None
        with self.lock:
            item = self.pending.get(run)
            if item is None or offset != len(item['data']) or not raw or len(item['data']) + len(raw) > item['size']:
                self.pending.pop(run, None)
                raise ProviderDenied('Invalid shown file chunk.')
            item['data'] += raw
        return {'received': offset + len(raw)}

    def take(self, run):
        with self.lock:
            item = self.pending.pop(run, None)
        if (item is None or len(item['data']) != item['size']
                or hashlib.sha256(item['data']).hexdigest() != item['sha256']):
            raise ProviderDenied('Shown file does not match its digest.')
        return item['name'], item['title'], bytes(item['data']), item['path'], item['of']


FILE_SHOW = 'file.show'
FILE_SHOW_DECLARATION = {'type': 'function', 'function': {
    'name': FILE_SHOW,
    'description': (
        'Show the member one file from your workspace in the chat, with a preview and a download control. '
        'Use it for a report, chart, spreadsheet, page or image you made, or a file on your computer\'s desktop '
        '(Desktop/ under your home). Images, video, audio, PDF, text, Markdown, CSV, JSON, HTML, Word and Excel '
        'preview; other types download. For a presentation, also show its PDF. Up to 20 MiB and eight files per turn. '
        'An interactive page is a `<name>.page.json` file: {"page": 1, "title": ..., "source": <a React TSX module whose '
        'default export uses only `react` and `page-kit`>, "data": <an object the page reads with usePageData()>}. '
        'Build the page from page-kit components, which follow the member\'s light or dark theme, and set no colours '
        'of your own. When the check fails, the result lists the type errors and the page-kit declarations. '
        'To change a file that you showed, edit it and show the same path again: the member sees a new version beside the chat. '
        'Its content is not returned to you. '
        'Show several files in one step, with one call for each. When the files complete the work, also give answer with '
        'the last or only one: they are shown and your turn ends with that text, with no other step.'),
    'parameters': {'type': 'object', 'properties': {
        'path': {'type': 'string', 'description': 'Workspace file path, relative to your home or absolute under it.'},
        'title': {'type': 'string', 'description': 'Optional short caption for the member.'},
        'answer': {'type': 'string', 'description': (
            'Your final answer to the member, in Markdown. Give it with the last file when the work is done and '
            'checked. Your turn then ends, so omit it when you still have work.')}},
        'required': ['path'], 'additionalProperties': False},
}}

# Haiku made a PDF and two diagrams and answered with their paths
# only (live run, 2026-10-30). Pinned Hermes tells every messaging platform how to
# send a file (agent/prompt_builder.py PLATFORM_HINTS).
FILE_SHOW_GUIDANCE = (
    '\n\n# Showing finished files\n'
    'When you finish a file the member asked for, such as a document, chart, diagram, page or '
    'spreadsheet, call file.show with it and put your final answer in its answer argument: the member '
    'sees the file and that answer, and your turn ends. With several files, make all the file.show calls '
    'in the same step. A workspace path in your answer is not '
    'enough: the member cannot open it from the chat.')

# openpyxl stores no results, and the preview shows only stored ones, so models wrote long code that edits the XML.
FILE_RESULTS_GUIDANCE = (
    ' When you show an Excel file, the computer calculates its formulas and stores the results in the '
    'file. Save formulas with openpyxl and do not write code that stores or adds their results.')


def shown_answer(records):
    """The final answer that the model gave with the files of its last step, or None.

    The step ends the turn only when it did nothing but show files and the member sees each of them.
    In every other case the model runs again and reads the results."""
    if not records or records[-1]['record']['type'] != 'tool_result':
        return None
    step = [item for item in records if item['round'] == records[-1]['round']]
    calls = [item['record'] for item in step if item['record']['type'] == 'tool_call']
    results = {item['record']['tool_call_id']: item['record']['content'] for item in step
               if item['origin'] == 'host-observed' and item['record']['type'] == 'tool_result'}
    answer = None
    for call in calls:
        try:
            shown = call['name'] == FILE_SHOW and json.loads(results[call['id']])['outcome'] == 'shown'
        except (KeyError, TypeError, ValueError):
            shown = False
        if not shown:
            return None
        text = call['arguments'].get('answer')
        answer = text if type(text) is str and text.strip() else answer
    return answer


async def shown_answer_events(text):
    """The events of a model round that the host answers with the text of `shown_answer`: no model call, no tokens."""
    yield {'type': 'response.output_text.delta', 'sequence_number': 0, 'delta': text}
    yield {'type': 'response.completed', 'sequence_number': 1,
           'response': {'usage': {'input_tokens': 0, 'output_tokens': 0}}}


class FileShowToolExecutor:
    """`file.show` (ADR 0145): the guest streams one workspace file through the
    copy frames of ADR 0285; the host checks each chunk and the whole digest,
    then keeps the file as the turn's content through the session's checked
    content calls. The model names a path and an optional title, nothing else."""

    limit = SHOWN_LIMIT
    size_guidance = f"Nothing was shown. Files up to {SHOWN_LIMIT // (1024 * 1024)} MiB can be shown."

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Shown file content unavailable.')
        self.content = content
        self.transfers, self.results = {}, {}

    def _refuse(self, call_id, reason, guidance):
        self.transfers.pop(call_id, None)
        self.results[call_id] = {'outcome': 'refused', 'reason': reason, 'guidance': guidance}
        return {'final': True}

    def step(self, grant, call, stage, payload):
        """Advance one host-observed `file.show` call with bytes from its guest."""
        if type(call) is not dict or call.get('name') != FILE_SHOW or type(call.get('id')) is not str:
            raise ProviderDenied('Tool is not file.show.')
        call_id, arguments = call['id'], call.get('arguments')
        if call_id in self.results:
            raise ProviderDenied('Shown file already completed.')
        if (type(arguments) is not dict or not {'path'} <= set(arguments) <= {'path', 'title', 'answer'}
                or type(arguments['path']) is not str or not arguments['path']
                or type(arguments.get('answer', '')) is not str):
            return self._refuse(call_id, 'invalid-arguments',
                                'Nothing was shown. Pass path, a workspace file, and optionally title and answer.')
        try:
            display_title(arguments.get('title'), 'file')
        except ProviderDenied:
            return self._refuse(call_id, 'invalid-title',
                                f'Nothing was shown. Use a title of at most {TITLE_LIMIT} printable characters.')
        if stage == 'source-error':
            if payload != {'reason': 'source-unavailable'}:
                raise ProviderDenied('Invalid shown file source result.')
            return self._refuse(call_id, 'source-unavailable',
                                'Nothing was shown. Use an existing regular file inside your workspace home.')
        if type(payload) is not dict:
            raise ProviderDenied('Invalid shown file step.')
        if stage == 'begin':
            if call_id in self.transfers or set(payload) != {'transfer', 'size', 'sha256'}:
                raise ProviderDenied('Invalid shown file begin.')
            size, digest = payload['size'], payload['sha256']
            if (type(size) is not int or size < 0 or type(digest) is not str or len(digest) != 64
                    or any(c not in '0123456789abcdef' for c in digest)):
                raise ProviderDenied('Invalid shown file begin.')
            if size > self.limit:
                return self._refuse(call_id, 'too-large', self.size_guidance)
            if size == 0:
                return self._refuse(call_id, 'empty', 'Nothing was shown. The file is empty.')
            self.transfers[call_id] = {'transfer': payload['transfer'], 'size': size, 'sha256': digest,
                                       'data': bytearray(), 'slides': None}
            return {'final': False, 'next_offset': 0}
        state = self.transfers.get(call_id)
        if state is None or payload.get('transfer') != state['transfer']:
            raise ProviderDenied('Shown file transfer unavailable.')
        if stage == 'chunk' and set(payload) == {'transfer', 'offset', 'data', 'sha256'}:
            try:
                data = base64.b64decode(payload['data'], validate=True)
            except (ValueError, TypeError):
                raise ProviderDenied('Invalid shown file chunk.') from None
            if (payload['offset'] != len(state['data']) or not data
                    or len(state['data']) + len(data) > state['size']
                    or hashlib.sha256(data).hexdigest() != payload['sha256']):
                raise ProviderDenied('Invalid shown file chunk.')
            state['data'] += data
            return {'final': False, 'next_offset': len(state['data'])}
        # After a whole deck, the computer may send the PDF it rendered from those bytes.
        if stage == 'slides_begin' and set(payload) == {'transfer', 'size', 'sha256'}:
            size, digest = payload['size'], payload['sha256']
            if (state['slides'] is not None or len(state['data']) != state['size']
                    or not arguments['path'].lower().endswith(('.pptx', '.ppt', '.odp'))
                    or type(size) is not int or not 0 < size <= self.limit or type(digest) is not str
                    or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest)):
                raise ProviderDenied('Invalid shown slides begin.')
            state['slides'] = {'size': size, 'sha256': digest, 'data': bytearray()}
            return {'final': False, 'next_offset': 0}
        if stage == 'slides_chunk' and set(payload) == {'transfer', 'offset', 'data', 'sha256'}:
            slides = state['slides']
            try:
                data = base64.b64decode(payload['data'], validate=True)
            except (ValueError, TypeError):
                raise ProviderDenied('Invalid shown slides chunk.') from None
            if (slides is None or payload['offset'] != len(slides['data']) or not data
                    or len(slides['data']) + len(data) > slides['size']
                    or hashlib.sha256(data).hexdigest() != payload['sha256']):
                raise ProviderDenied('Invalid shown slides chunk.')
            slides['data'] += data
            return {'final': False, 'next_offset': len(slides['data'])}
        if stage == 'finish' and set(payload) == {'transfer'}:
            self.transfers.pop(call_id)
            data = bytes(state['data'])
            if len(data) != state['size'] or hashlib.sha256(data).hexdigest() != state['sha256']:
                raise ProviderDenied('Shown file does not match its digest.')
            slides = None
            if state['slides'] is not None:
                slides = bytes(state['slides']['data'])
                if (len(slides) != state['slides']['size']
                        or hashlib.sha256(slides).hexdigest() != state['slides']['sha256']):
                    raise ProviderDenied('Shown slides do not match their digest.')
            try:
                # vision_analyze's executor keeps the three-argument completion; only a deck has slides.
                self.results[call_id] = (self.complete_file(grant, call, data) if slides is None
                                         else self.complete_file(grant, call, data, slides))
            except ProviderDenied:
                return self._refuse(call_id, 'invalid-name', 'Nothing was shown. The file name is not printable.')
            return {'final': True}
        raise ProviderDenied('Invalid shown file step.')

    def complete_file(self, grant, call, data, slides=None):
        arguments = call['arguments']
        name = arguments['path'].replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]
        return show(self.content, grant, name, arguments.get('title'), data,
                    workspace_path(arguments['path']), slides=slides)

    def execute(self, grant, _request, call):
        result = self.results.pop(call.get('id') if type(call) is dict else None, None)
        if result is None:
            raise ProviderDenied('Shown file has not completed.')
        return json.dumps(result, sort_keys=True, separators=(',', ':'))


def file_show_host_tools(executor):
    if not isinstance(executor, FileShowToolExecutor):
        raise ProviderDenied('Shown file executor unavailable.')
    return {FILE_SHOW: {'declaration': FILE_SHOW_DECLARATION, 'execute': executor.execute,
                        'action_class': 'connector', 'execution': 'guest-called', 'programmatic_read': False}}
