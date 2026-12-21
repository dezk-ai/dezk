"""Connector call observations on a fixed model-defined PostgreSQL schema.

The trusted host supplies a bounded factory. This module holds no DDL
credential, selects no live store and cannot authorize a provider effect.
"""
from contextlib import contextmanager
from functools import cache
import re
from .errors import ProviderDenied
from .connector_call_store import CallQueries
from .runtime_postgresql_privileges import COLUMN_RIGHTS, SEQUENCE_RIGHTS, TABLE_RIGHTS, read_relation_access
from .runtime_postgresql_records import CheckedServiceRecords
from .runtime_postgresql_schema import generated_service_policy, verify_catalog_once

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


_UNIFIED_CONNECTOR_TOKEN = object()
_UNIFIED_CONNECTOR_TABLES = tuple(sorted(SCHEMA_POLICY.columns))
_UNIFIED_CONNECTOR_COLUMNS = {
    f'connector_{table}': tuple(
        [(col, dtype, 'NO' if not_null else 'YES') for col, dtype, not_null in cols]
        + ([('member', 'text', 'NO')] if table == 'configuration' else [('store', 'uuid', 'NO')])
    )
    for table, cols in SCHEMA_POLICY.columns.items()
}
_UNIFIED_CONNECTOR_POLICIES = [
    (
        table,
        f'{table}_role_isolation',
        'PERMISSIVE',
        '{public}',
        'ALL',
        expr,
        expr,
    )
    for table in sorted(_UNIFIED_CONNECTOR_COLUMNS)
    for expr in (
        '(runtime_role = CURRENT_USER)'
        if table == 'connector_configuration'
        else f'(EXISTS ( SELECT 1 FROM connector_configuration cfg WHERE ((cfg.runtime_role = CURRENT_USER) AND (cfg.store = {table}.store))))',
    )
]
_UNIFIED_CONNECTOR_FUNCTIONS = ('broker.connector_store()',)
_UNIFIED_CONNECTOR_CHECKED_FUNCS = (
    'connector_store',
    *(f'connector_{func}' for _, _, func, _ in SCHEMA_POLICY.triggers),
)
_UNIFIED_CONNECTOR_TRIGGERS = sorted(
    (f'connector_{table}', enabled, f'connector_{func}', secdef)
    for table, enabled, func, secdef in SCHEMA_POLICY.triggers
)
_CALLS_SELECT_COLS = ','.join(col for col, _, _ in SCHEMA_POLICY.columns['calls'])
_PROVIDER_OPS_SELECT_COLS = ','.join(col for col, _, _ in SCHEMA_POLICY.columns['provider_operations'])
_CONNECTOR_TABLE_ALT = '|'.join(sorted(_UNIFIED_CONNECTOR_TABLES, key=len, reverse=True))


@cache
def _connector_table_pattern(legacy_schema):
    return re.compile(
        r"('(?:''|[^'])*')|(?<![a-zA-Z0-9_.])"
        + re.escape(legacy_schema)
        + r'\.(' + _CONNECTOR_TABLE_ALT + r')\b'
    )


@cache
def _rewrite_connector_sql(legacy_schema, statement):
    """Rewrite legacy ``<schema>.<table>`` SQL to store-scoped ``broker.connector_*``."""
    rewritten = _connector_table_pattern(legacy_schema).sub(
        lambda match: match.group(1) if match.group(1) is not None else 'broker.connector_' + match.group(2),
        statement,
    )
    rewritten = rewritten.replace(
        'SELECT * FROM broker.connector_calls ',
        f'SELECT {_CALLS_SELECT_COLS} FROM broker.connector_calls ',
    )
    rewritten = rewritten.replace(
        'SELECT * FROM broker.connector_provider_operations ',
        f'SELECT {_PROVIDER_OPS_SELECT_COLS} FROM broker.connector_provider_operations ',
    )
    rewritten = rewritten.replace(
        'SELECT id AS cursor,* FROM broker.connector_provider_operations ',
        f'SELECT id AS cursor,{_PROVIDER_OPS_SELECT_COLS} FROM broker.connector_provider_operations ',
    )
    return re.sub(r'\bON\s+CONFLICT\s*\((?!\s*store\b)', 'ON CONFLICT(store,', rewritten)


