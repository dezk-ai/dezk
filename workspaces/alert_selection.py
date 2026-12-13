"""Protected forward alert selection and explicit runtime construction."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

from .alert_database import AlertConnectionFactory, alert_descriptor_for_service, read_alert_profile
from .alert_source import AlertSourceGuard, private
from .boot_identity import inodes, same_binding
from .firecracker import ProviderDenied
from .network_observation_selection import _pairs, absolute_syntax, publish_record, sync_directory
from .operator_records import BINDING, binding_checked, canonical, digest, identifier, read_record

REFUSAL = 'Alert launch or selection unavailable or conflicting.'
LAUNCH_FIELDS = {'schema', 'service', 'profile_path', 'selection_sha256', 'operator'}
FRESH_SELECTION_FIELDS = {'schema', 'service', 'backend', 'source', 'binding', 'fresh', 'operator'}


def actor(value):
    if type(value) is not str or not re.fullmatch(r'operator:[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}', value):
        raise ValueError('Invalid operator actor identifier.')


def sha(value):
    if type(value) is not str or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Invalid SHA-256 hex digest.')


def service_uid(source):
    uid = Path(source).parent.lstat().st_uid
    private(Path(source).parent, uid, directory=True)
    return uid


def read_private(path, uid, *, root_only=False):
    path = absolute_syntax(str(path))
    info = private(path, uid)
    if path.resolve(strict=True) != path or info.st_size > 16384 or (root_only and info.st_uid != 0):
        raise ValueError('Private record failed path, size, or owner check.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if os.fstat(fd) != info:
            raise ValueError('Private record changed while opening.')
        return json.loads(os.read(fd, 16385), object_pairs_hook=_pairs)
    finally:
        os.close(fd)


def budget_identity(path, uid):
    path = absolute_syntax(str(path))
    if path.resolve(strict=True) != path:
        raise ValueError('Budget path is not canonical.')
    info = private(path, uid, directory=True)
    if info.st_uid != uid or set(os.listdir(path)) != {'0', '1'}:
        raise ValueError('Budget directory layout or owner mismatch.')
    result = [[info.st_dev, info.st_ino]]
    for name in ('0', '1'):
        info = private(path / name, uid)
        if info.st_uid != uid:
            raise ValueError('Budget slot owner mismatch.')
        result.append([info.st_dev, info.st_ino])
    if result[1] == result[2]:
        raise ValueError('Budget slot files alias the same inode.')
    return result


def profile_binding(profile, uid):
    version = getattr(profile, 'schema_version', None)
    if type(version) is not int or version != 2:
        # Note: the open edition reads only version 2 profiles. A profile of an earlier version is one
        # that an extension's profile policy read (service_schema_current.former_profile_policies), and it gives its
        # own binding; an open tree reads none.
        former = getattr(profile, 'former_binding', None)
        if not callable(former):
            raise ValueError('Unsupported profile schema version.')
        return former(uid)
    result = {key: getattr(profile, key) for key in BINDING}
    result['schema_version'] = version
    result.update(
        budget_directory=profile.budget_directory,
        budget_identity=budget_identity(profile.budget_directory, uid),
    )
    return result


def further_receipt(schema):
    """docs/editions.md: the check of a further stored selection receipt ``schema`` that a named part of the
    ``providers`` registry gives (a mapping from a schema number to an object with ``checked(value, source, uid)``
    and ``profile_sha256(value)``), or None. The open tree has no such part, so a
    receipt of a further schema refuses; a commercial tree decides by its tree, not by the environment, and refuses
    when the part is missing. An application guard."""
    from .edition import COMMERCIAL, open_tree
    from .extensions import provided

    if open_tree():
        return None
    receipts = provided('alert_receipts', {'DEZK_EDITION': COMMERCIAL})
    return None if receipts is None else receipts.get(schema)


def checked_selection(value, source, uid):
    if type(value) is not dict or type(value.get('schema')) is not int:
        raise ValueError('Invalid alert selection payload.')
    if value['schema'] != 2:
        receipt = further_receipt(value['schema'])
        if receipt is None:
            raise ValueError('Unsupported alert selection schema.')
        return receipt.checked(value, source, uid)
    if (set(value) != FRESH_SELECTION_FIELDS
            or value['service'] != 'alert-notifier'
            or value['backend'] != 'postgresql'
            or value['source'] != str(source)):
        raise ValueError('Alert selection fields do not match expected service or source.')
    actor(value['operator'])
    binding = value['binding']
    if (type(binding) is not dict
            or set(binding) != BINDING | {'budget_directory', 'budget_identity', 'schema_version'}
            or type(binding['schema_version']) is not int
            or binding['schema_version'] != 2):
        raise ValueError('Invalid alert selection binding.')
    binding_checked({key: binding[key] for key in BINDING})
    path = absolute_syntax(binding['budget_directory'])
    expected_name = f"{binding['database_identity']}-{binding['store']}-{binding['epoch']}"
    if path.name != expected_name or inodes(binding['budget_identity']) != inodes(budget_identity(path, uid)):
        raise ValueError('Alert selection budget binding mismatch.')
    fresh = value['fresh']
    if type(fresh) is not dict or set(fresh) != {'profile_sha256', 'bootstrap'}:
        raise ValueError('Invalid alert fresh selection metadata.')
    sha(fresh['profile_sha256'])
    bootstrap = fresh['bootstrap']
    if type(bootstrap) is not dict or set(bootstrap) != {'attempt', 'request_sha256', 'outcome_sha256'}:
        raise ValueError('Invalid alert bootstrap receipt metadata.')
    absolute_syntax(bootstrap['attempt'])
    sha(bootstrap['request_sha256'])
    sha(bootstrap['outcome_sha256'])
    return value


def selection(source):
    source = absolute_syntax(str(source))
    uid = service_uid(source)
    if os.path.lexists(str(source) + '.recovery-pending.json'):
        raise ValueError('Pending recovery blocks alert selection.')
    marker = Path(str(source) + '.postgresql-selected.json')
    if not os.path.lexists(marker):
        if os.path.lexists(source) and not stat.S_ISREG(source.lstat().st_mode):
            raise ValueError('Alert source is not a regular file.')
        return None
    value = checked_selection(read_private(marker, uid), source, uid)
    private(source, uid, directory=True)
    if canonical(read_private(source / 'selection.json', uid)) != canonical(value):
        raise ValueError('Inner alert selection conflicts with marker.')
    return value


def launch_path(state):
    return absolute_syntax(str(state)) / 'pins/alert-database.json'


def read_launch(state):
    path = launch_path(state)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Launch pins directory must be root-owned mode 0700.')
    value = read_private(path, os.geteuid() or 1, root_only=True)
    if (type(value) is not dict
            or set(value) != LAUNCH_FIELDS
            or type(value['schema']) is not int
            or value['schema'] != 1
            or value['service'] != 'alert-notifier'):
        raise ValueError('Invalid alert launch pin.')
    sha(value['selection_sha256'])
    actor(value['operator'])
    absolute_syntax(value['profile_path'])
    return value


def check_alert_launch(state, explicit_profile=None):
    try:
        if os.geteuid() != 0:
            raise ValueError('Root identity required to check alert launch.')
        state = absolute_syntax(str(state))
        source = state / 'alerts/alerts.sqlite3'
        pin = launch_path(state)
        if os.path.lexists(state / 'pins/alert-database-selection.pending'):
            raise ValueError('Alert database selection is pending.')
        if not os.path.lexists(source.parent):
            if os.path.lexists(pin) or explicit_profile is not None:
                raise ValueError('Unexpected alert pin or explicit profile without source directory.')
            return None
        value = selection(source)
        if value is None:
            if os.path.lexists(pin) or explicit_profile is not None:
                raise ValueError('Unexpected alert pin or explicit profile without selection.')
            return None
        launch = read_launch(state)
        if (digest(value) != launch['selection_sha256']
                or (explicit_profile is not None and str(explicit_profile) != launch['profile_path'])):
            raise ValueError('Alert launch pin conflicts with selection or explicit profile.')
        uid = service_uid(source)
        fd = alert_descriptor_for_service(launch['profile_path'], expected_uid=uid)
        try:
            _check_fresh_profile(value, fd)
            factory = AlertConnectionFactory(fd, expected_uid=uid)
            try:
                if not same_binding(profile_binding(factory.profile, uid), value['binding']):
                    raise ValueError('Alert launch profile binding mismatch.')
                backend = factory.open_backend()
                backend.close()
            finally:
                factory.close()
        finally:
            os.close(fd)
        if canonical(selection(source)) != canonical(value) or read_launch(state) != launch:
            raise ValueError('Alert selection or launch pin changed during check.')
        return Path(launch['profile_path'])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, ProviderDenied):
        raise ProviderDenied(REFUSAL) from None


class SelectedAlertStore:
    def __init__(self, backend, factory, guard):
        self.backend = backend
        self.factory = factory
        self.guard = guard

    def operations(self, *, readonly=False):
        return self.backend.operations(readonly=readonly)

    def close(self):
        try:
            self.backend.close()
        finally:
            try:
                self.factory.close()
            finally:
                self.guard.close()


def open_alert_store(directory, profile_fd, selection_sha256):
    """Open the selected PostgreSQL notification records; no SQLite file exists (ADR 0198)."""
    if profile_fd is None or selection_sha256 is None:
        raise ProviderDenied(
            'Member notifications need their PostgreSQL profile; the alert service does not start without it.'
        )
    factory = guard = None
    try:
        from .alert_notifier import _private_directory

        root = _private_directory(directory)
        source = root / 'alerts.sqlite3'
        sha(selection_sha256)
        guard = AlertSourceGuard(source, allow_selected=True)
        selected = selection(source)
        if selected is None or digest(selected) != selection_sha256:
            raise ValueError('Alert selection missing or digest mismatch.')
        _check_fresh_profile(selected, profile_fd)
        factory = AlertConnectionFactory(profile_fd, expected_uid=os.geteuid())
        if not same_binding(profile_binding(factory.profile, os.geteuid()), selected['binding']):
            raise ValueError('Alert profile binding mismatch.')
        backend = factory.open_backend()
        result = SelectedAlertStore(backend, factory, guard)
        factory = guard = None
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, ProviderDenied):
        raise ProviderDenied(REFUSAL) from None
    finally:
        if factory is not None:
            factory.close()
        if guard is not None:
            guard.close()


def _check_fresh_profile(selected, descriptor):
    if selected['schema'] == 2:
        expected = selected['fresh']['profile_sha256']
    else:
        # A further receipt names its own profile digest, or none (:func:`further_receipt`); the selection checks
        # the receipt before this.
        receipt = further_receipt(selected['schema'])
        expected = None if receipt is None else receipt.profile_sha256(selected)
    if expected is not None and hashlib.sha256(os.pread(descriptor, 16385, 0)).hexdigest() != expected:
        raise ValueError('Alert profile digest mismatch.')


def _fresh_exclusion(exclusion, state):
    """The state lease of ``state`` and the current check of a selection without a fresh creation.
    This is an operator-only call. Runtime consumers never import these owners. A launch service gives both when
    ``exclusion`` is a complete stopped source proof (part ``stopped_source``); without one no exclusion is one."""
    from workspaces.extensions import launch_part

    stopped = launch_part('stopped_source')
    if stopped is None:
        raise ProviderDenied('Actual complete stopped source proof required; normal restart is insufficient.')
    return stopped(exclusion, state)


def _fresh_record(path, value, uid=0):
    """Finish only these exact bytes, including a prior lost durability reply."""
    if os.path.lexists(path):
        if canonical(read_private(path, uid or 1, root_only=uid == 0)) != canonical(value):
            raise ValueError('Existing fresh selection record conflicts.')
    else:
        publish_record(path, value)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = private(path, uid or 1)
        if os.fstat(fd) != info or os.pread(fd, 16385, 0) != canonical(value):
            raise ValueError('Fresh selection record changed or content mismatch.')
        if info.st_uid != uid:
            os.fchown(fd, uid, uid)
        os.fsync(fd)
    finally:
        os.close(fd)
    sync_directory(path.parent)


@contextmanager
def _fresh_alert_database(operator, profile):
    """Lock the fixed current model set; never accept caller SQL or table names."""
    from scripts.current_database_snapshot import authority
    from .runtime_postgresql_schema import schema_fingerprint
    from .service_schema_current import CurrentAlertStore

    if (not isinstance(operator, psycopg.Connection)
            or not operator.autocommit
            or operator.info.transaction_status != TransactionStatus.IDLE
            or (operator.info.host, operator.info.port) != (profile.host, profile.port)
            or not operator.pgconn.ssl_in_use):
        raise ValueError('Invalid operator PostgreSQL connection for fresh alert selection.')
    metadata = authority('alert-notifier', include_migrations=True)
    with operator.transaction():
        operator.execute("SET LOCAL lock_timeout='1s'")
        operator.execute("SET LOCAL statement_timeout='30s'")
        operator.execute("SET LOCAL transaction_timeout='30s'")
        operator.execute('SET LOCAL search_path=pg_catalog,alert_notifier')
        role, session, database = operator.execute('SELECT current_user,session_user,current_database()').fetchone()
        if role != session or role == profile.user or database != profile.database:
            raise ValueError('Operator session role or database conflicts with runtime profile.')
        tables = metadata['tables']
        operator.execute(
            sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(
                sql.SQL(',').join(sql.Identifier('alert_notifier', name) for name in sorted(tables))
            )
        )
        present = operator.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='alert_notifier' AND c.relkind IN ('r','p','v','m','f')"
        ).fetchall()
        if {row[0] for row in present} != set(tables):
            raise ValueError('Alert schema tables do not match authority.')
        applied = set(operator.execute('SELECT app,name FROM alert_notifier.django_migrations').fetchall())
        if not {tuple(row) for row in metadata['migrations']} <= applied:
            raise ValueError('Alert schema missing required migrations.')
        policy = CurrentAlertStore.schema_policy
        if schema_fingerprint(operator, policy.queries) != policy.fingerprint:
            raise ValueError('Alert schema fingerprint mismatch.')
        owners = operator.execute(
            "SELECT DISTINCT c.relowner,n.nspowner,r.rolcanlogin,r.rolsuper FROM pg_class c "
            "JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_roles r ON r.oid=c.relowner "
            "WHERE n.nspname='alert_notifier' AND c.relkind IN ('r','S')"
        ).fetchall()
        if len(owners) != 1 or owners[0][0] != owners[0][1] or owners[0][2:] != (False, False):
            raise ValueError('Alert schema relation ownership check failed.')
        rows = operator.execute(
            'SELECT store,database_identity,schema_version,epoch,runtime_role,next_position '
            'FROM alert_notifier.configuration'
        ).fetchall()
        expected = (profile.store, profile.database_identity, 2, profile.epoch, profile.user, 0)
        if len(rows) != 1 or (str(rows[0][0]), str(rows[0][1]), *rows[0][2:]) != expected:
            raise ValueError('Alert configuration row mismatch.')
        for name in set(tables) - {'configuration', 'django_migrations'}:
            if operator.execute(
                sql.SQL('SELECT 1 FROM {} LIMIT 1').format(sql.Identifier('alert_notifier', name))
            ).fetchone():
                raise ValueError(f'Fresh alert table {name} is non-empty.')
        yield


def select_fresh_alert_source(
    state, profile_path, operator, attempt, *, service_uid, operator_identity,
    exclusion, audit, bootstrap_attempt=None, reconcile=False,
):
    """Select empty current state under stopped-writer or genuine new-creation authority."""
    fd = lease = guard = None
    record = None
    try:
        # Note: the composer of the operator record, resolved before any effect.
        from scripts.current_database_creation import FreshCurrentDatabaseCreation
        from scripts.desktop_runtime import launch_record, launch_records

        records = launch_records()
        if os.geteuid() != 0 or type(reconcile) is not bool:
            raise ValueError('Root identity and boolean reconcile flag required.')
        actor(operator_identity)
        state = absolute_syntax(str(state))
        profile_path = absolute_syntax(str(profile_path))
        attempt = absolute_syntax(str(attempt))
        identifier(attempt.name)
        private(attempt, 1, directory=True)
        if attempt.resolve(strict=True) != attempt or attempt.lstat().st_uid != 0:
            raise ValueError('Attempt directory must be canonical and root-owned.')
        source = state / 'alerts/alerts.sqlite3'
        uid = service_uid
        if (type(uid) is not int
                or not 0 < uid < 2**32 - 1
                or private(source.parent, uid, directory=True).st_uid != uid):
            raise ValueError('Invalid alert service uid or source directory owner.')
        creation = exclusion if type(exclusion) is FreshCurrentDatabaseCreation else None
        if creation is not None and creation.operator != operator_identity:
            raise ValueError('Creation operator does not match operator identity.')
        if creation is not None:
            lease = creation.selection_lease('alert-notifier', state, profile_path, service_uid=uid)

            def held():
                creation.check_selection('alert-notifier', state, profile_path, service_uid=uid)
        else:
            lease, held = _fresh_exclusion(exclusion, state)
        fd = alert_descriptor_for_service(profile_path, expected_uid=uid)
        profile = read_alert_profile(fd, expected_uid=uid)
        if profile.schema_version != 2:
            raise ValueError('Alert profile schema version must be 2.')
        bootstrap = absolute_syntax(str(bootstrap_attempt or state / 'attempts/alert-notifier'))
        if bootstrap.resolve(strict=True) != bootstrap or private(bootstrap, 1, directory=True).st_uid != 0:
            raise ValueError('Bootstrap attempt directory must be canonical and root-owned.')
        request = read_record(bootstrap / 'request.json')
        reserved = read_record(bootstrap / 'reserved-outcome.json')
        complete = read_record(bootstrap / 'outcome.json')
        public = asdict(profile)
        public.pop('password')
        request_fields = {'schema', 'operation', 'service', 'operator', 'binding'}
        if (type(request) is not dict
                or set(request) not in (request_fields, request_fields | {'instance', 'namespace'})
                or ('instance' in request
                    and (request['instance'], request['namespace']) != ('alert-notifier', 'alert_notifier'))
                or type(request['schema']) is not int
                or request['schema'] != 1
                or request['operation'] != 'bootstrap'
                or request['service'] != 'alert-notifier'
                or request['binding'] != public):
            raise ValueError('Bootstrap request conflicts with alert profile.')
        actor(request['operator'])
        if (reserved != dict(schema=1, state='unknown', request_sha256=digest(request))
                or complete != dict(schema=1, state='complete', request_sha256=digest(request))):
            raise ValueError('Bootstrap outcome records do not match request.')
        value = dict(
            schema=2,
            service='alert-notifier',
            backend='postgresql',
            source=str(source),
            binding=profile_binding(profile, uid),
            operator=operator_identity,
            fresh=dict(
                profile_sha256=hashlib.sha256(os.pread(fd, 16385, 0)).hexdigest(),
                bootstrap=dict(
                    attempt=str(bootstrap),
                    request_sha256=digest(request),
                    outcome_sha256=digest(complete),
                ),
            ),
        )
        checked_selection(value, source, uid)
        action = dict(
            schema=1,
            service='alert-notifier',
            operation='select-fresh',
            operator=operator_identity,
            profile_path=str(profile_path),
            selection_sha256=digest(value),
        )
        record = launch_record(
            'database-select-fresh',
            dict(operator=operator_identity, request=attempt.name, selection=digest(action), state=str(state)),
            records,
        )
        pending = state / 'pins/alert-database-selection.pending'
        pin = launch_path(state)
        if private(pin.parent, 1, directory=True).st_uid != 0:
            raise ValueError('Pins directory must be root-owned.')
        marker = Path(str(source) + '.postgresql-selected.json')
        replay = os.path.lexists(attempt / 'request.json')
        if replay:
            if (not reconcile
                    or read_record(attempt / 'request.json') != action
                    or any(path.name not in {'request.json', 'reserved-outcome.json', 'outcome.json'}
                           for path in attempt.iterdir())):
                raise ValueError('Replay attempt conflicts with action or directory layout.')
            if (os.path.lexists(attempt / 'reserved-outcome.json')
                    and read_record(attempt / 'reserved-outcome.json')
                    != dict(schema=1, state='unknown', request_sha256=digest(action))):
                raise ValueError('Replay reserved outcome mismatch.')
        elif any(attempt.iterdir()) or any(os.path.lexists(path) for path in (source, marker, pending, pin)):
            raise ValueError('Fresh selection refused: existing attempt or selection artifacts found.')
        if os.path.lexists(str(source) + '.recovery-pending.json'):
            raise ValueError('Pending recovery blocks fresh alert selection.')
        events = audit.events(record)
        allowed = (('reserved',), ('reserved', 'unknown'), ('reserved', 'succeeded'), ('reserved', 'unknown', 'succeeded'))
        if not replay and reconcile and events in (('reserved',), ('reserved', 'unknown')):
            replay = True
        if (replay and events not in allowed) or (not replay and events):
            raise ValueError('Audit event state conflicts with selection mode.')

        def check():
            held()
            _check_fresh_profile(value, fd)
            if os.fstat(fd) != profile_path.lstat():
                raise ValueError('Alert profile file changed during selection.')

        check()
        factory = AlertConnectionFactory(fd, expected_uid=uid)
        try:
            backend = factory.open_backend()
            backend.close()
        finally:
            factory.close()
        with _fresh_alert_database(operator, profile):
            check()
            if not replay:
                if audit.reserve(record) != record['request'] or audit.events(record) != ('reserved',):
                    raise ValueError('Audit reservation failed.')
            _fresh_record(attempt / 'request.json', action)
            _fresh_record(
                attempt / 'reserved-outcome.json',
                dict(schema=1, state='unknown', request_sha256=digest(action)),
            )
            _fresh_record(pending, action)
            guard = AlertSourceGuard(source, service_uid=uid, exclusive=True, allow_selected=True)
            if not os.path.lexists(source):
                source.mkdir(mode=0o700)
                os.chown(source, uid, uid)
                sync_directory(source.parent)
            if private(source, uid, directory=True).st_uid != uid:
                raise ValueError('Alert source directory owner mismatch.')
            _fresh_record(source / 'selection.json', value, uid)
            _fresh_record(marker, value, uid)
            launch = dict(
                schema=1,
                service='alert-notifier',
                profile_path=str(profile_path),
                selection_sha256=digest(value),
                operator=operator_identity,
            )
            _fresh_record(pin, launch)
            check()
        factory = AlertConnectionFactory(fd, expected_uid=uid)
        try:
            backend = factory.open_backend()
            backend.close()
        finally:
            factory.close()
        if read_launch(state) != launch or selection(source) != value:
            raise ValueError('Post-selection verification mismatch.')
        check()
        events = audit.events(record)
        if events not in allowed:
            raise ValueError('Unexpected audit events after selection.')
        if events[-1] != 'succeeded':
            audit.outcome(record, record['request'], 'succeeded')
        if audit.events(record) not in (('reserved', 'succeeded'), ('reserved', 'unknown', 'succeeded')):
            raise ValueError('Audit succeeded outcome not recorded.')
        _fresh_record(
            attempt / 'outcome.json',
            dict(schema=1, state='complete', request_sha256=digest(action)),
        )
        if read_record(pending) != action:
            raise ValueError('Pending marker conflicts before removal.')
        check()
        guard.close()
        guard = None
        pending.unlink()
        sync_directory(pending.parent)
        check()
        check_alert_launch(state, profile_path)
        return marker
    except (
        OSError, ValueError, TypeError, KeyError, AttributeError,
        UnicodeError, RecursionError, psycopg.Error, ProviderDenied,
    ):
        if record is not None:
            try:
                if audit.events(record) == ('reserved',):
                    audit.outcome(record, record['request'], 'unknown')
            except (OSError, ValueError, TypeError, KeyError, AttributeError, ProviderDenied):
                pass
        raise ProviderDenied(REFUSAL) from None
    finally:
        if guard is not None:
            guard.close()
        if fd is not None:
            os.close(fd)
        if lease is not None:
            os.close(lease)
