"""Protected host gate credentials for the existing trusted model service.

This module does not create a gate, migrate its source or select a live backend.
"""
from dataclasses import dataclass
import os


from .runtime_postgresql_version import current_profile_policy
from .runtime_postgresql_schema import detect_unified_service_schema
from .errors import ProviderDenied
# Note: the store classes and the earlier profiles, imported with this module so that a domain that
# preloads it needs no late import when a store opens.
from .service_schema_current import (
    CurrentHostGateRecords,
    UnifiedHostGateRecords,
    former_backend,
    former_profile_policies,
)
from .model_ledger_database import require_service_ca_access,service_ca_identity
from .network_observation_database import _absolute
from .profile_fork import protect_profile_descriptor
from .runtime_postgresql_profile import (
    ServiceDatabaseProfile,ServiceProfilePolicy,read_service_profile,BoundedServiceConnectionFactory,
)

REFUSAL = 'Host gate credentials or connection unavailable.'
FIELDS = frozenset({'schema', 'service', 'database', 'user', 'password', 'host', 'port',
                    'sslrootcert', 'database_identity', 'store', 'epoch', 'budget_directory', 'service_uid', 'lock_device', 'lock_inode'})


@dataclass(frozen=True)
class HostGateDatabaseProfile(ServiceDatabaseProfile):
    service_uid: int
    lock_device: int
    lock_inode: int
    schema_version: int


# The base fields and checks; the open edition reads only CURRENT_PROFILE_POLICY.
PROFILE_POLICY=ServiceProfilePolicy('host-model-gate',FIELDS,HostGateDatabaseProfile,REFUSAL,lambda v,u:type(v['service_uid']) is int and 0<v['service_uid']==u<2**32-1 and type(v['lock_device']) is int and 0<=v['lock_device']<2**63 and type(v['lock_inode']) is int and 0<v['lock_inode']<2**63)

CURRENT_PROFILE_POLICY = current_profile_policy(PROFILE_POLICY)

def read_host_gate_profile(descriptor, *, expected_uid):
    return read_service_profile(descriptor,CURRENT_PROFILE_POLICY,expected_uid=expected_uid,
        alternatives=lambda: former_profile_policies('host-model-gate'))


def host_gate_descriptor_for_service(path, *, expected_uid, expected_gid=None, supplementary_groups=()):
    """Root opens a checked capability; callers own and close its descriptor."""
    descriptor = None
    try:
        if os.geteuid() != 0:
            raise ValueError
        uid, gid, groups = service_ca_identity(expected_uid, expected_gid, supplementary_groups)
        path = _absolute(str(path))
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        profile = read_host_gate_profile(descriptor, expected_uid=expected_uid)
        require_service_ca_access(profile.sslrootcert, expected_uid=uid, expected_gid=gid,
                                  supplementary_groups=groups)
        protect_profile_descriptor(descriptor, os.fstat(descriptor))
        return descriptor
    except (OSError, ValueError, TypeError, ProviderDenied):
        if descriptor is not None:
            os.close(descriptor)
        raise ProviderDenied(REFUSAL) from None


def _host_model_gate_is_unified(connect):
    return detect_unified_service_schema(
        connect,
        target_schema='node',
        target_table='host_model_gate',
        legacy_schema='host_model_gate',
        legacy_table='gate',
        refusal=REFUSAL,
    )


class HostGateConnectionFactory(BoundedServiceConnectionFactory):
    def __init__(self,descriptor, *, expected_uid):
        self._unified = None
        super().__init__(read_host_gate_profile(descriptor,expected_uid=expected_uid),expected_uid=expected_uid,
            application_name='agent-platform-host-model-gate',refusal=REFUSAL)

    def open_backend(self):
        profile=self.profile
        # Note: an earlier schema version is an extension's store.
        if profile.schema_version == 2:
            if getattr(self, '_unified', None) is None:
                self._unified = _host_model_gate_is_unified(self)
            backend = UnifiedHostGateRecords if self._unified else CurrentHostGateRecords
        else:
            backend = former_backend('host-model-gate', profile.schema_version, REFUSAL)
        return backend(self,database_identity=profile.database_identity,store=profile.store,
            runtime_role=profile.user,service_uid=profile.service_uid,lock_device=profile.lock_device,
            lock_inode=profile.lock_inode,epoch=profile.epoch)
