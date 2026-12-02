"""Root pin selection for the complete node process; no store activation."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re

from workspaces.operator_records import digest
from workspaces.alert_selection import actor
from workspaces.firecracker import ProviderDenied
from workspaces.node_process_database import NodeConnectionFactory
from workspaces.runtime_postgresql_profile import read_root_record

REFUSAL='Original current node process launch capability required.'


@dataclass(frozen=True)
class NodeProcessLauncher:
    profile: str
    profile_sha256: str
    binding: dict
    service_uid: int

    @contextmanager
    def turn(self):
        from workspaces.runtime_postgresql_profile import checked_spawn_profile
        with checked_spawn_profile(self.profile,self.profile_sha256,self.binding,
                lambda fd:NodeConnectionFactory(fd,expected_uid=self.service_uid),REFUSAL) as capability:
            yield capability


def configured_node_process_launcher(state, *, service_uid):
    if type(service_uid) is not int or not 0<=service_uid<2**32-1:
        raise ProviderDenied(REFUSAL)
    state=Path(state)
    pin=state/'pins/node-process-database.json'
    required=state/'node-process.postgresql-required.json'
    present=[os.path.lexists(path) for path in (pin,required)]
    if not any(present):return None
    if os.geteuid()!=0:raise ProviderDenied(REFUSAL)
    if not all(present):raise ProviderDenied(REFUSAL)
    try:
        value=read_root_record(pin);marker=read_root_record(required)
        if (type(value) is not dict or set(value)!={'schema','service','runtime_profile','profile_sha256','binding','operator'}
                or type(value['schema']) is not int or value['schema']!=1 or value['service']!='node-process'
                or type(value['profile_sha256']) is not str or not re.fullmatch('[a-f0-9]{64}',value['profile_sha256'])
                or type(marker) is not dict or type(marker.get('schema')) is not int
                or marker!=dict(schema=1,service='node-process',launch_sha256=digest(value))):
            raise ValueError
        actor(value['operator'])
        return NodeProcessLauncher(value['runtime_profile'],value['profile_sha256'],value['binding'],service_uid)
    except (OSError,ValueError,TypeError,KeyError):raise ProviderDenied(REFUSAL) from None
