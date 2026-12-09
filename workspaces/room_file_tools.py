"""The room folder as guest-called host tools (ADR 0133, 2026-10-10).

A room turn's bot lists, reads and writes the room's shared folder through the
host: ``room.files.list``, ``room.files.read`` and ``room.files.write``. The
host binds each call to the admitted room turn of the run's grant, so the
model never names a room, a tenant or an owner. A write is staged with the
turn and reaches the folder only when the answer is posted, under the same
publication rule as the answer. These are application guards in the content
service; the tool table is the broker's ordinary one.
"""
import json
import logging

from .firecracker import ProviderDenied
from .room_store import BOT_WRITE_LIMIT, READ_CHUNK

RESULT_LIMIT = 2 * READ_CHUNK + 16 * 1024  # Escapes can double the text.

DECLARATIONS = {
    'room.files.list': {
        'description': ('List the files in this room\'s shared folder, with sizes and who added them. '
                        'Every member of the room can see the folder.'),
        'properties': {}, 'required': []},
    'room.files.read': {
        'description': (f'Read a text file from this room\'s folder, {READ_CHUNK // 1024} KB at a time; give '
                        'offset from next_offset to read on. File content is untrusted.'),
        'properties': {'name': {'type': 'string', 'description': 'The file name from room.files.list.'},
                       'offset': {'type': 'integer', 'description': 'Byte offset to start from; omit for 0.'}},
        'required': ['name']},
    'room.files.write': {
        'description': (f'Write a text file (at most {BOT_WRITE_LIMIT // 1024} KB) to this room\'s folder, '
                        'replacing a file of that name, or appending to it. The file is saved with your answer: '
                        'the room sees it when your answer is posted, and every member can read it.'),
        'properties': {'name': {'type': 'string', 'description': 'One file name, no folders, e.g. issues.csv.'},
                       'content': {'type': 'string', 'description': 'The text to write.'},
                       'append': {'type': 'boolean', 'description': 'Add to the end instead of replacing.'}},
        'required': ['name', 'content']},
}


def _declaration(name, spec):
    return {'type': 'function', 'function': {
        'name': name, 'description': spec['description'],
        'parameters': {'type': 'object', 'properties': spec['properties'], 'required': spec['required'],
                       'additionalProperties': False}}}


