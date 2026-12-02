"""ADR 0127 amendment of 2026-11-20: a readable name for an identifier on an MCP write card.

A Company administrator's rule names one argument of a Write tool and one Read tool of the same
connector. When the route proxy makes a new proposal, it calls that Read tool with the member's
grant, through its own Read path, and stores what it found beside the proposal. The name is text
from the remote server: a page aid that is never sent and never changes the call. These are
application guards, not a boundary.
"""
import json
import re
import time
import unicodedata

PLACE = '{value}'
RULES_PER_TOOL = 3
FIXED_LIMIT = 8
VALUE_LIMIT = 200
PATH_LIMIT = 6
NAME_LIMIT = 120
REPLY_LIMIT = 64 * 1024
# No rule starts after this many seconds; each call keeps the connector's own call timeout.
LOOKUP_SECONDS = 5
WORD = re.compile(r'[A-Za-z0-9_.-]{1,64}\Z')
FIND_LINE = {'line': True}


def rules_checked(rules, effects):
    """The name rules of one connector revision, keyed by Write tool, or ValueError with page text.
    ``effects`` maps each enabled tool to its class; a rule needs a Write tool and a Read tool."""
    if rules is None:
        return {}
    if type(rules) is not dict:
        raise ValueError('Name rules must be an object of tool names.')
    checked = {}
    for tool, items in rules.items():
        if type(tool) is not str or effects.get(tool) != 'write':
            raise ValueError(f'{tool}: a name rule needs an enabled Write tool.')
        if type(items) is not list or not 1 <= len(items) <= RULES_PER_TOOL:
            raise ValueError(f'{tool}: give 1 to {RULES_PER_TOOL} name rules.')
        arguments_seen, kept = set(), []
        for item in items:
            if type(item) is not dict or set(item) != {'argument', 'tool', 'arguments', 'find'}:
                raise ValueError(f'{tool}: a name rule has argument, tool, arguments and find.')
            argument, read, fixed, find = item['argument'], item['tool'], item['arguments'], item['find']
            if type(argument) is not str or not WORD.fullmatch(argument) or argument in arguments_seen:
                raise ValueError(f'{tool}: name one argument once in each rule.')
            if type(read) is not str or effects.get(read) != 'read':
                raise ValueError(f'{tool}: {read} must be an enabled Read tool of this server.')
            if (type(fixed) is not dict or len(fixed) > FIXED_LIMIT
                    or any(type(key) is not str or not WORD.fullmatch(key) for key in fixed)
                    or any(not (value is None or type(value) in (bool, int)
                                or type(value) is str and len(value) <= VALUE_LIMIT) for value in fixed.values())
                    or sum(value == PLACE for value in fixed.values()) != 1):
                raise ValueError(f'{tool}: the {read} arguments need exactly one "{PLACE}" value.')
            if find != FIND_LINE and not (
                    type(find) is dict and set(find) == {'field'} and type(find['field']) is list
                    and 1 <= len(find['field']) <= PATH_LIMIT
                    and all(type(step) is str and WORD.fullmatch(step) for step in find['field'])):
                raise ValueError(f'{tool}: find is {{"line": true}} or {{"field": [names]}}.')
            arguments_seen.add(argument)
            kept.append({'argument': argument, 'tool': read, 'arguments': dict(fixed),
                         'find': {'line': True} if find == FIND_LINE else {'field': list(find['field'])}})
        checked[tool] = kept
    return checked


def identifier(arguments, rule):
    """The identifier that a rule looks up, as text, or None when the write has no such value."""
    value = arguments.get(rule['argument']) if isinstance(arguments, dict) else None
    if type(value) is int or type(value) is str and 0 < len(value) <= VALUE_LIMIT:
        return str(value)
    return None


def _clean(text):
    text = ''.join(' ' if unicodedata.category(c).startswith(('C', 'Z')) else c for c in text)
    text = ' '.join(text.split())
    return text if len(text) <= NAME_LIMIT else text[:NAME_LIMIT - 1] + '…'


def _texts(result):
    """The text of a result's text blocks; a block that is JSON gives each of its strings."""
    content = result.get('content') if isinstance(result, dict) else None
    for block in content if isinstance(content, list) else ():
        if not (isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str)):
            continue
        try:
            value = json.loads(block['text'])
        except ValueError:
            yield block['text']
            continue
        stack = [value]
        while stack:
            item = stack.pop(0)
            if isinstance(item, str):
                yield item
            elif isinstance(item, dict):
                stack[:0] = list(item.values())
            elif isinstance(item, list):
                stack[:0] = item


def found_name(result, value, find):
    """The name in one Read tool result, or None."""
    if not isinstance(result, dict) or result.get('isError') is True:
        return None
    if 'field' in find:
        data = result.get('structuredContent')
        if not isinstance(data, (dict, list)):
            data = _first_json(result)
        for step in find['field']:
            if isinstance(data, dict):
                data = data.get(step)
            elif isinstance(data, list) and step.isdigit() and int(step) < len(data):
                data = data[int(step)]
            else:
                return None
        return _clean(str(data)) or None if type(data) in (str, int) else None
    for text in _texts(result):
        for line in text.splitlines():
            if value in line:
                return _clean(line) or None
    return None


def _first_json(result):
    """The first text block of a result that is JSON, parsed, or None."""
    for block in result.get('content') or ():
        if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str):
            try:
                return json.loads(block['text'])
            except ValueError:
                continue
    return None


def look_up(rules, arguments, read, *, clock=time.monotonic):
    """Each rule's outcome by argument: the name, or the state ``missing``. ``read(tool, arguments)``
    returns one Read tool result or None, and raises when the proxy refuses the call."""
    names, start = {}, clock()
    for rule in rules:
        value = identifier(arguments, rule)
        if value is None:
            continue
        name = None
        if clock() - start < LOOKUP_SECONDS:
            try:
                result = read(rule['tool'], {key: value if fixed == PLACE else fixed
                                             for key, fixed in rule['arguments'].items()})
            except Exception:  # A refused or failed lookup shows "No name found".
                result = None
            name = found_name(result, value, rule['find'])
        names[rule['argument']] = ({'tool': rule['tool'], 'name': name} if name
                                   else {'tool': rule['tool'], 'state': 'missing'})
    return names


def rules_published(rules, effects):
    """The saved rules that are still valid for this revision's classes; an administrator's later
    change of a tool's class drops a rule from the answer instead of refusing the connector."""
    kept = {}
    for tool, items in (rules or {}).items() if isinstance(rules, dict) else ():
        valid = []
        for item in items if isinstance(items, list) else ():
            try:
                valid.extend(rules_checked({tool: [item]}, effects)[tool])
            except ValueError:
                continue
        try:
            kept.update(rules_checked({tool: valid}, effects) if valid else {})
        except ValueError:
            continue
    return kept
