"""Executable seam for the canonical download storage contract.

No disk, mount, browser or authority implementation is present here.
The lifecycle adapter supplies trusted owner context. The guest names no tenant.
"""
from dataclasses import dataclass


LAYOUT_REVISION = 'downloads-fs-v1'


@dataclass(frozen=True)
class DownloadBudget:
    schema: int
    workspace_disk_bytes: int
    downloads_allocation_bytes: int
    minimum_protected_free_bytes: int
    layout_revision: str


# Fixed operator-profile defaults selected for B. They are not measurements.
GIB = 1024 ** 3
MIB = 1024 ** 2
BUDGET_KEY = 'agent_platform.downloads'
DEFAULTS = {GIB: (128 * MIB, 128 * MIB),
            20 * GIB: (GIB, GIB), 40 * GIB: (2 * GIB, 2 * GIB),
            80 * GIB: (4 * GIB, 4 * GIB)}


def budget_mapping(budget):
    from dataclasses import asdict
    return asdict(budget)


def checked_budget(value):
    if not isinstance(value, dict) or set(value) != set(DownloadBudget.__dataclass_fields__):
        raise ValueError('invalid-context')
    if type(value['schema']) is not int or value['schema'] != 1:
        raise ValueError('invalid-context')
    for name in ('workspace_disk_bytes', 'downloads_allocation_bytes', 'minimum_protected_free_bytes'):
        if type(value[name]) is not int or value[name] <= 0:
            raise ValueError('invalid-context')
    if (value['layout_revision'] != LAYOUT_REVISION
            or value['downloads_allocation_bytes'] + value['minimum_protected_free_bytes'] >= value['workspace_disk_bytes']):
        raise ValueError('invalid-context')
    return DownloadBudget(**value)


def default_budget(workspace_bytes):
    if type(workspace_bytes) is not int or workspace_bytes not in DEFAULTS:
        raise ValueError('invalid-context')
    downloads, floor = DEFAULTS[workspace_bytes]
    return DownloadBudget(1, workspace_bytes, downloads, floor, LAYOUT_REVISION)


def budget_digest(budget):
    import hashlib
    import json
    return hashlib.sha256(json.dumps(budget_mapping(budget), sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def encode_budget(budget):
    import base64
    import json
    checked_budget(budget_mapping(budget))
    return base64.urlsafe_b64encode(json.dumps(budget_mapping(budget), sort_keys=True, separators=(',', ':')).encode()).decode().rstrip('=')


def decode_budget(command_line):
    import base64
    import json
    values = [part for part in command_line.split() if part == BUDGET_KEY or part.startswith(BUDGET_KEY + '=')]
    if len(values) != 1 or '=' not in values[0] or len(values[0]) > 2048:
        raise ValueError('invalid-context')
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('invalid-context')
            result[key] = value
        return result
    try:
        text = values[0].split('=', 1)[1]
        raw = base64.b64decode(text + '=' * (-len(text) % 4), altchars=b'-_', validate=True)
        return checked_budget(json.loads(raw, object_pairs_hook=pairs))
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValueError('invalid-context') from exc


def add_budget_argument(state, config):
    """Pure host config projection. No storage effect or guest authority input."""
    from uuid import UUID
    arguments = config.setdefault('boot-source', {}).setdefault('boot_args', '')
    if not isinstance(arguments, str) or any(part.startswith(BUDGET_KEY) for part in arguments.split()):
        raise ValueError('invalid-context')
    # Old isolated config test doubles have no disk context. A new guest with
    # no host budget still refuses Chrome; this does not enable an escape.
    if 'disk_identity' not in state:
        return
    owner = state.get('owner')
    if not isinstance(owner, dict) or set(owner) != {'tenant', 'subject', 'workspace'}:
        raise ValueError('invalid-context')
    try:
        if any(str(UUID(value)) != value for value in owner.values()):
            raise ValueError
        budget = default_budget(state['disk_identity']['bytes'])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError('invalid-context') from exc
    config['boot-source']['boot_args'] = (arguments + ' ' + BUDGET_KEY + '=' + encode_budget(budget)).strip()
