"""Network observation (ADR 0120): shared rules, the PostgreSQL store and the report service.

Shared observation rules for what an observed candidate would have denied (ADR 0120).

The PostgreSQL store (`PostgreSQLNetworkObservationStore`, ADR 0198) holds the rows.
One row is kept per tenant, subject, compiled candidate, kind, destination, and
reason, with a count and the first and last time it was seen. Rows leave after
thirty days.

The rows are a bounded class of retained evidence: they hold plaintext
destinations (hostnames, and addresses with their port) and no payloads. They
are bounded per tenant; past the capacity one overflow row per candidate is
incremented instead of a new row being added.

This module keeps the closed row key, the limits and the store protocol.
The SQLite store is removed; no process opens STORE_FILE as a database.
STORE_FILE stays as the name of the source path that holds the selection marker.

An application guard, never a boundary.

The PostgreSQL adapter is isolated (ADR 0198).
A trusted host supplies a bounded connection factory for a dedicated service
role. The adapter does not select credentials, initialize schemas, authorize
callers, publish authority, or fall back to SQLite.

The report service (`NetworkObservationService`) answers the node's observation report socket (ADR 0120 observe mode).
The control plane asks, for one tenant and candidate revision, which admitted
flows the candidate would have denied since the observation started. Only
configured reader uids are answered; there is one action and its request
shape is closed. The service runs under the node's account beside the egress
world that owns the store, and expires rows past retention at most hourly.
The service is an application guard; the account separation is the operating-system boundary.
"""

from contextlib import contextmanager
import psycopg
from psycopg import IsolationLevel
from psycopg.pq import TransactionStatus
import re
import threading
import time
from typing import Protocol, runtime_checkable
from uuid import UUID

from . import network_observation_schema_generated as _obs_manifest
from .errors import ProviderDenied
from .identifiers import canonical_uuid
from .runtime_postgresql_profile import end_service_connection
from .runtime_postgresql_schema import UnifiedServiceSchemaSpec, transaction_settings, unified_rls_policies
from .unified_node_schema_ddl import NETWORK_OBSERVATION_UNIFIED_FINGERPRINT


STORE_FILE = 'network-observations.sqlite3'
KINDS = ('hostname', 'address')
OVERFLOW = 'overflow'
RETENTION_SECONDS = 30 * 86400
MAX_REPORT_ROWS = 500
DEFAULT_CAPACITY = 4096
IDENTIFIER_PATTERN = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
DIGEST_PATTERN = re.compile(r'^[0-9a-f]{64}$')
REASON_PATTERN = re.compile(r'^[a-z][a-z-]{0,31}$')
DESTINATION_PATTERN = re.compile(r'^[a-z0-9.:*-]{1,260}$')
_IDENTIFIER = IDENTIFIER_PATTERN
_DIGEST = DIGEST_PATTERN
_REASON = REASON_PATTERN
_DESTINATION = DESTINATION_PATTERN


def _identifier(value, label):
    if type(value) is not str or not _IDENTIFIER.match(value):
        raise ProviderDenied(f'Invalid observation {label}.')
    return value


def _seconds(value, label):
    if type(value) is not int or isinstance(value, bool) or not 0 <= value < 2 ** 40:
        raise ProviderDenied(f'Invalid observation {label}.')
    return value


def observation_key(*, tenant, subject, policy_revision, policy_digest, kind, destination, reason):
    """The closed row key; anything outside it is refused, never stored."""
    if type(policy_revision) is not int or isinstance(policy_revision, bool) or policy_revision < 1:
        raise ProviderDenied('Invalid observation policy revision.')
    if type(policy_digest) is not str or not _DIGEST.match(policy_digest):
        raise ProviderDenied('Invalid observation policy digest.')
    if kind not in KINDS:
        raise ProviderDenied('Invalid observation kind.')
    if type(destination) is not str or not _DESTINATION.match(destination):
        raise ProviderDenied('Invalid observation destination.')
    if type(reason) is not str or not _REASON.match(reason):
        raise ProviderDenied('Invalid observation reason.')
    return (_identifier(tenant, 'tenant'), _identifier(subject, 'subject'), policy_revision, policy_digest,
            kind, destination, reason)


def address_destination(address, port):
    """The destination text for an address flow: the address and its port."""
    return f'{address}:{port}'


