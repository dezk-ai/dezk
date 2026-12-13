"""Root-owned creation producer for a new database; never a stopped writer fence.

This application guard permits preparation only.
It does not migrate schemas, select a live stack, delete retained state or grant
recovery, backup, restore or previous-writer exclusion.
"""
import fcntl
import hashlib
from dataclasses import dataclass
import os
from pathlib import Path
import re
import threading
import weakref
from uuid import uuid4

import psycopg
from psycopg import sql

from workspaces.operator_records import actor, register_fresh_creation_type
from workspaces.errors import ProviderDenied
from workspaces.service_identities import fixture_root_lock
from workspaces.network_observation_selection import publish_record
from workspaces.original_baseline_exclusion import (
    HeldOriginalLease, canonical_root, private_directory, process_start,
)

REFUSAL = 'Genuine fresh database preparation required.'
_TOKEN = object()


def _service_members():
    """The preparation class of the launch service (the launch part ``member_preparation``), or None in an open tree
    (docs/editions.md). A tree with extensions without the part, or whose part gives no preparation class, refuses
    (``EditionRefused``)."""
    from scripts.current_database_preparation import service_members
    return service_members()


def _selection_members():
    """The members that select a fresh leaf source; the preparation class of a launch service adds its own."""
    members = _service_members()
    added = () if members is None else members.source_folders
    return frozenset({'alert-notifier', 'network-observation', *added})


def _ancestry(path):
    for parent in (path, *path.parents):
        private_directory(parent)


@dataclass(frozen=True)
class _ServerBinding:
    host: str
    port: int
    sslrootcert: str


def _operator_connection(connection):
    from workspaces.runtime_postgresql_primitives import _ca
    if (not isinstance(connection, psycopg.Connection) or connection.closed or not connection.autocommit
            or connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
            or not connection.pgconn.ssl_in_use or connection.info.host != '127.0.0.1'):
        raise ProviderDenied(REFUSAL)
    parameters = connection.info.get_parameters()
    if parameters.get('sslmode') != 'verify-full' or parameters.get('require_auth') != 'scram-sha-256':
        raise ProviderDenied(REFUSAL)
    login = connection.info.user
    row = connection.execute('SELECT current_user,session_user,current_database()').fetchone()
    if row != (login, login, connection.info.dbname):
        raise ProviderDenied(REFUSAL)
    return _ServerBinding(connection.info.host, connection.info.port, _ca(parameters['sslrootcert']))


