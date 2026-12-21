"""Private model-ledger credentials and shared namespace admission.

This module does not provision namespaces, transfer state or select a live backend.
"""
from dataclasses import dataclass, field
import os
import subprocess
from uuid import UUID

from .runtime_postgresql_version import current_profile_policy
from .runtime_postgresql_profile import BoundedServiceConnectionFactory, ServiceProfilePolicy, read_service_profile
from .runtime_postgresql_schema import detect_unified_service_schema
from .errors import ProviderDenied
from .profile_fork import protect_profile_descriptor
from .runtime_postgresql_primitives import _absolute, _ca

REFUSAL = 'Model ledger credentials or connection unavailable.'
FIELDS = frozenset({'schema', 'service', 'database', 'user', 'password', 'host', 'port',
                    'sslrootcert', 'database_identity', 'store', 'epoch', 'budget_directory'})


@dataclass(frozen=True)
class ModelLedgerDatabaseProfile:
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
    schema_version: int = 2


# The model ledger service never runs as root.
PROFILE_POLICY = ServiceProfilePolicy('model-ledger', FIELDS, ModelLedgerDatabaseProfile, REFUSAL, lambda value, uid: uid > 0)
CURRENT_PROFILE_POLICY = current_profile_policy(PROFILE_POLICY)


def read_model_ledger_profile(descriptor, *, expected_uid):
    """Read a launcher capability without consuming or taking ownership of it."""
    return read_service_profile(descriptor, CURRENT_PROFILE_POLICY, expected_uid=expected_uid)


def service_ca_identity(expected_uid, expected_gid=None, supplementary_groups=()):
    """Check trusted process facts; UID-only calls retain the minimum identity."""
    def valid(value):
        return type(value) is int and 0 < value < 2**32 - 1
    if (not valid(expected_uid) or type(supplementary_groups) is not tuple
            or any(not valid(group) for group in supplementary_groups)
            or expected_gid is None and supplementary_groups
            or expected_gid is not None and not valid(expected_gid)):
        raise ProviderDenied(REFUSAL)
    return expected_uid, expected_uid if expected_gid is None else expected_gid, supplementary_groups


def require_service_ca_access(path, *, expected_uid, expected_gid=None, supplementary_groups=()):
    """Root checks the public CA under the trusted admitted process identity."""
    try:
        if os.geteuid() != 0: raise ValueError
        uid, gid, groups = service_ca_identity(expected_uid, expected_gid, supplementary_groups)
        path = _ca(path)
        identity = os.stat(path, follow_symlinks=False)
        code = """import os,sys,stat
try:
 fd=os.open(sys.argv[1],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
 try:
  s=os.fstat(fd)
  assert stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode&0o022
  assert (s.st_dev,s.st_ino)==(int(sys.argv[2]),int(sys.argv[3]))
  assert os.read(fd,1)
 finally:os.close(fd)
except Exception:sys.exit(1)
"""
        result = subprocess.run(['/usr/bin/python3','-I','-S','-c',code,path,str(identity.st_dev),str(identity.st_ino)],
            user=uid,group=gid,extra_groups=groups,env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent'},
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            close_fds=True,pass_fds=(),timeout=5)
        if result.returncode != 0: raise ValueError
    except (OSError,ValueError,TypeError,ProviderDenied,subprocess.SubprocessError):
        raise ProviderDenied(REFUSAL) from None


def model_ledger_descriptor_for_service(path, *, expected_uid, expected_gid=None, supplementary_groups=()):
    """Root opens a checked capability; callers own and close its descriptor."""
    descriptor = None
    try:
        if os.geteuid() != 0:
            raise ValueError
        uid, gid, groups = service_ca_identity(expected_uid, expected_gid, supplementary_groups)
        path = _absolute(str(path))
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        profile = read_model_ledger_profile(descriptor, expected_uid=expected_uid)
        require_service_ca_access(profile.sslrootcert, expected_uid=uid, expected_gid=gid,
                                  supplementary_groups=groups)
        protect_profile_descriptor(descriptor, os.fstat(descriptor))
        return descriptor
    except (OSError, ValueError, TypeError, ProviderDenied):
        if descriptor is not None:
            os.close(descriptor)
        raise ProviderDenied(REFUSAL) from None


class ModelLedgerConnectionFactory(BoundedServiceConnectionFactory):
    """Use only a checked service descriptor; no ORM or environment selection."""

    def __init__(self, descriptor, *, expected_uid):
        try:
            profile = read_model_ledger_profile(descriptor, expected_uid=expected_uid)
        except ProviderDenied:
            raise ProviderDenied(REFUSAL) from None
        super().__init__(profile, expected_uid=expected_uid, application_name='agent-platform-model-ledger', refusal=REFUSAL)
        self._unified = None

    def is_unified(self):
        if self._unified is None:
            self._unified = detect_unified_service_schema(
                self,
                target_schema='broker',
                target_table='model_ledger_configuration',
                legacy_schema='model_ledger',
                legacy_table='configuration',
                refusal=REFUSAL,
            )
        return self._unified

    def probe(self):
        """Check the immutable service anchor without selecting a user namespace."""
        profile = self.profile
        backend = self._backend_type()(self, database_identity=profile.database_identity,
            store=profile.store, admission_store=profile.store, runtime_role=profile.user, epoch=profile.epoch)
        backend.close()

    def open_backend(self, namespace):
        """The trusted host supplies the file-local namespace, never a guest."""
        try:
            if type(namespace) is not str or str(UUID(namespace)) != namespace or namespace == self.profile.store:
                raise ValueError
        except (ValueError,TypeError,AttributeError): raise ProviderDenied(REFUSAL) from None
        profile = self.profile
        return self._backend_type()(self, database_identity=profile.database_identity,
            store=namespace, admission_store=profile.store, runtime_role=profile.user, epoch=profile.epoch)

    def _backend_type(self):
        from .service_schema_current import CurrentModelLedgerRecords, UnifiedModelLedgerRecords
        return UnifiedModelLedgerRecords if self.is_unified() else CurrentModelLedgerRecords