@runtime_checkable
class ObservationStore(Protocol):
    """Trusted store injection seam, not caller or tenant authorization."""

    def record(self, *, tenant: str, subject: str, policy_revision: int, policy_digest: str,
               kind: str, destination: str, reason: str, now: int) -> str: ...

    def report(self, tenant: str, *, policy_revision: int, since: int,
               limit: int = MAX_REPORT_ROWS) -> dict: ...

    def expire(self, before: int) -> int: ...

    def close(self) -> None: ...


REFUSAL = 'PostgreSQL observation store unavailable or invalid.'
SCHEMA = 'network_observation'

_UNIFIED_NETWORK_OBSERVATION_SPEC = UnifiedServiceSchemaSpec(
    target_schema='node',
    legacy_schema='network_observation',
    columns={f'network_observation_{t}': cols for t, cols in _obs_manifest.COLUMNS.items()},
    table_privileges={
        f'network_observation_{t}': rights for t, rights in _obs_manifest.TABLE_PRIVILEGES.items()
    },
    updates={f'network_observation_{t}': cols for t, cols in _obs_manifest.UPDATES.items()},
    policies=unified_rls_policies(
        'network_observation_configuration',
        ('network_observation_observations', 'network_observation_tenant_locks'),
    ),
    checked_functions=(),
    executable_functions=(),
    triggers=(),
    catalog_fingerprint=NETWORK_OBSERVATION_UNIFIED_FINGERPRINT,
    refusal=REFUSAL,
)



def _uuid(value):
    return UUID(canonical_uuid(value, ProviderDenied, REFUSAL))


