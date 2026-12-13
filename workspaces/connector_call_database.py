"""Protected capability for one connector call-log database.

It selects no live root and grants no connector or tenant authority.
"""
from dataclasses import dataclass
from pathlib import Path

from .errors import ProviderDenied

from .runtime_postgresql_profile import (
    ServiceDatabaseProfile, ServiceProfilePolicy, read_service_profile, BoundedServiceConnectionFactory,
)
from .connector_call_postgresql import (
    PostgreSQLCallRecords,
    connector_member as connector_member,
    connector_schema_policy,
)

REFUSAL = 'Connector call database credentials or connection unavailable.'
FIELDS = frozenset({'schema', 'service', 'database', 'user', 'password', 'host', 'port', 'sslrootcert',
                    'database_identity', 'store', 'epoch', 'budget_directory', 'schema_version'})


@dataclass(frozen=True)
class ConnectorCallDatabaseProfile(ServiceDatabaseProfile):
    schema_version: int = 2


POLICY = ServiceProfilePolicy('connector-call-log', FIELDS, ConnectorCallDatabaseProfile, REFUSAL,
    lambda value, uid:type(value['schema_version']) is int and value['schema_version'] == 2)


def read_connector_call_profile(descriptor, *, expected_uid):
    return read_service_profile(descriptor, POLICY, expected_uid=expected_uid)


class ConnectorCallConnectionFactory(BoundedServiceConnectionFactory):
    def __init__(self, descriptor, *, expected_uid, member="connector-mcp"):
        self.member=member
        self.schema_policy=connector_schema_policy(member)
        super().__init__(read_connector_call_profile(descriptor, expected_uid=expected_uid), expected_uid=expected_uid,
                         application_name='agent-platform-connector-calls', refusal=REFUSAL)

    def open_backend(self):
        profile = self.profile
        selection = getattr(self, '_connector_selection', None) or getattr(self, '_web_search_selection', None)
        return PostgreSQLCallRecords(self, database_identity=profile.database_identity, store=profile.store,
                                     runtime_role=profile.user, epoch=profile.epoch,
                                     selection_guard=None if selection is None else selection.check,member=self.member)


def require_distinct_connector_profiles(profiles):
    """Permit shared databases only across distinct fixed credential domains."""
    seen=[set()for _ in range(7)]
    try:
        for member,profile in profiles:
            connector_schema_policy(member)
            budget=Path(profile.budget_directory).lstat()
            values=(member,(profile.host,profile.port,profile.user),profile.password,
                profile.database_identity,profile.store,profile.budget_directory,
                (budget.st_dev,budget.st_ino))
            for group,value in zip(seen,values,strict=True):
                if value in group:raise ValueError
                group.add(value)
    except (OSError,ValueError,TypeError,AttributeError):
        raise ProviderDenied(REFUSAL)from None
