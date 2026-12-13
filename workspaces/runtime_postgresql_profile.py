"""Shared protected-profile mechanics with fixed service-owned policies.

This module does not select a service or share its credentials with another role.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import hashlib
import json
import logging
import os
import re
import threading
import time
from uuid import UUID
import weakref

import psycopg
from psycopg.pq import TransactionStatus

from .boot_identity import same_binding
from .firecracker import ProviderDenied
from .profile_fork import protect_profile_descriptor
from .runtime_postgresql_primitives import (
    ObservationConnectionBudget,
    _BudgetedConnection,
    _absolute,
    _ca,
    _pairs,
    _private,
)


@dataclass(frozen=True)
class ServiceDatabaseProfile:
    database: str
    user: str
    password: str = field(repr=False)
    host: str
    port: int
    sslrootcert: str
    database_identity: str
    store: str
    epoch: int
    budget_directory: str


@dataclass(frozen=True)
class ServiceProfilePolicy:
    service: str
    fields: frozenset
    profile_type: type
    refusal: str
    extra_check: object = None


def read_service_profile(descriptor, policy, *, expected_uid, alternatives=()):
    try:
        if (type(expected_uid) is not int
                or not 0 <= expected_uid < 2**32 - 1
                or os.geteuid() not in (0, expected_uid)
                or type(descriptor) is not int
                or descriptor < 3):
            raise ValueError('Invalid profile descriptor or caller identity.')
        _private(os.fstat(descriptor))
        if fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
            raise ValueError('Profile descriptor must be read-only.')
        data = os.pread(descriptor, 16385, 0)
        if len(data) > 16384:
            raise ValueError('Profile exceeds 16 KiB limit.')
        value = json.loads(data, object_pairs_hook=_pairs)
        # A call gives the alternatives only for a profile whose fields are not those of ``policy``.
        if callable(alternatives):
            alternatives = () if type(value) is dict and set(value) == policy.fields else alternatives()
        policies = (policy, *alternatives)
        if any(candidate.service != policy.service or candidate.refusal != policy.refusal for candidate in policies):
            raise ValueError('Conflicting service profile policy alternatives.')
        matching = [candidate for candidate in policies if type(value) is dict and set(value) == candidate.fields]
        if len(matching) != 1:
            raise ValueError('Profile fields match no unique policy.')
        policy = matching[0]
        if (type(value['schema']) is not int
                or value['schema'] != 1
                or value['service'] != policy.service
                or value['host'] != '127.0.0.1'
                or type(value['port']) is not int or not 1 <= value['port'] <= 65535
                or type(value['epoch']) is not int or not 1 <= value['epoch'] < 2**63
                or any(type(value[key]) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}', value[key])
                       for key in ('database', 'user'))
                or type(value['password']) is not str or not 32 <= len(value['password']) <= 256
                or any(not 33 <= ord(character) <= 126 for character in value['password'])
                or (policy.extra_check is not None and not policy.extra_check(value, expected_uid))):
            raise ValueError('Profile field validation failed.')
        for key in ('database_identity', 'store'):
            if type(value[key]) is not str or str(UUID(value[key])) != value[key]:
                raise ValueError(f'Non-canonical UUID for {key}.')
        value['sslrootcert'] = _ca(value['sslrootcert'])
        budget = _absolute(value['budget_directory'])
        expected_name = f"{value['database_identity']}-{value['store']}-{value['epoch']}"
        if budget.name != expected_name:
            raise ValueError('Budget directory name does not match profile binding.')
        _private(budget.lstat(), directory=True, owner_uid=expected_uid)
        return policy.profile_type(**{key: value[key] for key in policy.fields - {'schema', 'service'}})
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        raise ProviderDenied(policy.refusal) from None


def end_service_connection(connect, connection, reusable):
    """Give a connection back after a clean transaction, or close it."""
    if reusable and isinstance(connect, BoundedServiceConnectionFactory):
        connect.release(connection)
    else:
        connection.close()


class BoundedServiceConnectionFactory:
    # ADR 0210 amendments: a process keeps released connections
    # per profile and service name, so transactions skip the TLS and SCRAM
    # handshake. A kept connection gives its budget slot back while it waits, so
    # it never makes another client wait; a reuse takes a slot first. It
    # keeps up to one for each slot, so concurrent threads do not log in again.
    idle_seconds = 10.0
    max_age_seconds = 60.0
    _closed = False
    # Shared by every factory: the kept connections of each profile and name.
    _idle_lock = threading.Lock()
    _idle_kept = {}
    # ADR 0198: a factory that sets this refuses a checked transaction
    # that a thread opens inside its own open transaction of this factory.
    # One slot then holds one connection, and a nested open fails loudly.
    refuse_nested = False

    def __init__(
        self, profile, *, expected_uid, application_name, refusal,
        failure_type=ProviderDenied, slots=2, max_slots=None,
    ):
        self.profile = profile
        self.expected_uid = expected_uid
        self.application_name = application_name
        self.refusal = refusal
        self.failure_type = failure_type
        self.budget = ObservationConnectionBudget(
            profile.budget_directory, owner_uid=expected_uid, slots=slots, max_slots=max_slots,
        )

    def _reusable(self, connection):
        opened = getattr(connection, 'opened', None)
        return (
            type(opened) is tuple
            and opened[0] == os.getpid()
            and time.monotonic() - opened[1] < self.max_age_seconds
            and not connection.closed
            and connection.autocommit
            and connection.info.transaction_status == TransactionStatus.IDLE
        )

    def _key(self):
        profile = self.profile
        return (
            type(self),
            self.application_name,
            *(getattr(profile, name, None) for name in (
                'database', 'user', 'password', 'host', 'port',
                'database_identity', 'store', 'epoch', 'budget_directory',
            )),
        )

    def _take_idle(self):
        with self._idle_lock:
            kept = self._idle_kept.get(self._key())
            idle = kept.pop() if kept else None
            if kept is not None and not kept:
                del self._idle_kept[self._key()]
        if idle is None:
            return None
        connection, timer = idle
        timer.cancel()
        if self._reusable(connection):
            return connection
        # A forked child must not end the parent's session.
        if getattr(connection, 'opened', (None,))[0] == os.getpid():
            connection.close()
        return None

    def release(self, connection):
        """Keep a cleanly finished connection for a short time, or close it."""
        try:
            # A single-threaded process keeps none: root maintenance refuses to
            # change identity once the idle timer adds a thread.
            keep = (
                threading.active_count() > 1
                and type(connection) is _BudgetedConnection
                and not self._closed
                and self._reusable(connection)
            )
            if keep:
                connection.isolation_level = connection.read_only = None
        except (psycopg.Error, OSError, ValueError):
            keep = False
        if keep:
            timer = threading.Timer(self.idle_seconds, self._expire, (connection,))
            timer.daemon = True
            with self._idle_lock:
                kept = self._idle_kept.setdefault(self._key(), [])
                if len(kept) < self.budget.slots and not self._closed:
                    connection.detach_slot()
                    kept.append((connection, timer))
                    timer.start()
                    return
                if not kept:
                    del self._idle_kept[self._key()]
        connection.close()

    def _expire(self, connection):
        with self._idle_lock:
            kept = self._idle_kept.get(self._key(), [])
            found = [entry for entry in kept if entry[0] is connection]
            if not found:
                return
            kept.remove(found[0])
            if not kept:
                del self._idle_kept[self._key()]
        connection.close()

    def __call__(self):
        connection = self._take_idle()
        if connection is None:
            return self._open(budgeted=True)
        try:
            descriptor = self.budget.acquire()
        except ProviderDenied:
            logging.getLogger(__name__).warning(
                'Service database open refused: service=%s phase=connection-budget error=ProviderDenied',
                self.application_name,
            )
            connection.close()
            raise self.failure_type(self.refusal) from None
        connection.attach_slot(descriptor, self.budget.release)
        return connection

    def transaction_connection(self):
        """The connection of one checked transaction in this thread.

        The caller calls ``transaction_ended`` in the same thread after the
        transaction, also after a failure.
        """
        depths = self._depths()
        depth = depths.get(self, 0)
        if depth and self.refuse_nested:
            logging.getLogger(__name__).warning(
                'Service database open refused: service=%s phase=nested-transaction error=ProviderDenied',
                self.application_name,
            )
            raise self.failure_type(self.refusal)
        connection = self()
        depths[self] = depth + 1
        return connection

    def transaction_ended(self):
        depths = self._depths()
        depths[self] -= 1
        if not depths[self]:
            del depths[self]

    # Open checked transactions of each factory in this thread. The count is
    # not instance state, so a copied or spawned factory starts with none.
    _thread_depths = threading.local()

    @classmethod
    def _depths(cls):
        depths = getattr(BoundedServiceConnectionFactory._thread_depths, 'value', None)
        if depths is None:
            depths = BoundedServiceConnectionFactory._thread_depths.value = weakref.WeakKeyDictionary()
        return depths

    def listener(self):
        """One LISTEN connection outside the slot budget; see ``CheckedServiceRecords.listener``."""
        return self._open(budgeted=False)

    def _open(self, *, budgeted):
        connection = descriptor = None
        phase = 'identity'
        try:
            if os.geteuid() not in (0, self.expected_uid) or any(key.startswith('PG') for key in os.environ):
                raise ValueError('Invalid caller identity or PG environment variable present.')
            phase = 'certificate'
            profile = self.profile
            _ca(profile.sslrootcert)
            phase = 'connection-budget'
            if budgeted:
                descriptor = self.budget.acquire()
            phase = 'connect'
            connection = (_BudgetedConnection if budgeted else psycopg.Connection).connect(
                dbname=profile.database,
                user=profile.user,
                password=profile.password,
                host=profile.host,
                hostaddr=profile.host,
                port=profile.port,
                sslmode='verify-full',
                sslrootcert=profile.sslrootcert,
                gssencmode='disable',
                sslcertmode='disable',
                require_auth='scram-sha-256',
                connect_timeout=5,
                application_name=self.application_name + ('' if budgeted else '-wake'),
                options='',
                autocommit=True,
            )
            if not budgeted:
                return connection
            connection.attach_slot(descriptor, self.budget.release)
            descriptor = None
            connection.opened = (os.getpid(), time.monotonic())
            return connection
        except (psycopg.Error, OSError, ValueError, TypeError, ProviderDenied) as exc:
            # Operational metadata only. Never log a DSN, credential, profile
            # body or exception text from a failed connection.
            logging.getLogger(__name__).warning(
                'Service database open refused: service=%s phase=%s error=%s',
                self.application_name, phase, type(exc).__name__,
            )
            if connection is not None:
                connection.close()
            raise self.failure_type(self.refusal) from None
        except BaseException:
            if connection is not None:
                connection.close()
            raise
        finally:
            if descriptor is not None:
                self.budget.release(descriptor)

    def close(self):
        with self._idle_lock:
            self._closed = True
            kept = self._idle_kept.pop(self._key(), [])
        try:
            for connection, timer in kept:
                timer.cancel()
                connection.close()
        finally:
            self.budget.close()


# The largest root record that a reader accepts. A record that lists an entry for each computer of a host grows
# with the host, so the bound leaves room for several thousand entries.
ROOT_RECORD_BYTES = 1048576


def read_root_record(path):
    path = _absolute(str(path))
    before = path.lstat()
    _private(before)
    if before.st_size > ROOT_RECORD_BYTES:
        raise ValueError('Root record exceeds size limit.')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if os.fstat(descriptor) != before:
            raise ValueError('Root record changed while opening.')
        return json.loads(os.pread(descriptor, ROOT_RECORD_BYTES + 1, 0), object_pairs_hook=_pairs)
    finally:
        os.close(descriptor)


def service_profile_binding(factory):
    profile = factory.profile
    with factory.budget.lock:
        info = os.fstat(factory.budget.directory)
        identity = [[info.st_dev, info.st_ino], *[list(pair) for pair in factory.budget.identities]]
    return {
        **{key: getattr(profile, key) for key in (
            'database', 'user', 'host', 'port', 'database_identity', 'store', 'epoch',
        )},
        'budget_directory': profile.budget_directory,
        'budget_identity': identity,
    }


def protect_service_profile(configuration):
    if type(configuration) is not dict or set(configuration) != {'profile_fd', 'profile_sha256'}:
        raise ValueError('Invalid service profile configuration.')
    descriptor = configuration['profile_fd']
    expected = configuration['profile_sha256']
    if (type(descriptor) is not int
            or descriptor < 3
            or type(expected) is not str
            or not re.fullmatch('[a-f0-9]{64}', expected)):
        raise ValueError('Invalid service profile descriptor or digest.')
    info = os.fstat(descriptor)
    _private(info)
    if fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
        raise ValueError('Service profile descriptor must be read-only.')
    data = os.pread(descriptor, 16385, 0)
    if len(data) > 16384 or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('Service profile digest mismatch.')
    protect_profile_descriptor(descriptor, info)
    return descriptor


def _restore_spawn_profile(descriptor, profile_hash):
    fd = descriptor.detach()
    try:
        value = dict(profile_fd=fd, profile_sha256=profile_hash)
        protect_service_profile(value)
        return value
    except BaseException:
        os.close(fd)
        raise


class SpawnServiceProfile:
    """Reduce the descriptor only inside spawn; do not use a global FD sharer."""

    def __init__(self, configuration):
        protect_service_profile(configuration)
        self.fd = configuration['profile_fd']
        self.hash = configuration['profile_sha256']

    def __reduce__(self):
        from multiprocessing import context, reduction
        if context.get_spawning_popen() is None:
            raise ProviderDenied('Protected service profile requires spawn.')
        return _restore_spawn_profile, (reduction.DupFd(self.fd), self.hash)


@contextmanager
def checked_spawn_profile(path, profile_sha256, binding, build_factory, refusal, *, profile_check=None):
    """Common root preflight for an existing protected service spawn profile."""
    descriptor = factory = None
    try:
        try:
            if os.geteuid() != 0:
                raise ValueError('Root identity required for spawn preflight.')
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            value = dict(profile_fd=descriptor, profile_sha256=profile_sha256)
            protect_service_profile(value)
            factory = build_factory(descriptor)
            if (not same_binding(service_profile_binding(factory), binding)
                    or (profile_check is not None and not profile_check(factory.profile))):
                raise ValueError('Spawn profile binding or check mismatch.')
            records = factory.open_backend()
            records.close()
            factory.close()
            factory = None
            capability = SpawnServiceProfile(value)
        except (OSError, ValueError, TypeError, KeyError, ProviderDenied):
            raise ProviderDenied(refusal) from None
        # The caller owns body failures. Cleanup errors take precedence and retain
        # the body failure as their exception context.
        yield capability
    finally:
        try:
            if factory is not None:
                factory.close()
        finally:
            if descriptor is not None:
                os.close(descriptor)
