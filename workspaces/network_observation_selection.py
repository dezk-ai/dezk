"""Closed observation backend selection; no SQLite fallback after selection."""
import json
import os
from pathlib import Path
import re
from uuid import UUID

from .firecracker import ProviderDenied
from .network_observation_fence import ObservationSourceGuard, marker_path, private, source_path, recovery_pending_path, fresh_pending_path
from .runtime_postgresql_primitives import _pairs
from .boot_identity import inodes

REFUSAL = 'Observation storage selection unavailable or conflicting.'
BINDING_FIELDS = {'database', 'user', 'host', 'port', 'database_identity', 'store', 'capacity',
                  'budget_directory', 'budget_identity'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def budget_identity(path):
    directory = Path(path)
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError
    info = private(directory, directory=True)
    values = [[info.st_dev, info.st_ino]]
    if set(os.listdir(directory)) != {'0', '1'}:
        raise ValueError
    for index in range(2):
        slot = private(directory / str(index))
        values.append([slot.st_dev, slot.st_ino])
    return values


def _uuid(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError


def absolute_syntax(value):
    if (type(value) is not str or not Path(value).is_absolute() or str(Path(value)) != value
            or '..' in Path(value).parts):
        raise ValueError
    return Path(value)


def archived_binding(value):
    if (type(value) is not dict or set(value) != BINDING_FIELDS
            or value['host'] != '127.0.0.1' or type(value['port']) is not int or not 1 <= value['port'] <= 65535
            or type(value['capacity']) is not int or not 1 <= value['capacity'] <= 2**31 - 1
            or any(type(value[key]) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}', value[key])
                   for key in ('database', 'user'))):
        raise ValueError
    for key in ('database_identity', 'store'):
        _uuid(value[key])
    if (absolute_syntax(value['budget_directory']).name != value['database_identity'] + '-' + value['store']
            or type(value['budget_identity']) is not list or len(value['budget_identity']) != 3
            or any(type(pair) is not list or len(pair) != 2 or any(type(i) is not int or i < 0 for i in pair)
                   for pair in value['budget_identity'])
            or len({tuple(pair) for pair in value['budget_identity']}) != 3):
        raise ValueError


def validate_binding(value):
    archived_binding(value)
    if inodes(value['budget_identity']) != inodes(budget_identity(value['budget_directory'])):
        raise ValueError


def further_receipt(schema):
    """The check of a further stored selection receipt ``schema`` that a named part gives (an object with
    ``checked(value, source)`` and ``profile_checked(receipt, profile, descriptor)``), or None. The open tree has
    no such part, so it reads only the schema 3 receipt of a fresh selection and refuses every other receipt."""
    from .extensions import provided
    checks = provided('receipt_schemas')
    return None if checks is None else checks.get(schema)


def read_receipt(record, source):
    private(record)
    descriptor = os.open(record, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        data = os.read(descriptor, 16385)
        if len(data) > 16384:
            raise ValueError
        value = json.loads(data, object_pairs_hook=_pairs)
        if type(value) is not dict or type(value.get('schema')) is not int:
            raise ValueError
        if value['schema'] == 3:
            from .current_leaf_selection import validate_fresh_receipt
            return validate_fresh_receipt(value, source, 'network-observation')
        receipt = further_receipt(value['schema'])
        if receipt is None:
            raise ValueError
        return receipt.checked(value, source)
    finally:
        os.close(descriptor)


def check_blocker(source, receipt):
    private(source, directory=True)
    if read_receipt(Path(source) / 'selection.json', source) != receipt:
        raise ValueError


def sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def publish_record(path, value):
    """Publish once. An uncertain fsync never removes the published marker."""
    temporary = path.with_name(path.name + '.new')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(canonical(value)); output.flush(); os.fsync(output.fileno())
        os.link(temporary, path, follow_symlinks=False)
        temporary.unlink()
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def observation_configuration(path, profile_fd=None):
    """Trusted launcher validation without opening a database connection.

    Observations have no SQLite store to fall back to.
    Without a profile and a selection the result is empty: generations record no observation.
    A selection without its profile, or a profile without a selection, refuses.
    """
    try:
        path = source_path(path)
        if os.path.lexists(recovery_pending_path(path)) or os.path.lexists(fresh_pending_path(path)):
            raise ValueError
        if profile_fd is None and not os.path.lexists(marker_path(path)):
            return {}
        if profile_fd is None or not os.path.lexists(marker_path(path)):
            raise ValueError
        from .network_observation_database import read_observation_profile
        receipt = read_receipt(marker_path(path), path)
        profile = read_observation_profile(profile_fd)
        if receipt['schema'] == 3:
            from .current_leaf_selection import check_current_profile
            check_current_profile(receipt, profile, profile_fd, 'network-observation')
        else:
            further = further_receipt(receipt['schema'])
            if further is None:
                raise ValueError
            further.profile_checked(receipt, profile, profile_fd)
        check_blocker(path, receipt)
        return {'observation_store': str(path), 'observation_profile_fd': profile_fd}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        raise ProviderDenied(REFUSAL) from None


class _SelectedStore:
    def __init__(self, store, factory, guard):
        self.store, self.factory, self.guard = store, factory, guard

    def record(self, **kwargs):
        return self.store.record(**kwargs)

    def record_batch(self, entries):
        return self.store.record_batch(entries)

    def report(self, tenant, **kwargs):
        return self.store.report(tenant, **kwargs)

    def expire(self, before):
        return self.store.expire(before)

    def close(self):
        try:
            self.store.close()
        finally:
            try:
                self.factory.close()
            finally:
                self.guard.close()


def open_observation_store(path, profile_fd=None):
    guard = ObservationSourceGuard(path)
    factory = None
    try:
        if 'observation_profile_fd' not in observation_configuration(guard.path, profile_fd):
            raise ProviderDenied(REFUSAL)
        from .network_observation_database import ObservationConnectionFactory
        factory = ObservationConnectionFactory(profile_fd)
        store = factory.open_store()
        result = _SelectedStore(store, factory, guard)
        guard = factory = None
        return result
    finally:
        if factory is not None:
            factory.close()
        if guard is not None:
            guard.close()
