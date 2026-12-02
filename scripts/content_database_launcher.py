"""Root delivery of the existing content SQL profile to its admitted owner."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re

from workspaces.alert_selection import actor
from workspaces.operator_records import digest
from workspaces.content_database import ContentConnectionFactory
from workspaces.firecracker import ProviderDenied
from workspaces.network_observation_selection import absolute_syntax
from workspaces.runtime_postgresql_profile import checked_spawn_profile, read_root_record

REFUSAL = 'Selected current content launch unavailable or conflicting.'
# ADR 0198: content has no SQLite store to fall back to.
MISSING = ('Content service PostgreSQL pin required; content does not start without '
           'pins/content-service-database.json and content-service.postgresql-required.json.')


def refuse_historical_content(root):
    """Refuse retained historical facts instead of importing or hiding them."""
    root = Path(root)
    if (any(root.glob('*.sqlite3*')) or any(root.glob('delivery-policy.db*'))):
        raise ProviderDenied(REFUSAL)


@dataclass(frozen=True)
class ContentDatabaseLauncher:
    profile: Path
    profile_sha256: str
    binding: dict
    service_uid: int

    @contextmanager
    def exec_configuration(self):
        with checked_spawn_profile(self.profile, self.profile_sha256, self.binding,
                lambda fd: ContentConnectionFactory(fd, expected_uid=self.service_uid), REFUSAL) as capability:
            yield dict(profile_fd=capability.fd, profile_sha256=capability.hash)


def configured_content_launcher(state, *, service_uid):
    """Read existing root selection; this function publishes no selection.

    A root without the pin and its marker refuses (ADR 0198).
    """
    try:
        if os.geteuid() != 0 or type(service_uid) is not int or not 0 < service_uid < 2**32 - 1:
            raise ValueError
        state = absolute_syntax(str(state))
        pin = state / 'pins/content-service-database.json'
        required = state / 'content-service.postgresql-required.json'
        present = (os.path.lexists(pin), os.path.lexists(required))
        if present == (False, False):
            raise ProviderDenied(MISSING)
        if present != (True, True):
            raise ValueError
        value, marker = read_root_record(pin), read_root_record(required)
        fields = {'schema', 'service', 'runtime_profile', 'profile_sha256', 'binding', 'operator', 'service_uid'}
        if (type(value) is not dict or set(value) != fields
                or type(value['schema']) is not int or value['schema'] != 1
                or value['service'] != 'content-service'
                or type(value['service_uid']) is not int or value['service_uid'] != service_uid
                or type(value['profile_sha256']) is not str
                or not re.fullmatch('[a-f0-9]{64}', value['profile_sha256'])
                or type(value['binding']) is not dict
                or type(marker) is not dict or type(marker.get('schema')) is not int
                or marker != dict(schema=1, service='content-service', launch_sha256=digest(value))):
            raise ValueError
        actor(value['operator'])
        return ContentDatabaseLauncher(absolute_syntax(value['runtime_profile']), value['profile_sha256'],
                                       value['binding'], service_uid)
    except (OSError, ValueError, TypeError, KeyError):
        raise ProviderDenied(REFUSAL) from None
