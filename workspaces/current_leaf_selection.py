"""Fixed fresh-current leaf selection; no historical transfer or recovery authority."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import os
from pathlib import Path
import re
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

from .firecracker import ProviderDenied
from .network_observation_fence import (
    ObservationSourceGuard, fresh_pending_path, marker_path, private, recovery_pending_path, source_path,
)
from .network_observation_selection import absolute_syntax, canonical, sync_directory
from .boot_identity import same_binding

REFUSAL = 'Genuine fresh current leaf selection required.'
FIELDS = {'schema', 'service', 'backend', 'source', 'binding', 'fresh', 'operator'}


def _observation_family():
    from .network_observation_database import ObservationConnectionFactory, read_observation_profile
    from .network_observation_selection import BINDING_FIELDS, validate_binding
    from .service_schema_current import CurrentNetworkObservationStore
    return read_observation_profile, ObservationConnectionFactory, BINDING_FIELDS, validate_binding, CurrentNetworkObservationStore


def _observation_launch(state_root, profile_path):
    from .network_observation_launch import check_observation_launch
    check_observation_launch(state_root, profile_path)


# Built-in fresh leaf selections, keyed by service name: stored source and launch paths (`paths`),
# profile/factory/binding/store loader (`family`), configuration row extra column (`extra`),
# probe opener (`open`), and post-selection launch check (`launch`). Registered extensions may add
# entries in the same shape; unknown services raise ValueError.
CORE_LEAVES = {
    'network-observation': {
        'paths': ('hostname-egress/network-observations.sqlite3', 'hostname-egress/network-observation-launch.json'),
        'family': _observation_family,
        'extra': lambda profile: ('capacity', profile.capacity),
        'open': lambda factory: factory.open_store(),
        'launch': _observation_launch,
    },
}


def _leaves():
    from .extensions import provided
    added = provided('leaves')
    return {**({} if added is None else added), **CORE_LEAVES}


def _leaf(service):
    leaf = _leaves().get(service)
    if leaf is None:
        raise ValueError
    return leaf


def _family(service):
    return _leaf(service)['family']()


def current_binding(profile, service):
    from .network_observation_selection import budget_identity
    _, _, fields, validate, _ = _family(service)
    if type(profile.schema_version) is not int or profile.schema_version != 2:
        raise ValueError
    value = {key: getattr(profile, key) for key in fields - {'budget_identity'}}
    value['budget_identity'] = budget_identity(profile.budget_directory)
    validate(value)
    return dict(value, schema_version=2)


def validate_fresh_receipt(value, source, service):
    _, _, fields, validate, _ = _family(service)
    if (type(value) is not dict or set(value) != FIELDS or type(value['schema']) is not int
            or value['schema'] != 3 or value['service'] != service or value['backend'] != 'postgresql'
            or value['source'] != str(source_path(source)) or type(value['binding']) is not dict
            or set(value['binding']) != fields | {'schema_version'}
            or type(value['binding']['schema_version']) is not int or value['binding']['schema_version'] != 2
            or type(value['operator']) is not str
            or not re.fullmatch('operator:[A-Za-z0-9_.@-]{1,96}', value['operator'])):
        raise ValueError
    validate({key: item for key, item in value['binding'].items() if key != 'schema_version'})
    fresh = value['fresh']
    if (type(fresh) is not dict or set(fresh) != {'profile_sha256', 'bootstrap'}
            or type(fresh['bootstrap']) is not dict
            or set(fresh['bootstrap']) != {'attempt', 'request_sha256', 'outcome_sha256'}):
        raise ValueError
    absolute_syntax(fresh['bootstrap']['attempt'])
    for digest in (fresh['profile_sha256'], fresh['bootstrap']['request_sha256'], fresh['bootstrap']['outcome_sha256']):
        if type(digest) is not str or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError
    return value


def check_current_profile(receipt, profile, descriptor, service):
    if (not same_binding(current_binding(profile, service), receipt['binding'])
            or receipt['fresh']['profile_sha256'] != hashlib.sha256(os.pread(descriptor, 16385, 0)).hexdigest()):
        raise ValueError


def _bootstrap(attempt, profile, service, namespace):
    from .operator_records import digest, read_record
    private(attempt, directory=True)
    if attempt.resolve(strict=True) != attempt or attempt.lstat().st_uid != 0:
        raise ValueError
    request = read_record(attempt/'request.json')
    reserved, outcome = (read_record(attempt/name) for name in ('reserved-outcome.json', 'outcome.json'))
    public = asdict(profile); public.pop('password')
    fields = {'schema', 'operation', 'service', 'operator', 'binding'}
    if (type(request) is not dict or set(request) not in (fields, fields | {'instance', 'namespace'})
            or type(request['schema']) is not int or request['schema'] != 1
            or request['operation'] != 'bootstrap' or request['service'] != service or request['binding'] != public
            or type(request['operator']) is not str
            or not re.fullmatch('operator:[A-Za-z0-9_.@-]{1,128}', request['operator'])
            or 'instance' in request and (request['instance'], request['namespace']) != (service, namespace)):
        raise ValueError
    if (reserved != dict(schema=1, state='unknown', request_sha256=digest(request))
            or outcome != dict(schema=1, state='complete', request_sha256=digest(request))):
        raise ValueError
    return dict(attempt=str(attempt), request_sha256=digest(request), outcome_sha256=digest(outcome))


@contextmanager
def _empty_current_database(operator, profile, service):
    from scripts.current_database_snapshot import authority
    from .runtime_postgresql_schema import schema_fingerprint
    from .transfer_operator_login import checked_operator_login
    if (not isinstance(operator, psycopg.Connection) or not operator.autocommit
            or operator.info.transaction_status != TransactionStatus.IDLE
            or (operator.info.host, operator.info.port) != (profile.host, profile.port)
            or not operator.pgconn.ssl_in_use or operator.info.get_parameters().get('sslmode') != 'verify-full'):
        raise ValueError
    checked_operator_login(operator, database=profile.database, runtime_role=profile.user)
    _, _, _, _, current = _family(service)
    policy = current.schema_policy
    metadata = authority(service, include_migrations=True)
    schema, tables = policy.schema, metadata['tables']
    with operator.transaction():
        operator.execute("SET LOCAL lock_timeout='1s'")
        operator.execute("SET LOCAL statement_timeout='30s'")
        operator.execute("SET LOCAL transaction_timeout='30s'")
        operator.execute(sql.SQL('SET LOCAL search_path=pg_catalog,{}').format(sql.Identifier(schema)))
        operator.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(sql.SQL(',').join(
            sql.Identifier(schema, name) for name in sorted(tables))))
        found = operator.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname=%s AND c.relkind IN ('r','p','v','m','f')", (schema,)).fetchall()
        if {row[0] for row in found} != set(tables): raise ValueError
        applied = set(operator.execute(sql.SQL('SELECT app,name FROM {}').format(
            sql.Identifier(schema, 'django_migrations'))).fetchall())
        if not {tuple(row) for row in metadata['migrations']} <= applied: raise ValueError
        if schema_fingerprint(operator, policy.queries) != policy.fingerprint: raise ValueError
        owners = operator.execute('SELECT DISTINCT c.relowner,n.nspowner,r.rolcanlogin,r.rolsuper FROM pg_class c '
            'JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_roles r ON r.oid=c.relowner '
            "WHERE n.nspname=%s AND c.relkind IN ('r','S')", (schema,)).fetchall()
        if len(owners) != 1 or owners[0][0] != owners[0][1] or owners[0][2:] != (False, False): raise ValueError
        extra = _leaf(service)['extra'](profile)
        rows = operator.execute(sql.SQL('SELECT store,database_identity,schema_version,{},runtime_role FROM {}').format(
            sql.Identifier(extra[0]), sql.Identifier(schema, 'configuration'))).fetchall()
        if rows != [(UUID(profile.store), UUID(profile.database_identity), 2, extra[1], profile.user)]: raise ValueError
        for name in set(tables) - {'configuration', 'django_migrations'}:
            if operator.execute(sql.SQL('SELECT 1 FROM {} LIMIT 1').format(sql.Identifier(schema, name))).fetchone():
                raise ValueError
        yield


def select_fresh_leaf_source(state_root, profile_path, operator, attempt, *, service, creation, audit, bootstrap_attempt,
                             records=None):
    """One root preparation attempt; a partial result is retained for inspection. ``records`` is the record composer
    that the caller resolved (``scripts.desktop_runtime.launch_records``); without it this call resolves it first,
    before any effect. The tree decides: a commercial tree without a composer refuses
    (``ProviderDenied``) and never sends the bare open fields."""
    descriptor = lease = guard = factory = None
    record = None
    try:
        from .edition import open_tree
        if records is None:
            from scripts.desktop_runtime import launch_records
            records = launch_records()
        if not open_tree() and not callable(getattr(records, 'launch_record', None)):
            raise ValueError
        from scripts.current_database_creation import FreshCurrentDatabaseCreation
        from .alert_selection import _fresh_record
        from .operator_records import digest
        if (os.geteuid() != 0 or type(creation) is not FreshCurrentDatabaseCreation
                or service not in _leaves()): raise ValueError
        state = absolute_syntax(str(state_root))
        path = absolute_syntax(str(profile_path))
        attempt = absolute_syntax(str(attempt))
        if str(UUID(attempt.name)) != attempt.name: raise ValueError
        private(attempt, directory=True)
        if attempt.resolve(strict=True) != attempt or attempt.lstat().st_uid != 0 or any(attempt.iterdir()): raise ValueError
        leaf = _leaf(service)
        read, make_factory, _, _, current = leaf['family']()
        lease = creation.selection_lease(service, state, path, service_uid=0)
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        profile = read(descriptor)
        receipt = dict(schema=3, service=service, backend='postgresql', source=str(state/leaf['paths'][0]),
            binding=current_binding(profile, service), operator=creation.operator,
            fresh=dict(profile_sha256=hashlib.sha256(os.pread(descriptor, 16385, 0)).hexdigest(),
                bootstrap=_bootstrap(absolute_syntax(str(bootstrap_attempt)), profile, service, current.schema_policy.schema)))
        source = source_path(Path(receipt['source']))
        private(source.parent, directory=True)
        if source.parent.lstat().st_uid != 0: raise ValueError
        validate_fresh_receipt(receipt, source, service)
        marker, pending, launch = marker_path(source), fresh_pending_path(source), state/leaf['paths'][1]
        if any(os.path.lexists(p) for p in (source, marker, pending, launch, recovery_pending_path(source))): raise ValueError
        def check():
            creation.check_selection(service, state, path, service_uid=0)
            check_current_profile(receipt, profile, descriptor, service)
            if os.fstat(descriptor) != path.lstat(): raise ValueError
        def probe():
            nonlocal factory
            factory = make_factory(descriptor)
            backend = leaf['open'](factory)
            backend.close(); factory.close(); factory = None
        check(); probe()
        action = dict(schema=1, service=service, operation='select-fresh', operator=creation.operator,
            profile_path=str(path), selection_sha256=digest(receipt))
        # Note: the operator record is the record sink's; this selection gives its outcome fields (the
        # digest of its action and the state root), whose request orders the reserve and the finish. An open tree's
        # sink records nothing.
        fields = dict(operator=creation.operator, request=attempt.name, service=service,
                      selection=digest(action), state=str(state))
        record = fields if open_tree() else records.launch_record('database-selection', fields)
        if audit.events(record) or audit.reserve(record) != record['request'] or audit.events(record) != ('reserved',):
            raise ValueError
        _fresh_record(attempt/'request.json', action)
        _fresh_record(attempt/'reserved-outcome.json', dict(schema=1, state='unknown', request_sha256=digest(action)))
        guard = ObservationSourceGuard(source, exclusive=True)
        _fresh_record(pending, action)
        with _empty_current_database(operator, profile, service):
            check()
            source.mkdir(mode=0o700); sync_directory(source.parent)
            _fresh_record(source/'selection.json', receipt)
            _fresh_record(marker, receipt)
            _fresh_record(launch, dict(schema=1, service=service, profile_path=str(path),
                selection_sha256=digest(receipt), operator=creation.operator))
            check()
        probe(); check()
        audit.outcome(record, record['request'], 'succeeded')
        if audit.events(record) != ('reserved', 'succeeded'): raise ValueError
        _fresh_record(attempt/'outcome.json', dict(schema=1, state='complete', request_sha256=digest(action)))
        check()
        guard.close(); guard = None
        pending.unlink(); sync_directory(pending.parent)
        leaf['launch'](state, path)
        return marker
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, psycopg.Error, ProviderDenied):
        if record is not None:
            try:
                if audit.events(record) == ('reserved',): audit.outcome(record, record['request'], 'unknown')
            except (OSError, ValueError, TypeError, KeyError, AttributeError, ProviderDenied): pass
        raise ProviderDenied(REFUSAL) from None
    finally:
        if factory is not None: factory.close()
        if guard is not None: guard.close()
        if descriptor is not None: os.close(descriptor)
        if lease is not None: os.close(lease)
