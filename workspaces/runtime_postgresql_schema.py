"""Shared catalog checks with fixed, service-owned PostgreSQL policies.

Policies are trusted code constants, not selectors accepted from a caller.
This module does not select storage, initialize SQL or authorize a tenant.
"""
from dataclasses import dataclass
import hashlib
import json
import os
import threading
import weakref
from types import MappingProxyType
from .errors import ProviderDenied
from .runtime_postgresql_privileges import read_relation_access, TABLE_RIGHTS, SEQUENCE_RIGHTS, COLUMN_RIGHTS


@dataclass(frozen=True)
class ServiceSchemaPolicy:
    schema: str
    columns: dict
    table_privileges: dict
    updates: dict
    fingerprint: str
    queries: dict
    triggers: tuple
    refusal: str
    executable_functions: tuple=()
    prior_fingerprints: tuple=()


# The table rights that an extension may add; it may add column updates too (runtime_rights).
ADDED_TABLE_RIGHTS = frozenset({'SELECT', 'INSERT', 'DELETE'})


# The members of the connector call log share one contract, and each instance keeps only the writes that its
# member does (runtime_rights). Only the web search member writes its daily usage (web_search_cap_store), so each
# other instance loses the writes of `web_search_usage`. The web search member writes no approval (the MCP member and
# an extension's members do), so its instance loses the writes of `provider_operations`. SELECT stays. An extension
# can still add rights to its own instances. Migration connector_calls 0011 revokes these rights in an existing
# instance.
WRITE_RIGHTS = frozenset({'INSERT', 'DELETE'})
ONE_WRITER_TABLES = MappingProxyType({'web_search_usage': 'connector_calls_web_search'})
NOT_WRITTEN = MappingProxyType({'connector_calls_web_search': frozenset({'provider_operations'})})


def member_writes_removed(schema, tables):
    """The tables of ``tables`` whose writes the runtime role of instance ``schema`` does not get."""
    return frozenset(table for table in tables
                     if ONE_WRITER_TABLES.get(table, schema) != schema or table in NOT_WRITTEN.get(schema, ()))


# The canonical schemas to which an extension may add runtime rights, and the most that it may add to each: by table,
# the table rights and the updatable columns. Each entry is exactly the rights that the core runtime role held before
# the core stopped using them; the rows stay shared schema. An addition outside this ceiling refuses.
# - node_process, owner decision Q59: the writes that bind and drain a node service group and seal a
#   generation. The rows stay in the node process schema, because a run admission reads them in the transaction that
#   inserts the run.
# - controller_execution, reviewer_execution, model_ledger and content_service: the host link
#   records, the fleet bind and drain, the review audit acknowledgement and performance, and the turn and call
#   performance records. The core reads none of the host link and turn performance records and writes none of these.
_NONE = frozenset()
EXTENSIBLE_SCHEMAS = MappingProxyType({
    'node_process': MappingProxyType({
        'generation_seals': (frozenset({'INSERT'}), _NONE),
        'service_groups': (_NONE, frozenset({'drain', 'incarnation'})),
    }),
    'controller_execution': MappingProxyType({
        'fleet_admission': (_NONE, frozenset({'drain', 'incarnation'})),
        'link_hosts': (frozenset({'SELECT', 'INSERT', 'DELETE'}),
                       frozenset({'join_digest', 'join_expires_at', 'join_used', 'incarnation', 'budget_mib'})),
        'link_placements': (frozenset({'SELECT', 'INSERT', 'DELETE'}), frozenset({'host', 'size', 'generation'})),
        'link_replays': (frozenset({'SELECT', 'INSERT', 'DELETE'}), frozenset({'reply'})),
        'link_egress_records': (frozenset({'SELECT', 'INSERT'}), frozenset({'dns_used', 'connection_used'})),
    }),
    'reviewer_execution': MappingProxyType({
        'reviews': (_NONE, frozenset({'audit_acknowledgement', 'performance', 'performance_bound'})),
    }),
    'model_ledger': MappingProxyType({
        'configuration': (_NONE, frozenset({'next_outbox_position'})),
        'performance_outbox': (frozenset({'INSERT'}), _NONE),
    }),
    'content_service': MappingProxyType({
        'turn_performance_current': (frozenset({'SELECT', 'INSERT', 'DELETE'}), frozenset({'revision', 'outcome'})),
        'turn_performance_outbox': (frozenset({'SELECT', 'INSERT', 'DELETE'}), _NONE),
    }),
})