class PostgreSQLNetworkObservationStore:
    # A store of one schema version names its version and checks its schema (``_verify``):
    # ``service_schema_current.CurrentNetworkObservationStore``. This base keeps no store of its own (owner decision
    # Note: the open edition reads only version 2).
    schema_version = None
    _schema = SCHEMA
    _observations_table = 'network_observation.observations'
    _tenant_locks_table = 'network_observation.tenant_locks'

    def __init__(self, connect, *, database_identity, store, runtime_role, capacity=DEFAULT_CAPACITY):
        if (self.schema_version is None or not callable(connect) or type(runtime_role) is not str
                or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', runtime_role)
                or type(capacity) is not int or capacity < 1):
            raise ProviderDenied(REFUSAL)
        self.connect, self.role, self.capacity = connect, runtime_role, capacity
        self.identity, self.store = _uuid(database_identity), _uuid(store)
        self.closed = False
        # No connection survives construction or an operation.
        with self._transaction():
            pass

    def close(self):
        self.closed = True

    @contextmanager
    def _transaction(self, *, readonly=False):
        if self.closed:
            raise ProviderDenied(REFUSAL)
        connection, reusable = None, False
        try:
            connection = self.connect()
            if not isinstance(connection, psycopg.Connection):
                raise ProviderDenied(REFUSAL)
            db = connection
            if (not db.autocommit
                    or db.info.transaction_status != TransactionStatus.IDLE):
                raise ProviderDenied(REFUSAL)
            # BEGIN carries the isolation level and read-only mode; one
            # statement applies the six transaction-local bounds.
            db.isolation_level = IsolationLevel.REPEATABLE_READ if readonly else IsolationLevel.READ_COMMITTED
            db.read_only = True if readonly else None
            with db.transaction():
                db.execute(transaction_settings(self._schema))
                self._verify(db)
                yield db
            reusable = True
        except (psycopg.Error, OSError):
            raise ProviderDenied(REFUSAL) from None
        finally:
            if isinstance(connection, psycopg.Connection):
                end_service_connection(self.connect, connection, reusable)

    def _lock(self, db, tenant):
        db.execute(
            f'INSERT INTO {self._tenant_locks_table}(store,tenant) VALUES (%s,%s) ON CONFLICT DO NOTHING',
            (self.store, tenant),
        )
        db.execute(
            f'SELECT tenant FROM {self._tenant_locks_table} WHERE store=%s AND tenant=%s FOR UPDATE',
            (self.store, tenant),
        ).fetchone()

    def record(self, *, tenant, subject, policy_revision, policy_digest, kind, destination, reason, now):
        key = observation_key(tenant=tenant, subject=subject, policy_revision=policy_revision,
                              policy_digest=policy_digest, kind=kind, destination=destination, reason=reason)
        now = _seconds(now,'time')
        with self._transaction() as db:
            self._lock(db,tenant)
            return self._add(db, key, 1, now, now)

    def record_batch(self, entries):
        """Add counted observations in one transaction: ``entries`` maps each key from
        ``observation_key`` to (count, first_seen, last_seen). Tenants lock in a fixed order."""
        checked = []
        for key, (count, first, last) in entries.items():
            key = observation_key(**dict(zip(('tenant','subject','policy_revision','policy_digest','kind',
                                               'destination','reason'), key, strict=True)))
            if type(count) is not int or count < 1:
                raise ProviderDenied('Invalid observation count.')
            checked.append((key, count, _seconds(first,'time'), _seconds(last,'time')))
        if not checked:
            return {}
        outcomes = {}
        with self._transaction() as db:
            for tenant in sorted({key[0] for key, *_ in checked}):
                self._lock(db, tenant)
            for key, count, first, last in sorted(checked):
                outcomes[key] = self._add(db, key, count, first, last)
        return outcomes

    def _add(self, db, key, count, first, last):
        tenant = key[0]
        obs_table = self._observations_table
        updated = db.execute(f'''UPDATE {obs_table} SET count=count+%s,last_seen=greatest(last_seen,%s)
            WHERE store=%s AND tenant=%s AND subject=%s AND policy_revision=%s AND policy_digest=%s
            AND kind=%s AND destination=%s AND reason=%s''', (count,last,self.store,*key)).rowcount
        if updated:
            return 'recorded'
        held = db.execute(f"SELECT count(*) FROM {obs_table} WHERE store=%s AND tenant=%s AND kind<>%s",
                          (self.store,tenant,OVERFLOW)).fetchone()[0]
        if held >= self.capacity:
            values = (tenant,'',key[2],key[3],OVERFLOW,'','')
            outcome = 'overflow'
        else:
            values, outcome = key, 'recorded'
        db.execute(f'''INSERT INTO {obs_table}
            (store,tenant,subject,policy_revision,policy_digest,kind,destination,reason,count,first_seen,last_seen)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (store,tenant,subject,policy_revision,policy_digest,kind,destination,reason)
            DO UPDATE SET count={obs_table}.count+excluded.count,
                last_seen=greatest({obs_table}.last_seen,excluded.last_seen)''',
                   (self.store,*values,count,first,last))
        return outcome

    def report(self, tenant, *, policy_revision, since, limit=MAX_REPORT_ROWS):
        tenant = _identifier(tenant,'tenant')
        since = _seconds(since,'since')
        if type(policy_revision) is not int or policy_revision < 1 or type(limit) is not int or not 1 <= limit <= MAX_REPORT_ROWS:
            raise ProviderDenied('Invalid observation report limit or revision.')
        obs_table = self._observations_table
        with self._transaction(readonly=True) as db:
            parameters = (self.store,tenant,policy_revision,since)
            rows = db.execute(f'''SELECT subject,kind,destination,reason,count,first_seen,last_seen
                FROM {obs_table} WHERE store=%s AND tenant=%s AND policy_revision=%s
                AND last_seen>=%s AND kind<>'overflow'
                ORDER BY count DESC,destination COLLATE "C",subject COLLATE "C",kind COLLATE "C",reason COLLATE "C" LIMIT %s''',
                              (*parameters,limit)).fetchall()
            total, overflow = db.execute(f'''SELECT count(*) FILTER (WHERE kind<>'overflow'),
                coalesce(sum(count) FILTER (WHERE kind='overflow'),0)
                FROM {obs_table} WHERE store=%s AND tenant=%s AND policy_revision=%s AND last_seen>=%s''',parameters).fetchone()
        return {'rows':[dict(zip(('subject','kind','destination','reason','count','first_seen','last_seen'),
                                 row, strict=True)) for row in rows],
                'overflow':int(overflow),'rows_total':total}

    def expire(self, before):
        before = _seconds(before,'expiry')
        obs_table = self._observations_table
        with self._transaction() as db:
            tenants = db.execute(f'SELECT DISTINCT tenant FROM {obs_table} WHERE store=%s AND last_seen<%s ORDER BY tenant',
                                 (self.store,before)).fetchall()
            total = 0
            for (tenant,) in tenants:
                self._lock(db,tenant)
                total += db.execute(f'DELETE FROM {obs_table} WHERE store=%s AND tenant=%s AND last_seen<%s',
                                    (self.store,tenant,before)).rowcount
            return total


EXPIRY_INTERVAL = 3600


