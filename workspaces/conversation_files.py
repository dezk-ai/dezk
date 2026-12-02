"""ADR 0189: the home files a bot read or wrote in one conversation, as labels.

The entries come from the conversation's own records: host-observed calls of the
pinned guest file tools, and the files the host kept for ``file.show``. A path is
the model's untrusted label; it never authorizes a read. The Files read route
checks every read again (ADR 0185). This projection is an application guard.
"""
from .firecracker import ProviderDenied
from .shown_files import PATH_LIMIT, WORKSPACE_HOME

# The pinned guest-local file tools (ADR 0096) whose `path` argument names one file.
FILE_TOOLS = {'read_file': 'read', 'write_file': 'write', 'patch': 'write'}
FILES_LIMIT = 64
TURN_LIMIT = 100


def home_path(value):
    """The home-relative path a tool named, or None when it is not a visible home
    file: outside the home folder, with a `..` or hidden component, or not plain."""
    if type(value) is not str or not value or len(value) > 4 * PATH_LIMIT:
        return None
    path = value.replace('\\', '/')
    if path.startswith(WORKSPACE_HOME):
        path = path[len(WORKSPACE_HOME):]
    elif path.startswith('~/'):
        path = path[2:]
    elif path.startswith('/') or path.startswith('~'):
        return None
    parts = [part for part in path.split('/') if part not in ('', '.')]
    if not parts or any(part == '..' or part.startswith('.') for part in parts):
        return None
    path = '/'.join(parts)
    if len(path) > PATH_LIMIT or any(ord(c) < 32 or ord(c) == 127 for c in path):
        return None
    return path


def tool_events(records):
    """(path, op) for each host-observed file tool call of one turn's records."""
    for wrapper in records:
        record = wrapper['record']
        if (wrapper['origin'] != 'host-observed' or record['type'] != 'tool_call'
                or record.get('preload') is True or record['name'] not in FILE_TOOLS
                or not isinstance(record['arguments'], dict)):
            continue
        path = home_path(record['arguments'].get('path'))
        if path is not None:
            yield path, FILE_TOOLS[record['name']]


def merged(events, *, truncated=False):
    """One entry per path from (path, op, at) events: write over read, the newest
    time, newest first with unknown times last, at most FILES_LIMIT entries."""
    entries = {}
    for path, op, at in events:
        if op not in ('read', 'write') or (at is not None and (type(at) not in (int, float) or at < 0)):
            raise ProviderDenied('Invalid conversation file event.')
        entry = entries.setdefault(path, {'path': path, 'op': op, 'at': at})
        if op == 'write':
            entry['op'] = 'write'
        if at is not None and (entry['at'] is None or at > entry['at']):
            entry['at'] = at
    files = sorted(entries.values(), key=lambda entry: (entry['at'] is None, -(entry['at'] or 0), entry['path']))
    return {'files': files[:FILES_LIMIT], 'truncated': truncated or len(files) > FILES_LIMIT}


def checked(value):
    """The closed wire shape, for the adapters that carry it."""
    if (not isinstance(value, dict) or set(value) != {'files', 'truncated'} or type(value['truncated']) is not bool
            or type(value['files']) is not list or len(value['files']) > FILES_LIMIT):
        raise ProviderDenied('Invalid conversation files.')
    seen = set()
    for entry in value['files']:
        if (not isinstance(entry, dict) or set(entry) != {'path', 'op', 'at'} or entry['op'] not in ('read', 'write')
                or home_path(entry['path']) != entry['path'] or entry['path'] in seen
                or (entry['at'] is not None and (type(entry['at']) not in (int, float) or entry['at'] < 0))):
            raise ProviderDenied('Invalid conversation files.')
        seen.add(entry['path'])
    return value
