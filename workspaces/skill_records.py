"""Closed storage seam for the content service's skill records.

The store validates owner and content shapes before these operations.
Current adapters map the five selection variants to the model-defined typed selection table.
Operation parameters and result fields keep their existing shapes.
Each operation's value is its one statement, so an unknown name has no statement.
This module does not select credentials or authorize a caller.
"""
import re
from enum import Enum, unique


class SkillConflict(Exception):
    """A unique record conflicts with the current skill selection."""


_COMMON = ('id', 'tenant', 'subject')
_BUNDLE = ('name', 'description', 'identifier', 'source', 'trust_level', 'scan_verdict', 'digest')


def _fields(target, kind):
    pairs = [(field, field) for field in _COMMON]
    pairs += [('bot' if target == 'bot' else 'conversation', 'target')]
    if target == 'conversation' and kind == 'personal':
        pairs += [('bot', 'bound_bot')]
    if kind == 'bundle':
        pairs += [(field, field) for field in _BUNDLE]
    elif kind == 'catalog':
        pairs += [(field, field) for field in ('name', 'scope', 'catalog_id', 'revision', 'digest')]
    else:
        pairs += [('name', 'name'), ('description', 'description')]
    pairs += [('selected' if target == 'bot' else 'attached', 'selected_at')]
    return pairs


def _scope(target, kind):
    return "target_kind='" + target + "' AND kind='" + kind + "'"


def _select(target, kind, extra=''):
    pairs = _fields(target, kind) + [('removed' if target == 'bot' else 'detached', 'ended_at')]
    return ('SELECT ' + ','.join(column + ' AS ' + alias for alias, column in pairs)
            + ' FROM skill_selections WHERE tenant=? AND subject=? AND target=? AND '
            + _scope(target, kind) + ' AND ended_at IS NULL' + extra + ' ORDER BY selected_at,id')


def _insert(target, kind):
    pairs = _fields(target, kind)
    return ('INSERT INTO skill_selections(' + ','.join(column for _, column in pairs)
            + ',target_kind,kind) VALUES (' + ','.join(':' + alias for alias, _ in pairs)
            + ",'" + target + "','" + kind + "')")


def _end(target, kind):
    return 'UPDATE skill_selections SET ended_at=? WHERE id=? AND ' + _scope(target, kind)


def _current(query):
    """The PostgreSQL form of a statement written with ``?`` and ``:name`` parameters."""
    return re.sub(r'(?<!:):([a-z][a-z0-9_]*)', r'%(\1)s', query.replace('?', '%s'))


@unique
class SkillOperation(Enum):
    CONVERSATION_ACTIVE = _current(_select('conversation', 'bundle'))
    CONVERSATION_NAMED = _current(_select('conversation', 'bundle', ' AND name=?'))
    BOT_ACTIVE = _current(_select('bot', 'bundle'))
    BOT_NAMED = _current(_select('bot', 'bundle', ' AND name=?'))
    BOT_INSERT = _current(_insert('bot', 'bundle'))
    CATALOG_ACTIVE = _current(_select('bot', 'catalog'))
    CATALOG_SUBJECT_REFS = _current("SELECT DISTINCT scope,catalog_id,revision,digest FROM skill_selections "
        "WHERE tenant=? AND subject=? AND target_kind='bot' AND kind='catalog' AND ended_at IS NULL "
        'ORDER BY scope,catalog_id,revision,digest LIMIT 257')
    CATALOG_REMOVE = _current(_end('bot', 'catalog'))
    CATALOG_INSERT = _current(_insert('bot', 'catalog'))
    PERSONAL_ACTIVE = _current(_select('bot', 'personal'))
    PERSONAL_INSERT = _current(_insert('bot', 'personal'))
    PERSONAL_REMOVE = _current(_end('bot', 'personal'))
    PERSONAL_FORGET = _current('UPDATE skill_selections SET ended_at=? WHERE tenant=? AND subject=? '
        "AND name=? AND target_kind='bot' AND kind='personal' AND ended_at IS NULL")
    CONVERSATION_PERSONAL_FORGET = _current('UPDATE skill_selections SET ended_at=? WHERE tenant=? AND subject=? '
        "AND name=? AND target_kind='conversation' AND kind='personal' AND ended_at IS NULL")
    ERASE_MEMBER = _current('DELETE FROM skill_selections WHERE tenant=? AND subject=?')
    CONVERSATION_PERSONAL_ACTIVE = _current(_select('conversation', 'personal'))
    CONVERSATION_PERSONAL_BOT = _current(_select('conversation', 'personal', ' AND bound_bot=?'))
    CONVERSATION_PERSONAL_INSERT = _current(_insert('conversation', 'personal'))
    CONVERSATION_PERSONAL_REMOVE = _current(_end('conversation', 'personal'))
    BOT_REMOVE = _current(_end('bot', 'bundle'))
    BUNDLE_INSERT = _current('INSERT INTO skill_bundles(digest,files,bytes,created) VALUES (?,?,?,?) '
        'ON CONFLICT(digest) DO NOTHING')
    CONVERSATION_INSERT = _current(_insert('conversation', 'bundle'))
    CONVERSATION_REMOVE = _current(_end('conversation', 'bundle'))
    BUNDLE_FILES = _current('SELECT files FROM skill_bundles WHERE digest=?')