def extensible_schemas():
    """The schemas to which an extension may add runtime rights: its own schema instances
    (``schema_instance_fingerprints.INSTANCES`` without the open ones), within :data:`ADDED_TABLE_RIGHTS`, and the
    canonical schemas of :data:`EXTENSIBLE_SCHEMAS`, within their ceilings; never an open instance or another
    canonical schema."""
    from .schema_instance_fingerprints import INSTANCES, OPEN_INSTANCES
    return (frozenset(INSTANCES) - frozenset(OPEN_INSTANCES)) | frozenset(EXTENSIBLE_SCHEMAS)


def runtime_rights(manifest):
    """The runtime role's table rights and updatable columns of the generated contract ``manifest``.

    A connector call log instance first loses the writes that its member does not do (:func:`member_writes_removed`).

    docs/editions.md: these are the rights of the contract, and the rights that an
    extension adds to the runtime role of its schema (the ``added_schema_rights`` part: by schema name, by table, a
    pair of table rights and updatable columns).
    The tree decides, not the environment: an open tree adds none and reads no part.
    A tree with extensions refuses (``EditionRefused``) when the part is missing or None, is not a mapping, names a
    schema that may take no added rights (:func:`extensible_schemas`), names a table or a column that the contract
    does not have, names a table right other than SELECT, INSERT and DELETE, or adds to a canonical schema more than
    its ceiling in :data:`EXTENSIBLE_SCHEMAS`; it never takes the rights of the contract alone.
    Each grant step, each preparation and each runtime policy reads the rights here, so a role never gets other rights
    than its catalog check expects.
    This is an application guard over the database's own grants, not a boundary.
    """
    from collections.abc import Mapping
    from .edition import COMMERCIAL, EditionRefused, open_tree
    rights = {table: frozenset(value) for table, value in manifest.TABLE_PRIVILEGES.items()}
    updates = {table: frozenset(value) for table, value in manifest.UPDATES.items()}
    for table in member_writes_removed(manifest.SCHEMA_NAME, rights):
        rights[table] -= WRITE_RIGHTS
        updates[table] = frozenset()
    if open_tree():
        return rights, updates
    from .extensions import provided
    part = provided('added_schema_rights', {'DEZK_EDITION': COMMERCIAL})
    try:
        if not isinstance(part, Mapping) or not set(part) <= extensible_schemas():
            raise TypeError
        added = part.get(manifest.SCHEMA_NAME, {}).items()
        for table, (table_rights, columns) in added:
            columns_of = {column[0] for column in manifest.COLUMNS[table]}
            ceiling = EXTENSIBLE_SCHEMAS.get(manifest.SCHEMA_NAME, {})
            if (not isinstance(table_rights, frozenset) or not isinstance(columns, frozenset)
                    or not table_rights <= ADDED_TABLE_RIGHTS or not columns <= columns_of
                    or manifest.SCHEMA_NAME in EXTENSIBLE_SCHEMAS and (
                        table not in ceiling or not table_rights <= ceiling[table][0]
                        or not columns <= ceiling[table][1])):
                raise ValueError(table)
            rights[table] |= table_rights
            updates[table] |= columns
    except (AttributeError, KeyError, TypeError, ValueError):
        raise EditionRefused('The added_schema_rights part is malformed.') from None
    return rights, updates


def generated_service_policy(manifest, *, refusal):
    """Build a fixed runtime policy from the operator-exported current catalog and the rights of
    :func:`runtime_rights`."""
    if isinstance(manifest, str):
        from importlib import import_module
        manifest = import_module('.' + manifest + '_schema_generated', __package__)
    table_privileges, updates = runtime_rights(manifest)
    return ServiceSchemaPolicy(schema=manifest.SCHEMA_NAME, columns=manifest.COLUMNS,
        table_privileges=table_privileges, updates=updates,
        fingerprint=manifest.CATALOG_FINGERPRINT, queries=manifest.CATALOG_QUERIES,
        triggers=manifest.TRIGGERS, executable_functions=manifest.EXECUTABLE_FUNCTIONS, refusal=refusal)


