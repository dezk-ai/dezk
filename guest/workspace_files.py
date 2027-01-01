#!/usr/bin/env python3
"""ADR 0185 fixed-root, file guest helper. The guest is untrusted.

ADR 0188 adds new folders, moves, and a trash in the hidden `.trash` folder.
ADR 0202 adds personal skills in a second fixed root, the Hermes skills folder.
An internal change adds the workspace notes in a third fixed root, the Hermes memories folder.
An internal change streams a large media file in place, by range, for the Files viewer's player.
An internal change also renders a deck to PDF with LibreOffice, for the Files viewer's slide preview,
and stores the missing results of the formulas of an Excel file that the agent shows.
Bots share this uid and can change the same files; nothing here isolates them."""
import base64
import ctypes
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import posixpath
import re
import secrets
import socket
import signal
import stat
import subprocess
import tempfile
import threading
import time
from xml.etree import ElementTree
from xml.sax.saxutils import escape
import zipfile

VERSION = 1
PORT = 5261
FRAME_LIMIT = 128 * 1024
FILE_LIMIT = 20 * 1024 * 1024
UPLOAD_LIMIT = 64 * 1024 * 1024
CHUNK_LIMIT = 64 * 1024
ENTRY_LIMIT = 128
SCAN_LIMIT = 4096
HANDLE_SECONDS = 60
# ADR 0188 bounds.
ITEM_LIMIT = 20000
DEPTH_LIMIT = 64
MANAGE_SECONDS = 4
TRASH = '.trash'
TRASH_LIST_LIMIT = 64
META_LIMIT = 4096
MANAGE_OPERATIONS = frozenset({'mkdir', 'move', 'trash', 'trash_list', 'restore', 'purge', 'empty'})
# ADR 0202 personal skills: the second fixed root and its bounds.
SKILL_OPERATIONS = frozenset({'skills_list', 'skill_read', 'skill_save', 'skill_delete'})
SKILL_COUNT_LIMIT = 32
SKILL_LIST_LIMIT = 48
SKILL_LIMIT = 256 * 1024
SKILL_TEXT_LIMIT = 64 * 1024
SKILL_HEAD_LIMIT = 1536
SKILL_ITEM_LIMIT = 4096
SKILL_DEPTH_LIMIT = 16
SKILL_SIZE_SECONDS = 2
# An Agent Skills name for a new skill; Hermes reads a wider set of folder names.
SKILL_NEW_NAME = re.compile(r'[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}\Z')
SKILL_NAME = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}\Z')
# ADR 0024 amendment 2026-10-22: the workspace notes in the third fixed root.
# ADR 0230 slice 7: Hermes's memory tool writes this bot's note and the profile under
# the lock file beside each one (``MEMORY.md.lock``, ``USER.md.lock``). An edit here takes that
# lock too, after the folder lock that earlier images' workspace_notes tool took, so neither
# writer drops what the other saved.
NOTE_OPERATIONS = frozenset({'notes_read', 'notes_append', 'notes_save'})
NOTE_LIMIT = 16 * 1024
NOTE_ENTRY_LIMIT = 4 * 1024
NOTE_NAME = 'MEMORY.md'
# The user profile beside the shared note, in the same folder and under the
# same lock. A note is entries separated by lines that hold only the separator, and /remember
# adds one entry only while the note stays within the always-loaded budget, in characters.
PROFILE_NAME = 'USER.md'
NOTE_SEPARATOR = '\u00a7'
NOTES_BUDGET = 2200
NOTE_LOCK = '.MEMORY.md.lock'
NOTE_LOCK_SECONDS = 2
NOTE_BOT = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
ERRORS = frozenset({'unavailable', 'not-found', 'changed', 'too-large', 'limit', 'invalid-request', 'exists'})
# A video or audio file streams in place, without a snapshot, up to this size. Every
# range read checks that the file is still the one opened; a changed file ends the stream.
MEDIA_EXTENSIONS = frozenset({'mp4', 'm4v', 'mov', 'webm', 'ogv', 'ogg', 'oga', 'opus', 'mp3', 'm4a', 'aac',
                              'wav', 'flac', 'weba'})
MEDIA_LIMIT = 2 * 1024 * 1024 * 1024
# A deck renders to PDF in this computer, one at a time. LibreOffice runs with a new
# private profile that disables macros, and inherits this unit's limits: no IP sockets, a private /tmp.
DECK_EXTENSIONS = frozenset({'pptx', 'ppt', 'odp'})
RENDER_SECONDS = 60
# A viewer shows the result that an Excel file stores with each formula; openpyxl stores none. LibreOffice
# calculates a copy, and only the missing results go into the file, so all its other parts stay as they are.
RESULT_SECONDS = 20
RESULT_XML_LIMIT = 200 * 1024 * 1024
_CELL = re.compile(rb'<c((?:\s+[\w:]+="[^"]*")*)\s*>(.*?)</c>', re.DOTALL)
_FORMULA = re.compile(rb'<f(?:\s[^>]*)?/>|<f(?:\s[^>]*)?>.*?</f>', re.DOTALL)
_VALUE = re.compile(rb'<v(?:\s[^>]*)?/>|<v(?:\s[^>]*)?>(.*?)</v>', re.DOTALL)
_ATTRIBUTE = re.compile(rb'\s+([\w:]+)="([^"]*)"')
# LibreOffice gives #NAME? for a function that it does not have; Excel can have it, so that result is not stored.
_RESULT_ERRORS = frozenset({'#DIV/0!', '#N/A', '#NULL!', '#NUM!', '#REF!', '#VALUE!'})
_SHEET = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
_RELATION = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
RENDER_CACHE = 8
SOFFICE = '/usr/bin/soffice'
_NO_MACROS = '''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
'''
_render_lock = threading.Lock()


class FileError(Exception):
    def __init__(self, code):
        self.code = code if code in ERRORS else 'unavailable'
        super().__init__(self.code)


def path_checked(value, *, root=False):
    if type(value) is not str:
        raise FileError('invalid-request')
    try:
        encoded = value.encode('utf-8')
    except UnicodeError:
        raise FileError('invalid-request') from None
    if root and value == '':
        return value
    if (not value or len(encoded) > 1024 or '\\' in value
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or any(not p or p.startswith('.') or len(p.encode('utf-8')) > 255 for p in value.split('/'))):
        raise FileError('invalid-request')
    return value


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise FileError('invalid-request')
    return value


def token(value):
    if type(value) is not str or len(value) != 32 or any(c not in '0123456789abcdef' for c in value):
        raise FileError('invalid-request')
    return value


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise FileError('invalid-request')
        result[key] = value
    return result


def decode(raw):
    try:
        if len(raw) > FRAME_LIMIT or not raw.endswith(b'\n'):
            raise FileError('invalid-request')
        value = json.loads(raw, object_pairs_hook=_pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(FileError('invalid-request')))
        if type(value) is not dict:
            raise FileError('invalid-request')
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise FileError('invalid-request') from None