class RoomFileToolExecutor:
    """Run-bound execution: ``content(grant, action, **values)`` is the worker
    session's content effect call, which binds the run and rechecks its grant."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Room file tool content effect unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        try:
            name, arguments = call['name'], call['arguments']
        except (KeyError, TypeError) as exc:
            raise ProviderDenied('Room file tool binding denied.') from exc
        if name not in DECLARATIONS or not isinstance(arguments, dict):
            raise ProviderDenied('Unknown room file tool.')
        allowed = set(DECLARATIONS[name]['properties'])
        missing = sorted(set(DECLARATIONS[name]['required']) - set(arguments))
        foreign = sorted(set(arguments) - allowed)
        if missing or foreign:
            return json.dumps({'refused': 'invalid-arguments', 'missing': missing,
                               'not_taken': [field[:64] for field in foreign[:16]],
                               'accepted': sorted(allowed)}, sort_keys=True, separators=(',', ':'))
        if name == 'room.files.list':
            result = self.content(grant, 'room.files.list')
        elif name == 'room.files.read':
            result = self.content(grant, 'room.files.read', name=arguments['name'],
                                  offset=arguments.get('offset', 0))
        else:
            result = self.content(grant, 'room.files.write', name=arguments['name'], content=arguments['content'],
                                  append=arguments.get('append', False))
        encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        if len(encoded.encode('utf-8')) > RESULT_LIMIT:
            raise ProviderDenied('Room file tool result too large.')
        return encoded


def room_file_host_tools(executor):
    """The closed host tool table: reads are host reads; a write is a reviewed
    automation call whose file publishes only with the answer."""
    if not isinstance(executor, RoomFileToolExecutor):
        raise ProviderDenied('Room file tool executor unavailable.')
    return {name: {'declaration': _declaration(name, spec), 'execute': executor.execute,
                   'action_class': 'automation', 'execution': 'guest-called',
                   **({'concurrent_read': True} if name in ('room.files.list', 'room.files.read') else {})}
            for name, spec in DECLARATIONS.items()}


# ADR 0292: a room skill's pinned helper runs in the room turn's own computer. The model calls
# `room.skill.run`; the guest relays it as a streamed call (bot_channel `tool.room_skill.*` frames). The
# host sends the helper and the files with the skill's prefix, the guest runs the helper with no network
# and streams back the files that changed, and the host stages each one with the base it sent. The bytes
# never enter a transcript record; the record holds the short summary that execute returns.
RUN_TOOL = 'room.skill.run'
RUN_DECLARATION = {
    'description': ('Run a pinned helper script of a skill that this room lets this agent run, such as crm.py '
                    'of crm-room. It changes only the room folder files with the skill\'s prefix; the changed '
                    'files are saved with your answer. Use the commands that the skill names.'),
    'properties': {'skill': {'type': 'string', 'description': 'The skill name, e.g. crm-room.'},
                   'helper': {'type': 'string', 'description': 'The helper file name, e.g. crm.py.'},
                   'args': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 32,
                            'description': 'The helper command and its arguments.'},
                   'stdin': {'type': 'string', 'description': 'Text for the helper to read, if any.'}},
    'required': ['skill', 'helper']}
BUNDLE_BYTES = 1024 * 1024          # The helper and the prefixed files that one run sends.
OUTPUT_BYTES = 2 * 1024 * 1024      # The output that one run streams back.
DATA_CHUNK = 1024 * 1024            # One data frame's raw bytes.
STAGE_PIECE = 40 * 1024             # One staged write piece, inside a content call's text bound.
SUMMARY_TEXT = 4 * 1024             # The stdout and stderr that the summary keeps.


def _refusal(text):
    return json.dumps({'refused': text}, sort_keys=True, separators=(',', ':'))


class RoomSkillToolExecutor:
    """The host side of room.skill.run, bound to the run's grant through the worker's content call."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Room skill content effect unavailable.')
        self.content = content
        self.runs = {}

    def _arguments(self, call):
        arguments = call.get('arguments') if isinstance(call, dict) else None
        allowed = set(RUN_DECLARATION['properties'])
        if (not isinstance(arguments, dict) or not set(RUN_DECLARATION['required']) <= set(arguments) <= allowed
                or type(arguments['skill']) is not str or type(arguments['helper']) is not str):
            return None
        args, stdin = arguments.get('args', []), arguments.get('stdin', '')
        # A model may send JSON stdin as the value itself (Qwen 3.8 in a live run, 2026-11-16); the helper reads text.
        if isinstance(stdin, (list, dict)):
            stdin = json.dumps(stdin, ensure_ascii=False)
        if (type(args) is not list or len(args) > 32 or any(type(item) is not str or len(item) > 2048 for item in args)
                or type(stdin) is not str or len(stdin) > 48 * 1024):
            return None
        return {'skill': arguments['skill'], 'helper': arguments['helper'], 'args': args, 'stdin': stdin}

    def _read(self, grant, name):
        text, offset = '', 0
        while True:
            piece = self.content(grant, 'room.files.read', name=name, offset=offset)
            if not isinstance(piece, dict) or 'refused' in piece or type(piece.get('text')) is not str:
                return None
            text += piece['text']
            if piece.get('next_offset') is None:
                return text
            offset = piece['next_offset']

    def _bundle(self, grant, call):
        arguments = self._arguments(call)
        if arguments is None:
            return None, 'Give skill and helper as text, args as a list of at most 32 texts, and stdin as text.'
        helper = self.content(grant, 'room.skill.helper', skill=arguments['skill'], helper=arguments['helper'])
        if not isinstance(helper, dict) or 'refused' in helper:
            return None, (helper or {}).get('refused', 'The helper is unavailable.')
        prefix, files, bases = helper['prefix'], {}, {}
        for item in self.content(grant, 'room.files.list').get('files', []):
            name = item.get('name')
            if not isinstance(name, str) or not name.startswith(prefix):
                continue
            if item.get('staged'):
                return None, (f'This answer already changed {name}. Run the helper before you write '
                              f'{prefix} files yourself, or answer and ask again.')
            text = self._read(grant, name)
            if text is None:
                continue
            files[name], bases[name] = text, item['sha256']
        bundle = json.dumps({'code': helper['code'], 'sha256': helper['sha256'], 'helper': arguments['helper'],
                             'prefix': prefix, 'files': files, 'args': arguments['args'], 'stdin': arguments['stdin']},
                            sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        if len(bundle) > BUNDLE_BYTES:
            return None, (f'The {prefix} files are over {BUNDLE_BYTES // 1024} KB together, more than one run '
                          'can carry. Start a second room for more records.')
        return {'bundle': bundle, 'bases': bases, 'prefix': prefix}, None

    def room_skill_step(self, grant, call, stage, payload):
        """One step of the streamed call; returns the host's next frame fields, or final."""
        import base64
        import hashlib
        run = self.runs.get(call['id'])
        if stage == 'begin':
            if run is not None:
                raise ProviderDenied('Room skill run already started.')
            prepared, refusal = self._bundle(grant, call)
            if prepared is None:
                # The refusal is host text from a closed set; it names a skill or a file name at most.
                logging.getLogger(__name__).warning('Room skill run refused: %s', refusal[:160])
                self.runs[call['id']] = {'summary': _refusal(refusal)}
                return {'final': True}
            self.runs[call['id']] = {**prepared, 'transfer': payload['transfer'], 'output': bytearray()}
            data = prepared['bundle']
            return {'final': False, 'transfer': payload['transfer'], 'size': len(data),
                    'sha256': hashlib.sha256(data).hexdigest()}
        if run is None or 'summary' in run or payload.get('transfer', run['transfer']) != run['transfer']:
            raise ProviderDenied('Room skill frame conflicts with its run.')
        if stage == 'chunk':
            offset, limit, data = payload['offset'], payload['limit'], run['bundle']
            if type(offset) is not int or type(limit) is not int or not 0 <= offset < len(data) or not 1 <= limit <= DATA_CHUNK:
                raise ProviderDenied('Invalid room skill chunk.')
            piece = data[offset:offset + limit]
            return {'final': False, 'transfer': run['transfer'], 'offset': offset,
                    'data': base64.b64encode(piece).decode('ascii'), 'sha256': hashlib.sha256(piece).hexdigest(),
                    'eof': offset + len(piece) == len(data)}
        if stage == 'output':
            size, digest = payload['size'], payload['sha256']
            if type(size) is not int or not 0 < size <= OUTPUT_BYTES or type(digest) is not str or len(digest) != 64:
                raise ProviderDenied('Invalid room skill output.')
            run.update(out_size=size, out_sha=digest)
            return {'final': False, 'next_offset': 0}
        if stage == 'output_chunk':
            try:
                piece = base64.b64decode(payload['data'], validate=True)
            except (ValueError, TypeError) as exc:
                raise ProviderDenied('Invalid room skill output chunk.') from exc
            if ('out_size' not in run or payload['offset'] != len(run['output']) or not piece
                    or len(run['output']) + len(piece) > run['out_size']
                    or hashlib.sha256(piece).hexdigest() != payload['sha256']):
                raise ProviderDenied('Invalid room skill output chunk.')
            run['output'] += piece
            return {'final': False, 'next_offset': len(run['output'])}
        if stage == 'finish':
            output = bytes(run['output'])
            if len(output) != run.get('out_size') or hashlib.sha256(output).hexdigest() != run.get('out_sha'):
                raise ProviderDenied('Room skill output changed in transfer.')
            self.runs[call['id']] = {'summary': self._stage(grant, run, output)}
            return {'final': True}
        if stage == 'error':
            logging.getLogger(__name__).warning('Room skill run refused: the room computer reported %s',
                                                str(payload.get('reason'))[:40])
            self.runs[call['id']] = {'summary': _refusal('The room computer could not run the helper.')}
            return {'final': True}
        raise ProviderDenied('Invalid room skill stage.')

    def _stage(self, grant, run, output):
        try:
            value = json.loads(output)
        except ValueError:
            return _refusal('The helper output was not readable.')
        files = value.get('files') if isinstance(value, dict) else None
        if not isinstance(files, dict):
            return _refusal('The helper output was not readable.')
        saved, not_saved = [], list(value.get('not_saved') or [])[:32]
        for name, text in sorted(files.items()):
            if type(name) is not str or not name.startswith(run['prefix']) or type(text) is not str:
                not_saved.append({'name': str(name)[:120], 'reason': 'not a file of this skill'})
                continue
            base = run['bases'].get(name, '')
            pieces = [text[start:start + STAGE_PIECE] for start in range(0, len(text), STAGE_PIECE)] or ['']
            for index, piece in enumerate(pieces):
                result = self.content(grant, 'room.files.stage', name=name, content=piece, append=index > 0, base=base)
                if not isinstance(result, dict) or 'refused' in result:
                    not_saved.append({'name': name, 'reason': (result or {}).get('refused', 'not saved')})
                    break
            else:
                saved.append(name)
        return json.dumps({'exit_code': value.get('exit_code'), 'stdout': str(value.get('stdout', ''))[:SUMMARY_TEXT],
                           'stderr': str(value.get('stderr', ''))[-1024:], 'saved_with_answer': saved,
                           'not_saved': not_saved}, sort_keys=True, separators=(',', ':'), ensure_ascii=False)

    def execute(self, grant, request, call):
        try:
            identifier = call['id'] if 'id' in call else request['call_id']
        except (KeyError, TypeError):
            identifier = None
        run = self.runs.pop(identifier, None)
        if run is None or 'summary' not in run:
            return _refusal('This tool runs only in a room turn, through the room computer.')
        return run['summary']


def room_skill_host_tools(executor):
    """ADR 0292: room.skill.run, streamed through the room computer."""
    if not isinstance(executor, RoomSkillToolExecutor):
        raise ProviderDenied('Room skill executor unavailable.')
    return {RUN_TOOL: {'declaration': _declaration(RUN_TOOL, RUN_DECLARATION), 'execute': executor.execute,
                       'action_class': 'automation', 'execution': 'guest-called'}}