def schema_fingerprint(db,queries):
    metadata={key:sorted(db.execute(query).fetchall(),key=lambda row:json.dumps(list(row),sort_keys=True,separators=(',',':')))
              for key,query in queries.items()}
    return hashlib.sha256(json.dumps(metadata,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def transaction_settings(schema, *, local=True):
    """One statement for the six runtime settings, local to the transaction by default.

    The schema is a trusted policy constant, never caller input.
    """
    scope = 'true' if local else 'false'
    return ("SELECT pg_catalog.set_config('lock_timeout','1s'," + scope + "),"
            "pg_catalog.set_config('statement_timeout','5s'," + scope + "),"
            "pg_catalog.set_config('transaction_timeout','5s'," + scope + "),"
            "pg_catalog.set_config('idle_in_transaction_session_timeout','10s'," + scope + "),"
            "pg_catalog.set_config('search_path','pg_catalog," + schema + "'," + scope + "),"
            "pg_catalog.set_config('synchronous_commit','on'," + scope + ")")


# ADR 0255 amendment of 2026-11-10: the six settings once for each connection and schema.
_CONNECTION_SETTINGS = weakref.WeakKeyDictionary()
_CONNECTION_SETTINGS_LOCK = threading.Lock()


def apply_connection_settings(connection, schema):
    """Give an idle autocommit connection the six settings for ``schema``, unless it has them.

    The statement runs outside a transaction, so the settings stay with the session; a
    connection that another schema used gets them again. Only the service's own code uses
    its connections, and none of it changes these settings."""
    with _CONNECTION_SETTINGS_LOCK:
        if _CONNECTION_SETTINGS.get(connection) == schema:
            return
    connection.execute(transaction_settings(schema, local=False))
    with _CONNECTION_SETTINGS_LOCK:
        _CONNECTION_SETTINGS[connection] = schema


# ADR 0210 section 4 amendment, an internal change: warm runtime transactions reuse a process's first verification.
_ADMITTED_LIMIT=1024
_admitted={}
_admitted_lock=threading.Lock()


def verify_service_schema_once(db,expected_role,policy,binding):
    """Verify a runtime binding on its first transaction in this process only.

    Django migrations own the schema and supported grant changes restart the services.
    A later transaction keeps its own configuration, owner and outcome checks.
    PostgreSQL still enforces the role's actual grants on every statement.
    Operator, preparation and maintenance paths call verify_service_schema directly.
    """
    verify_catalog_once(db,expected_role,policy,binding,policy.refusal,
                        lambda db:verify_service_schema(db,expected_role,policy))


def verify_catalog_once(db,expected_role,token,binding,refusal,check):
    """Run a fixed catalog check(db) once per process and binding.

    The token is a trusted module constant that names the check.
    """
    info=db.info
    if info.user!=expected_role:raise ProviderDenied(refusal)
    key=(os.getpid(),os.geteuid(),info.host,info.port,info.dbname,expected_role,id(token),binding)
    with _admitted_lock:
        if _admitted.get(key) is token:return
    check(db)
    with _admitted_lock:
        if len(_admitted)>=_ADMITTED_LIMIT:_admitted.clear()
        _admitted[key]=token


def forget_verified_schemas():
    """Make the next runtime transaction in this process verify again."""
    with _admitted_lock:_admitted.clear()


def verify_service_schema(db,expected_role,policy):
    def require(value):
        if not value:raise ProviderDenied(policy.refusal)
    schema=policy.schema
    role=db.execute('''SELECT current_user,session_user,rolsuper,rolcreatedb,rolcreaterole,
        rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user''').fetchone()
    require(role==(expected_role,expected_role,False,False,False,False,False))
    require(not db.execute('''SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname<>current_user
        AND pg_has_role(current_user,oid,'MEMBER')) OR has_database_privilege(current_database(),'CREATE,TEMP')''').fetchone()[0])
    require(not db.execute('''SELECT EXISTS(SELECT 1 FROM pg_database d,
        LATERAL aclexplode(COALESCE(d.datacl,acldefault('d',d.datdba))) a
        WHERE d.datname=current_database() AND a.grantee=0)
        OR EXISTS(SELECT 1 FROM pg_namespace n,LATERAL aclexplode(n.nspacl) a WHERE n.nspname=%s AND a.grantee=0)
        OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
        LATERAL aclexplode(c.relacl) a WHERE n.nspname=%s AND a.grantee=0)
        OR EXISTS(SELECT 1 FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace,LATERAL aclexplode(a.attacl) p
        WHERE n.nspname=%s AND p.grantee=0)''',(schema,schema,schema)).fetchone()[0])
    schemas=db.execute('''SELECT nspname,nspowner=(SELECT oid FROM pg_roles WHERE rolname=current_user),
        has_schema_privilege(oid,'USAGE'),has_schema_privilege(oid,'CREATE') FROM pg_namespace
        WHERE nspname NOT IN ('pg_catalog','information_schema')
        AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp_%' ''').fetchall()
    require(any(name==schema and usage for name,_,usage,_ in schemas)
        and not any(owner or create or usage and name!=schema for name,owner,usage,create in schemas))
    relations=db.execute('''SELECT c.oid,n.nspname,c.relname,c.relkind,
        c.relowner=(SELECT oid FROM pg_roles WHERE rolname=current_user)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
        AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp_%'
        AND c.relkind IN ('r','p','v','m','f','S')''').fetchall()
    access=read_relation_access(db,relations,refusal=policy.refusal)
    present=set()
    for oid,namespace,name,kind,owned in relations:
        known=namespace==schema and name in policy.columns and kind=='r'
        require(not owned)
        expected=policy.table_privileges[name] if known else set()
        rights=SEQUENCE_RIGHTS if kind=='S' else TABLE_RIGHTS
        for right in rights:
            actual,grantable=access[oid].privileges[right]
            require(actual==(right in expected) and not grantable)
        if kind=='S':continue
        if known:present.add(name)
        columns=access[oid].columns
        require(not known or tuple(columns)==policy.columns[name])
        for column,_,_ in columns:
            for right in COLUMN_RIGHTS:
                wanted=known and (right in expected or right=='UPDATE' and column in policy.updates[name])
                actual,grantable=access[oid].column_privileges[column,right]
                require(actual==wanted and not grantable)
    require(present==set(policy.columns))
    allowed=set()
    for function in policy.executable_functions:
        oid=db.execute('SELECT %s::regprocedure::oid',(function,)).fetchone()[0]
        require(db.execute("SELECT has_function_privilege(%s,'EXECUTE'),has_function_privilege(%s,'EXECUTE WITH GRANT OPTION')",(oid,oid)).fetchone()==(True,False))
        allowed.add(oid)
    executable=db.execute('''SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'
        AND n.nspname NOT LIKE 'pg_temp_%' AND has_function_privilege(p.oid,'EXECUTE')''').fetchall()
    require({row[0] for row in executable}==allowed)
    triggers=db.execute('''SELECT c.relname,t.tgenabled,p.proname,p.prosecdef FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_proc p ON p.oid=t.tgfoid WHERE n.nspname=%s AND NOT t.tgisinternal
        ORDER BY c.relname,t.tgname''',(schema,)).fetchall()
    require(tuple(triggers)==policy.triggers)
    require(schema_fingerprint(db,policy.queries) in (policy.fingerprint,*policy.prior_fingerprints))
    require(not db.execute('''SELECT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,
        LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
        WHERE n.nspname=%s AND a.grantee=0)''',(schema,)).fetchone()[0])
    require(not db.execute('''SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND (c.relrowsecurity OR c.relforcerowsecurity
        OR EXISTS(SELECT 1 FROM pg_rewrite r WHERE r.ev_class=c.oid)))''',(schema,)).fetchone()[0])


@dataclass(frozen=True)
class UnifiedServiceSchemaSpec:
    target_schema: str
    legacy_schema: str
    columns: dict
    table_privileges: dict
    updates: dict
    policies: tuple
    checked_functions: tuple
    executable_functions: tuple
    triggers: tuple
    catalog_fingerprint: str
    refusal: str


def unified_rls_policies(config_table, child_tables):
    """Return normalized per-store RLS policy tuples expected in pg_policies."""
    policies = [
        (
            config_table,
            f'{config_table}_role_isolation',
            'PERMISSIVE',
            '{public}',
            'ALL',
            '(runtime_role = CURRENT_USER)',
            '(runtime_role = CURRENT_USER)',
        ),
    ]
    for table in child_tables:
        expr = (
            f'(EXISTS ( SELECT 1 FROM {config_table} cfg '
            f'WHERE ((cfg.runtime_role = CURRENT_USER) AND (cfg.store = {table}.store))))'
        )
        policies.append((
            table,
            f'{table}_role_isolation',
            'PERMISSIVE',
            '{public}',
            'ALL',
            expr,
            expr,
        ))
    return tuple(sorted(policies))


def _normalize_policy_row(row):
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


def unified_schema_fingerprint(connection, *, target_schema, tables, functions):
    """Compute a deterministic SHA-256 catalog fingerprint for unified target objects."""
    table_names = sorted(tables)
    function_names = sorted(functions)
    queries = (
        (
            'constraints',
            'SELECT c.relname, k.contype, pg_get_constraintdef(k.oid), '
            'k.convalidated, k.condeferrable, k.condeferred '
            'FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid '
            'JOIN pg_namespace n ON n.oid=c.relnamespace '
            'WHERE n.nspname=%s AND c.relname=ANY(%s::text[]) ORDER BY 1,2,3',
            (target_schema, table_names),
        ),
        (
            'defaults',
            'SELECT c.relname, a.attname, pg_get_expr(d.adbin, d.adrelid) '
            'FROM pg_attrdef d JOIN pg_class c ON c.oid=d.adrelid '
            'JOIN pg_namespace n ON n.oid=c.relnamespace '
            'JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=d.adnum '
            'WHERE n.nspname=%s AND c.relname=ANY(%s::text[]) ORDER BY 1,2',
            (target_schema, table_names),
        ),
        (
            'functions',
            'SELECT p.proname, pg_get_functiondef(p.oid) '
            'FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace '
            'WHERE n.nspname=%s AND p.proname=ANY(%s::text[]) ORDER BY 1,2',
            (target_schema, function_names),
        ),
        (
            'triggers',
            'SELECT c.relname, pg_get_triggerdef(t.oid), t.tgenabled '
            'FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid '
            'JOIN pg_namespace n ON n.oid=c.relnamespace '
            'WHERE n.nspname=%s AND c.relname=ANY(%s::text[]) AND NOT t.tgisinternal ORDER BY 1,2',
            (target_schema, table_names),
        ),
    )
    metadata = {
        key: sorted(
            connection.execute(query, params).fetchall(),
            key=lambda row: json.dumps(list(row), sort_keys=True, separators=(',', ':')),
        )
        for key, query, params in queries
    }
    return hashlib.sha256(json.dumps(metadata, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def verify_unified_service_schema(connection, expected_role, spec):
    """Verify unified target-schema tables, RLS policies, grants, functions, ACLs, and triggers."""
    def require(value):
        if not value:
            raise ProviderDenied(spec.refusal)

    table_names = sorted(spec.columns)
    target = spec.target_schema
    rls_rows = connection.execute(
        'SELECT c.relname, (c.relrowsecurity AND c.relforcerowsecurity) '
        'FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace '
        'WHERE n.nspname = %s AND c.relname = ANY(%s::text[]) ORDER BY c.relname',
        (target, table_names),
    ).fetchall()
    require(rls_rows == [(name, True) for name in table_names])

    policy_rows = [
        _normalize_policy_row(row)
        for row in connection.execute(
            'SELECT tablename, policyname, permissive, roles::text, cmd, qual, with_check '
            'FROM pg_catalog.pg_policies '
            'WHERE schemaname = %s AND tablename = ANY(%s::text[]) '
            'ORDER BY tablename, policyname',
            (target, table_names),
        ).fetchall()
    ]
    require(policy_rows == list(spec.policies))

    public_or_legacy = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM pg_database d, LATERAL aclexplode(NULLIF(COALESCE(d.datacl,acldefault('d',d.datdba)),'{}'::aclitem[])) a WHERE d.datname=current_database() AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_namespace n, LATERAL aclexplode(NULLIF(n.nspacl,'{}'::aclitem[])) a WHERE n.nspname=%s AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace, LATERAL aclexplode(NULLIF(c.relacl,'{}'::aclitem[])) a WHERE n.nspname=%s AND c.relname = ANY(%s::text[]) AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_attribute col JOIN pg_class t ON t.oid=col.attrelid JOIN pg_namespace n ON n.oid=t.relnamespace, LATERAL aclexplode(NULLIF(col.attacl,'{}'::aclitem[])) a WHERE n.nspname=%s AND t.relname = ANY(%s::text[]) AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace, LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a WHERE n.nspname=%s AND p.proname = ANY(%s::text[]) AND a.grantee=0) "
        "OR EXISTS(SELECT 1 FROM pg_catalog.pg_namespace n WHERE n.nspname=%s AND pg_catalog.has_schema_privilege(current_user, n.oid, 'USAGE'))",
        (target, target, table_names, target, table_names, target, list(spec.checked_functions), spec.legacy_schema),
    ).fetchone()
    require(not (public_or_legacy and public_or_legacy[0]))

    role_row = connection.execute(
        'SELECT current_user,session_user,rolsuper,rolcreatedb,rolcreaterole,'
        'rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user'
    ).fetchone()
    require(role_row == (expected_role, expected_role, False, False, False, False, False))
    require(not connection.execute(
        'SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname<>current_user '
        "AND pg_has_role(current_user,oid,'MEMBER')) "
        "OR has_database_privilege(current_database(),'CREATE,TEMP')"
    ).fetchone()[0])

    schemas = connection.execute(
        'SELECT nspname, nspowner=(SELECT oid FROM pg_roles WHERE rolname=current_user), '
        "has_schema_privilege(oid,'USAGE'), has_schema_privilege(oid,'CREATE') "
        'FROM pg_namespace '
        "WHERE nspname NOT IN ('pg_catalog','information_schema') "
        "AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp_%'"
    ).fetchall()
    require(
        any(name == target and usage for name, _, usage, _ in schemas)
        and not any(owner or create or (usage and name != target) for name, owner, usage, create in schemas)
    )

    relations = connection.execute(
        'SELECT c.oid, n.nspname, c.relname, c.relkind, '
        'c.relowner=(SELECT oid FROM pg_roles WHERE rolname=current_user) '
        'FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace '
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema') "
        "AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp_%' "
        "AND c.relkind IN ('r','p','v','m','f','S')"
    ).fetchall()
    access = read_relation_access(connection, relations, refusal=spec.refusal)
    present = set()
    for oid, namespace, name, kind, owned in relations:
        known = namespace == target and name in spec.columns and kind == 'r'
        require(not owned)
        expected = spec.table_privileges[name] if known else set()
        updates = spec.updates[name] if known else frozenset()
        rights = SEQUENCE_RIGHTS if kind == 'S' else TABLE_RIGHTS
        for right in rights:
            actual_right, grantable = access[oid].privileges[right]
            require(actual_right == (right in expected) and not grantable)
        if kind == 'S':
            continue
        if known:
            present.add(name)
        columns = access[oid].columns
        require(not known or tuple(columns) == spec.columns[name])
        for column, _, _ in columns:
            for right in COLUMN_RIGHTS:
                wanted = known and (right in expected or (right == 'UPDATE' and column in updates))
                actual_right, grantable = access[oid].column_privileges[column, right]
                require(actual_right == wanted and not grantable)
    require(present == set(spec.columns))

    allowed_funcs = set()
    for function in spec.executable_functions:
        oid = connection.execute('SELECT %s::regprocedure::oid', (function,)).fetchone()[0]
        require(connection.execute(
            "SELECT has_function_privilege(%s,'EXECUTE'), has_function_privilege(%s,'EXECUTE WITH GRANT OPTION')",
            (oid, oid),
        ).fetchone() == (True, False))
        allowed_funcs.add(oid)
    executable = connection.execute(
        'SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace '
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' "
        "AND n.nspname NOT LIKE 'pg_temp_%' AND has_function_privilege(p.oid,'EXECUTE')"
    ).fetchall()
    require({row[0] for row in executable} == allowed_funcs)

    triggers = connection.execute(
        'SELECT c.relname, t.tgenabled, p.proname, p.prosecdef '
        'FROM pg_trigger t '
        'JOIN pg_class c ON c.oid = t.tgrelid '
        'JOIN pg_namespace n ON n.oid = c.relnamespace '
        'JOIN pg_proc p ON p.oid = t.tgfoid '
        'WHERE n.nspname = %s AND c.relname = ANY(%s::text[]) '
        'AND NOT t.tgisinternal ORDER BY c.relname, t.tgname',
        (target, table_names),
    ).fetchall()
    require(triggers == list(spec.triggers))

    require(
        unified_schema_fingerprint(
            connection,
            target_schema=target,
            tables=table_names,
            functions=spec.checked_functions,
        ) == spec.catalog_fingerprint
    )

    require(not connection.execute(
        'SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace '
        'WHERE n.nspname = %s AND c.relname = ANY(%s::text[]) '
        'AND EXISTS(SELECT 1 FROM pg_rewrite r WHERE r.ev_class = c.oid))',
        (target, table_names),
    ).fetchone()[0])


def verify_unified_service_schema_once(connection, expected_role, spec, binding):
    """Run unified schema catalog verification once per process and binding."""
    verify_catalog_once(
        connection,
        expected_role,
        spec,
        binding,
        spec.refusal,
        lambda db: verify_unified_service_schema(db, expected_role, spec),
    )


def detect_unified_service_schema(connect, *, target_schema, target_table, legacy_schema, legacy_table, refusal):
    """Return True when the role uses only unified tables, False for legacy only; fail closed otherwise."""
    import psycopg
    from psycopg import IsolationLevel
    from psycopg.pq import TransactionStatus
    from .runtime_postgresql_profile import end_service_connection

    connection, reusable = None, False
    try:
        connection = connect()
        if not isinstance(connection, psycopg.Connection):
            raise ProviderDenied(refusal)
        if not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE:
            raise ProviderDenied(refusal)
        connection.isolation_level = IsolationLevel.REPEATABLE_READ
        connection.read_only = True
        with connection.transaction():
            has_legacy, has_unified = connection.execute(
                'SELECT '
                'EXISTS ('
                'SELECT 1 FROM pg_catalog.pg_class c '
                'JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace '
                "WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'r' "
                "AND pg_catalog.has_schema_privilege(current_user, n.oid, 'USAGE') "
                "AND pg_catalog.has_table_privilege(current_user, c.oid, 'SELECT')"
                '), '
                'EXISTS ('
                'SELECT 1 FROM pg_catalog.pg_class c '
                'JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace '
                "WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'r' "
                "AND pg_catalog.has_schema_privilege(current_user, n.oid, 'USAGE') "
                "AND pg_catalog.has_table_privilege(current_user, c.oid, 'SELECT')"
                ')',
                (legacy_schema, legacy_table, target_schema, target_table),
            ).fetchone()
        reusable = True
    except (psycopg.Error, OSError):
        raise ProviderDenied(refusal) from None
    finally:
        if isinstance(connection, psycopg.Connection):
            end_service_connection(connect, connection, reusable)
    if has_legacy and has_unified:
        raise ProviderDenied(refusal)
    if has_unified:
        return True
    if has_legacy:
        return False
    raise ProviderDenied(refusal)
