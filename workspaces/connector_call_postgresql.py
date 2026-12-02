"""Connector call observations on a fixed model-defined PostgreSQL schema.

The trusted host supplies a bounded factory. This module holds no DDL
credential, selects no live store and cannot authorize a provider effect.
"""
from .runtime_postgresql_schema import generated_service_policy

from contextlib import contextmanager
from .firecracker import ProviderDenied
from .connector_call_store import CallQueries
from .runtime_postgresql_records import CheckedServiceRecords
from . import connector_calls_schema_generated as generated

REFUSAL = 'Connector call storage unavailable or conflicting.'
SCHEMA_POLICY = generated_service_policy('connector_calls', refusal=REFUSAL)


_PROVIDER_MEMBERS={'mcp':'connector-mcp','web-search':'connector-web-search'}
_MEMBER_SCHEMAS={'connector-mcp':None,'connector-web-search':'connector_calls_web_search'}


def _added():
    """By provider, the call-log member and its schema that an extension adds for its providers (its
    ``call_members``); the open edition adds none."""
    from .connector_manifest import _extension_part
    part=_extension_part()
    return part.call_members() if part is not None else {}


def connector_member(provider):
    if type(provider) is str and provider in _PROVIDER_MEMBERS:
        return _PROVIDER_MEMBERS[provider]
    added=_added().get(provider) if type(provider) is str else None
    if added is None:
        raise ProviderDenied(REFUSAL)
    return added[0]


def connector_schema_policy(member):
    if type(member) is str and member in _MEMBER_SCHEMAS:
        schema=_MEMBER_SCHEMAS[member]
    else:
        schema=next((added[1] for added in (_added().values() if type(member) is str else ()) if added[0]==member),
                    None)
        if schema is None:
            raise ProviderDenied(REFUSAL)
    if schema is None:return SCHEMA_POLICY
    from .schema_instance_policy import fixed_alias_policy
    return fixed_alias_policy(schema,SCHEMA_POLICY)


def require_connector_member(records,member):
    policy=connector_schema_policy(member)
    if (getattr(records,'connector_member',None)!=member
            or getattr(records,'schema_policy',None)!=policy):
        raise ProviderDenied(REFUSAL)
    return policy.schema

class PostgreSQLCallRecords(CallQueries, CheckedServiceRecords):
    schema_version = 2
    schema_policy = SCHEMA_POLICY
    table = 'connector_calls.calls'
    configuration = 'connector_calls.configuration'
    marker = '%s'
    refusal = REFUSAL
    transaction_refusal = 'Connector call operation requires its checked transaction.'


    def __init__(self, *args, selection_guard=None, member="connector-mcp", **kwargs):
        self.connector_member=member
        self.schema_policy=connector_schema_policy(member)
        self.table=self.schema_policy.schema+".calls"
        self.configuration=self.schema_policy.schema+".configuration"
        self._selection_guard = selection_guard
        super().__init__(*args, **kwargs)

    @contextmanager
    def transaction(self, *, readonly=False):
        if self._selection_guard is not None:
            self._selection_guard()
        with super().transaction(readonly=readonly):
            yield
