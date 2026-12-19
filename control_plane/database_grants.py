"""ADR 0166 operator grants and read-only runtime privilege checks."""
from uuid import UUID

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.migrations.executor import MigrationExecutor


READ_ONLY = {'django_migrations', 'tenancy_controlplanedatabaseidentity'}
TABLE_RIGHTS = ('SELECT', 'INSERT', 'UPDATE', 'DELETE')
WRITE_RIGHTS = ('INSERT', 'UPDATE', 'DELETE')
REFUSAL = 'Runtime database privileges are incomplete or excessive; run the operator grant check before startup.'


class GrantCheckRefused(ValueError):
    """Controlled grant-check refusal whose messages contain only safe operator causes."""

# docs/editions.md (owner decision of 2026-12-01): the managed tables that no code of the core inserts, updates or
# deletes, also not through a related manager, a raw statement, a trigger, a row lock or a delete that cascades or
# sets a reference to NULL. The runtime role reads them, and an extension may add the write rights of WRITE_RIGHTS on
# each (the ``added_table_writes`` part), but never on another table. Each was writable before; the rows stay.
# Django's own tables keep their rights.
EXTENSION_WRITE_TABLES = frozenset({
    'publication_subjectpolicypublication', 'tenancy_adminapikey', 'tenancy_adminconnectordiscovery',
    'tenancy_auditaccessrequest', 'tenancy_auditaccessuse', 'tenancy_auditbootstrapjournal', 'tenancy_auditcase',
    'tenancy_auditcaseentry', 'tenancy_auditconversation', 'tenancy_auditexporttoken', 'tenancy_auditfindingfile',
    'tenancy_auditfindingmark', 'tenancy_auditpolicy', 'tenancy_auditpolicychange', 'tenancy_auditpolicyversion',
    'tenancy_auditpseudonymkey', 'tenancy_auditsuppression', 'tenancy_billingaccount', 'tenancy_billingcycle',
    'tenancy_billinginvoice', 'tenancy_billinginvoiceentry', 'tenancy_billingstatement', 'tenancy_billingtestcustomer',
    'tenancy_billingtestexport', 'tenancy_billingtestobservation', 'tenancy_billingtestreceipt',
    'tenancy_billingusageevidence', 'tenancy_breakglassuse', 'tenancy_companynetworkattachment',
    'tenancy_computerauthoritywatermark', 'tenancy_confidentialcheckpolicy', 'tenancy_connectorclientsecret',
    'tenancy_connectorsigninattempt', 'tenancy_connectortokencandidate', 'tenancy_desktopsignincode',
    'tenancy_devicecommandgrantcode', 'tenancy_deviceenrollmentcode', 'tenancy_devicefilegrantcode',
    'tenancy_devicefolderrequest', 'tenancy_deviceroutecode', 'tenancy_domaincheck', 'tenancy_entitlementchange',
    'tenancy_federatedidentity', 'tenancy_foureyesapproval', 'tenancy_googlepermissionpolicy',
    'tenancy_groupbrowserpolicy', 'tenancy_groupdevicefilepolicy', 'tenancy_identityprovider',
    'tenancy_identityproviderchange', 'tenancy_incidentholdaccess', 'tenancy_incidentholdrecord',
    'tenancy_installedcommandgrant', 'tenancy_installeddevice', 'tenancy_installedfilegrant',
    'tenancy_installedroutedestination', 'tenancy_installedrouteselection', 'tenancy_installkey',
    'tenancy_installstack', 'tenancy_installusageconflict', 'tenancy_installusagereport',
    'tenancy_installusageselection', 'tenancy_legalhold', 'tenancy_loginactivity', 'tenancy_managedpolicyexception',
    'tenancy_marketplacemeterhour', 'tenancy_memberattribute', 'tenancy_membernetworkprofile',
    'tenancy_membertailscaleconnection', 'tenancy_microsoftconnectorpolicy', 'tenancy_modelendpointtrust',
    'tenancy_networkenrollmentkey', 'tenancy_operatoraction', 'tenancy_operatorfactor',
    'tenancy_organizationentitlement', 'tenancy_pendingauditrecord', 'tenancy_planchangerequest',
    'tenancy_policyteamadministrator', 'tenancy_priceagreement', 'tenancy_routedestinationcode',
    'tenancy_routeprivatedestination', 'tenancy_scimdirectory', 'tenancy_scopedcomputerauthoritywatermark',
    'tenancy_securityprofileapplication', 'tenancy_signindomain', 'tenancy_signupattempt', 'tenancy_signupcode',
    'tenancy_signupconfirmation', 'tenancy_speechusage', 'tenancy_spendcappolicy', 'tenancy_vaultitem', 'tenancy_vaultitembot',
    'tenancy_vaultsaverequest', 'tenancy_vaultsecret', 'workspaces_dispatch', 'workspaces_lifecyclecommand',
    'workspaces_workspacelease',
})


