"""Protected controller-only service credential; no live profile activation."""
from dataclasses import dataclass
import os
from uuid import UUID

from .runtime_postgresql_profile import (ServiceDatabaseProfile, ServiceProfilePolicy,
    read_service_profile, BoundedServiceConnectionFactory, protect_service_profile)
from .controller_admission_postgresql import (PostgreSQLControllerBackend, UnifiedControllerBackend,
    _controller_execution_is_unified, ControllerAdmissionRecords, ControllerPolicyRecords, ControllerRepairAuditRecords)
from .controller_execution_schema import REFUSAL
from .runtime_postgresql_primitives import CONTROLLER_CONNECTION_SLOTS
from .errors import ProviderDenied

FIELDS = frozenset({'schema','service','database','user','password','host','port','sslrootcert',
    'database_identity','store','epoch','budget_directory','schema_version','fleet_identity','policy_capacity'})


@dataclass(frozen=True)
class ControllerDatabaseProfile(ServiceDatabaseProfile):
    schema_version: int = 2
    fleet_identity: str = ''
    policy_capacity: int = 65536


def valid_profile(value, uid):
    try:
        return (uid == 0 and type(value['schema_version']) is int and value['schema_version'] == 2
                and type(value['policy_capacity']) is int and value['policy_capacity'] >= 65536  # Only rises
                and str(UUID(value['fleet_identity'])) == value['fleet_identity'])
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


POLICY = ServiceProfilePolicy('controller-admission', FIELDS,
    ControllerDatabaseProfile, REFUSAL, valid_profile)


def read_controller_profile(descriptor, *, expected_uid):
    return read_service_profile(descriptor, POLICY, expected_uid=expected_uid)


class ControllerConnectionFactory(BoundedServiceConnectionFactory):
    def __init__(self, configuration, *, expected_uid=0):
        if os.geteuid() != 0 or expected_uid != 0:
            raise ProviderDenied(REFUSAL)
        try:
            descriptor = protect_service_profile(configuration)
            profile = read_controller_profile(descriptor, expected_uid=expected_uid)
        except (ValueError, OSError, TypeError):
            raise ProviderDenied(REFUSAL) from None
        super().__init__(profile, expected_uid=expected_uid,
            application_name='agent-platform-controller-admission', refusal=REFUSAL,
            slots=None, max_slots=CONTROLLER_CONNECTION_SLOTS)
        self._unified = None

    def is_unified(self):
        if self._unified is None:
            self._unified = _controller_execution_is_unified(self)
        return self._unified

    def _backend(self):
        p = self.profile
        backend_type = UnifiedControllerBackend if self.is_unified() else PostgreSQLControllerBackend
        return backend_type(self, database_identity=p.database_identity,
            store=p.store, runtime_role=p.user, epoch=p.epoch)

    def open_admission(self):
        backend = self._backend()
        try:
            return ControllerAdmissionRecords(backend, fleet_identity=self.profile.fleet_identity)
        except BaseException:
            backend.close()
            raise

    def open_policy(self):
        backend = self._backend()
        try:
            return ControllerPolicyRecords(backend, fleet_identity=self.profile.fleet_identity)
        except BaseException:
            backend.close()
            raise

    def open_repair_audit(self):
        backend = self._backend()
        try:
            return ControllerRepairAuditRecords(backend, fleet_identity=self.profile.fleet_identity)
        except BaseException:
            backend.close()
            raise