class BatchedObservations:
    """ADR 0026 amendment of 2026-11-12: count observations in the generation child's memory and
    write them in one transaction at most every ``interval`` seconds, and at close. A failed write keeps
    the counts for the next one and raises to the caller, which counts the error. A crash loses at most
    one interval of counts; the store is bounded evidence (ADR 0120), not an audit record."""

    def __init__(self, store, *, interval=5.0, clock=time.monotonic, limit=4096):
        if not callable(clock) or not 0 < interval <= 60 or type(limit) is not int or limit < 1:
            raise ProviderDenied('Invalid observation batch configuration.')
        self.store, self.interval, self.clock, self.limit = store, interval, clock, limit
        self._pending, self._lock, self._flushed, self._timer = {}, threading.Lock(), clock(), None

    def record(self, *, now, **fields):
        key = observation_key(**fields)
        now = _seconds(now, 'time')
        with self._lock:
            entry = self._pending.get(key)
            if entry is None:
                if len(self._pending) >= self.limit:
                    raise ProviderDenied('Observation batch is full.')
                self._pending[key] = [1, now, now]
            else:
                entry[0] += 1
                entry[1], entry[2] = min(entry[1], now), max(entry[2], now)
            due = self.clock() - self._flushed >= self.interval
            if not due and self._timer is None:
                # Counts reach the report within an interval even when no further flow comes.
                self._timer = threading.Timer(self.interval, self._timed)
                self._timer.daemon = True
                self._timer.start()
        if due:
            self.flush()
        return 'pending'

    def _timed(self):
        with self._lock:
            self._timer = None
        try:
            self.flush()
        except Exception:
            pass  # the counts are kept; the next record or the close writes them and reports the error

    def flush(self):
        with self._lock:
            pending, self._pending, self._flushed = self._pending, {}, self.clock()
        if not pending:
            return 0
        try:
            self.store.record_batch({key: tuple(entry) for key, entry in pending.items()})
        except BaseException:
            with self._lock:
                for key, (count, first, last) in pending.items():
                    entry = self._pending.setdefault(key, [0, first, last])
                    entry[0] += count
                    entry[1], entry[2] = min(entry[1], first), max(entry[2], last)
            raise
        return len(pending)

    def report(self, tenant, **kwargs):
        return self.store.report(tenant, **kwargs)

    def expire(self, before):
        return self.store.expire(before)

    def close(self):
        with self._lock:
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
        try:
            self.flush()
        finally:
            self.store.close()


class NetworkObservationService:
    def __init__(self, store, *, reader_uids, clock=time.time):
        if (not isinstance(store, ObservationStore) or type(reader_uids) is not frozenset or not reader_uids
                or any(type(uid) is not int or uid < 0 for uid in reader_uids) or not callable(clock)):
            raise ProviderDenied('Trusted observation readers required.')
        self.store, self.reader_uids, self.clock = store, reader_uids, clock
        self._expired_at = None

    def maintain(self, now=None):
        now = int(now if now is not None else self.clock())
        if self._expired_at is not None and now - self._expired_at < EXPIRY_INTERVAL:
            return 0
        self._expired_at = now
        return self.store.expire(now - RETENTION_SECONDS)

    def handle(self, request, uid):
        action = request.get('action') if type(request) is dict else None
        if (action == 'report' and type(uid) is int and uid in self.reader_uids
                and set(request) == {'action', 'tenant', 'policy_revision', 'since'}):
            self.maintain()
            return self.store.report(request['tenant'], policy_revision=request['policy_revision'],
                                     since=request['since'], limit=MAX_REPORT_ROWS)
        raise ProviderDenied('Observation operation denied.')


class NetworkObservationClient:
    """The control plane's side of the socket. A transport failure or a denial
    is a ProviderDenied; the caller reports the service as unavailable."""

    def __init__(self, socket_path, service_uid):
        if not socket_path or type(service_uid) is not int or service_uid < 0:
            raise ProviderDenied('Trusted observation service required.')
        self.path, self.uid = str(socket_path), service_uid

    def report(self, tenant, *, policy_revision, since):
        from .service_rpc import RPC_MAX_RESPONSE_LIMIT, rpc
        try:
            return rpc(self.path, {'action': 'report', 'tenant': tenant, 'policy_revision': policy_revision,
                                   'since': since}, expected_uid=self.uid, response_limit=RPC_MAX_RESPONSE_LIMIT)
        except OSError as exc:
            raise ProviderDenied('Observation service unavailable.') from exc