def added_write_tables():
    """The tables of :data:`EXTENSION_WRITE_TABLES` to which the extension of this tree adds :data:`WRITE_RIGHTS`.

    The tree decides, not the environment: an open tree adds none and reads no part. A tree with extensions
    takes the ``added_table_writes`` part, a frozenset of table names within :data:`EXTENSION_WRITE_TABLES`, and
    refuses (``EditionRefused``) when the part is missing, None or another value; it never takes the open rules.
    The selection is an application guard. PostgreSQL enforces the resulting grants as the runtime role's privilege
    boundary (not externally reviewed).
    """
    from workspaces.edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return frozenset()
    from workspaces.extensions import provided
    part = provided('added_table_writes', {'DEZK_EDITION': COMMERCIAL})
    if not isinstance(part, frozenset) or not part <= EXTENSION_WRITE_TABLES:
        raise EditionRefused('The added_table_writes part is malformed.')
    return part


def table_rules():
    """The runtime role's rights on each managed table: SELECT only on the READ_ONLY tables and on the tables of
    :data:`EXTENSION_WRITE_TABLES` to which this edition adds no write right (:func:`added_write_tables`), else
    TABLE_RIGHTS."""
    names = {model._meta.db_table for model in apps.get_models(include_auto_created=True)
             if model._meta.managed and not model._meta.proxy}
    read_only = READ_ONLY | (EXTENSION_WRITE_TABLES - added_write_tables())
    return {name: ('SELECT',) if name in read_only else TABLE_RIGHTS
            for name in sorted(names | READ_ONLY)}


# docs/editions.md (amendment of 2026-11-24): the open edition installs no Django admin, so its table rules no longer
# list the Django admin log. An install made by an earlier release keeps that table with the
# runtime grants of that time.
RETIRED_RELATIONS = ('django_admin_log',)


def revoke_retired_relations(connection, role):
    """Revoke the runtime role's privileges on each retired relation, and its sequence, that this release's table
    rules do not list. The relations and their rows stay. A listed relation, as in the commercial edition, is not
    changed, and inspect_grants stays strict for every other relation. Returns the revoked relation names."""
    rules, quote, revoked = table_rules(), connection.ops.quote_name, []
    with connection.cursor() as cursor:
        for name in RETIRED_RELATIONS:
            if name in rules:
                continue
            target = 'public.' + quote(name)
            cursor.execute('SELECT to_regclass(%s) IS NOT NULL', [target])
            if not cursor.fetchone()[0]:
                continue
            cursor.execute(f'REVOKE ALL ON TABLE {target} FROM {quote(role)}')
            cursor.execute("SELECT s.oid::regclass::text FROM pg_class s JOIN pg_depend d ON d.objid=s.oid "
                           "AND d.classid='pg_class'::regclass AND d.refclassid='pg_class'::regclass "
                           "WHERE s.relkind='S' AND d.deptype IN ('a','i') AND d.refobjid=%s::regclass", [target])
            for (sequence,) in cursor.fetchall():
                cursor.execute(f'REVOKE ALL ON SEQUENCE {sequence} FROM {quote(role)}')
            revoked.append(name)
    return revoked


