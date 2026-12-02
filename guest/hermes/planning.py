"""Bounded adapter for Hermes's per-agent todo store; no persistent state."""
import copy
import json
from typing import Protocol

from .protocol import LOCAL_TOOL_DECLARATIONS

MAX_ITEMS = 16
MAX_RESULT_BYTES = 8 * 1024
STATUSES = ('pending', 'in_progress', 'completed', 'cancelled')


class TodoState(Protocol):
    def read(self) -> list: ...
    def write(self, todos: list, merge: bool = False) -> list: ...
    def snapshot(self) -> dict: ...


def _text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value.encode('utf-8')) <= limit


def bounded_todo(arguments, *, store: TodoState):
    """Validate before writing; use the upstream store for revisions and ordering."""
    try:
        if store is None or type(arguments) is not dict or set(arguments) - {'todos'}:
            raise ValueError
        if 'todos' in arguments:
            todos = arguments['todos']
            if type(todos) is not list or len(todos) > MAX_ITEMS:
                raise ValueError
            ids = set()
            active = 0
            for item in todos:
                if (type(item) is not dict or set(item) != {'id', 'content', 'status'}
                        or not _text(item['id'], 32) or not _text(item['content'], 256)
                        or item['id'] != item['id'].strip()
                        or item['id'] in ids or item['status'] not in STATUSES):
                    raise ValueError
                ids.add(item['id'])
                active += item['status'] == 'in_progress'
            if len(json.dumps(todos, ensure_ascii=False).encode()) > MAX_RESULT_BYTES - 512:
                raise ValueError
            if active > 1:
                raise ValueError
            items = store.write(copy.deepcopy(todos))
        else:
            items = store.read()
        result = {'todos': items, 'revision': store.snapshot()['revision'],
                  'summary': {'total': len(items), **{
                      status: sum(item['status'] == status for item in items) for status in STATUSES}}}
        encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':'))
        if len(encoded.encode()) > MAX_RESULT_BYTES:
            raise ValueError
        return encoded
    except (ValueError, TypeError, UnicodeError):
        return json.dumps({'error': 'Invalid plan. Use at most 16 unique items with id (32 bytes), content (256 bytes), and a valid status; at most one in_progress. Prior valid plans are retained.'})


def install_planning_tool():
    # Importing the native module registers its original schema first.
    from tools import todo_tool
    from tools.registry import registry
    from agent.inline_tool_executors import INLINE_TOOL_EXECUTORS

    declaration = next(item['function'] for item in LOCAL_TOOL_DECLARATIONS
                       if item['function']['name'] == 'todo_list')
    registry.register(name='todo_list', toolset='todo', schema=copy.deepcopy(declaration),
                      handler=lambda args, **kw: bounded_todo(args, store=kw.get('store')),
                      check_fn=todo_tool.check_todo_requirements)
    # Native todo calls bypass the registry in both execution paths.
    # Override that seam as well so model arguments cannot escape our bounds.
    INLINE_TOOL_EXECUTORS['todo_list'] = lambda agent, args, ctx: bounded_todo(
        args, store=agent._todo_store)
