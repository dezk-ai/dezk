"""ADR 0185 owner-bound workspace file broker; ADR 0228 gives its changes, not its reads, to the audit sink.

ADR 0188 adds manage operations, ADR 0202 adds personal skills, and
An internal change adds the workspace notes of the workspace_notes tool."""
import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import re
import secrets
from time import monotonic

from guest.workspace_files import (CHUNK_LIMIT, ENTRY_LIMIT, ERRORS, FILE_LIMIT, FRAME_LIMIT, ITEM_LIMIT,
                                   MEDIA_LIMIT, NOTE_BOT, RENDER_SECONDS, NOTE_LIMIT, SCAN_LIMIT, SKILL_COUNT_LIMIT, SKILL_HEAD_LIMIT, SKILL_LIST_LIMIT, SKILL_NAME,
                                   SKILL_TEXT_LIMIT, TRASH_LIST_LIMIT, VERSION, FileError, decode, encode, integer,
                                   path_checked, token)
from .firecracker import Owner, ProviderDenied
from .skill_frontmatter import SPEC_NAME, SkillFormatError, checked_skill_md, description_of, frontmatter
from .workspace_file_contract import FileTarget


# The closed failure classes of a Files or skills call (an internal issue of 2026-10-21).
# The edge logs one and answers it to the page. A class names no path, name,
# identifier, or reply text. Telling them apart is an application guard, not a boundary.
# The closed classes of a refused Files start; the chat host sets the host ones.
START_REASONS = frozenset({'no-host', 'start-sign-in', 'start-not-held', 'start-busy', 'start-not-stopped',
                           'start-refused', 'start-state', 'start-error'})
FAILURE_REASONS = START_REASONS | frozenset({
    'sign-in', 'not-current', 'feature-missing', 'not-live', 'generation-changed', 'invalid-request',
    'audit-unavailable', 'audit-timeout', 'computer-unreachable', 'guest-closed', 'guest-timeout',
    'guest-reply', 'not-confirmed', *('guest-' + code for code in ERRORS)})


def tagged(exc, reason):
    """Attach one closed failure class to an exception, and return it."""
    exc.reason = reason if reason in FAILURE_REASONS else 'not-confirmed'
    return exc


def failure_reason(exc, started=False):
    """The closed class of a failure: its tag, else a guest reply or a request failure."""
    reason = getattr(exc, 'reason', None)
    if type(reason) is str and reason in FAILURE_REASONS:
        return reason
    return 'guest-reply' if started else 'invalid-request'


class GuestFileRefused(FileError):
    """A closed guest error reply, distinct from an invalid or missing reply."""
    def __init__(self, code):
        super().__init__(code)
        self.reason = 'guest-' + self.code


class FileChangeRefused(ProviderDenied):
    """ADR 0188: the guest refused a change before its effect, and the audit sink got the outcome failed."""
    def __init__(self, code):
        self.code = code
        super().__init__('Workspace file change refused.')


# ADR 0188: the closed manage operations and their exact request fields.
MANAGE = {'mkdir': {'path'}, 'move': {'path', 'destination'}, 'trash': {'path'}, 'trash_list': set(),
          'restore': {'id'}, 'purge': {'id'}, 'empty': set()}
REFUSALS = frozenset({'exists', 'not-found', 'changed', 'limit', 'invalid-request'})
# ADR 0202: the personal skills operations, their guest operations, and their exact request fields.
SKILLS = {'list': ('skills_list', set()), 'read': ('skill_read', {'name'}),
          'save': ('skill_save', {'name', 'text', 'digest', 'source'}), 'delete': ('skill_delete', {'name', 'digest'})}
SKILL_REFUSALS = REFUSALS | {'too-large'}
SKILL_STATES = frozenset({'ok', 'too-large', 'invalid'})
SKILL_DESCRIPTION_LIMIT = 200
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')
# Tab, line feed, and carriage return are the only control characters in skill text.
_SKILL_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


class SkillTextRefused(ProviderDenied):
    """ADR 0202: the host refused the skill text before any audit or guest call; nothing changed."""
    def __init__(self, message):
        self.code, self.message = 'invalid-skill', message
        super().__init__(message)


def skill_digest(value):
    if type(value) is not str or value and not _DIGEST.match(value):
        raise FileError('invalid-request')
    return value


def checked_skill_text(name, text):
    """The UTF-8 bytes of a SKILL.md the panel or /learn may save, or SkillTextRefused with a plain message."""
    if type(name) is not str or not SPEC_NAME.match(name):
        raise SkillTextRefused('Use a name of 1 to 64 lowercase letters, digits, and single hyphens.')
    if type(text) is not str or not text.strip():
        raise SkillTextRefused('Write the skill text first.')
    try:
        data = text.encode('utf-8')
    except UnicodeError:
        raise SkillTextRefused('The skill text has characters that cannot be saved.') from None
    if len(data) > SKILL_TEXT_LIMIT:
        raise SkillTextRefused('SKILL.md is larger than 64 KiB. Make it shorter.')
    if _SKILL_CONTROL.search(text):
        raise SkillTextRefused('The skill text has control characters. Remove them.')
    try:
        values = frontmatter(text)
        if values is None or not isinstance(values.get('name'), str) or 'description' not in values:
            raise SkillFormatError(f'Start SKILL.md with front matter that has name: {name} and a description.')
        checked_skill_md(text, name=name)
    except SkillFormatError as exc:
        raise SkillTextRefused(str(exc)) from None
    return data


