"""Root pin selection for the complete node process; no store activation."""
from contextlib import contextmanager
from dataclasses import dataclass
import os

from scripts.service_database_launcher import read_launch_selection
from workspaces.errors import ProviderDenied
from workspaces.node_process_database import NodeConnectionFactory
from workspaces.runtime_postgresql_profile import read_root_record

REFUSAL = 'Original current node process launch capability required.'


@dataclass(frozen=True)
class NodeProcessLauncher:
    profile: str
    profile_sha256: str
    binding: dict
    service_uid: int

    @contextmanager
    def turn(self):
        from workspaces.runtime_postgresql_profile import checked_spawn_profile
        with checked_spawn_profile(
                self.profile, self.profile_sha256, self.binding,
                lambda fd: NodeConnectionFactory(fd, expected_uid=self.service_uid), REFUSAL) as capability:
            yield capability


def configured_node_process_launcher(state, *, service_uid):
    if type(service_uid) is not int or not 0 <= service_uid < 2**32 - 1:
        raise ProviderDenied(REFUSAL)
    value = read_launch_selection(
        state,
        refusal=REFUSAL,
        service='node-process',
        allow_missing=True,
        check_root_first=False,
        require_binding=False,
        require_runtime_profile=False,
        normalize_state=False,
        read_record=read_root_record,
        geteuid=os.geteuid,
    )
    return (None if value is None
            else NodeProcessLauncher(value['runtime_profile'], value['profile_sha256'], value['binding'], service_uid))
