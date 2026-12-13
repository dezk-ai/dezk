"""The schema authority and the runtime profile of a current database member, never serving SQL."""
import os

from schema_authority.registry import CURRENT
from schema_authority.snapshot import REFUSAL, authority
from workspaces.errors import ProviderDenied

__all__ = ('REFUSAL', 'authority', 'read_runtime_profile')


def read_runtime_profile(service, path, uid):
    """Reuse the operator bootstrap's exact existing family profile readers."""
    from control_plane.database_profile import PrivateDatabaseProfileSource
    if service == 'control-plane':
        if uid != 0:
            raise ProviderDenied(REFUSAL)
        return PrivateDatabaseProfileSource().read(path)
    from schema_authority.bootstrap import PROFILES
    _kind, reader, scoped = PROFILES[service]
    if not scoped and uid != 0:
        raise ProviderDenied(REFUSAL)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        profile = reader(fd, expected_uid=uid) if scoped else reader(fd)
        if profile.schema_version != CURRENT[service].version:
            raise ProviderDenied(REFUSAL)
        return profile
    finally:
        os.close(fd)