def _head_description(head, name, state):
    """(description, state) from the first bytes of SKILL.md; a cut front matter is closed for reading only."""
    text = head.decode('utf-8', 'ignore').replace('\r\n', '\n')
    lines = text.split('\n')
    complete = not lines or lines[0].strip() != '---' or any(line.strip() == '---' for line in lines[1:])
    if state == 'ok' and complete:
        try:
            checked_skill_md(text, name=name)
        except SkillFormatError:
            state = 'invalid'
    if not complete:
        text = '\n'.join(lines[:-1]) + '\n---\n'
    return ' '.join(description_of(text).split())[:SKILL_DESCRIPTION_LIMIT], state


def skill_result(operation, result, values):
    """Validate an untrusted guest skills reply exactly, and shape the host result, or raise."""
    shapes = {'list': {'skills', 'count', 'limit'}, 'read': {'name', 'data', 'digest', 'size'},
              'save': {'name', 'digest'}, 'delete': {'removed'}}
    if set(result) != shapes[operation]:
        raise FileError('unavailable')
    if operation == 'delete':
        if result['removed'] is not True:
            raise FileError('unavailable')
        return {'removed': True}
    if operation == 'save':
        if result['name'] != values['name'] or result['digest'] != values['digest_after']:
            raise FileError('unavailable')
        return {'name': result['name'], 'digest': result['digest']}
    if operation == 'read':
        if (result['name'] != values['name'] or type(result['data']) is not str
                or len(result['data']) > 4 * ((SKILL_TEXT_LIMIT + 2) // 3) or not _bounded(result['size'], 0, 2**53)):
            raise FileError('unavailable')
        data = base64.b64decode(result['data'], validate=True)
        if len(data) > SKILL_TEXT_LIMIT or hashlib.sha256(data).hexdigest() != result['digest']:
            raise FileError('unavailable')
        text = data.decode('utf-8')
        description = ' '.join(description_of(text).split())[:SKILL_DESCRIPTION_LIMIT]
        return {'name': result['name'], 'description': description, 'text': text, 'digest': result['digest'],
                'size': result['size']}
    if (type(result['skills']) is not list or len(result['skills']) > SKILL_LIST_LIMIT
            or not _bounded(result['count'], len(result['skills']), SCAN_LIMIT)
            or result['limit'] != SKILL_COUNT_LIMIT or type(result['limit']) is not int):
        raise FileError('unavailable')
    skills, previous = [], ''
    for entry in result['skills']:
        if (type(entry) is not dict or set(entry) != {'name', 'size', 'digest', 'state', 'head'}
                or type(entry['name']) is not str or not SKILL_NAME.match(entry['name']) or entry['name'] <= previous
                or not _bounded(entry['size'], 0, 2**53) or type(entry['state']) is not str
                or entry['state'] not in SKILL_STATES or type(entry['head']) is not str
                or len(entry['head']) > 4 * ((SKILL_HEAD_LIMIT + 2) // 3)):
            raise FileError('unavailable')
        skill_digest(entry['digest'])
        head = base64.b64decode(entry['head'], validate=True)
        if len(head) > SKILL_HEAD_LIMIT:
            raise FileError('unavailable')
        previous = entry['name']
        description, state = _head_description(head, entry['name'], entry['state'])
        skills.append({'name': entry['name'], 'description': description, 'size': entry['size'],
                       'digest': entry['digest'], 'state': state})
    return {'skills': skills, 'count': result['count'], 'limit': result['limit']}


# ADR 0024 and ADR 0202 amendments of 2026-10-22: the member's own reads and
# writes of the workspace notes, through the Files authority. The operations, their guest
# operations, and their exact request fields.
NOTES = {'read': ('notes_read', {'scope', 'bot'}), 'append': ('notes_append', {'scope', 'bot', 'text', 'date'}),
         'save': ('notes_save', {'scope', 'bot', 'text', 'version'})}
NOTE_REFUSALS = frozenset({'too-large', 'changed', 'invalid-request'})
# One /remember entry, after its spaces are joined; the dated entry fits the guest's entry bound.
NOTE_ENTRY_CHARACTERS = 1000
# Best effort only: text that looks like a credential is not saved by /remember.
# This is an application guard on one path; a bot or a terminal can still write the file.
_SECRET_LIKE = (
    re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'),
    re.compile(r'(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{20,}'
               r'|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})'),
    re.compile(r'\b(?:password|passwd|passcode|pin code|api[ _-]?key|secret|access token|token)\b'
               r'(?:\s*[:=]\s*\S+|\s+is\s+\S*[0-9!@#$%^&*]\S*)', re.IGNORECASE),
    re.compile(r'(?=[A-Za-z0-9+/_=-]*[A-Z])(?=[A-Za-z0-9+/_=-]*[a-z])(?=[A-Za-z0-9+/_=-]*[0-9])[A-Za-z0-9+/_=-]{40,}'),
)
_NOTE_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


class NoteTextRefused(ProviderDenied):
    """The host refused the note text before any audit or guest call; nothing changed."""
    def __init__(self, message):
        self.code, self.message = 'invalid-note', message
        super().__init__(message)


def looks_secret(text):
    """Whether text looks like a password, key or token. Best effort, never a guarantee."""
    return any(pattern.search(text) for pattern in _SECRET_LIKE)


def note_entry(text, day, *, today=None):
    """The one dated line that /remember adds, or NoteTextRefused with a plain message."""
    if type(text) is not str or type(day) is not str:
        raise NoteTextRefused('Type what to remember after /remember.')
    if _NOTE_CONTROL.search(text):
        raise NoteTextRefused('The note has characters that cannot be saved. Remove them.')
    joined = ' '.join(text.split())
    # An internal issue, 2026-10-23: "/remember that I like X" saves "I like X"; the rest stays as typed.
    joined = re.sub(r'^that ', '', joined, count=1, flags=re.IGNORECASE)
    if not joined:
        raise NoteTextRefused('Type what to remember after /remember.')
    if len(joined) > NOTE_ENTRY_CHARACTERS:
        raise NoteTextRefused('Keep one note to 1,000 characters or fewer.')
    if looks_secret(joined):
        raise NoteTextRefused('This looks like a password, key or token. Notes are not a safe place for secrets, '
                              'so it was not saved.')
    try:
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
            raise ValueError
        given = date.fromisoformat(day)
    except ValueError:
        raise NoteTextRefused('The date of this note is not valid. Reload the page and try again.') from None
    # The page's own date, so the entry has the member's day; it may differ by one from UTC.
    now = today or datetime.now(timezone.utc).date()
    if abs(given - now) > timedelta(days=1):
        raise NoteTextRefused('The date of this note is not valid. Check the clock of your device, then try again.')
    return f'- {day}: {joined}\n'


def checked_note_text(text):
    """The whole note that the member saves from the notes view, or NoteTextRefused."""
    if type(text) is not str:
        raise NoteTextRefused('The notes could not be saved. Reload the page and try again.')
    try:
        size = len(text.encode('utf-8'))
    except UnicodeError:
        raise NoteTextRefused('The notes have characters that cannot be saved.') from None
    if size > NOTE_LIMIT:
        raise NoteTextRefused('The notes can be at most 16 KiB. Make them shorter.')
    if _NOTE_CONTROL.search(text):
        raise NoteTextRefused('The notes have control characters. Remove them.')
    return text


def note_version(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def note_result(operation, result, values):
    """Validate an untrusted guest notes reply exactly, and shape the host result, or raise."""
    if set(result) != ({'exists', 'version', 'text', 'size'} if operation == 'read' else {'version', 'size'}):
        raise FileError('unavailable')
    base = {'scope': values['scope'], 'limit': NOTE_LIMIT}
    if operation == 'read':
        text, exists = result['text'], result['exists']
        if (type(exists) is not bool or type(text) is not str or len(text) > NOTE_LIMIT
                or not _bounded(result['size'], 0, NOTE_LIMIT) or len(text.encode('utf-8')) != result['size']
                or result['version'] != (note_version(text) if exists else 'absent') or not exists and text):
            raise FileError('unavailable')
        return {**base, 'exists': exists, 'version': result['version'], 'text': text, 'size': result['size']}
    if type(result['version']) is not str or not _bounded(result['size'], 0, NOTE_LIMIT):
        raise FileError('unavailable')
    if operation == 'save':
        expected = note_version(values['text']) if values['text'] else 'absent'
        if result['version'] != expected or result['size'] != len(values['text'].encode('utf-8')):
            raise FileError('unavailable')
    elif not _DIGEST.match(result['version']) or result['size'] < len(values['entry'].encode('utf-8')):
        raise FileError('unavailable')
    return {**base, 'version': result['version'], 'size': result['size']}


def _bounded(value, low, high):
    return type(value) is int and low <= value <= high


def manage_result(operation, result):
    """Validate an untrusted guest reply exactly, or raise."""
    shapes = {'mkdir': set(), 'move': set(), 'trash': {'id', 'items'}, 'trash_list': {'entries', 'more'},
              'restore': {'path'}, 'purge': {'removed', 'remaining'}, 'empty': {'removed', 'remaining'}}
    if set(result) != shapes[operation]:
        raise FileError('unavailable')
    if operation == 'trash':
        token(result['id'])
        if not _bounded(result['items'], 0, ITEM_LIMIT):
            raise FileError('unavailable')
    elif operation == 'restore':
        path_checked(result['path'])
    elif operation == 'purge':
        if (result['removed'], result['remaining']) not in ((1, 0), (0, 1)) or type(result['removed']) is not int \
                or type(result['remaining']) is not int:
            raise FileError('unavailable')
    elif operation == 'empty':
        if not _bounded(result['removed'], 0, SCAN_LIMIT) or not _bounded(result['remaining'], 0, SCAN_LIMIT):
            raise FileError('unavailable')
    elif operation == 'trash_list':
        if (type(result['more']) is not bool or type(result['entries']) is not list
                or len(result['entries']) > TRASH_LIST_LIMIT):
            raise FileError('unavailable')
        seen = set()
        for entry in result['entries']:
            if (type(entry) is not dict or set(entry) != {'id', 'path', 'kind', 'items', 'size', 'trashed_ns'}
                    or type(entry['kind']) is not str or entry['kind'] not in ('file', 'directory')
                    or not _bounded(entry['items'], 0, ITEM_LIMIT) or not _bounded(entry['size'], 0, 2**63 - 1)
                    or not _bounded(entry['trashed_ns'], 0, 2**63 - 1) or token(entry['id']) in seen):
                raise FileError('unavailable')
            path_checked(entry['path'])
            seen.add(entry['id'])
    return result


STREAM_HEAD = 8192
STREAM_RANGE = 4 * 1024 * 1024  # The most bytes one media request returns.


def _stream_opened(opened):
    if (set(opened) != {'handle', 'size', 'stamp'} or type(opened['stamp']) is not str
            or not re.fullmatch('[0-9a-f]{32}', opened['stamp'])):
        raise FileError('unavailable')
    return integer(opened['size'], 0, MEDIA_LIMIT), opened['stamp'], token(opened['handle'])


def _ranges(call, handle, start, length):
    """`length` bytes from `start` of an open stream, in guest-sized reads."""
    if not 0 <= length <= STREAM_RANGE:
        raise FileError('invalid-request')
    result = bytearray()
    while len(result) < length:
        limit = min(CHUNK_LIMIT, length - len(result))
        offset = start + len(result)
        chunk = call('range', handle=handle, offset=offset, limit=limit)
        if (set(chunk) != {'offset', 'data'} or chunk['offset'] != offset or type(chunk['data']) is not str
                or len(chunk['data']) > 4 * ((limit + 2) // 3)):
            raise FileError('unavailable')
        block = base64.b64decode(chunk['data'], validate=True)
        if len(block) != limit:
            raise FileError('unavailable')
        result.extend(block)
    return bytes(result)


# The whole reply must arrive inside this time (a render: RENDER_SECONDS more). A timeout per
# recv let a guest that sent one byte every few seconds hold a shared edge slot for days.
REPLY_SECONDS = 5


class SocketFileChannel:
    """A connected, trusted host-selected socket; the peer is an untrusted guest."""
    def __init__(self, connection):
        self.connection = connection
        connection.settimeout(REPLY_SECONDS)
        self.pending = bytearray()

    def close(self):
        self.connection.close()

    def _line(self, deadline):
        """One reply line of at most FRAME_LIMIT + 1 bytes, read before `deadline`."""
        data = self.pending
        while b'\n' not in data and len(data) <= FRAME_LIMIT:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError('guest reply deadline')
            self.connection.settimeout(remaining)
            block = self.connection.recv(65536)
            if not block:
                break
            data.extend(block)
        end = data.find(b'\n')
        size = min(FRAME_LIMIT + 1, len(data) if end < 0 else end + 1)
        line = bytes(data[:size])
        del data[:size]
        return line

    def call(self, operation, **values):
        identifier = secrets.token_hex(16)
        request = encode({'v': VERSION, 'id': identifier, 'op': operation, **values})
        try:
            self.connection.sendall(request)
            # The guest answers a deck rendering only when LibreOffice ends.
            raw = self._line(monotonic() + (RENDER_SECONDS if operation == 'render' else 0) + REPLY_SECONDS)
        except TimeoutError as exc:
            tagged(exc, 'guest-timeout')
            raise
        except OSError as exc:
            tagged(exc, 'guest-closed')
            raise
        if not raw:
            # The guest service closes a connection it has no slot for, with no reply.
            raise tagged(FileError('unavailable'), 'guest-closed')
        try:
            response = decode(raw)
        except FileError as exc:
            tagged(exc, 'guest-reply')
            raise
        if (set(response) not in ({'v', 'id', 'result'}, {'v', 'id', 'error'})
                or type(response['v']) is not int or response['v'] != VERSION
                or response['id'] != identifier):
            raise tagged(FileError('unavailable'), 'guest-reply')
        if 'error' in response:
            if type(response['error']) is not str or response['error'] not in ERRORS:
                raise tagged(FileError('unavailable'), 'guest-reply')
            raise GuestFileRefused(response['error'])
        if type(response['result']) is not dict:
            raise tagged(FileError('unavailable'), 'guest-reply')
        return response['result']


def file_record(fields):
    """The audit record of one workspace file effect from its outcome ``fields``: the ``effect``, the owner's
    ``tenant``, ``member`` and ``workspace``, and the effect's own values (a path only as its digest, never a
    name or a text). The tree decides, not the environment: an open tree's sink (NullAudit) takes the
    fields and records nothing; a commercial tree composes its record from them with its named part, and refuses
    when it is missing."""
    from .edition import COMMERCIAL, open_tree
    from .extensions import provided
    if open_tree():
        return dict(fields)
    return provided('workspace_file_records', {'DEZK_EDITION': COMMERCIAL}).workspace_file_record(fields)


def _digest(path):
    return hashlib.sha256(path.encode()).hexdigest()


class WorkspaceFiles:
    """Explicit trusted owner, current authority, a required audit sink, bounded results."""
    def __init__(self, owner, authority, audit, connect, *, generation=None):
        self.owner, self.authority, self.audit, self.connect = owner, authority, audit, connect
        self.generation = generation

    def _current(self, expected=None):
        if not isinstance(self.owner, Owner):
            raise tagged(FileError('unavailable'), 'not-current')
        self.owner.fields()  # Reject malformed trusted-adapter identities too.
        try:
            target = self.authority.current(self.owner)
        except Exception as exc:
            tagged(exc, getattr(exc, 'reason', 'not-current'))
            raise
        if (not isinstance(target, FileTarget) or target.owner != self.owner
                or type(target.generation) is not int or target.generation < 1
                or type(target.endpoint) is not str or not target.endpoint):
            raise tagged(FileError('unavailable'), 'not-current')
        if ((self.generation is not None and (type(self.generation) is not int
                or self.generation < 1 or self.generation != target.generation))
                or (expected is not None and target != expected)):
            raise tagged(FileError('unavailable'), 'generation-changed')
        return target

    def _fields(self, effect, **values):
        """The outcome fields of one effect of this owner; :func:`file_record` makes its record."""
        return file_record({'effect': effect, 'tenant': str(self.owner.tenant), 'member': str(self.owner.subject),
                            'workspace': str(self.owner.workspace), **values})

    def _reserve(self, record):
        """Reserve with the audit sink; a refusal or a timeout of the audit sink is its own class."""
        try:
            reservation = self.audit.reserve(record)
        except Exception as exc:
            cause = exc.__cause__ if exc.__cause__ is not None else exc
            slow = isinstance(cause, TimeoutError) or getattr(cause, 'rpc_error_class', None) == 'TimeoutError'
            tagged(exc, 'audit-timeout' if slow else 'audit-unavailable')
            raise
        if type(reservation) is not str or not reservation:
            raise tagged(FileError('unavailable'), 'audit-unavailable')
        return reservation

    def _deliver(self, path, version):
        """ADR 0295 rule 1: the audit sink gets one read outcome before a file's bytes reach the owner's browser. It
        names the workspace, a digest of the path and the file version, never the name or the content. A refused or
        unreachable audit sink refuses the delivery."""
        if self.audit is None:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'audit-unavailable')
        try:
            self.audit.read(self._fields('files.deliver', path=_digest(path), version=version))
        except Exception as exc:
            cause = exc.__cause__ if exc.__cause__ is not None else exc
            slow = isinstance(cause, TimeoutError) or getattr(cause, 'rpc_error_class', None) == 'TimeoutError'
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'audit-timeout' if slow else 'audit-unavailable') from None

    def _connect(self, target):
        try:
            return self.connect(target)
        except Exception as exc:
            tagged(exc, 'computer-unreachable')
            raise

    def _run(self, action, path, operation, *, with_generation=False, checked=True):
        """One guest read of the owner's own computer for the current generation. ADR 0228
        rule 1: a read of the caller's own data gives nothing to the audit sink; ADR 0295: the
        read, render and stream start that send a file's bytes give one outcome with `_deliver`.
        `checked=False` is only for a range of a stream whose opening `stream_begin`
        checked the authority."""
        channel, started = None, False
        try:
            path_checked(path, root=action == 'list')
            target = self._current()
            self._current(target)
            channel = self._connect(target)

            def call(op, **values):
                nonlocal started
                # A stream range checks the authority before it connects and after
                # its last read; the guest checks the file's stamp on every read between.
                if checked:
                    self._current(target)
                started = True
                result = channel.call(op, **values)
                if checked:
                    self._current(target)
                return result

            result = operation(call)
            channel.close()
            channel = None
            self._current(target)
            return {'generation': target.generation, **result} if with_generation else result
        except Exception as exc:
            raise tagged(ProviderDenied('Workspace files unavailable.'), failure_reason(exc, started)) from None
        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass

    def listing(self, path='', limit=ENTRY_LIMIT):
        def operation(call):
            integer(limit, 1, ENTRY_LIMIT)
            result = call('list', path=path, limit=limit)
            if (set(result) != {'entries', 'truncated'} or type(result['truncated']) is not bool
                    or type(result['entries']) is not list or len(result['entries']) > limit):
                raise FileError('unavailable')
            previous = None
            for entry in result['entries']:
                if type(entry) is not dict or set(entry) != {'name', 'kind', 'size', 'modified_ns'}:
                    raise FileError('unavailable')
                name = path_checked(entry['name'])
                if '/' in name or (previous is not None and name <= previous):
                    raise FileError('unavailable')
                previous = name
                if (type(entry['kind']) is not str
                        or entry['kind'] not in ('file', 'directory', 'symlink', 'other')
                        or type(entry['size']) is not int or not 0 <= entry['size'] <= 2**63 - 1
                        or (entry['kind'] != 'file' and entry['size'] != 0)
                        or type(entry['modified_ns']) is not int or not -2**63 <= entry['modified_ns'] < 2**63):
                    raise FileError('unavailable')
            return result
        return self._run('list', path, operation)

    def page(self, path='', *, after='', revision=None):
        def operation(call):
            result = call('page', path=path, limit=ENTRY_LIMIT, after=after, revision=revision)
            if (set(result) != {'entries', 'next', 'revision'}
                    or type(result['entries']) is not list or len(result['entries']) > ENTRY_LIMIT
                    or type(result['revision']) is not str or len(result['revision']) != 64
                    or any(c not in '0123456789abcdef' for c in result['revision'])
                    or (revision is not None and result['revision'] != revision)):
                raise FileError('unavailable')
            previous = after
            for entry in result['entries']:
                if type(entry) is not dict or set(entry) != {'name', 'kind', 'size', 'modified_ns'}:
                    raise FileError('unavailable')
                name = path_checked(entry['name'])
                if ('/' in name or name <= previous or type(entry['kind']) is not str
                        or entry['kind'] not in ('file', 'directory', 'symlink', 'other')
                        or type(entry['size']) is not int or not 0 <= entry['size'] <= 2**63 - 1
                        or (entry['kind'] != 'file' and entry['size'] != 0)
                        or type(entry['modified_ns']) is not int or not -2**63 <= entry['modified_ns'] < 2**63):
                    raise FileError('unavailable')
                previous = name
            if result['next'] is not None and (len(result['entries']) != ENTRY_LIMIT
                                               or result['next'] != previous):
                raise FileError('unavailable')
            return result
        return self._run('list', path, operation, with_generation=True)

    def observe(self, path):
        """Check one snapshot digest without transferring its file chunks."""
        if self.generation is None:
            raise tagged(ProviderDenied('Workspace files unavailable.'), 'invalid-request')
        def operation(call):
            opened = call('open', path=path)
            if set(opened) != {'handle', 'size', 'sha256'}:
                raise FileError('unavailable')
            handle = token(opened['handle'])
            size = integer(opened['size'], 0, FILE_LIMIT)
            digest = opened['sha256']
            if (type(digest) is not str or len(digest) != 64
                    or any(c not in '0123456789abcdef' for c in digest)):
                raise FileError('unavailable')
            closed = call('close', handle=handle)
            if closed != {'closed': True} or type(closed.get('closed')) is not bool:
                raise FileError('unavailable')
            return {'size': size, 'sha256': digest}
        return self._run('observe', path, operation, with_generation=True)

    def stream_begin(self, path):
        """Open a media file once for streaming, checked as one read. Returns
        its generation, size, stamp and first bytes, from which the host types it."""
        def operation(call):
            size, stamp, handle = _stream_opened(call('stream_open', path=path))
            return {'size': size, 'stamp': stamp, 'head': _ranges(call, handle, 0, min(STREAM_HEAD, size))}
        opened = self._run('stream', path, operation, with_generation=True)
        # ADR 0295: the stream's opening is its delivery; its ranges add no record.
        self._deliver(path, opened['stamp'])
        return opened

    def stream_range(self, path, stamp, start, length):
        """`length` bytes from `start` of a stream that `stream_begin` admitted.
        The authority is checked before it connects and after its last read; the generation
        and the file's stamp must still match."""
        def operation(call):
            size, current, handle = _stream_opened(call('stream_open', path=path))
            if current != stamp or not 0 <= start <= start + length <= size:
                raise FileError('changed')
            return _ranges(call, handle, start, length)
        return self._run('stream', path, operation, checked=False)

    @staticmethod
    def _fetch(call, opened):
        """The bytes of one read handle, checked against its size and digest, then closed."""
        if set(opened) != {'handle', 'size', 'sha256'}:
            raise FileError('unavailable')
        handle, size, digest = token(opened['handle']), integer(opened['size'], 0, FILE_LIMIT), opened['sha256']
        if (type(digest) is not str or len(digest) != 64
                or any(c not in '0123456789abcdef' for c in digest)):
            raise FileError('unavailable')
        result = bytearray()
        while len(result) < size:
            limit = min(CHUNK_LIMIT, size - len(result))
            chunk = call('chunk', handle=handle, offset=len(result), limit=limit)
            if (set(chunk) != {'offset', 'data'} or type(chunk['offset']) is not int
                    or chunk['offset'] != len(result) or type(chunk['data']) is not str
                    or len(chunk['data']) > 4 * ((limit + 2) // 3)):
                raise FileError('unavailable')
            block = base64.b64decode(chunk['data'], validate=True)
            if len(block) != limit:
                raise FileError('unavailable')
            result.extend(block)
        if hashlib.sha256(result).hexdigest() != digest:
            raise FileError('unavailable')
        closed = call('close', handle=handle)
        if closed != {'closed': True} or type(closed.get('closed')) is not bool:
            raise FileError('unavailable')
        return bytes(result)

    def read(self, path):
        data = self._run('read', path, lambda call: self._fetch(call, call('open', path=path)))
        self._deliver(path, hashlib.sha256(data).hexdigest())
        return data

    def render(self, path):
        """A deck's PDF rendering, made by LibreOffice in the computer."""
        data = self._run('render', path, lambda call: self._fetch(call, call('render', path=path)))
        self._deliver(path, hashlib.sha256(data).hexdigest())
        return data

    def manage(self, operation, **values):
        """ADR 0188: one change, whose outcome goes to the audit sink, or a trash read, for the bound owner and
        generation.

        A known guest refusal raises `FileChangeRefused`. Any other failure can
        conceal a completed write; callers must not retry automatically."""
        channel, record, reservation = None, None, None
        outcome, finalized, refused = 'refused', False, None
        write = operation != 'trash_list'
        try:
            if operation not in MANAGE or set(values) != MANAGE[operation] or self.generation is None:
                raise FileError('invalid-request')
            for key in ('path', 'destination'):
                if key in values:
                    path_checked(values[key])
            if 'id' in values:
                token(values['id'])
            if operation == 'move' and (values['destination'] == values['path']
                                        or values['destination'].startswith(values['path'] + '/')):
                raise FileError('invalid-request')
            target = self._current()
            # ADR 0228 rule 1: the owner's list of their own trash writes no record.
            if write:
                if self.audit is None:
                    raise tagged(FileError('unavailable'), 'audit-unavailable')
                record = self._fields(f'files.{operation}', generation=target.generation, **{
                    key: _digest(values[key]) if key in ('path', 'destination') else values[key] for key in values})
                reservation = self._reserve(record)
            self._current(target)
            channel = self._connect(target)
            self._current(target)
            outcome = 'unknown' if write else 'failed'
            try:
                # The envelope owns `id`, so the guest names a trash entry `entry`.
                result = channel.call(operation, **{('entry' if key == 'id' else key): value
                                                    for key, value in values.items()})
            except GuestFileRefused as exc:
                # Unavailable can follow an effect whose reply was lost.
                if exc.code in REFUSALS:
                    outcome, refused = 'failed', exc.code
                raise
            result = manage_result(operation, result)
            outcome = 'succeeded'
            channel.close()
            channel = None
            if write:
                acknowledged = self.audit.outcome(record, reservation, outcome)
                finalized = True
                if acknowledged is not True:
                    raise tagged(FileError('unavailable'), 'audit-unavailable')
            self._current(target)
            return {'generation': target.generation, **result}
        except Exception as exc:
            acknowledged = False
            if reservation and not finalized:
                try:
                    acknowledged = self.audit.outcome(record, reservation, outcome) is True
                except Exception:
                    pass  # The sink did not take the outcome.
            if refused is not None and (acknowledged or not write):
                raise FileChangeRefused(refused) from None
            raise tagged(ProviderDenied('Workspace file change not confirmed. Refresh before trying again.'),
                         failure_reason(exc, outcome != 'refused')) from None
        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass

    def skills(self, operation, **values):
        """ADR 0202: one personal skills operation in the fixed skills root; its outcome goes to the audit sink.

        A host refusal of the text raises `SkillTextRefused` before anything goes to the audit sink.
        A known guest refusal raises `FileChangeRefused`. Any other failure of a save
        or a delete can conceal a completed write; callers must not retry automatically."""
        channel, record, reservation = None, None, None
        outcome, finalized, refused, started = 'refused', False, None, False
        write = operation in ('save', 'delete')
        if operation not in SKILLS or set(values) != SKILLS[operation][1]:
            raise tagged(ProviderDenied('Workspace skills unavailable.'), 'invalid-request')
        guest = {}
        try:
            if 'name' in values and (type(values['name']) is not str or not SKILL_NAME.match(values['name'])):
                raise FileError('invalid-request')
            if 'digest' in values:
                skill_digest(values['digest'])
            if operation == 'save':
                if values['source'] not in ('panel', 'learn') or type(values['source']) is not str:
                    raise FileError('invalid-request')
                data = checked_skill_text(values['name'], values['text'])
                values = {**values, 'digest_after': hashlib.sha256(data).hexdigest()}
                guest = {'name': values['name'], 'data': base64.b64encode(data).decode('ascii'),
                         'digest': values['digest']}
            else:
                guest = {key: values[key] for key in SKILLS[operation][1]}
        except SkillTextRefused:
            raise
        except Exception:
            raise tagged(ProviderDenied('Workspace skills unavailable.'), 'invalid-request') from None
        try:
            if self.generation is not None:
                raise FileError('invalid-request')
            target = self._current()
            # ADR 0228 rule 1: a list or read of the owner's own skills writes no record.
            if write:
                if self.audit is None:
                    raise tagged(FileError('unavailable'), 'audit-unavailable')
                record = self._fields(f'skills.{operation}', generation=target.generation, name=values['name'],
                                      **({'digest': values['digest_after'], 'source': values['source']}
                                         if operation == 'save' else {'digest': values['digest']}))
                reservation = self._reserve(record)
            self._current(target)
            channel = self._connect(target)
            self._current(target)
            started, outcome = True, 'unknown' if write else 'failed'
            try:
                result = channel.call(SKILLS[operation][0], **guest)
            except GuestFileRefused as exc:
                # Unavailable can follow an effect whose reply was lost.
                if exc.code in SKILL_REFUSALS:
                    outcome, refused = 'refused', exc.code
                raise
            result = skill_result(operation, result, values)
            outcome = 'succeeded'
            channel.close()
            channel = None
            if write:
                acknowledged = self.audit.outcome(record, reservation, outcome)
                finalized = True
                if acknowledged is not True:
                    raise tagged(FileError('unavailable'), 'audit-unavailable')
            self._current(target)
            return result
        except Exception as exc:
            acknowledged = False
            if reservation and not finalized:
                try:
                    acknowledged = self.audit.outcome(record, reservation, outcome) is True
                except Exception:
                    pass  # The sink did not take the outcome.
            if refused is not None and (acknowledged or not write):
                raise FileChangeRefused(refused) from None
            raise tagged(ProviderDenied('Workspace skills change not confirmed. Refresh before trying again.'
                                        if write and started else 'Workspace skills unavailable.'),
                         failure_reason(exc, started)) from None
        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass

    def notes(self, operation, **values):
        """One read or write of the shared note, a bot's own note, or the profile; a write gives its outcome
        to the audit sink.

        The bot folder name addresses only this owner's computer; it is not an identity
        and grants nothing. A host text refusal raises `NoteTextRefused` before anything
        goes to the audit sink. A known guest refusal raises `FileChangeRefused`. Any other failure of a
        write can conceal a completed write; callers must not retry automatically."""
        channel, record, reservation = None, None, None
        outcome, finalized, refused, started = 'refused', False, None, False
        write = operation != 'read'
        if operation not in NOTES or set(values) != NOTES[operation][1]:
            raise tagged(ProviderDenied('Workspace notes unavailable.'), 'invalid-request')
        try:
            scope, bot = values['scope'], values['bot']
            # `profile` is the user profile, USER.md, which every bot reads.
            # /remember adds only to notes, so the profile takes no append.
            if (type(scope) is not str or scope not in ('shared', 'bot', 'profile') or type(bot) is not str
                    or (scope == 'bot') == (bot == '') or scope == 'bot' and not NOTE_BOT.fullmatch(bot)
                    or scope == 'profile' and operation == 'append'):
                raise FileError('invalid-request')
            if operation == 'save' and (type(values['version']) is not str or values['version'] != 'absent'
                                        and not _DIGEST.match(values['version'])):
                raise FileError('invalid-request')
        except Exception:
            raise tagged(ProviderDenied('Workspace notes unavailable.'), 'invalid-request') from None
        if operation == 'append':
            values = {**values, 'entry': note_entry(values['text'], values['date'])}
            guest = {'scope': scope, 'bot': bot, 'text': values['entry']}
        elif operation == 'save':
            guest = {'scope': scope, 'bot': bot, 'text': checked_note_text(values['text']),
                     'version': values['version']}
        else:
            guest = {'scope': scope, 'bot': bot}
        try:
            if self.generation is not None:
                raise FileError('invalid-request')
            target = self._current()
            # ADR 0228 rule 1: a read of the owner's own note writes no record.
            if write:
                if self.audit is None:
                    raise tagged(FileError('unavailable'), 'audit-unavailable')
                # The record names the note, never its text.
                record = self._fields(f'notes.{operation}', generation=target.generation, scope=scope, bot=bot)
                reservation = self._reserve(record)
            self._current(target)
            channel = self._connect(target)
            self._current(target)
            started, outcome = True, 'unknown' if write else 'failed'
            try:
                result = channel.call(NOTES[operation][0], **guest)
            except GuestFileRefused as exc:
                # Unavailable can follow an effect whose reply was lost.
                if exc.code in NOTE_REFUSALS:
                    outcome, refused = 'refused', exc.code
                raise
            result = note_result(operation, result, values)
            outcome = 'succeeded'
            channel.close()
            channel = None
            if write:
                acknowledged = self.audit.outcome(record, reservation, outcome)
                finalized = True
                if acknowledged is not True:
                    raise tagged(FileError('unavailable'), 'audit-unavailable')
            self._current(target)
            return result
        except Exception as exc:
            acknowledged = False
            if reservation and not finalized:
                try:
                    acknowledged = self.audit.outcome(record, reservation, outcome) is True
                except Exception:
                    pass  # The sink did not take the outcome.
            if refused is not None and (acknowledged or not write):
                raise FileChangeRefused(refused) from None
            raise tagged(ProviderDenied('Workspace notes change not confirmed. Refresh before trying again.'
                                        if write and started else 'Workspace notes unavailable.'),
                         failure_reason(exc, started)) from None
        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass

    def upload(self, path, data):
        """Create only; an unavailable reply can conceal a completed write."""
        from guest.workspace_files import UPLOAD_LIMIT
        channel, record, reservation = None, None, None
        deadline = monotonic() + 60
        outcome, finalized, started = 'refused', False, False
        try:
            path_checked(path)
            if type(data) not in (bytes, bytearray) or len(data) > UPLOAD_LIMIT or self.generation is None:
                raise FileError('invalid-request')
            target = self._current()
            digest = hashlib.sha256(data).hexdigest()
            if self.audit is None:
                raise tagged(FileError('unavailable'), 'audit-unavailable')
            record = self._fields('files.upload', generation=target.generation, path=_digest(path),
                                  size=len(data), sha256=digest)
            reservation = self._reserve(record)
            self._current(target)
            channel = self._connect(target)

            def stage(operation, **values):
                nonlocal started, outcome
                if monotonic() >= deadline:
                    raise FileError('unavailable')
                self._current(target)
                started, outcome = True, 'failed'
                result = channel.call(operation, **values)
                self._current(target)
                return result

            opened = stage('upload_open', path=path, size=len(data), sha256=digest)
            if set(opened) != {'handle'}:
                raise FileError('unavailable')
            handle = token(opened['handle'])
            for offset in range(0, len(data), CHUNK_LIMIT):
                block = memoryview(data)[offset:offset + CHUNK_LIMIT]
                result = stage('upload_chunk', handle=handle, offset=offset,
                               data=base64.b64encode(block).decode('ascii'))
                if (set(result) != {'offset'} or type(result['offset']) is not int
                        or result['offset'] != offset + len(block)):
                    raise FileError('unavailable')
            self._current(target)
            if monotonic() >= deadline:
                raise FileError('unavailable')
            outcome = 'unknown'
            try:
                result = channel.call('upload_commit', handle=handle)
            except GuestFileRefused as exc:
                # Unavailable may follow a publication whose acknowledgement was lost.
                outcome = 'unknown' if exc.code == 'unavailable' else 'failed'
                raise
            if (set(result) != {'size', 'sha256'} or type(result['size']) is not int
                    or result['size'] != len(data) or result['sha256'] != digest):
                raise FileError('unavailable')
            outcome = 'succeeded'
            self._current(target)
            channel.close()
            channel = None
            acknowledged = self.audit.outcome(record, reservation, outcome)
            finalized = True
            if acknowledged is not True:
                raise tagged(FileError('unavailable'), 'audit-unavailable')
            self._current(target)
            return {'generation': target.generation, 'size': len(data), 'sha256': digest}
        except Exception as exc:
            if reservation and not finalized:
                try:
                    self.audit.outcome(record, reservation, outcome if started else 'refused')
                except Exception:
                    pass
            raise tagged(ProviderDenied('Workspace upload not confirmed. Refresh before trying again.'),
                         failure_reason(exc, started)) from None
        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass
