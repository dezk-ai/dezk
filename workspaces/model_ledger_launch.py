"""Trusted namespace allocation and model worker selection.

The caller admits the owner/run and selects a protected service profile.
This module does not select a transferred source or activate a demo launch pin.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
from uuid import UUID

import psycopg

from .admission_owner import owner_checked
from .alert_selection import actor, profile_binding, read_private, sha
from .boot_identity import same_binding
from .firecracker import ProviderDenied
from .model_broker import ModelLedger
from .model_ledger_database import ModelLedgerConnectionFactory
from .model_ledger_namespace import TABLES, namespace_for_run, target
from .model_ledger_source import ModelLedgerSourceGuard, private
from .model_protocol import MAX_ROUNDS
from .network_observation_selection import absolute_syntax, publish_record, sync_directory
from .operator_records import BINDING, canonical, digest, identifier, read_record

REFUSAL = 'Model ledger allocation or launch unavailable; retain its private evidence.'
MODEL_ATTEMPT_TOKEN_BUDGET = 73728
MODEL_ATTEMPT_LIMIT = MAX_ROUNDS + 2
SELECTION_FIELDS = {
    'schema', 'service', 'backend', 'source', 'owner', 'run',
    'namespace', 'binding', 'allocation_sha256',
}
REQUEST_FIELDS = {
    'schema', 'service', 'operation', 'owner', 'run', 'namespace',
    'binding', 'budget', 'units', 'attempt_limit', 'source_release', 'operator',
}


@contextmanager
def failure():
    try:
        yield
    except (
        OSError, ValueError, TypeError, KeyError, AttributeError,
        UnicodeError, RecursionError, ProviderDenied, psycopg.Error,
    ):
        raise ProviderDenied(REFUSAL) from None


def checked_request(value):
    if (type(value) is not dict
            or set(value) != REQUEST_FIELDS
            or type(value['schema']) is not int
            or value['schema'] != 1
            or value['service'] != 'model-ledger'
            or value['operation'] != 'allocate'
            or value['units'] != 'tokens'
            or type(value['budget']) is not int or not 0 < value['budget'] < 2**63
            or type(value['attempt_limit']) is not int or not 1 <= value['attempt_limit'] <= MODEL_ATTEMPT_LIMIT
            or type(value['source_release']) is not str
            or not re.fullmatch('[a-f0-9]{40}', value['source_release'])):
        raise ValueError('Invalid model-ledger allocation request.')
    actor(value['operator'])
    owner_checked(value['owner'])
    identifier(value['run'])
    if value['namespace'] != namespace_for_run(value['binding']['store'], value['owner'], value['run']):
        raise ValueError('Allocation namespace does not match run binding.')
    return value


def root_directory(path):
    path = absolute_syntax(str(path))
    info = path.lstat()
    if (path.resolve(strict=True) != path
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('Private root-owned directory required.')
    return path


def _same_or_publish(path, value):
    if os.path.lexists(path):
        if canonical(read_record(path)) != canonical(value):
            raise ValueError('Existing allocation record conflicts with request.')
    else:
        publish_record(path, value)


def protect_worker_profile(configuration):
    """Protect an explicit worker capability before a spawn or Python fork."""
    if configuration is None:
        return
    with failure():
        if type(configuration) is not dict or set(configuration) != {'profile_fd', 'selection_sha256'}:
            raise ValueError('Invalid worker profile configuration.')
        fd = configuration['profile_fd']
        sha(configuration['selection_sha256'])
        if type(fd) is not int or fd < 3 or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
            raise ValueError('Invalid worker profile descriptor.')
        identity = os.fstat(fd)
        os.set_inheritable(fd, False)

        def close_child():
            try:
                now = os.fstat(fd)
                if (now.st_dev, now.st_ino) == (identity.st_dev, identity.st_ino):
                    os.close(fd)
            except OSError:
                pass

        os.register_at_fork(after_in_child=close_child)


def selection(source, owner, run, uid):
    source = absolute_syntax(str(source))
    owner_checked(owner)
    identifier(run)
    if os.path.lexists(str(source) + '.recovery-pending.json'):
        raise ValueError('Pending recovery blocks selection.')
    marker = Path(str(source) + '.postgresql-selected.json')
    value = read_private(marker, uid)
    if (type(value) is not dict
            or set(value) != SELECTION_FIELDS
            or type(value['schema']) is not int
            or value['schema'] != 1
            or value['service'] != 'model-ledger'
            or value['backend'] != 'postgresql'
            or value['source'] != str(source)
            or value['owner'] != owner
            or value['run'] != run
            or value['namespace'] != namespace_for_run(value['binding']['store'], owner, run)):
        raise ValueError('Invalid model-ledger selection marker.')
    sha(value['allocation_sha256'])
    private(source, uid, directory=True)
    if canonical(read_private(source / 'selection.json', uid)) != canonical(value):
        raise ValueError('Inner selection record conflicts with marker.')
    return value


class SelectedModelLedger:
    def __init__(self, ledger, factory, guard):
        self.ledger = ledger
        self.factory = factory
        self.guard = guard

    def __getattr__(self, name):
        return getattr(self.ledger, name)

    def open_worker_state(self, *, owner, run, capacity):
        from .observations import ObservationLedger
        from .policy_decision import PolicyDecisionStore
        from .service_schema_current import CurrentPolicyRecords, CurrentWorkerObservationRecords

        profile = self.factory.profile
        policy_type, observation_type = CurrentPolicyRecords, CurrentWorkerObservationRecords
        args = dict(
            owner=owner,
            run=run,
            capacity=capacity,
            database_identity=profile.database_identity,
            store=str(self.ledger.records.store),
            admission_store=profile.store,
            runtime_role=profile.user,
            epoch=profile.epoch,
        )
        policy = observation = None
        try:
            policy = PolicyDecisionStore.from_records(policy_type(self.factory, **args), capacity=capacity)
            observation = ObservationLedger.from_records(observation_type(self.factory, **args))
            return policy, observation
        except BaseException:
            if policy is not None:
                policy.close()
            if observation is not None:
                observation.close()
            raise

    def close(self):
        try:
            self.ledger.close()
        finally:
            try:
                self.factory.close()
            finally:
                self.guard.close()


def open_model_ledger(root, binding, configuration):
    """Use the trusted selected PostgreSQL backend; no SQLite ledger exists."""
    if configuration is None:
        raise ProviderDenied('Model ledger PostgreSQL profile required; the worker does not start without it.')
    owner = binding['owner']
    run = binding['run']
    with failure():
        owner_checked(owner)
        identifier(run)
    source = Path(root) / 'runs' / run / 'model.db'
    factory = guard = backend = None
    try:
        with failure():
            protect_worker_profile(configuration)
            guard = ModelLedgerSourceGuard(source, allow_selected=True, require_existing_lock=True)
            value = selection(source, owner, run, os.geteuid())
            if digest(value) != configuration['selection_sha256']:
                raise ValueError('Selection digest mismatch.')
            factory = ModelLedgerConnectionFactory(configuration['profile_fd'], expected_uid=os.geteuid())
            if not same_binding(profile_binding(factory.profile, os.geteuid()), value['binding']):
                raise ValueError('Profile binding mismatch.')
            backend = factory.open_backend(value['namespace'])
            ledger = ModelLedger.from_records(backend, owner['tenant'], attempt_limit=MODEL_ATTEMPT_LIMIT)
            result = SelectedModelLedger(ledger, factory, guard)
            factory = guard = backend = None
            return result
    finally:
        if backend is not None:
            backend.close()
        if factory is not None:
            factory.close()
        if guard is not None:
            guard.close()


def allocate_namespace(
    operator, factory, allocation_root, *, owner, run, source_release, operator_identity, reconcile=False,
):
    """Root-only allocation; unknown completion is reconciled explicitly.

    No source path participates in the durable namespace address.
    A completed request never recreates a missing namespace or resets quota.
    """
    with failure():
        if os.geteuid() != 0 or type(reconcile) is not bool:
            raise ValueError('Root identity and boolean reconcile flag required.')
        owner_checked(owner)
        identifier(run)
        actor(operator_identity)
        profile = factory.profile
        binding = profile_binding(profile, factory.expected_uid)
        namespace = namespace_for_run(profile.store, owner, run)
        base = root_directory(allocation_root)
        directory = base / namespace
        if not os.path.lexists(directory):
            directory.mkdir(mode=0o700)
            sync_directory(base)
        root_directory(directory)
        # Independent calls to this namespace serialize before reading evidence.
        lock = directory / 'allocation.lock'
        fd = os.open(lock, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (info.st_uid != 0
                    or not stat.S_ISREG(info.st_mode)
                    or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_nlink != 1):
                raise ValueError('Invalid allocation lock file.')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            requested = dict(
                schema=1,
                service='model-ledger',
                operation='allocate',
                owner=owner,
                run=run,
                namespace=namespace,
                binding=binding,
                budget=MODEL_ATTEMPT_TOKEN_BUDGET * MODEL_ATTEMPT_LIMIT,
                units='tokens',
                attempt_limit=MODEL_ATTEMPT_LIMIT,
                source_release=source_release,
                operator=operator_identity,
            )
            checked_request(requested)
            request_path = directory / 'request.json'
            outcome_path = directory / 'outcome.json'
            previous = os.path.lexists(request_path)
            if previous:
                request = checked_request(read_record(request_path))
                stable = REQUEST_FIELDS - {'source_release', 'operator'}
                if any(canonical(request[k]) != canonical(requested[k]) for k in stable):
                    raise ValueError('Existing allocation request conflicts with requested binding.')
            else:
                if {p.name for p in directory.iterdir()} != {'allocation.lock'}:
                    raise ValueError('Unexpected files in fresh allocation directory.')
                request = requested
            unknown = dict(schema=1, state='unknown', request_sha256=digest(request))
            done = dict(schema=1, state='complete', request_sha256=digest(request), namespace=namespace)
            if previous:
                if canonical(read_record(directory / 'reserved-outcome.json')) != canonical(unknown):
                    raise ValueError('Reserved outcome conflicts with prior allocation request.')
            completed = os.path.lexists(outcome_path)
            if completed:
                if canonical(read_record(outcome_path)) != canonical(done):
                    raise ValueError('Completed outcome conflicts with allocation request.')
            elif previous:
                if not reconcile or request != requested:
                    raise ValueError('Incomplete allocation requires explicit matching reconciliation.')
            factory.probe()
            with target(operator, {k: binding[k] for k in BINDING}, schema_version=profile.schema_version) as db:
                config = db.execute(
                    'SELECT database_identity, schema_version, epoch, runtime_role, '
                    'next_review_position, next_outbox_position, next_round_position '
                    'FROM configuration WHERE store=%s FOR UPDATE',
                    (namespace,),
                ).fetchall()
                if completed:
                    if len(config) != 1:
                        raise ValueError('Completed namespace configuration row missing.')
                    # A completed namespace can have legitimate quota use and history.
                else:
                    if config and not previous:
                        raise ValueError('Unexpected pre-existing configuration row.')
                    _same_or_publish(request_path, request)
                    _same_or_publish(directory / 'reserved-outcome.json', unknown)
                    wanted = (
                        UUID(binding['database_identity']),
                        profile.schema_version,
                        binding['epoch'],
                        binding['user'],
                        0, 0, 0,
                    )
                    initial = (
                        owner['tenant'],
                        request['budget'],
                        'tokens',
                        request['attempt_limit'],
                        request['attempt_limit'],
                    )
                    if config:
                        budget_rows = db.execute(
                            'SELECT tenant, available, units, remaining, limit_value FROM budget WHERE store=%s',
                            (namespace,),
                        ).fetchall()
                        if config != [wanted] or budget_rows != [initial]:
                            raise ValueError('Reconciled namespace configuration or budget mismatch.')
                        for table in set(TABLES) - {'budget'}:
                            if db.execute(
                                f'SELECT 1 FROM model_ledger.{table} WHERE store=%s LIMIT 1',
                                (namespace,),
                            ).fetchone():
                                raise ValueError(f'Reconciled namespace table {table} is non-empty.')
                    else:
                        db.execute(
                            'INSERT INTO configuration(store, database_identity, schema_version, epoch, runtime_role) '
                            'VALUES(%s, %s, %s, %s, %s)',
                            (namespace, binding['database_identity'], profile.schema_version,
                             binding['epoch'], binding['user']),
                        )
                        db.execute('INSERT INTO budget VALUES(%s, %s, %s, %s, %s, %s)', (namespace, *initial))
                        db.execute(
                            'INSERT INTO worker_configuration(store, tenant, subject, workspace, run, policy_capacity) '
                            'VALUES(%s, %s, %s, %s, %s, %s)',
                            (namespace, owner['tenant'], owner['subject'], owner['workspace'],
                             run, 8 * MODEL_ATTEMPT_LIMIT),
                        )
            # Runtime checks must pass before the completion is exposed.
            backend = factory.open_backend(namespace)
            try:
                backend.check_profile(owner['tenant'], 'tokens', MODEL_ATTEMPT_LIMIT)
                with backend._session(readonly=True) as db:
                    configured = db.execute(
                        'SELECT tenant, subject, workspace, run, policy_capacity '
                        'FROM worker_configuration WHERE store=%s',
                        (namespace,),
                    ).fetchall()
                    expected_worker = [(owner['tenant'], owner['subject'], owner['workspace'], run, 8 * MODEL_ATTEMPT_LIMIT)]
                    if configured != expected_worker:
                        raise ValueError('Worker configuration row mismatch.')
            finally:
                backend.close()
            _same_or_publish(directory / 'reserved-outcome.json', unknown)
            _same_or_publish(outcome_path, done)
            return dict(namespace=namespace, binding=binding, allocation_sha256=digest(done))
        finally:
            os.close(fd)


def _attach_namespace(source, factory, allocation, *, owner, run):
    """Attach an existing, completed namespace; caller admits the worker root."""
    with failure():
        if os.geteuid() != 0:
            raise ValueError('Root identity required to attach namespace.')
        uid = factory.expected_uid
        source = absolute_syntax(str(source))
        owner_checked(owner)
        identifier(run)
        if source.name != 'model.db' or source.parent.name != run or source.parent.parent.name != 'runs':
            raise ValueError('Unexpected model ledger source path layout.')
        if (allocation['namespace'] != namespace_for_run(factory.profile.store, owner, run)
                or not same_binding(profile_binding(factory.profile, uid), allocation['binding'])):
            raise ValueError('Allocation binding mismatch.')
        if type(allocation) is not dict or set(allocation) != {'namespace', 'binding', 'allocation_sha256'}:
            raise ValueError('Invalid allocation payload.')
        sha(allocation['allocation_sha256'])
        value = dict(
            schema=1,
            service='model-ledger',
            backend='postgresql',
            source=str(source),
            owner=owner,
            run=run,
            **allocation,
        )
        if os.path.lexists(source):
            private(source, uid, directory=True)
            inner = source / 'selection.json'
            if os.path.lexists(inner):
                if canonical(read_private(inner, uid)) != canonical(value):
                    raise ValueError('Existing inner selection record conflicts.')
            elif any(source.iterdir()):
                raise ValueError('Non-empty model ledger source directory without selection record.')
        else:
            source.mkdir(mode=0o700)
            sync_directory(source.parent)
        os.chown(source, uid, -1, follow_symlinks=False)
        for path in (source / 'selection.json', Path(str(source) + '.postgresql-selected.json')):
            if os.path.lexists(path):
                if canonical(read_private(path, uid)) != canonical(value):
                    raise ValueError('Existing selection file conflicts.')
            else:
                publish_record(path, value)
            os.chown(path, uid, -1, follow_symlinks=False)
        if selection(source, owner, run, uid) != value:
            raise ValueError('Post-attach selection verification failed.')
        return digest(value)


def prepare_run_namespace(
    source, operator, factory, allocation_root, *, owner, run, source_release, operator_identity, reconcile=False,
):
    """Exclude source opens across allocation and the matching local attachment."""
    with failure(), ModelLedgerSourceGuard(source, service_uid=factory.expected_uid, exclusive=True, allow_selected=True):
        if os.path.lexists(source):
            private(source, factory.expected_uid, directory=True)
        allocation = allocate_namespace(
            operator,
            factory,
            allocation_root,
            owner=owner,
            run=run,
            source_release=source_release,
            operator_identity=operator_identity,
            reconcile=reconcile,
        )
        return _attach_namespace(source, factory, allocation, owner=owner, run=run)