def revoke_moved_rights(connection, role):
    """Revoke the runtime role's write rights on each table of :data:`EXTENSION_WRITE_TABLES` that this release's
    table rules do not give, and its rights on the sequences of such a table, as the release before gave them
    (owner decision of 2026-12-01). The tables and their rows stay. A right that the rules give, or a right on
    another relation, is not changed, so inspect_grants stays strict for every other excess. A right through PUBLIC
    or another role stays and inspect_grants refuses it. Returns the names of the tables whose rights it revoked."""
    rules, quote, revoked = table_rules(), connection.ops.quote_name, []
    with connection.cursor() as cursor:
        for name in sorted(EXTENSION_WRITE_TABLES & set(rules)):
            rights = [right for right in WRITE_RIGHTS if right not in rules[name]]
            if not rights:
                continue
            target = 'public.' + quote(name)
            cursor.execute('SELECT to_regclass(%s) IS NOT NULL', [target])
            if not cursor.fetchone()[0]:
                continue
            cursor.execute("SELECT s.oid::regclass::text FROM pg_class s JOIN pg_depend d ON d.objid=s.oid "
                           "AND d.classid='pg_class'::regclass AND d.refclassid='pg_class'::regclass "
                           "WHERE s.relkind='S' AND d.deptype IN ('a','i') AND d.refobjid=%s::regclass", [target])
            sequences = [] if 'INSERT' in rules[name] else [row[0] for row in cursor.fetchall()]
            cursor.execute("SELECT EXISTS (SELECT FROM aclexplode((SELECT relacl FROM pg_class WHERE oid=%s::regclass)) a "
                           "JOIN pg_roles r ON r.oid=a.grantee WHERE r.rolname=%s AND a.privilege_type=ANY(%s)) "
                           "OR EXISTS (SELECT FROM pg_attribute t, aclexplode(t.attacl) a JOIN pg_roles r ON r.oid=a.grantee "
                           "WHERE t.attrelid=%s::regclass AND r.rolname=%s AND a.privilege_type=ANY(%s)) "
                           "OR EXISTS (SELECT FROM pg_class s, aclexplode(s.relacl) a JOIN pg_roles r ON r.oid=a.grantee "
                           "WHERE s.oid::regclass::text=ANY(%s) AND r.rolname=%s)",
                           [target, role, rights, target, role, rights, sequences, role])
            if not cursor.fetchone()[0]:
                continue
            # Revoking a table right also revokes that right on each column of the table.
            cursor.execute(f'REVOKE {", ".join(rights)} ON TABLE {target} FROM {quote(role)}')
            for sequence in sequences:
                cursor.execute(f'REVOKE ALL ON SEQUENCE {sequence} FROM {quote(role)}')
            revoked.append(name)
    return revoked


def require_current_schema(connection):
    executor = MigrationExecutor(connection)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise ImproperlyConfigured('Apply control-plane migrations with the operator role before startup.')


def _require_user_object_scope(cursor, role, allowed):
    # System metadata has PostgreSQL's own access policy. This inventory covers
    # user relations and schemas, including rights through PUBLIC and MEMBER
    # roles whose grants are not automatically inherited by the runtime role.
    roles = ("WITH runtime_roles AS (SELECT oid FROM pg_roles WHERE rolname=%s "
             "OR pg_has_role(%s, oid, 'MEMBER')) ")
    user_schema = ("n.nspname NOT IN ('pg_catalog', 'information_schema') "
                   "AND n.nspname !~ '^pg_(toast|temp)(_|$)' ")
    cursor.execute(roles + "SELECT 1 FROM pg_namespace n CROSS JOIN runtime_roles r WHERE " + user_schema +
                   "AND (n.nspowner=r.oid OR has_schema_privilege(r.oid, n.oid, 'CREATE') "
                   "OR (n.nspname<>'public' AND has_schema_privilege(r.oid, n.oid, 'USAGE'))) LIMIT 1",
                   [role, role])
    if cursor.fetchone() is not None:
        raise GrantCheckRefused('The runtime role has excessive user-schema privileges.')
    cursor.execute(roles + "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                   "CROSS JOIN runtime_roles r WHERE " + user_schema +
                   "AND c.relkind IN ('r','p','v','m','f','S') AND NOT (c.oid=ANY(%s::oid[])) "
                   "AND (c.relowner=r.oid OR CASE WHEN c.relkind='S' "
                   "THEN has_sequence_privilege(r.oid, c.oid, 'USAGE,SELECT,UPDATE') "
                   "ELSE has_table_privilege(r.oid, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN') "
                   "OR has_any_column_privilege(r.oid, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES') END) LIMIT 1",
                   [role, role, allowed])
    if cursor.fetchone() is not None:
        raise GrantCheckRefused('The runtime role has privileges on an unlisted user relation.')
    cursor.execute(roles + "SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                   "CROSS JOIN runtime_roles r WHERE " + user_schema +
                   "AND n.nspname<>'public' AND has_function_privilege(r.oid, p.oid, 'EXECUTE') LIMIT 1",
                   [role, role])
    if cursor.fetchone() is not None:
        raise GrantCheckRefused('The runtime role has execution privileges on a foreign user routine.')


