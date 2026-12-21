"""Private observation credentials and shared connection admission (ADR 0198).

This host adapter does not select a live backend, deliver guest credentials,
initialize a database, or authorize tenants. All clients of a selected store
must share one operator-created budget directory. No fallback is provided.
"""
from dataclasses import dataclass, field
import fcntl
import json
import os
import re
from uuid import UUID

# ObservationConnectionBudget and _BudgetedConnection stay importable from here.
from .runtime_postgresql_primitives import (
    _private, _absolute, _ca, _pairs,
    ObservationConnectionBudget as ObservationConnectionBudget,
    _BudgetedConnection as _BudgetedConnection,
)
from .runtime_postgresql_profile import BoundedServiceConnectionFactory
from .runtime_postgresql_schema import detect_unified_service_schema
from .errors import ProviderDenied
# Note: the store classes and the earlier profiles, imported with this module so that a domain that
# preloads it needs no late import when a store opens.
from .service_schema_current import (
    CurrentNetworkObservationStore,
    UnifiedNetworkObservationStore,
    former_backend,
    former_profile_policies,
)

REFUSAL = 'Observation database credentials or connection unavailable.'
FIELDS = frozenset({'schema', 'service', 'database', 'user', 'password', 'host', 'port',
                    'sslrootcert', 'database_identity', 'store', 'capacity', 'budget_directory'})


@dataclass(frozen=True)
class ObservationDatabaseProfile:
    database: str
    user: str
    password: str = field(repr=False)
    host: str
    port: int
    sslrootcert: str
    database_identity: str
    store: str
    capacity: int
    budget_directory: str
    schema_version: int


def read_observation_profile(descriptor):
    """Read a launcher capability without consuming or taking ownership of it. The open edition reads only a
    version 2 profile; a profile of an earlier version reads only through an extension's profile policy (owner
    decision Q51)."""
    try:
        if type(descriptor) is not int or descriptor < 3:
            raise ValueError
        _private(os.fstat(descriptor))
        if fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY:
            raise ValueError
        data = os.pread(descriptor, 16385, 0)
        if len(data) > 16384:
            raise ValueError
        value = json.loads(data, object_pairs_hook=_pairs)
        if type(value) is not dict:
            raise ValueError
        if set(value) == FIELDS | {'schema_version'}:
            if type(value['schema_version']) is not int or value['schema_version'] != 2:
                raise ValueError
            profile_type = ObservationDatabaseProfile
        else:
            # This reader has no per-service check, so a former policy that names one refuses rather than read looser.
            former = [policy for policy in former_profile_policies('network-observation')
                      if (policy.service, policy.refusal, policy.fields, policy.extra_check)
                      == ('network-observation', REFUSAL, set(value), None)]
            if len(former) != 1:
                raise ValueError
            profile_type = former[0].profile_type
        if (type(value['schema']) is not int or value['schema'] != 1
                or value['service'] != 'network-observation' or value['host'] != '127.0.0.1'
                or type(value['port']) is not int or not 1 <= value['port'] <= 65535
                or type(value['capacity']) is not int or not 1 <= value['capacity'] <= 2**31 - 1
                or any(type(value[key]) is not str or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', value[key])
                       for key in ('database', 'user'))
                or type(value['password']) is not str or not 32 <= len(value['password']) <= 256
                or any(not 33 <= ord(char) <= 126 for char in value['password'])):
            raise ValueError
        for key in ('database_identity', 'store'):
            if type(value[key]) is not str or str(UUID(value[key])) != value[key]:
                raise ValueError
        value['sslrootcert'] = _ca(value['sslrootcert'])
        budget = _absolute(value['budget_directory'])
        if budget.name != value['database_identity'] + '-' + value['store']:
            raise ValueError
        _private(budget.lstat(), directory=True)
        return profile_type(**{key: value[key] for key in set(value) - {'schema', 'service'}})
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        raise ProviderDenied(REFUSAL) from None


def observation_descriptor_for_service(path):
    """Root opens a checked capability; callers own and close its descriptor."""
    descriptor = None
    try:
        if os.geteuid() != 0:
            raise ValueError
        path = _absolute(str(path))
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        read_observation_profile(descriptor)
        identity = os.fstat(descriptor)
        def close_in_fork_child():
            # Explicit exec pass_fds is the delivery seam. An unrelated Python
            # fork must not retain this capability, even after it drops UID.
            try:
                current = os.fstat(descriptor)
                if (current.st_dev,current.st_ino) == (identity.st_dev,identity.st_ino):
                    os.close(descriptor)
            except OSError:
                pass
        os.register_at_fork(after_in_child=close_in_fork_child)
        return descriptor
    except (OSError, ValueError, TypeError, ProviderDenied):
        if descriptor is not None:
            os.close(descriptor)
        raise ProviderDenied(REFUSAL) from None


def _network_observation_is_unified(connect):
    return detect_unified_service_schema(
        connect,
        target_schema='node',
        target_table='network_observation_configuration',
        legacy_schema='network_observation',
        legacy_table='configuration',
        refusal=REFUSAL,
    )


class ObservationConnectionFactory(BoundedServiceConnectionFactory):
    """Use only a checked service descriptor; no ORM or environment selection."""

    def __init__(self, descriptor):
        try:
            profile = read_observation_profile(descriptor)
        except ProviderDenied:
            raise ProviderDenied(REFUSAL) from None
        self._unified = None
        super().__init__(profile, expected_uid=0, application_name='agent-platform-network-observation', refusal=REFUSAL)

    def open_store(self):
        """Explicit isolated PostgreSQL construction; never choose a file backend."""
        profile = self.profile
        # Note: an earlier schema version is an extension's store.
        if profile.schema_version == 2:
            if getattr(self, '_unified', None) is None:
                self._unified = _network_observation_is_unified(self)
            backend = UnifiedNetworkObservationStore if self._unified else CurrentNetworkObservationStore
        else:
            backend = former_backend('network-observation', profile.schema_version, REFUSAL)
        return backend(self, database_identity=profile.database_identity,
            store=profile.store, runtime_role=profile.user, capacity=profile.capacity)