def _normalize_connector_policy_row(row):
    tablename, policyname, permissive, roles_text, cmd, qual, with_check = row
    return (
        tablename,
        policyname,
        permissive,
        roles_text,
        cmd,
        ' '.join((qual or '').split()),
        ' '.join((with_check or '').split()),
    )


def _verify_unified_connector_schema(connection, expected_role, policy):
    """Verify ``broker.connector_*`` structure, RLS policies, grants, functions, ACLs, and triggers (#1875)."""
    table_names = sorted(_UNIFIED_CONNECTOR_COLUMNS)
    rows = connection.execute(
        'SELECT table_name, column_name, data_type, is_nullable '
        'FROM information_schema.columns '
        "WHERE table_schema = 'broker' AND table_name = ANY(%s) "
        'ORDER BY table_name, ordinal_position',
        (table_names,),
    ).fetchall()
    actual = {name: [] for name in table_names}
    for table_name, column_name, data_type, is_nullable in rows:
        if table_name in actual:
            actual[table_name].append((column_name, data_type, is_nullable))
    if any(sorted(actual[name]) != sorted(_UNIFIED_CONNECTOR_COLUMNS[name]) for name in table_names):
        raise ProviderDenied(REFUSAL)
    rls_rows = connection.execute(
        'SELECT c.relname, (c.relrowsecurity AND c.relforcerowsecurity) '
        'FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace '
        "WHERE n.nspname = 'broker' AND c.relname = ANY(%s) ORDER BY c.relname",
        (table_names,),
    ).fetchall()
    if rls_rows != [(name, True) for name in table_names]:
        raise ProviderDenied(REFUSAL)
    policy_rows = [
        _normalize_connector_policy_row(row)
        for row in connection.execute(
            'SELECT tablename, policyname, permissive, roles::text, cmd, qual, with_check '
            'FROM pg_catalog.pg_policies '
            "WHERE schemaname = 'broker' AND tablename = ANY(%s) "
            'ORDER BY tablename, policyname',
            (table_names,),
        ).fetchall()
    ]
    if policy_rows != _UNIFIED_CONNECTOR_POLICIES:
        raise ProviderDenied(REFUSAL)
    public_or_legacy = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM pg_database d, LATERAL aclexplode(NULLIF(COALESCE(d.datacl,acldefault('d',d.datdba)),'{}'::aclitem[])) a WHERE d.datname=current_database() AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_namespace n, LATERAL aclexplode(NULLIF(n.nspacl,'{}'::aclitem[])) a WHERE n.nspname='broker' AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace, LATERAL aclexplode(NULLIF(c.relacl,'{}'::aclitem[])) a WHERE n.nspname='broker' AND c.relname = ANY(%s) AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_attribute col JOIN pg_class t ON t.oid=col.attrelid JOIN pg_namespace n ON n.oid=t.relnamespace, LATERAL aclexplode(NULLIF(col.attacl,'{}'::aclitem[])) a WHERE n.nspname='broker' AND t.relname = ANY(%s) AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace, LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a WHERE n.nspname='broker' AND p.proname = ANY(%s) AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_catalog.pg_namespace n WHERE n.nspname=%s AND pg_catalog.has_schema_privilege(current_user, n.oid, 'USAGE'))",
        (table_names, table_names, list(_UNIFIED_CONNECTOR_CHECKED_FUNCS), policy.schema),
    ).fetchone()
    if public_or_legacy and public_or_legacy[0]:
        raise ProviderDenied(REFUSAL)
    role_row = connection.execute(
        'SELECT current_user,session_user,rolsuper,rolcreatedb,rolcreaterole,'
        'rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user'
    ).fetchone()
    if role_row != (expected_role, expected_role, False, False, False, False, False):
        raise ProviderDenied(REFUSAL)
    if connection.execute(
        'SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname<>current_user '
        "AND pg_has_role(current_user,oid,'MEMBER')) "
        "OR has_database_privilege(current_database(),'CREATE,TEMP')"
    ).fetchone()[0]:
        raise ProviderDenied(REFUSAL)
    schemas = connection.execute(
        'SELECT nspname, nspowner=(SELECT oid FROM pg_roles WHERE rolname=current_user), '
        "has_schema_privilege(oid,'USAGE'), has_schema_privilege(oid,'CREATE') "
        'FROM pg_namespace '
        "WHERE nspname NOT IN ('pg_catalog','information_schema') "
        "AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp_%'"
    ).fetchall()
    if (not any(name == 'broker' and usage for name, _, usage, _ in schemas)
            or any(owner or create or (usage and name != 'broker') for name, owner, usage, create in schemas)):
        raise ProviderDenied(REFUSAL)
    relations = connection.execute(
        'SELECT c.oid, n.nspname, c.relname, c.relkind, '
        'c.relowner=(SELECT oid FROM pg_roles WHERE rolname=current_user) '
        'FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace '
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema') "
        "AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp_%' "
        "AND c.relkind IN ('r','p','v','m','f','S')"
    ).fetchall()
    access = read_relation_access(connection, relations, refusal=REFUSAL)
    present = set()
    for oid, namespace, name, kind, owned in relations:
        known = namespace == 'broker' and name in _UNIFIED_CONNECTOR_COLUMNS and kind == 'r'
        if owned:
            raise ProviderDenied(REFUSAL)
        orig_name = name[len('connector_'):] if known else None
        expected = policy.table_privileges[orig_name] if known else set()
        updates = policy.updates[orig_name] if known else frozenset()
        rights = SEQUENCE_RIGHTS if kind == 'S' else TABLE_RIGHTS
        for right in rights:
            actual_right, grantable = access[oid].privileges[right]
            if actual_right != (right in expected) or grantable:
                raise ProviderDenied(REFUSAL)
        if kind == 'S':
            continue
        if known:
            present.add(name)
        for column, _, _ in access[oid].columns:
            for right in COLUMN_RIGHTS:
                wanted = known and (right in expected or (right == 'UPDATE' and column in updates))
                actual_right, grantable = access[oid].column_privileges[column, right]
                if actual_right != wanted or grantable:
                    raise ProviderDenied(REFUSAL)
    if present != set(_UNIFIED_CONNECTOR_COLUMNS):
        raise ProviderDenied(REFUSAL)
    allowed_funcs = set()
    for function in _UNIFIED_CONNECTOR_FUNCTIONS:
        oid = connection.execute('SELECT %s::regprocedure::oid', (function,)).fetchone()[0]
        if connection.execute(
            "SELECT has_function_privilege(%s,'EXECUTE'), has_function_privilege(%s,'EXECUTE WITH GRANT OPTION')",
            (oid, oid),
        ).fetchone() != (True, False):
            raise ProviderDenied(REFUSAL)
        allowed_funcs.add(oid)
    executable = connection.execute(
        'SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace '
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' "
        "AND n.nspname NOT LIKE 'pg_temp_%' AND has_function_privilege(p.oid,'EXECUTE')"
    ).fetchall()
    if {row[0] for row in executable} != allowed_funcs:
        raise ProviderDenied(REFUSAL)
    triggers = connection.execute(
        'SELECT c.relname, t.tgenabled, p.proname, p.prosecdef '
        'FROM pg_trigger t '
        'JOIN pg_class c ON c.oid = t.tgrelid '
        'JOIN pg_namespace n ON n.oid = c.relnamespace '
        'JOIN pg_proc p ON p.oid = t.tgfoid '
        "WHERE n.nspname = 'broker' AND c.relname = ANY(%s) "
        'AND NOT t.tgisinternal ORDER BY c.relname, t.tgname',
        (table_names,),
    ).fetchall()
    if triggers != _UNIFIED_CONNECTOR_TRIGGERS:
        raise ProviderDenied(REFUSAL)


class UnifiedPostgreSQLCallRecords(PostgreSQLCallRecords):
    """Unified ``broker.connector_*`` call-log adapter scoped by store RLS (#1875 slice 5.3f)."""

    def _connection_schema(self):
        return 'broker'

    def _verify_schema(self, connection):
        verify_catalog_once(
            connection,
            self.role,
            (_UNIFIED_CONNECTOR_TOKEN, self.connector_member),
            (self.identity, self.store, self.epoch),
            self.refusal,
            lambda conn: _verify_unified_connector_schema(conn, self.role, self.schema_policy),
        )

    def _check_binding(self, connection):
        actual = connection.execute(
            'SELECT database_identity,store,epoch,schema_version,runtime_role,member '
            'FROM broker.connector_configuration WHERE store=%s',
            (self.store,),
        ).fetchall()
        if actual != [(self.identity, self.store, self.epoch, self.schema_version, self.role, self.connector_member)]:
            raise ProviderDenied(self.refusal)

    def _prepare_query(self, query):
        return _rewrite_connector_sql(self.schema_policy.schema, query)