def inspect_grants(connection, role):
    """Return missing grants; refuse excessive privileges and missing objects.

    The caller selects a trusted database connection and role, never a tenant.
    No query changes a role, schema, object, sequence value, or grant.
    """
    if connection.vendor != 'postgresql':
        raise GrantCheckRefused('PostgreSQL is required.')
    rules = table_rules()
    with connection.cursor() as cursor:
        cursor.execute('SELECT oid, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls '
                       'FROM pg_roles WHERE rolname=%s', [role])
        row = cursor.fetchone()
        if row is None or any(row[1:]):
            raise GrantCheckRefused('The runtime role is missing or privileged.')
        # Runtime needs no predefined operational role. MEMBER also checks
        # indirect and non-inherited memberships that can permit SET ROLE.
        cursor.execute("SELECT 1 FROM pg_roles WHERE pg_has_role(%s, oid, 'MEMBER') "
                       "AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls "
                       "OR left(rolname, 3)='pg_') LIMIT 1", [role])
        if cursor.fetchone() is not None:
            raise GrantCheckRefused('The runtime role can assume a privileged role.')
        cursor.execute("SELECT has_database_privilege(%s, current_database(), 'CREATE'), "
                       "has_database_privilege(%s, current_database(), 'TEMP'), "
                       "has_database_privilege(%s, current_database(), 'CONNECT'), "
                       "has_schema_privilege(%s, 'public', 'CREATE'), "
                       "has_schema_privilege(%s, 'public', 'USAGE'), "
                       "pg_has_role(%s, datdba, 'MEMBER'), "
                       "pg_has_role(%s, (SELECT nspowner FROM pg_namespace WHERE nspname='public'), 'MEMBER') "
                       "FROM pg_database WHERE datname=current_database()", [role] * 7)
        create_db, temporary, connect, create_schema, usage, owns_db, owns_schema = cursor.fetchone()
        if create_db or temporary or create_schema or owns_db or owns_schema:
            raise GrantCheckRefused('The runtime role has database or schema administration privileges.')
        missing = []
        if not connect:
            missing.append(('database', None, 'CONNECT'))
        if not usage:
            missing.append(('schema', 'public', 'USAGE'))
        cursor.execute("SELECT c.oid, c.relname, c.relkind, pg_has_role(%s, c.relowner, 'MEMBER') "
                       "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                       "WHERE n.nspname='public' AND c.relname=ANY(%s)", [role, list(rules)])
        tables = cursor.fetchall()
        if {row[1] for row in tables} != set(rules):
            raise GrantCheckRefused('An application table is missing from public.')
        for _oid, _name, kind, owned in tables:
            if kind not in ('r', 'p') or owned:
                raise GrantCheckRefused('The runtime role owns an application object or its kind is invalid.')
        # Column rights and their grant options can exceed table rights.
        # A column-only grant never substitutes for required whole-table access.
        cursor.execute("SELECT c.relname, p.privilege, has_table_privilege(%s, c.oid, p.privilege), "
                       "has_table_privilege(%s, c.oid, p.privilege || ' WITH GRANT OPTION'), "
                       "CASE WHEN p.privilege IN ('SELECT','INSERT','UPDATE','REFERENCES') "
                       "THEN has_any_column_privilege(%s, c.oid, p.privilege) ELSE false END, "
                       "CASE WHEN p.privilege IN ('SELECT','INSERT','UPDATE','REFERENCES') "
                       "THEN has_any_column_privilege(%s, c.oid, p.privilege || ' WITH GRANT OPTION') ELSE false END "
                       "FROM pg_class c CROSS JOIN unnest(%s::text[]) AS p(privilege) "
                       "WHERE c.oid=ANY(%s::oid[])",
                       [role, role, role, role, [*TABLE_RIGHTS, 'TRUNCATE', 'REFERENCES', 'TRIGGER', 'MAINTAIN'],
                        [r[0] for r in tables]])
        for name, right, present, grantable, column_present, column_grantable in cursor.fetchall():
            if grantable or column_grantable or ((present or column_present) and right not in rules[name]):
                raise GrantCheckRefused('The runtime role has excessive table privileges.')
            if not present and right in rules[name]:
                missing.append(('table', name, right))
        writable = [oid for oid, name, _, _ in tables if 'INSERT' in rules[name]]
        cursor.execute("SELECT s.oid, n.nspname, s.relname, pg_has_role(%s, s.relowner, 'MEMBER') "
                       "FROM pg_class s JOIN pg_namespace n ON n.oid=s.relnamespace "
                       "JOIN pg_depend d ON d.objid=s.oid AND d.classid='pg_class'::regclass "
                       "AND d.refclassid='pg_class'::regclass "
                       "WHERE s.relkind='S' AND d.deptype IN ('a','i') AND d.refobjid=ANY(%s::oid[])",
                       [role, writable])
        sequences = cursor.fetchall()
        for _, schema, _, owned in sequences:
            if schema != 'public' or owned:
                raise GrantCheckRefused('The runtime role owns an application sequence or its schema is invalid.')
        cursor.execute("SELECT s.relname, p.privilege, has_sequence_privilege(%s, s.oid, p.privilege), "
                       "has_sequence_privilege(%s, s.oid, p.privilege || ' WITH GRANT OPTION') "
                       "FROM pg_class s CROSS JOIN unnest(ARRAY['USAGE','SELECT','UPDATE']) AS p(privilege) "
                       "WHERE s.oid=ANY(%s::oid[])", [role, role, [r[0] for r in sequences]])
        for name, right, present, grantable in cursor.fetchall():
            if grantable or (present and right == 'UPDATE'):
                raise GrantCheckRefused('The runtime role has excessive sequence privileges.')
            if not present and right in ('USAGE', 'SELECT'):
                missing.append(('sequence', name, right))
        _require_user_object_scope(cursor, role, [row[0] for row in tables + sequences])
    return missing


def require_runtime_grants(connection):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_user')
            role = cursor.fetchone()[0]
        if inspect_grants(connection, role):
            raise ValueError
    except Exception:
        raise ImproperlyConfigured(REFUSAL) from None


def runtime_grants(connection, *, role, database, database_identity, apply=False, operator=None, reason=None):
    """Check or atomically grant the current release's required runtime rights."""
    return operator_grants(connection, role=role, database=database, database_identity=database_identity,
                           apply=apply, operator=operator, reason=reason, inspect=inspect_grants,
                           action='database.runtime-grants', failure='Runtime grant verification failed.',
                           reconcile=revoke_moved_rights)


def operator_grants(connection, *, role, database, database_identity, apply, operator, reason, inspect, action,
                    failure, reconcile=None):
    """Check, or atomically grant, the rights that ``inspect(connection, role)`` names as missing, as the operator
    action ``action``; ``failure`` is the refusal when a right is still missing after the grant. With ``apply``,
    ``reconcile(connection, role)`` revokes the rights that the release before gave and this release does not
    (:func:`revoke_moved_rights`), after the operator history step and before the grants, in the same transaction.
    The report names the tables that it revokes (``revoked``) when there are any; so does the operator history of a
    tree with extensions (an open tree keeps no history row). The missing rights are those after the revoke, which
    a savepoint that is rolled back finds before the history step. Without ``apply``, such a right is refused like
    any other excess."""
    if connection.vendor != 'postgresql':
        raise GrantCheckRefused('PostgreSQL is required.')
    expected = UUID(str(database_identity))
    require_current_schema(connection)
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_database(), identity FROM public.tenancy_controlplanedatabaseidentity WHERE id=1')
            row = cursor.fetchone()
            if row is None or row[0] != database or UUID(str(row[1])) != expected:
                raise GrantCheckRefused('The database target conflicts.')
        revoked = []
        if apply and reconcile is not None:
            savepoint = transaction.savepoint(using=connection.alias)
            try:
                revoked = reconcile(connection, role)
                missing = inspect(connection, role)
            finally:
                transaction.savepoint_rollback(savepoint, using=connection.alias)
        else:
            missing = inspect(connection, role)
        report = {'database': database, 'database_identity': str(expected), 'role': role,
                  'missing': [{'kind': kind, 'object': name, 'privilege': right} for kind, name, right in missing],
                  **({'revoked': revoked} if revoked else {}), 'applied': False}
        if not apply:
            return report
        from tenancy.operator_actions import operator_account, checked_reason, operator_history
        operator_account(operator)
        reason = checked_reason(reason)
        history = operator_history()
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND usename=%s LIMIT 1', [role])
            if cursor.fetchone() is not None:
                raise GrantCheckRefused('Stop application sessions before changing grants (the target role has open sessions).')
        # The operator history is written before GRANT, in the same transaction (in a tree with extensions).
        history(action=action, organization=None, operator=operator, reason=reason,
                detail={key: value for key, value in report.items() if key != 'applied'}, using=connection.alias)
        if revoked and reconcile(connection, role) != revoked:
            raise ValueError(failure)
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            for kind, name, right in missing:
                target = quote(database) if kind == 'database' else quote(name)
                if kind in ('table', 'sequence'):
                    target = 'public.' + target
                cursor.execute(f'GRANT {right} ON {kind.upper()} {target} TO {quote(role)}')
        if inspect(connection, role):
            raise ValueError(failure)
        return {**report, 'applied': True}
