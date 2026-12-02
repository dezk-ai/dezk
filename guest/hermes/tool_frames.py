"""The closed frames of a host-driven turn (ADR 0243 section 2).

The host and the guest import this one module, so neither side keeps a copy of a
frame's shape. It imports no Hermes code. These are application guards on the
channel, not a boundary.
"""
import hashlib
import json
import re
from uuid import UUID

MAX_TOOL_ARGUMENT_BYTES = 64 * 1024
MAX_TOOL_RESULT_BYTES = 256 * 1024
TASK_PATTERN = re.compile(r'[a-z0-9-]{1,64}\Z')
NAME_PATTERN = re.compile(r'[A-Za-z0-9_.-]{1,64}\Z')
DIGEST_PATTERN = re.compile(r'[0-9a-f]{64}\Z')
PARENT_TASK = 'turn'
TURN_CLOSE = {'operation': 'turn.close', 'schema': 1}


class FrameDenied(ValueError):
    """A frame that this turn must not accept."""


def _call_id(value):
    try:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise FrameDenied('Invalid tool call ID.') from None
    return value


def _closed(value, operation, fields):
    if type(value) is not dict or set(value) != {'operation', 'schema', *fields}:
        raise FrameDenied('Invalid frame shape.')
    if value['operation'] != operation or value['schema'] != 1:
        raise FrameDenied('Invalid frame operation.')
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def catalog_digest(declarations):
    return hashlib.sha256(canonical(declarations).encode('utf-8')).hexdigest()


def build_tool_catalog(declarations):
    """The tool table of this turn, in the order of the table that a guest round sends."""
    tools = list(declarations)
    return {'operation': 'tool.catalog', 'schema': 1, 'sha256': catalog_digest(tools), 'tools': tools}


def validate_tool_catalog(value):
    _closed(value, 'tool.catalog', {'sha256', 'tools'})
    tools = value['tools']
    if type(tools) is not list or DIGEST_PATTERN.fullmatch(str(value['sha256'])) is None:
        raise FrameDenied('Invalid tool catalog.')
    names = [item.get('function', {}).get('name') if type(item) is dict else None for item in tools]
    if (any(type(name) is not str or NAME_PATTERN.fullmatch(name) is None for name in names)
            or len(names) != len(set(names)) or catalog_digest(tools) != value['sha256']):
        raise FrameDenied('Invalid tool catalog.')
    return value


def build_tool_run(call_id, name, arguments, *, round_number, task_id=PARENT_TASK):
    return validate_tool_run({'operation': 'tool.run', 'schema': 1, 'call_id': call_id, 'name': name,
                              'arguments': arguments, 'round': round_number, 'task_id': task_id})


def validate_tool_run(value):
    _closed(value, 'tool.run', {'call_id', 'name', 'arguments', 'round', 'task_id'})
    _call_id(value['call_id'])
    if (type(value['name']) is not str or NAME_PATTERN.fullmatch(value['name']) is None
            or type(value['arguments']) is not dict
            or len(canonical(value['arguments']).encode('utf-8')) > MAX_TOOL_ARGUMENT_BYTES
            or type(value['round']) is not int or value['round'] < 1
            or type(value['task_id']) is not str or TASK_PATTERN.fullmatch(value['task_id']) is None):
        raise FrameDenied('Invalid tool run.')
    return value


def build_tool_result(call_id, content):
    return validate_tool_result({'operation': 'tool.result', 'schema': 1, 'call_id': call_id, 'content': content})


def validate_tool_result(value, *, outstanding=None):
    """``outstanding`` is the one call that the host waits for; a result for another call fails the turn."""
    _closed(value, 'tool.result', {'call_id', 'content'})
    _call_id(value['call_id'])
    if (type(value['content']) is not str or not value['content']
            or len(value['content'].encode('utf-8')) > MAX_TOOL_RESULT_BYTES):
        raise FrameDenied('Invalid tool result.')
    if outstanding is not None and value['call_id'] != outstanding:
        raise FrameDenied('A tool result names no outstanding call.')
    return value


def build_tool_cancel(call_id):
    return validate_tool_cancel({'operation': 'tool.cancel', 'schema': 1, 'call_id': call_id})


def validate_tool_cancel(value):
    _closed(value, 'tool.cancel', {'call_id'})
    _call_id(value['call_id'])
    return value


NOTES_EXPORT = {'operation': 'notes.export', 'schema': 1}
MAX_EXPORTED_NOTES = 256
MAX_EXPORTED_BYTES = 512 * 1024
MAX_NOTE_BYTES = 16 * 1024
NOTE_SCOPES = ('shared', 'profile', 'bot')


def build_notes_exported(notes, *, complete=True):
    return validate_notes_exported({'operation': 'notes.exported', 'schema': 1, 'notes': notes,
                                    'complete': complete})


def validate_notes_exported(value):
    """ADR 0243 section 5: the member's note files, as text. A file is copied, never moved."""
    _closed(value, 'notes.exported', {'notes', 'complete'})
    notes = value['notes']
    # A computer with more notes than fit says so, and the member stays on the files.
    if (type(notes) is not list or len(notes) > MAX_EXPORTED_NOTES or type(value['complete']) is not bool
            or (notes and not value['complete'])):
        raise FrameDenied('Invalid notes export.')
    seen = set()
    for item in notes:
        if (type(item) is not dict or set(item) != {'scope', 'bot', 'text'} or item['scope'] not in NOTE_SCOPES
                or type(item['bot']) is not str or type(item['text']) is not str
                or len(item['text'].encode('utf-8')) > MAX_NOTE_BYTES
                or (item['scope'] == 'bot') != bool(item['bot'])
                or (item['scope'], item['bot']) in seen):
            raise FrameDenied('Invalid notes export.')
        if item['bot']:
            _call_id(item['bot'])
        seen.add((item['scope'], item['bot']))
    return value


CONTEXT_EXPORT = {'operation': 'context.export', 'schema': 1}
MAX_CONTEXT_BYTES = 16 * 1024


def build_context_exported(project_context, skills_list):
    return validate_context_exported({'operation': 'context.exported', 'schema': 1,
                                      'project_context': project_context, 'skills_list': skills_list})


def validate_context_exported(value):
    """ADR 0243 section 6: the results of the two reads, for a turn with the computer off.
    An empty result says that the host has no copy of that read."""
    _closed(value, 'context.exported', {'project_context', 'skills_list'})
    for key in ('project_context', 'skills_list'):
        if type(value[key]) is not str or len(value[key].encode('utf-8')) > MAX_CONTEXT_BYTES:
            raise FrameDenied('Invalid context export.')
    return value


def validate_turn_close(value):
    if value != TURN_CLOSE:
        raise FrameDenied('Invalid turn close.')
    return value