class FreshCurrentDatabaseCreation:
    """Only create() can issue this nonserialized, same-process preparation."""
    def __init__(self, token):
        if token is not _TOKEN:
            raise ProviderDenied(REFUSAL)
        self._root_lease = self._state_lease = self._connection = None
        self._experiment = None
        self._closed = False
        self._sealed = False
        self._launch_borrowed = False
        self._registered = {}
        self._mutex = threading.RLock()

    def __reduce__(self):
        raise TypeError('Fresh preparation cannot be serialized.')

    @classmethod
    def create(cls, args, *, operator_connection, database, operator):
        """Claim fresh paths, reserve durable evidence, then create the database.

        The dedicated verified operator connection transfers to this owner after
        validation. It can use PostgreSQL's maintenance database without CP tables.
        Existing paths or databases refuse.
        A partial attempt retains its files, roles and possible database.
        It cannot be resumed from a JSON receipt.
        """
        if cls is not FreshCurrentDatabaseCreation or os.geteuid() != 0:
            raise ProviderDenied(REFUSAL)
        actor(operator)
        if type(database) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}', database):
            raise ProviderDenied(REFUSAL)
        from scripts.current_database_baseline import named_component_requirements
        root, state = canonical_root(args.root), canonical_root(args.state_root)
        if (root == state or root.is_relative_to(state) or state.is_relative_to(root)
                or getattr(args, 'fresh_current_creation', None) is not None
                or getattr(args, 'current_baseline_allocations', None) is not None
                or _kept_private_state(args)):
            raise ProviderDenied(REFUSAL)
        members = frozenset(named_component_requirements(args))
        _ancestry(root.parent); _ancestry(state.parent)
        server = _operator_connection(operator_connection)
        if database == operator_connection.info.dbname:
            raise ProviderDenied(REFUSAL)
        result = cls(_TOKEN)
        result.root, result.state_root, result.operator = root, state, operator
        result.database, result._server, result._members = database, server, members
        result._pid, result._start = os.getpid(), process_start(os.getpid())
        result._thread = threading.current_thread()
        root_fd = state_fd = None
        result._connection = operator_connection
        result._login, result._maintenance = operator_connection.info.user, operator_connection.info.dbname
        result._backend = operator_connection.info.backend_pid
        try:
            root_fd = fixture_root_lock(root)
            state_fd = fixture_root_lock(state)
            if os.path.lexists(root) or os.path.lexists(state):
                raise ProviderDenied(REFUSAL)
            result._root_lease = HeldOriginalLease(root, root_fd)
            state.mkdir(mode=0o700)
            result._state_lease = HeldOriginalLease(state, state_fd)
            result._state_identity = private_directory(state)
            metadata = state / 'fresh-current-creation'
            metadata.mkdir(mode=0o700)
            result._metadata = metadata
            db = result._connection
            privilege = db.execute('SELECT rolsuper OR (rolcreatedb AND rolcreaterole) FROM pg_roles '
                'WHERE rolname=current_user').fetchone()
            if privilege != (True,):
                raise ProviderDenied(REFUSAL)
            if (not db.pgconn.ssl_in_use or db.execute(
                    'SELECT 1 FROM pg_database WHERE datname=%s', (database,)).fetchone() is not None):
                raise ProviderDenied(REFUSAL)
            result._owner = 'stack_owner_' + uuid4().hex
            request = dict(schema=1, operation='create-current-database', operator=operator,
                database=database, database_owner=result._owner, root=str(root), state_root=str(state),
                members=sorted(members))
            publish_record(metadata / 'request.json', request)
            digest = hashlib.sha256((metadata / 'request.json').read_bytes()).hexdigest()
            publish_record(metadata / 'reserved-outcome.json', dict(schema=1, state='unknown', request_sha256=digest))
            db.execute(sql.SQL('CREATE ROLE {} NOLOGIN').format(sql.Identifier(result._owner)))
            db.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(database), sql.Identifier(result._owner)))
            row = db.execute('SELECT d.oid,r.oid FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba '
                'WHERE d.datname=%s AND r.rolname=%s AND NOT r.rolcanlogin', (database, result._owner)).fetchone()
            if row is None:
                raise ProviderDenied(REFUSAL)
            result._database_identity = tuple(row)
            # PUBLIC receives no application database access at creation.
            db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(database)))
            publish_record(metadata / 'outcome.json', dict(schema=1, state='complete', request_sha256=digest,
                database_oid=row[0], owner_oid=row[1]))
            result._metadata_identity = private_directory(metadata)
            expected_files = {'request.json', 'reserved-outcome.json', 'outcome.json'}
            if set(p.name for p in metadata.iterdir()) != expected_files:
                raise ProviderDenied(REFUSAL)
            result._facts = {name: ((metadata / name).lstat().st_dev, (metadata / name).lstat().st_ino,
                hashlib.sha256((metadata / name).read_bytes()).hexdigest()) for name in expected_files}
            result._check()
            args.fresh_current_creation = result
            return result
        except BaseException as primary:
            try:
                result.close()
            except BaseException as cleanup:
                primary.add_note('Fresh creation cleanup also failed: ' + type(cleanup).__name__)
                raise primary from cleanup
            raise
        finally:
            if state_fd is not None: os.close(state_fd)
            if root_fd is not None: os.close(root_fd)

    def _check(self, *, allow_root=False):
        if (self._closed or self._sealed or os.geteuid() != 0 or os.getpid() != self._pid
                or process_start(self._pid) != self._start or threading.current_thread() is not self._thread
                or self._connection is None or self._connection.closed):
            raise ProviderDenied(REFUSAL)
        _ancestry(self.root.parent); _ancestry(self.state_root.parent)
        self._root_lease.check(require_root=self._experiment is not None)
        self._state_lease.check()
        if (private_directory(self.state_root) != self._state_identity
                or private_directory(self._metadata) != self._metadata_identity
                or set(p.name for p in self._metadata.iterdir()) != set(self._facts)):
            raise ProviderDenied(REFUSAL)
        for name, expected in self._facts.items():
            path = self._metadata / name
            info = path.lstat()
            if (not path.is_file() or path.is_symlink() or info.st_uid != 0 or info.st_mode & 0o077
                    or info.st_nlink != 1 or (info.st_dev, info.st_ino,
                        hashlib.sha256(path.read_bytes()).hexdigest()) != expected):
                raise ProviderDenied(REFUSAL)
        if self._experiment is None and not allow_root and os.path.lexists(self.root):
            raise ProviderDenied(REFUSAL)
        if (_operator_connection(self._connection) != self._server
                or self._connection.info.backend_pid != self._backend
                or self._connection.info.user != self._login or self._connection.info.dbname != self._maintenance):
            raise ProviderDenied(REFUSAL)
        row = self._connection.execute('SELECT d.oid,r.oid FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba '
            'WHERE d.datname=%s AND r.rolname=%s AND NOT r.rolcanlogin', (self.database, self._owner)).fetchone()
        if row is None or tuple(row) != self._database_identity:
            raise ProviderDenied(REFUSAL)

    def _allow_uninitialized_state(self, state_root):
        with self._mutex:
            self._check(allow_root=True)
            if (canonical_root(state_root) != self.state_root or self._experiment is not None
                    or set(p.name for p in self.state_root.iterdir()) != {'fresh-current-creation'}):
                raise ProviderDenied(REFUSAL)
            return True

    def _bind_experiment(self, experiment):
        with self._mutex:
            self._check(allow_root=True)
            if (type(experiment) not in _host_classes() or self._experiment is not None
                    or experiment.root != self.root or experiment.state != self.state_root
                    or getattr(experiment.args, 'fresh_current_creation', None) is not self):
                raise ProviderDenied(REFUSAL)
            self._root_lease.check()
            self._experiment = weakref.ref(experiment)

    def borrow_launch_locks(self):
        """Lend the real leases once; the creator retains its own descriptions."""
        with self._mutex:
            self._check()
            if self._launch_borrowed or self._experiment is not None:
                raise ProviderDenied(REFUSAL)
            # The run root does not exist yet. The creator checks the original
            # lease with require_root=False.
            root_fd = fcntl.fcntl(self._root_lease.descriptor, fcntl.F_DUPFD_CLOEXEC, 3)
            state_fd = None
            try:
                state_fd = self._state_lease.duplicate()
                self._check()
                self._launch_borrowed = True
                return root_fd, state_fd
            except BaseException:
                os.close(root_fd)
                if state_fd is not None:
                    os.close(state_fd)
                raise

    def _profile_binding(self, member, profile_path, service_uid):
        from scripts.current_database_snapshot import read_runtime_profile
        if (type(member) is not str or member not in self._members
                or member not in _selection_members() or self._experiment is None):
            raise ProviderDenied(REFUSAL)
        experiment = self._experiment()
        if experiment is None:
            raise ProviderDenied(REFUSAL)
        expected_uid = getattr(experiment, 'alerts_uid', None) if member == 'alert-notifier' else 0
        if (type(service_uid) is not int or service_uid != expected_uid
                or member == 'alert-notifier' and service_uid not in experiment.reserved_uids):
            raise ProviderDenied(REFUSAL)
        path = canonical_root(profile_path)
        _ancestry(path.parent)
        profile = read_runtime_profile(member, path, service_uid)
        if ((profile.database, profile.host, profile.port, profile.sslrootcert) !=
                (self.database, self._server.host, self._server.port, self._server.sslrootcert)):
            raise ProviderDenied(REFUSAL)
        info = path.lstat()
        return str(path), info.st_dev, info.st_ino, hashlib.sha256(path.read_bytes()).hexdigest(), service_uid

    def register_profile(self, member, profile_path, *, service_uid):
        with self._mutex:
            self._check()
            binding = self._profile_binding(member, profile_path, service_uid)
            if member in self._registered:
                raise ProviderDenied(REFUSAL)
            self._registered[member] = binding

    def check_selection(self, member, state_root, profile_path, *, service_uid):
        with self._mutex:
            self._check()
            binding = self._profile_binding(member, profile_path, service_uid)
            if (canonical_root(state_root) != self.state_root
                    or self._registered.get(member) != binding):
                raise ProviderDenied(REFUSAL)

    def selection_lease(self, member, state_root, profile_path, *, service_uid):
        with self._mutex:
            self.check_selection(member, state_root, profile_path, service_uid=service_uid)
            return self._state_lease.duplicate()

    def _seal_preparation(self, experiment):
        """The start of the services permanently ends fresh selection preparation."""
        with self._mutex:
            if (self._closed or self._experiment is None or experiment is not self._experiment()):
                raise ProviderDenied(REFUSAL)
            if not self._sealed:
                self._check()
                if set(self._registered) != self._members.intersection(_selection_members()):
                    raise ProviderDenied(REFUSAL)
                for member, binding in self._registered.items():
                    path = Path(binding[0])
                    if member == 'network-observation':
                        from workspaces.network_observation_launch import check_observation_launch
                        check_observation_launch(self.state_root, path)
                    elif member == 'alert-notifier':
                        from workspaces.alert_selection import check_alert_launch
                        check_alert_launch(self.state_root, path)
                    else:
                        # A member of a launch service: its preparation class checks the launch.
                        members = _service_members()
                        if members is None:
                            raise ProviderDenied(REFUSAL)
                        members.check_source_launch(member, self.state_root, path)
                self._sealed = True

    def close(self):
        with self._mutex:
            self._closed = True
            for lease in (self._state_lease, self._root_lease):
                if lease is not None: lease.close()
            if self._connection is not None:
                self._connection.close()


def _host_classes():
    """docs/editions.md: the host harness classes that may bind: HostExperiment under each import spelling already
    loaded, and the classes of a launch service (its ``host_classes`` part). An object of another type, even a
    subclass, is refused."""
    import sys
    from workspaces.extensions import launch_part
    found = [getattr(sys.modules[name], 'HostExperiment', None)
             for name in ('host_experiment', 'scripts.host_experiment') if name in sys.modules]
    extra = launch_part('host_classes')
    found.extend(() if extra is None else extra())
    return tuple(cls for cls in found if cls is not None)


def requested_creation(args):
    value = getattr(args, 'fresh_current_creation', None)
    if value is not None:
        if (type(value) is not FreshCurrentDatabaseCreation
                or canonical_root(args.root) != value.root or canonical_root(args.state_root) != value.state_root):
            raise ProviderDenied(REFUSAL)
        value._check()
    return value


def _kept_private_state(args):
    """True when a launch service says that the options keep a private state root (part ``kept_state``)."""
    from workspaces.extensions import launch_part
    part = launch_part('kept_state')
    return part is not None and bool(part(args))


register_fresh_creation_type(FreshCurrentDatabaseCreation)
