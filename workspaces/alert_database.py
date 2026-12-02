"""Private alert-notifier credentials; explicit bounded PostgreSQL access only."""
from dataclasses import dataclass, field
import os

from .runtime_postgresql_version import current_profile_policy
from .runtime_postgresql_profile import BoundedServiceConnectionFactory, ServiceProfilePolicy, read_service_profile
from .firecracker import ProviderDenied
# Note: the store classes and the earlier profiles, imported with this module so that a domain that
# preloads it needs no late import when a store opens.
from .service_schema_current import CurrentAlertStore, former_backend, former_profile_policies
from .network_observation_database import _absolute

REFUSAL = 'Alert database credentials or connection unavailable.'
FIELDS = frozenset({'schema', 'service', 'database', 'user', 'password', 'host', 'port',
                    'sslrootcert', 'database_identity', 'store', 'epoch', 'budget_directory'})


@dataclass(frozen=True)
class AlertDatabaseProfile:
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
    schema_version: int


# The alert service never runs as root. The base fields and checks; the open edition reads only
# CURRENT_PROFILE_POLICY.
PROFILE_POLICY = ServiceProfilePolicy('alert-notifier', FIELDS, AlertDatabaseProfile, REFUSAL, lambda value, uid: uid > 0)
CURRENT_PROFILE_POLICY = current_profile_policy(PROFILE_POLICY)


def read_alert_profile(descriptor, *, expected_uid):
    """Read a launcher capability without consuming or taking ownership of it."""
    return read_service_profile(descriptor, CURRENT_PROFILE_POLICY, expected_uid=expected_uid,
                                alternatives=lambda: former_profile_policies('alert-notifier'))


def alert_descriptor_for_service(path, *, expected_uid):
    """Root opens a checked capability; callers own and close its descriptor."""
    descriptor = None
    try:
        if os.geteuid() != 0:
            raise ValueError
        path = _absolute(str(path))
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        read_alert_profile(descriptor, expected_uid=expected_uid)
        identity = os.fstat(descriptor)
        def close_in_fork_child():
            # The trusted alert service owns this capability. An unrelated Python
            # fork must not retain it after dropping UID.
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


class AlertConnectionFactory(BoundedServiceConnectionFactory):
    """Use only a checked service descriptor; no ORM or environment selection."""

    def __init__(self, descriptor, *, expected_uid):
        try:
            profile = read_alert_profile(descriptor, expected_uid=expected_uid)
        except ProviderDenied:
            raise ProviderDenied(REFUSAL) from None
        super().__init__(profile, expected_uid=expected_uid, application_name='agent-platform-alert-notifier', refusal=REFUSAL)

    def open_backend(self):
        """Explicit isolated PostgreSQL construction; never choose a file backend."""
        profile = self.profile
        # Note: an earlier schema version is an extension's store.
        backend = (CurrentAlertStore if profile.schema_version == 2
                   else former_backend('alert-notifier', profile.schema_version, REFUSAL))
        return backend(self, database_identity=profile.database_identity,
            store=profile.store, runtime_role=profile.user, epoch=profile.epoch)
