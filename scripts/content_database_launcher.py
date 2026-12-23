"""Root delivery of the existing content SQL profile to its admitted owner."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path

from scripts.service_database_launcher import read_launch_selection
from workspaces.content_database import ContentConnectionFactory
from workspaces.errors import ProviderDenied
from workspaces.network_observation_selection import absolute_syntax
from workspaces.operator_records import digest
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
    if type(service_uid) is not int or not 0 < service_uid < 2**32 - 1:
        raise ProviderDenied(REFUSAL)
    value = read_launch_selection(
        state,
        refusal=REFUSAL,
        service='content-service',
        missing_error=MISSING,
        service_uid=service_uid,
        require_pin_uid=True,
        read_record=read_root_record,
        geteuid=os.geteuid,
    )
    return ContentDatabaseLauncher(absolute_syntax(value['runtime_profile']), value['profile_sha256'],
                                   value['binding'], service_uid)