def encode(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode() + b'\n'
    if len(raw) > FRAME_LIMIT:
        raise FileError('limit')
    return raw


class _OpenHow(ctypes.Structure):
    _fields_ = [('flags', ctypes.c_uint64), ('mode', ctypes.c_uint64), ('resolve', ctypes.c_uint64)]


def open_beneath(root, path, *, directory=False):
    """Linux openat2: beneath root, no links, magic links, or mount crossings."""
    path_checked(path, root=directory)
    return _openat2(root, path, directory=directory)


def _openat2(root, path, *, directory=False):
    if platform.machine() not in ('x86_64', 'aarch64'):
        raise FileError('unavailable')
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | (os.O_DIRECTORY if directory else 0)
    how = _OpenHow(flags, 0, 0x01 | 0x02 | 0x04 | 0x08)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    fd = libc.syscall(ctypes.c_long(437), ctypes.c_int(root),
                      ctypes.c_char_p((path or '.').encode()), ctypes.byref(how), ctypes.sizeof(how))
    if fd < 0:
        reason = ctypes.get_errno()
        raise FileError('unavailable' if reason in (errno.ENOSYS, errno.EPERM) else 'not-found')
    return fd


_RENAME_ERRORS = {errno.EEXIST: 'exists', errno.ENOTEMPTY: 'exists', errno.ENOENT: 'not-found',
                  errno.EXDEV: 'invalid-request', errno.EINVAL: 'invalid-request', errno.ENOTDIR: 'invalid-request',
                  errno.EISDIR: 'invalid-request', errno.ENOSPC: 'limit', errno.EDQUOT: 'limit'}


def rename_noreplace(old_dir, old, new_dir, new):
    """renameat2 with RENAME_NOREPLACE: never replaces any existing name. Names are single components."""
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.renameat2(ctypes.c_int(old_dir), ctypes.c_char_p(old.encode()), ctypes.c_int(new_dir),
                            ctypes.c_char_p(new.encode()), ctypes.c_uint(1))
    if result != 0:
        raise FileError(_RENAME_ERRORS.get(ctypes.get_errno(), 'unavailable'))


class _Deadline(Exception):
    pass


def _stamp(info):
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _media_stamp(info):
    """A short name for one version of a file: its inode, size and change times."""
    return hashlib.sha256(f'{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}'
                          .encode()).hexdigest()[:32]


def convert(source, work, form='pdf', seconds=RENDER_SECONDS):
    """One office file to `form` in `work`; the process group ends with the call."""
    profile = os.path.join(work, 'profile')
    os.makedirs(os.path.join(profile, 'user'))
    with open(os.path.join(profile, 'user', 'registrymodifications.xcu'), 'w') as settings:
        settings.write(_NO_MACROS)
    out = os.path.join(work, 'out')
    os.mkdir(out)
    process = subprocess.Popen(
        [SOFFICE, f'-env:UserInstallation=file://{profile}', '--headless', '--invisible', '--norestore',
         '--nologo', '--nodefault', '--nolockcheck', '--convert-to', form, '--outdir', out, source],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=work,
        env={'HOME': work, 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, start_new_session=True)
    try:
        process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        raise FileError('limit') from None
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
    made = os.path.join(out, Path(source).stem + '.' + form)
    if not os.path.isfile(made):
        raise FileError('unavailable')
    return made


def _sheet_parts(book):
    """{sheet name: its part} of an open Excel package."""
    targets = {item.get('Id'): item.get('Target', '')
               for item in ElementTree.fromstring(book.read('xl/_rels/workbook.xml.rels'))}
    return {item.get('name'): posixpath.normpath(posixpath.join('/xl', targets[item.get(_RELATION)])).lstrip('/')
            for item in ElementTree.fromstring(book.read('xl/workbook.xml')).iter(_SHEET + 'sheet')
            if item.get(_RELATION) in targets}


def _without_result(cell):
    """The attributes of a formula cell that stores no result, or None. Text can be stored as empty."""
    attributes, body = dict(_ATTRIBUTE.findall(cell[1])), cell[2]
    value = _VALUE.search(body)
    return (attributes if _FORMULA.search(body) and not (value and value[1]) and attributes.get(b't') != b'str'
            and b'r' in attributes else None)


def _calculated(book, part):
    """{cell: (type, result)} of the formulas of one sheet that LibreOffice saved."""
    found = {}
    with book.open(part) as sheet:
        for _, item in ElementTree.iterparse(sheet):
            if item.tag == _SHEET + 'c' and item.find(_SHEET + 'f') is not None:
                kind, value = item.get('t', 'n'), item.findtext(_SHEET + 'v')
                if (kind == 'str' or value and (kind in ('n', 'b') or kind == 'e' and value in _RESULT_ERRORS)):
                    found[item.get('r')] = kind, value or ''
            if item.tag == _SHEET + 'row':
                item.clear()
    return found


def _with_result(cell, results):
    """One cell of a sheet, with its result when it is a formula that stored none."""
    attributes = _without_result(cell)
    result = None if attributes is None else results.get(attributes[b'r'].decode())
    if result is None:
        return cell[0]
    kept = b''.join(b' %s="%s"' % pair for pair in _ATTRIBUTE.findall(cell[1]) if pair[0] != b't')
    kind = b'' if result[0] == 'n' else b' t="%s"' % result[0].encode()
    value = b'<v>' + escape(result[1], {'\r': '&#13;'}).encode() + b'</v>'
    body = _FORMULA.sub(lambda formula: formula[0] + value, _VALUE.sub(b'', cell[2]), count=1)
    return b'<c' + kept + kind + b'>' + body + b'</c>'


def store_results(data):
    """The Excel file with the results of its formulas that stored none, or None when it needs no change."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as book:
            if sum(item.file_size for item in book.infolist()) > RESULT_XML_LIMIT:
                raise FileError('too-large')
            sheets = {name: (part, book.read(part)) for name, part in _sheet_parts(book).items()
                      if part.startswith('xl/worksheets/')}
            sheets = {name: (part, text) for name, (part, text) in sheets.items()
                      if any(_without_result(cell) is not None for cell in _CELL.finditer(text))}
            if not sheets:
                return None
            with tempfile.TemporaryDirectory() as work:
                source = os.path.join(work, 'book.xlsx')
                with open(source, 'wb') as copy:
                    copy.write(data)
                changed = {}
                with zipfile.ZipFile(convert(source, work, 'xlsx', RESULT_SECONDS)) as done:
                    parts = _sheet_parts(done)
                    for name, (part, text) in sheets.items():
                        results = _calculated(done, parts[name]) if name in parts else {}
                        filled = _CELL.sub(lambda cell, results=results: _with_result(cell, results), text)
                        if filled != text:
                            changed[part] = filled
            if not changed:
                return None
            made = io.BytesIO()
            with zipfile.ZipFile(made, 'w') as target:
                for item in book.infolist():
                    target.writestr(item, changed[item.filename] if item.filename in changed else book.read(item))
            return made.getvalue()
    except FileError:
        raise
    except Exception:
        # A damaged package fails in many ways (zipfile, zlib, lzma, XML). None of them may end the local service.
        raise FileError('unavailable') from None


class Files:
    def __init__(self, root, *, skills_root=None, notes_root=None, clock=time.monotonic):
        self.root = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        self.skills_root, self.notes_root = skills_root, notes_root
        self.clock, self.pending, self.staged, self.stream = clock, None, None, None

    def close_read(self):
        if self.pending:
            self.pending['file'].close()
            self.pending = None

    def close_upload(self):
        if self.staged:
            self.staged['file'].close()
            os.close(self.staged['parent'])
            self.staged = None

    def close(self):
        self.close_upload()
        self.close_read()
        self.close_stream()
        os.close(self.root)

    def close_stream(self):
        if self.stream:
            os.close(self.stream['fd'])
            self.stream = None

    def stream_open(self, path):
        """One media file opened in place for range reads; its stamp names
        this exact version, so a later request can refuse a file that changed."""
        if self.pending or self.staged or self.stream:
            raise FileError('limit')
        path_checked(path)
        name = path.rsplit('/', 1)[-1]
        if '.' not in name or name.rsplit('.', 1)[-1].lower() not in MEDIA_EXTENSIONS:
            raise FileError('invalid-request')
        fd = open_beneath(self.root, path)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise FileError('not-found')
            if info.st_size > MEDIA_LIMIT:
                raise FileError('too-large')
        except BaseException:
            os.close(fd)
            raise
        handle = secrets.token_hex(16)
        self.stream = {'handle': handle, 'fd': fd, 'stamp': _media_stamp(info), 'size': info.st_size}
        return {'handle': handle, 'size': info.st_size, 'stamp': self.stream['stamp']}

    def range_read(self, handle, offset, limit):
        token(handle)
        if not self.stream or self.stream['handle'] != handle:
            raise FileError('not-found')
        item = self.stream
        offset, limit = integer(offset, 0, item['size']), integer(limit, 1, CHUNK_LIMIT)
        if offset + limit > item['size']:
            raise FileError('invalid-request')
        block = os.pread(item['fd'], limit, offset)
        if len(block) != limit or _media_stamp(os.fstat(item['fd'])) != item['stamp']:
            self.close_stream()
            raise FileError('changed')
        return {'offset': offset, 'data': base64.b64encode(block).decode('ascii')}

    def _whole(self, path, expected=None):
        """The bytes of one file; with `expected`, only the bytes that have that sha256."""
        with os.fdopen(open_beneath(self.root, path), 'rb') as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise FileError('not-found')
            if before.st_size > FILE_LIMIT:
                raise FileError('too-large')
            data = source.read(FILE_LIMIT + 1)
            if len(data) != before.st_size or _stamp(before) != _stamp(os.fstat(source.fileno())):
                raise FileError('changed')
        if expected is not None and hashlib.sha256(data).hexdigest() != expected:
            raise FileError('changed')
        return data

    def results(self, path, sha256):
        """The Excel file whose bytes have that sha256, with the results that its formulas did not store, as a
        read handle. A size of 0 and no handle say that it needs no change."""
        if self.pending or self.staged:
            raise FileError('limit')
        path_checked(path)
        if not path.lower().endswith('.xlsx'):
            raise FileError('invalid-request')
        data = self._whole(path, sha256)
        if not _render_lock.acquire(timeout=RESULT_SECONDS):
            raise FileError('limit')
        try:
            filled = store_results(data)
        finally:
            _render_lock.release()
        if filled is None:
            return {'handle': None, 'size': 0, 'sha256': None}
        if len(filled) > FILE_LIMIT:
            raise FileError('too-large')
        return self._opened(io.BytesIO(filled), len(filled), hashlib.sha256(filled).hexdigest())

    def _opened(self, file, size, digest):
        handle = secrets.token_hex(16)
        self.pending = {'handle': handle, 'file': file, 'offset': 0, 'expires': self.clock() + HANDLE_SECONDS}
        return {'handle': handle, 'size': size, 'sha256': digest}

    def render(self, path, expected=None):
        """A deck's PDF rendering as a read handle, kept for its exact bytes.
        With `expected`, only the deck whose bytes have that sha256 renders; another is 'changed'."""
        if self.pending or self.staged:
            raise FileError('limit')
        path_checked(path)
        name = path.rsplit('/', 1)[-1]
        extension = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        if extension not in DECK_EXTENSIONS:
            raise FileError('invalid-request')
        data = self._whole(path, expected)
        cache = os.path.join(tempfile.gettempdir(), 'deck-renders')
        os.makedirs(cache, mode=0o700, exist_ok=True)
        cached = os.path.join(cache, hashlib.sha256(data).hexdigest() + '.pdf')
        if os.path.exists(cached):
            os.utime(cached)
        else:
            if not _render_lock.acquire(blocking=False):
                raise FileError('limit')
            try:
                with tempfile.TemporaryDirectory() as work:
                    deck = os.path.join(work, 'deck.' + extension)
                    with open(deck, 'wb') as copy:
                        copy.write(data)
                    pdf = convert(deck, work)
                    if os.path.getsize(pdf) > FILE_LIMIT:
                        raise FileError('too-large')
                    os.replace(pdf, cached)
                kept = sorted(os.scandir(cache), key=lambda entry: entry.stat().st_mtime_ns, reverse=True)
                for entry in kept[RENDER_CACHE:]:
                    os.unlink(entry.path)
            finally:
                _render_lock.release()
        rendering = open(cached, 'rb')
        digest, count = hashlib.sha256(), 0
        while block := rendering.read(CHUNK_LIMIT):
            digest.update(block)
            count += len(block)
        if count > FILE_LIMIT:
            rendering.close()
            raise FileError('too-large')
        rendering.seek(0)
        return self._opened(rendering, count, digest.hexdigest())

    def listing(self, path, limit, *, after='', revision=None):
        path_checked(path, root=True)
        integer(limit, 1, ENTRY_LIMIT)
        if after:
            path_checked(after)
            if '/' in after:
                raise FileError('invalid-request')
        elif type(after) is not str:
            raise FileError('invalid-request')
        if revision is not None and (type(revision) is not str or len(revision) != 64
                                    or any(c not in '0123456789abcdef' for c in revision)):
            raise FileError('invalid-request')
        if bool(after) != (revision is not None):
            raise FileError('invalid-request')
        fd = open_beneath(self.root, path, directory=True)
        entries = []
        try:
            before = os.fstat(fd)
            with os.scandir(fd) as listing:
                for scanned, entry in enumerate(listing, 1):
                    if scanned > SCAN_LIMIT:
                        raise FileError('limit')
                    if entry.name.startswith('.'):
                        continue
                    path_checked(entry.name)
                    info = entry.stat(follow_symlinks=False)
                    kind = ('file' if stat.S_ISREG(info.st_mode) else 'directory' if stat.S_ISDIR(info.st_mode)
                            else 'symlink' if stat.S_ISLNK(info.st_mode) else 'other')
                    entries.append({'name': entry.name, 'kind': kind,
                                    'size': info.st_size if kind == 'file' else 0,
                                    'modified_ns': info.st_mtime_ns})
            if _stamp(before) != _stamp(os.fstat(fd)):
                raise FileError('changed')
            current = hashlib.sha256(repr((before.st_dev, before.st_ino, _stamp(before))).encode()).hexdigest()
            if revision is not None and revision != current:
                raise FileError('changed')
            entries.sort(key=lambda item: item['name'])
            entries = [item for item in entries if item['name'] > after]
            selected = entries[:limit]
            return {'entries': selected, 'next': selected[-1]['name'] if len(entries) > limit else None,
                    'revision': current}
        finally:
            os.close(fd)

    def open_read(self, path):
        if self.pending or self.staged:
            raise FileError('limit')
        path_checked(path)
        fd = open_beneath(self.root, path)
        try:
            snapshot = tempfile.TemporaryFile()
        except BaseException:
            os.close(fd)
            raise
        try:
            with os.fdopen(fd, 'rb') as source:
                before = os.fstat(source.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise FileError('not-found')
                if before.st_size > FILE_LIMIT:
                    raise FileError('too-large')
                digest, count = hashlib.sha256(), 0
                while block := source.read(CHUNK_LIMIT):
                    count += len(block)
                    if count > FILE_LIMIT:
                        raise FileError('too-large')
                    snapshot.write(block)
                    digest.update(block)
                if count != before.st_size or _stamp(before) != _stamp(os.fstat(source.fileno())):
                    raise FileError('changed')
            snapshot.seek(0)
            handle = secrets.token_hex(16)
            self.pending = {'handle': handle, 'file': snapshot, 'offset': 0,
                            'expires': self.clock() + HANDLE_SECONDS}
            return {'handle': handle, 'size': count, 'sha256': digest.hexdigest()}
        except BaseException:
            snapshot.close()
            raise

    def open_upload(self, path, size, sha256):
        if self.pending or self.staged:
            raise FileError('limit')
        path_checked(path)
        integer(size, 0, UPLOAD_LIMIT)
        if (type(sha256) is not str or len(sha256) != 64
                or any(c not in '0123456789abcdef' for c in sha256)):
            raise FileError('invalid-request')
        parent_path, _, name = path.rpartition('/')
        parent = open_beneath(self.root, parent_path, directory=True)
        try:
            # No named stage or partial destination exists, even after a crash.
            fd = os.open('.', os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=parent)
            try:
                stream = os.fdopen(fd, 'w+b')
            except BaseException:
                os.close(fd)
                raise
        except BaseException:
            os.close(parent)
            raise
        handle = secrets.token_hex(16)
        self.staged = {'handle': handle, 'file': stream, 'parent': parent, 'parent_path': parent_path,
                       'name': name, 'size': size, 'sha256': sha256, 'digest': hashlib.sha256(),
                       'offset': 0, 'expires': self.clock() + HANDLE_SECONDS}
        return {'handle': handle}

    def upload(self, operation, values):
        token(values['handle'])
        if self.staged and self.staged['expires'] <= self.clock():
            self.close_upload()
        item = self.staged
        if not item or item['handle'] != values['handle']:
            raise FileError('not-found')
        if operation == 'upload_chunk':
            offset = integer(values['offset'], 0, UPLOAD_LIMIT)
            data = values['data']
            if (offset != item['offset'] or type(data) is not str or not data
                    or len(data) > 4 * ((CHUNK_LIMIT + 2) // 3)):
                raise FileError('invalid-request')
            try:
                block = base64.b64decode(data, validate=True)
            except ValueError:
                raise FileError('invalid-request') from None
            if not block or len(block) > CHUNK_LIMIT or offset + len(block) > item['size']:
                raise FileError('invalid-request')
            item['file'].write(block)
            item['digest'].update(block)
            item['offset'] += len(block)
            return {'offset': item['offset']}
        if item['offset'] != item['size'] or item['digest'].hexdigest() != item['sha256']:
            raise FileError('changed')
        item['file'].flush()
        os.fsync(item['file'].fileno())
        current = open_beneath(self.root, item['parent_path'], directory=True)
        try:
            before, now = os.fstat(item['parent']), os.fstat(current)
            if (before.st_dev, before.st_ino) != (now.st_dev, now.st_ino):
                raise FileError('changed')
            # linkat follows this fixed proc descriptor, never a client path.
            # It atomically refuses every existing destination; there is no unlink or replace.
            os.link('/proc/self/fd/' + str(item['file'].fileno()), item['name'],
                    dst_dir_fd=current, follow_symlinks=True)
        finally:
            os.close(current)
        result = {'size': item['size'], 'sha256': item['sha256']}
        self.close_upload()
        return result

    # ADR 0188: new folders, moves, and the trash. Every name change refuses an existing name.
    def _parent(self, path):
        path_checked(path)
        parent_path, _, name = path.rpartition('/')
        return open_beneath(self.root, parent_path, directory=True), name

    def _source(self, parent, name):
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            raise FileError('not-found') from None
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise FileError('invalid-request')
        if info.st_dev != os.fstat(parent).st_dev:
            raise FileError('invalid-request')
        return info

    def mkdir(self, path):
        parent, name = self._parent(path)
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            raise FileError('exists') from None
        finally:
            os.close(parent)
        return {}

    def move(self, path, destination):
        path_checked(path)
        path_checked(destination)
        if destination == path or destination.startswith(path + '/'):
            raise FileError('invalid-request')
        source, name = self._parent(path)
        try:
            target, new = self._parent(destination)
            try:
                self._source(source, name)
                rename_noreplace(source, name, target, new)
            finally:
                os.close(target)
        finally:
            os.close(source)
        return {}

    def _deadline(self):
        return self.clock() + MANAGE_SECONDS

    def _count(self, directory, deadline, depth=1):
        """Files and folders inside an open folder, within the ADR 0188 bounds, or `limit`."""
        if depth > DEPTH_LIMIT:
            raise FileError('limit')
        count, device = 0, os.fstat(directory).st_dev
        with os.scandir(directory) as listing:
            for entry in listing:
                count += 1
                if count > ITEM_LIMIT or self.clock() >= deadline:
                    raise FileError('limit')
                if entry.is_dir(follow_symlinks=False):
                    if entry.stat(follow_symlinks=False).st_dev != device:
                        raise FileError('invalid-request')
                    child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                    dir_fd=directory)
                    try:
                        count += self._count(child, deadline, depth + 1)
                    finally:
                        os.close(child)
                    if count > ITEM_LIMIT:
                        raise FileError('limit')
        return count

    def _trash(self, *, create):
        """The service's own hidden trash folder: a real folder of this uid beneath the root."""
        for attempt in (0, 1):
            try:
                fd = _openat2(self.root, TRASH, directory=True)
            except FileError as exc:
                if exc.code != 'not-found' or not create or attempt:
                    raise
                try:
                    os.mkdir(TRASH, 0o700, dir_fd=self.root)
                except FileExistsError:
                    pass
                continue
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                os.close(fd)
                raise FileError('unavailable')
            return fd
        raise FileError('unavailable')

    def trash(self, path):
        parent, name = self._parent(path)
        trash = entry = None
        try:
            info = self._source(parent, name)
            items, size = 0, info.st_size if stat.S_ISREG(info.st_mode) else 0
            if stat.S_ISDIR(info.st_mode):
                folder = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
                try:
                    items = self._count(folder, self._deadline())
                finally:
                    os.close(folder)
            trash = self._trash(create=True)
            identifier = secrets.token_hex(16)
            os.mkdir(identifier, 0o700, dir_fd=trash)
            entry = os.open(identifier, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=trash)
            meta = {'v': 1, 'path': path, 'kind': 'directory' if stat.S_ISDIR(info.st_mode) else 'file',
                    'items': items, 'size': size, 'trashed_ns': time.time_ns()}
            try:
                fd = os.open('meta.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=entry)
                with os.fdopen(fd, 'wb') as output:
                    output.write(json.dumps(meta, ensure_ascii=False, separators=(',', ':')).encode())
                    output.flush()
                    os.fsync(output.fileno())
                os.fsync(entry)
                rename_noreplace(parent, name, entry, 'item')
            except BaseException:
                for undo in (lambda: os.unlink('meta.json', dir_fd=entry), lambda: os.rmdir(identifier, dir_fd=trash)):
                    try:
                        undo()
                    except OSError:
                        pass
                raise
            return {'id': identifier, 'items': items}
        finally:
            for fd in (entry, trash, parent):
                if fd is not None:
                    os.close(fd)

    def _meta(self, trash, identifier):
        """One trash entry, validated again: the trash is untrusted guest state."""
        token(identifier)
        try:
            entry = os.open(identifier, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=trash)
        except OSError:
            raise FileError('not-found') from None
        try:
            try:
                fd = os.open('meta.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=entry)
            except OSError:
                raise FileError('not-found') from None
            with os.fdopen(fd, 'rb') as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise FileError('not-found')
                raw = source.read(META_LIMIT + 1)
            try:
                meta = decode(raw + b'\n') if len(raw) <= META_LIMIT else None
            except FileError:
                meta = None
            if (type(meta) is not dict or set(meta) != {'v', 'path', 'kind', 'items', 'size', 'trashed_ns'}
                    or type(meta['v']) is not int or meta['v'] != 1 or meta['kind'] not in ('file', 'directory')
                    or type(meta['items']) is not int or not 0 <= meta['items'] <= ITEM_LIMIT
                    or type(meta['size']) is not int or not 0 <= meta['size'] < 2**63
                    or type(meta['trashed_ns']) is not int or not 0 <= meta['trashed_ns'] < 2**63):
                raise FileError('not-found')
            path_checked(meta['path'])
            try:
                os.stat('item', dir_fd=entry, follow_symlinks=False)
            except OSError:
                raise FileError('not-found') from None
            return entry, meta
        except BaseException:
            os.close(entry)
            raise

    def _names(self, trash):
        names, more = [], False
        with os.scandir(trash) as listing:
            for scanned, item in enumerate(listing, 1):
                if scanned > SCAN_LIMIT:
                    more = True
                    break
                if len(item.name) == 32 and all(c in '0123456789abcdef' for c in item.name):
                    names.append(item.name)
        return names, more

    def trash_list(self):
        try:
            trash = self._trash(create=False)
        except FileError as exc:
            if exc.code == 'not-found':
                return {'entries': [], 'more': False}
            raise
        try:
            names, more = self._names(trash)
            entries = []
            for name in names:
                try:
                    entry, meta = self._meta(trash, name)
                except FileError:
                    continue
                os.close(entry)
                entries.append({'id': name, 'path': meta['path'], 'kind': meta['kind'], 'items': meta['items'],
                                'size': meta['size'], 'trashed_ns': meta['trashed_ns']})
            entries.sort(key=lambda item: (-item['trashed_ns'], item['id']))
            return {'entries': entries[:TRASH_LIST_LIMIT], 'more': more or len(entries) > TRASH_LIST_LIMIT}
        finally:
            os.close(trash)

    def restore(self, entry):
        id = entry
        trash = self._trash(create=False)
        try:
            entry, meta = self._meta(trash, id)
            try:
                parent, name = self._parent(meta['path'])
                try:
                    rename_noreplace(entry, 'item', parent, name)
                finally:
                    os.close(parent)
                for cleanup in (lambda: os.unlink('meta.json', dir_fd=entry), lambda: os.rmdir(id, dir_fd=trash)):
                    try:
                        cleanup()
                    except OSError:
                        pass  # An entry without its item is no longer listed.
            finally:
                os.close(entry)
            return {'path': meta['path']}
        finally:
            os.close(trash)

    def _remove(self, directory, name, deadline, device, depth=0):
        """Remove one name for ever: no link is followed and no mount is crossed."""
        if self.clock() >= deadline or depth > 4 * DEPTH_LIMIT:
            raise _Deadline()
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(name, dir_fd=directory)
            return
        if info.st_dev != device:
            raise FileError('invalid-request')
        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
        try:
            while True:
                with os.scandir(child) as listing:
                    names = [item.name for _, item in zip(range(256), listing, strict=False)]
                if not names:
                    break
                for each in names:
                    self._remove(child, each, deadline, device, depth + 1)
        finally:
            os.close(child)
        os.rmdir(name, dir_fd=directory)

    def _purge(self, trash, identifier, deadline):
        """Remove the item first, so a partly removed entry stays listed with its metadata."""
        token(identifier)
        device = os.fstat(trash).st_dev
        try:
            entry = os.open(identifier, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=trash)
        except OSError:
            raise FileError('not-found') from None
        try:
            self._remove(entry, 'item', deadline, device)
            with os.scandir(entry) as listing:
                rest = [item.name for _, item in zip(range(256), listing, strict=False)]
            for each in rest:
                self._remove(entry, each, deadline, device)
        finally:
            os.close(entry)
        os.rmdir(identifier, dir_fd=trash)

    def purge(self, entry):
        id = token(entry)
        trash = self._trash(create=False)
        try:
            try:
                self._purge(trash, id, self._deadline())
            except _Deadline:
                return {'removed': 0, 'remaining': 1}
            return {'removed': 1, 'remaining': 0}
        finally:
            os.close(trash)

    def empty(self):
        try:
            trash = self._trash(create=False)
        except FileError as exc:
            if exc.code == 'not-found':
                return {'removed': 0, 'remaining': 0}
            raise
        try:
            names, more = self._names(trash)
            deadline, removed = self._deadline(), 0
            for name in names:
                try:
                    self._purge(trash, name, deadline)
                except _Deadline:
                    break
                except FileError:
                    continue
                removed += 1
            remaining = len(self._names(trash)[0])
            return {'removed': removed, 'remaining': remaining}
        finally:
            os.close(trash)

    # ADR 0202: personal skills in the second fixed root. Bots share this uid and can
    # change the same folders at the same time; the checks here are not a transaction.
    def _skills(self):
        if self.skills_root is None:
            raise FileError('unavailable')
        try:
            fd = os.open(self.skills_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise FileError('unavailable') from None
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            raise FileError('unavailable')
        return fd

    @staticmethod
    def _skill_name(value, *, new=False):
        if type(value) is not str or not (SKILL_NEW_NAME if new else SKILL_NAME).fullmatch(value):
            raise FileError('invalid-request')
        return value

    @staticmethod
    def _skill_digest(value):
        if type(value) is not str or value and (len(value) != 64 or any(c not in '0123456789abcdef' for c in value)):
            raise FileError('invalid-request')
        return value

    def _skill_md(self, directory):
        """(fd, stat) of a regular SKILL.md opened with no links, or None when it is absent."""
        try:
            fd = _openat2(directory, 'SKILL.md')
        except FileError as exc:
            if exc.code == 'not-found':
                return None
            raise
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            return None
        return fd, info

    @staticmethod
    def _skill_bytes(fd, info):
        """(digest, head, text or None). Text only within the 64 KiB edit bound; digest '' above 1 MiB."""
        if info.st_size > 1024 * 1024:
            with os.fdopen(os.dup(fd), 'rb') as source:
                return '', source.read(SKILL_HEAD_LIMIT), None
        digest, kept = hashlib.sha256(), bytearray()
        with os.fdopen(os.dup(fd), 'rb') as source:
            source.seek(0)
            while block := source.read(CHUNK_LIMIT):
                digest.update(block)
                if len(kept) <= SKILL_TEXT_LIMIT:
                    kept.extend(block)
        text = bytes(kept) if len(kept) <= SKILL_TEXT_LIMIT else None
        return digest.hexdigest(), bytes(kept[:SKILL_HEAD_LIMIT]), text

    def _skill_size(self, directory, depth=1, counted=None):
        """(bytes of regular files, complete) within the item, depth, and 256 KiB bounds."""
        counted = counted if counted is not None else [0]
        total, device = 0, os.fstat(directory).st_dev
        with os.scandir(directory) as listing:
            for entry in listing:
                counted[0] += 1
                if counted[0] > SKILL_ITEM_LIMIT or total > SKILL_LIMIT:
                    return total, False
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
                elif stat.S_ISDIR(info.st_mode):
                    if info.st_dev != device or depth >= SKILL_DEPTH_LIMIT:
                        return total, False
                    child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                    dir_fd=directory)
                    try:
                        size, complete = self._skill_size(child, depth + 1, counted)
                    finally:
                        os.close(child)
                    total += size
                    if not complete:
                        return total, False
        return total, total <= SKILL_LIMIT

    def _skill_folders(self, root):
        """(sorted readable names, count of non-hidden folders) of the skills root."""
        names, count = [], 0
        with os.scandir(root) as listing:
            for scanned, entry in enumerate(listing, 1):
                if scanned > SCAN_LIMIT:
                    raise FileError('limit')
                if entry.name.startswith('.') or not entry.is_dir(follow_symlinks=False):
                    continue
                count += 1
                if SKILL_NAME.fullmatch(entry.name):
                    names.append(entry.name)
        return sorted(names), count

    def skills_list(self):
        root = self._skills()
        try:
            names, count = self._skill_folders(root)
            skills = []
            for name in names[:SKILL_LIST_LIMIT]:
                try:
                    directory = _openat2(root, name, directory=True)
                except FileError:
                    continue
                try:
                    size, complete = self._skill_size(directory)
                    found = self._skill_md(directory)
                    digest, head, state = '', b'', 'invalid'
                    if found:
                        fd, info = found
                        try:
                            digest, head, text = self._skill_bytes(fd, info)
                        finally:
                            os.close(fd)
                        if not complete or text is None:
                            state = 'too-large'
                        else:
                            try:
                                text.decode('utf-8')
                                state = 'ok' if SKILL_NEW_NAME.fullmatch(name) else 'invalid'
                            except UnicodeError:
                                state = 'invalid'
                    skills.append({'name': name, 'size': min(size, 2**53), 'digest': digest, 'state': state,
                                   'head': base64.b64encode(head).decode('ascii')})
                finally:
                    os.close(directory)
            return {'skills': skills, 'count': count, 'limit': SKILL_COUNT_LIMIT}
        finally:
            os.close(root)

    def skill_read(self, name):
        self._skill_name(name)
        root = self._skills()
        try:
            directory = _openat2(root, name, directory=True)
            try:
                found = self._skill_md(directory)
                if not found:
                    raise FileError('not-found')
                fd, info = found
                try:
                    digest, _head, text = self._skill_bytes(fd, info)
                finally:
                    os.close(fd)
                if text is None:
                    raise FileError('too-large')
                try:
                    text.decode('utf-8')
                except UnicodeError:
                    raise FileError('invalid-request') from None
                size, _complete = self._skill_size(directory)
                return {'name': name, 'data': base64.b64encode(text).decode('ascii'), 'digest': digest,
                        'size': min(size, 2**53)}
            finally:
                os.close(directory)
        finally:
            os.close(root)

    @staticmethod
    def _skill_text(data):
        if type(data) is not str or len(data) > 4 * ((SKILL_TEXT_LIMIT + 2) // 3):
            raise FileError('invalid-request')
        try:
            text = base64.b64decode(data, validate=True)
            text.decode('utf-8')
        except (ValueError, UnicodeError):
            raise FileError('invalid-request') from None
        if not text or len(text) > SKILL_TEXT_LIMIT:
            raise FileError('invalid-request')
        return text

    @staticmethod
    def _write_new(directory, name, text):
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                     dir_fd=directory)
        with os.fdopen(fd, 'wb') as output:
            output.write(text)
            output.flush()
            os.fsync(output.fileno())

    def skill_save(self, name, data, digest):
        self._skill_digest(digest)
        self._skill_name(name, new=not digest)
        text = self._skill_text(data)
        root = self._skills()
        try:
            if not digest:
                return self._skill_create(root, name, text)
            directory = _openat2(root, name, directory=True)
            try:
                found = self._skill_md(directory)
                if not found:
                    raise FileError('changed')
                fd, info = found
                try:
                    current, _head, _text = self._skill_bytes(fd, info)
                finally:
                    os.close(fd)
                if current != digest:
                    raise FileError('changed')
                size, complete = self._skill_size(directory)
                if not complete or size - info.st_size + len(text) > SKILL_LIMIT:
                    raise FileError('too-large')
                staged = '.SKILL.md.' + secrets.token_hex(8)
                try:
                    self._write_new(directory, staged, text)
                    os.rename(staged, 'SKILL.md', src_dir_fd=directory, dst_dir_fd=directory)
                except BaseException:
                    try:
                        os.unlink(staged, dir_fd=directory)
                    except OSError:
                        pass
                    raise
                os.fsync(directory)
            finally:
                os.close(directory)
            return {'name': name, 'digest': hashlib.sha256(text).hexdigest()}
        except IsADirectoryError:
            raise FileError('changed') from None
        finally:
            os.close(root)

    def _skill_create(self, root, name, text):
        if self._skill_folders(root)[1] >= SKILL_COUNT_LIMIT:
            raise FileError('limit')
        try:
            os.stat(name, dir_fd=root, follow_symlinks=False)
            raise FileError('exists')
        except FileNotFoundError:
            pass
        staging = '.staging-' + secrets.token_hex(16)
        os.mkdir(staging, 0o700, dir_fd=root)
        folder = None
        try:
            folder = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
            self._write_new(folder, 'SKILL.md', text)
            os.fsync(folder)
            rename_noreplace(root, staging, root, name)
        except BaseException:
            # Only the hidden staging folder is undone; the named skill is never touched here.
            if folder is not None:
                try:
                    os.unlink('SKILL.md', dir_fd=folder)
                except OSError:
                    pass
            try:
                os.rmdir(staging, dir_fd=root)
            except OSError:
                pass
            raise
        finally:
            if folder is not None:
                os.close(folder)
        os.fsync(root)
        return {'name': name, 'digest': hashlib.sha256(text).hexdigest()}

    def skill_delete(self, name, digest):
        self._skill_name(name)
        self._skill_digest(digest)
        root = self._skills()
        try:
            directory = _openat2(root, name, directory=True)
            try:
                before = os.fstat(directory)
                found = self._skill_md(directory)
                current = ''
                if found:
                    fd, info = found
                    try:
                        current = self._skill_bytes(fd, info)[0]
                    finally:
                        os.close(fd)
                if current != digest:
                    raise FileError('changed')
            finally:
                os.close(directory)
            removed = '.removed-' + secrets.token_hex(16)
            rename_noreplace(root, name, root, removed)
            moved = os.stat(removed, dir_fd=root, follow_symlinks=False)
            if (moved.st_dev, moved.st_ino) != (before.st_dev, before.st_ino):
                rename_noreplace(root, removed, root, name)
                raise FileError('changed')
            deadline, device = self._deadline(), before.st_dev
            try:
                self._remove(root, removed, deadline, device)
                with os.scandir(root) as listing:
                    rest = [item.name for _, item in zip(range(SCAN_LIMIT), listing, strict=False)
                            if item.name.startswith('.removed-')]
                for each in rest:
                    self._remove(root, each, deadline, device)
            except (_Deadline, OSError, FileError):
                pass  # The hidden rest stays until a later delete removes it.
            return {'removed': True}
        finally:
            os.close(root)

    # The shared note, each bot's own note, and the user profile in the third fixed root. A bot
    # folder name is a folder name only, never an identity; every process of this uid can
    # read and change these files, so nothing here isolates bots from one another.
    def _notes_folder(self, scope, bot, *, create):
        """The open folder of one note, or None when it is absent and `create` is false."""
        if self.notes_root is None:
            raise FileError('unavailable')
        if scope not in ('shared', 'bot', 'profile') or type(bot) is not str or (
                scope != 'bot' and bot != '' or scope == 'bot' and not NOTE_BOT.fullmatch(bot)):
            raise FileError('invalid-request')
        try:
            folder = os.open(self.notes_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise FileError('unavailable') from None
        info = os.fstat(folder)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            os.close(folder)
            raise FileError('unavailable')
        if scope != 'bot':
            return folder
        try:
            for name in ('bots', bot):
                try:
                    inner = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
                except FileNotFoundError:
                    if not create:
                        os.close(folder)
                        return None
                    try:
                        os.mkdir(name, 0o700, dir_fd=folder)
                    except FileExistsError:
                        pass
                    inner = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
                os.close(folder)
                folder = inner
            return folder
        except OSError:
            os.close(folder)
            raise FileError('invalid-request') from None

    def _note_lock(self, folder, name=NOTE_NAME):
        """The folder's lock and then the note's own lock, within one short wait.

        Returns both descriptors; closing them releases the locks."""
        deadline = self.clock() + NOTE_LOCK_SECONDS
        locks = []
        try:
            for path in (NOTE_LOCK, name + '.lock'):
                try:
                    lock = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=folder)
                except OSError:
                    raise FileError('unavailable') from None
                locks.append(lock)
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if self.clock() >= deadline:
                            raise FileError('changed') from None
                        time.sleep(0.05)
            return locks
        except BaseException:
            for lock in reversed(locks):
                os.close(lock)
            raise

    @staticmethod
    def _note_unlock(locks):
        for lock in reversed(locks):
            os.close(lock)

    @staticmethod
    def _note_read(folder, name=NOTE_NAME):
        """The note text, or None when there is no note. A link or a special file is refused."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
        except FileNotFoundError:
            return None
        except OSError:
            raise FileError('invalid-request') from None
        with os.fdopen(fd, 'rb') as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise FileError('invalid-request')
            raw = source.read(NOTE_LIMIT + 1)
        if len(raw) > NOTE_LIMIT:
            raise FileError('too-large')
        try:
            return raw.decode('utf-8')
        except UnicodeError:
            raise FileError('invalid-request') from None

    @staticmethod
    def _note_version(text):
        return 'absent' if text is None else hashlib.sha256(text.encode('utf-8')).hexdigest()

    @staticmethod
    def _note_write(folder, text, name=NOTE_NAME):
        """Replace the note atomically, as the workspace_notes tool does; an empty text removes it."""
        try:
            info = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise FileError('invalid-request')
        except FileNotFoundError:
            pass
        if not text:
            try:
                os.unlink(name, dir_fd=folder)
            except FileNotFoundError:
                pass
            os.fsync(folder)
            return
        staged = '.MEMORY.md.' + secrets.token_hex(8)
        try:
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                         dir_fd=folder)
            with os.fdopen(fd, 'wb') as output:
                output.write(text.encode('utf-8'))
                output.flush()
                os.fsync(output.fileno())
            os.rename(staged, name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            try:
                os.unlink(staged, dir_fd=folder)
            except OSError:
                pass
            raise
        os.fsync(folder)

    @staticmethod
    def _note_text(value, limit):
        if type(value) is not str:
            raise FileError('invalid-request')
        try:
            size = len(value.encode('utf-8'))
        except UnicodeError:
            raise FileError('invalid-request') from None
        if size > limit:
            raise FileError('too-large')
        if any(ord(c) < 32 and c not in '\t\n\r' or ord(c) == 127 for c in value):
            raise FileError('invalid-request')
        return value

    def notes_read(self, scope, bot):
        folder = self._notes_folder(scope, bot, create=False)
        if folder is None:
            return {'exists': False, 'version': 'absent', 'text': '', 'size': 0}
        try:
            text = self._note_read(folder, PROFILE_NAME if scope == 'profile' else NOTE_NAME)
        finally:
            os.close(folder)
        return {'exists': text is not None, 'version': self._note_version(text), 'text': text or '',
                'size': len((text or '').encode('utf-8'))}

    def notes_append(self, scope, bot, text):
        """Add one entry to the end of a note under the tool's lock, as the tool's add does.

        It is refused when the note would grow past its always-loaded budget; the
        profile has no /remember, so it takes no append."""
        entry = self._note_text(text, NOTE_ENTRY_LIMIT).strip()
        if not entry or scope == 'profile' or any(line.strip() == NOTE_SEPARATOR for line in entry.split('\n')):
            raise FileError('invalid-request')
        folder = self._notes_folder(scope, bot, create=True)
        try:
            locks = self._note_lock(folder)
            try:
                current = self._note_read(folder) or ''
                result = current.rstrip()
                result = (result + '\n' + NOTE_SEPARATOR + '\n' if result else '') + entry + '\n'
                if len(result) - 1 > NOTES_BUDGET or len(result.encode('utf-8')) > NOTE_LIMIT:
                    raise FileError('too-large')
                self._note_write(folder, result)
                return {'version': self._note_version(result), 'size': len(result.encode('utf-8'))}
            finally:
                self._note_unlock(locks)
        finally:
            os.close(folder)

    def notes_save(self, scope, bot, text, version):
        """Replace or remove a note only when it is still the version that was read."""
        text = self._note_text(text, NOTE_LIMIT)
        if type(version) is not str or version != 'absent' and not re.fullmatch(r'[0-9a-f]{64}', version):
            raise FileError('invalid-request')
        folder = self._notes_folder(scope, bot, create=bool(text))
        if folder is None:
            if version != 'absent':
                raise FileError('changed')
            return {'version': 'absent', 'size': 0}
        try:
            name = PROFILE_NAME if scope == 'profile' else NOTE_NAME
            locks = self._note_lock(folder, name)
            try:
                if self._note_version(self._note_read(folder, name)) != version:
                    raise FileError('changed')
                self._note_write(folder, text, name)
                return {'version': self._note_version(text or None), 'size': len(text.encode('utf-8'))}
            finally:
                self._note_unlock(locks)
        finally:
            os.close(folder)

    def _read(self, handle):
        token(handle)
        if self.pending and self.pending['expires'] <= self.clock():
            self.close_read()
        if not self.pending or self.pending['handle'] != handle:
            raise FileError('not-found')
        return self.pending

    def call(self, operation, values):
        fields = {'list': {'path', 'limit'}, 'page': {'path', 'limit', 'after', 'revision'}, 'open': {'path'},
                  'chunk': {'handle', 'offset', 'limit'}, 'close': {'handle'},
                  'stream_open': {'path'}, 'range': {'handle', 'offset', 'limit'}, 'render': {'path'},
                  'slides': {'path', 'sha256'}, 'results': {'path', 'sha256'},
                  'upload_open': {'path', 'size', 'sha256'},
                  'upload_chunk': {'handle', 'offset', 'data'}, 'upload_commit': {'handle'},
                  'mkdir': {'path'}, 'move': {'path', 'destination'}, 'trash': {'path'}, 'trash_list': set(),
                  'restore': {'entry'}, 'purge': {'entry'}, 'empty': set(),
                  'skills_list': set(), 'skill_read': {'name'}, 'skill_save': {'name', 'data', 'digest'},
                  'skill_delete': {'name', 'digest'},
                  'notes_read': {'scope', 'bot'}, 'notes_append': {'scope', 'bot', 'text'},
                  'notes_save': {'scope', 'bot', 'text', 'version'}}
        if operation not in fields or set(values) != fields[operation]:
            raise FileError('invalid-request')
        if operation in MANAGE_OPERATIONS or operation in SKILL_OPERATIONS or operation in NOTE_OPERATIONS:
            if self.pending or self.staged:
                raise FileError('limit')
            return getattr(self, operation)(**values)
        if operation == 'upload_open':
            return self.open_upload(**values)
        if operation in ('upload_chunk', 'upload_commit'):
            try:
                return self.upload(operation, values)
            except FileExistsError:
                self.close_upload()
                raise FileError('exists') from None
            except BaseException:
                self.close_upload()
                raise
        if operation == 'list':
            result = self.listing(**values)
            return {'entries': result['entries'], 'truncated': result['next'] is not None}
        if operation == 'page':
            return self.listing(**values)
        if operation == 'open':
            return self.open_read(**values)
        if operation == 'stream_open':
            return self.stream_open(**values)
        if operation == 'render':
            return self.render(**values)
        if operation in ('slides', 'results'):
            digest = values['sha256']
            if type(digest) is not str or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise FileError('invalid-request')
            return self.results(**values) if operation == 'results' else self.render(values['path'], expected=digest)
        if operation == 'range':
            return self.range_read(**values)
        item = self._read(values['handle'])
        if operation == 'close':
            self.close_read()
            return {'closed': True}
        offset, limit = integer(values['offset'], 0, FILE_LIMIT), integer(values['limit'], 1, CHUNK_LIMIT)
        if offset != item['offset']:
            raise FileError('invalid-request')
        block = item['file'].read(limit)
        item['offset'] += len(block)
        return {'offset': offset, 'data': base64.b64encode(block).decode('ascii')}


def serve_connection(connection, root, skills_root=None, notes_root=None, operations=None):
    files = None
    with connection:
        connection.settimeout(5)
        try:
            files = Files(root, skills_root=skills_root, notes_root=notes_root)
            with connection.makefile('rb') as reader:
                while raw := reader.readline(FRAME_LIMIT + 1):
                    request = decode(raw)
                    identifier = token(request.get('id'))
                    try:
                        if (type(request.get('v')) is not int or request['v'] != VERSION
                                or not {'v', 'id', 'op'} <= set(request)
                                or operations is not None and request['op'] not in operations):
                            raise FileError('invalid-request')
                        result = files.call(request['op'], {k: v for k, v in request.items()
                                                           if k not in ('v', 'id', 'op')})
                        response = {'v': VERSION, 'id': identifier, 'result': result}
                    except (FileError, OSError) as exc:
                        response = {'v': VERSION, 'id': identifier,
                                    'error': exc.code if isinstance(exc, FileError) else 'unavailable'}
                    connection.sendall(encode(response))
        except (FileError, OSError, ValueError, TypeError):
            pass
        finally:
            if files:
                files.close()


# The computer's own agent renders a deck and calculates an Excel file it shows, here rather than in its own process:
# this unit has no IP sockets, a private /tmp, and LibreOffice runs without macros. The socket is in this
# unit's runtime folder (mode 0700, user ubuntu, the agent's uid) and takes only these operations.
LOCAL_SOCKET = '/run/workspace-files/local.sock'
LOCAL_OPERATIONS = frozenset({'slides', 'results', 'chunk', 'close'})


def serve_local(root, path=LOCAL_SOCKET):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(path)
        os.chmod(path, 0o600)
        server.listen(1)
        while True:
            connection, _ = server.accept()
            serve_connection(connection, root, operations=LOCAL_OPERATIONS)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    # ADR 0202: the fixed personal skills folder; absent, every skills operation is unavailable.
    parser.add_argument('--skills-root', type=Path)
    # The fixed Hermes memories folder; absent, every notes operation is unavailable.
    parser.add_argument('--notes-root', type=Path)
    args = parser.parse_args()
    # Two Files requests and two media ranges, as the host edge allows.
    slots = threading.BoundedSemaphore(4)
    def client(connection):
        try:
            serve_connection(connection, args.root, args.skills_root, args.notes_root)
        finally:
            slots.release()
    threading.Thread(target=serve_local, args=(args.root,), daemon=True).start()
    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as server:
        server.bind((socket.VMADDR_CID_ANY, PORT))
        server.listen(4)
        print('WORKSPACE_FILES_SPIKE_READY', flush=True)
        while True:
            connection, _ = server.accept()
            if not slots.acquire(blocking=False):
                connection.close()
                continue
            threading.Thread(target=client, args=(connection,), daemon=True).start()


if __name__ == '__main__':
    main()
