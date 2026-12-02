#!/usr/bin/env python3
"""Plan, review or apply service schema migrations as each schema's owner.

Usage (the PostgreSQL account of an install or dev, called by scripts/install_upgrade.py
through scripts/upgrade_steps.py):

  python -I -B scripts/demo_root_service_schemas.py RELEASE_SOURCE TARGET plan|review|grant
  python -I -B scripts/demo_root_service_schemas.py RELEASE_SOURCE TARGET migrate MEMBER

TARGET is a JSON file path or a JSON object.
It names the database, socket directory, port and superuser.
It holds no password.
The caller is the operating-system account of the named superuser.
It reaches PostgreSQL through peer authentication on the local socket, as the install's Django migration does.
Each fixed member whose schema exists is included; an absent schema is reported and skipped.
Its runtime role is the role that preparation made with the owner role (runtime_<token> for owner_<token>).
For one service member, the session sets its role to the owner of the member's schema,
so new objects keep that owner, and runs that member's committed schema_authority migrations.
After a migration it grants the member's runtime role the privileges of the release's
generated contract, as database preparation does.
`review` adds the release migration review and the SQL of each pending migration.
`grant` grants each present member's runtime role its generated privileges with no migration,
so a release that changes a member's privileges without a migration still reaches it.
Each member runs in its own process, because a schema_authority process serves one service.
This is an application guard run by the operator, not a boundary.
An install with ADR 0166 roles keeps its separate runtime, migration and backup roles.
"""
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys

def canonical_members():
    """The members whose schema keeps its canonical name outside the ordinary topology: the ``CANONICAL`` members of
    an extension's topology part (schema_authority.topology_bindings). The open edition has none."""
    from schema_authority.topology_bindings import _PART
    return () if _PART is None else tuple(_PART.CANONICAL)


def members():
    """Each fixed service member: (name, service, schema, runtime role or None)."""
    from schema_authority.instances import resolve_instance
    from schema_authority.registry import CURRENT
    from schema_authority.topology_bindings import _MEMBERS
    canonical = canonical_members()
    found = []
    for name, service, _target in _MEMBERS + tuple((member, member, None) for member in canonical):
        # docs/editions.md: a member schema whose app an extension gives (registry PLUGIN_SCHEMAS) is absent in the
        # open edition.
        if service is None or service not in CURRENT:
            continue
        schema = resolve_instance(CURRENT[service], None if name in canonical else name).target_schema
        found.append((name, service, schema, None))
    return found


def child(target, command, name, runtime):
    """One member in its own process: the pending migrations, their review, or apply them and grant."""
    from schema_authority.registry import CURRENT
    service, namespace = next((service, schema) for member, service, schema, _user
                              in members() if member == name)
    spec = CURRENT[service]
    os.environ.update(DJANGO_SETTINGS_MODULE='schema_authority.settings', SCHEMA_SERVICE=service,
                      SCHEMA_VERSION=str(spec.version))
    if name not in canonical_members():
        os.environ['SCHEMA_INSTANCE'] = name
    from django.conf import settings
    from django.db.backends.signals import connection_created
    from schema_authority.settings import verify_operator_owner
    if settings.SCHEMA_NAMESPACE != namespace:
        raise ValueError('The member profile names another schema than its fixed instance.')
    import psycopg
    superuser = target['superuser']
    with psycopg.connect(dbname=target['database'], user=superuser, host=target['host'], port=target['port'],
                         sslmode='disable', autocommit=True, connect_timeout=5) as db:
        owner = db.execute('SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname=%s',
                           (namespace,)).fetchone()
        if owner is None and runtime is None:
            return {'member': name, 'service': service, 'schema': namespace, 'absent': True, 'pending': []}
        if owner is None or not re.fullmatch('owner_[0-9a-f]{32}', owner[0]):
            raise ValueError('The member schema has no recognised owner role.')
        owner = owner[0]
        if runtime is None:
            # Preparation made the owner, migration and runtime roles with one token.
            runtime = 'runtime_' + owner.removeprefix('owner_')
            usable = db.execute("SELECT has_schema_privilege(r.oid, %s, 'USAGE') FROM pg_roles r WHERE r.rolname=%s",
                                (namespace, runtime)).fetchone()
            if usable != (True,):
                raise ValueError('The member schema has no runtime role prepared with its owner.')
    # The TLS operator check would refuse this peer session; the checks below replace it.
    connection_created.disconnect(verify_operator_owner)
    settings.DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql', 'NAME': target['database'], 'USER': superuser,
        'PASSWORD': '', 'HOST': target['host'], 'PORT': str(target['port']), 'CONN_MAX_AGE': 0,
        'OPTIONS': {'connect_timeout': 5, 'application_name': 'agent-platform-service-schema-operator',
                    'options': f'-csearch_path={namespace} -crole={owner}'
                               + ('' if command in ('migrate', 'grant') else ' -cdefault_transaction_read_only=on')}}}
    import django
    django.setup()
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_database(), current_user, session_user')
        if cursor.fetchone() != (target['database'], owner, superuser):
            raise ValueError('The operator session is not the member schema owner.')
    if command == 'migrate':
        from django.core.management import call_command
        call_command('migrate', spec.label, interactive=False, verbosity=0)
        grant(connection, name, service, namespace, runtime)
    elif command == 'grant':
        grant(connection, name, service, namespace, runtime)
    executor = MigrationExecutor(connection)
    if executor.loader.detect_conflicts():
        raise ValueError('The service migration graph has conflicting leaf nodes.')
    executor.loader.check_consistent_history(connection)
    pending = executor.migration_plan(executor.loader.graph.leaf_nodes(spec.label))
    result = {'member': name, 'service': service, 'schema': namespace,
              'pending': [migration.name for migration, _backwards in pending]}
    if command == 'review' and pending:
        result.update(review(connection, executor, pending))
    connection.close()
    return result


def review(connection, executor, pending):
    """The same review and SQL text as the control-plane review (control_plane.release_migration_class)."""
    import io
    from django.core.management import call_command
    from control_plane.release_migration_class import added_rows, dropped_rows, review_plan
    report = review_plan(pending)
    report['dropped_rows'] = dropped_rows(executor, pending, connection)
    report['added_rows'] = added_rows(pending)
    sql = []
    for migration, _backwards in pending:
        output = io.StringIO()
        call_command('sqlmigrate', migration.app_label, migration.name, stdout=output)
        sql.append({'app': migration.app_label, 'name': migration.name, 'sql': output.getvalue()})
    return {'report': report, 'sql': sql}


def grant(connection, name, service, namespace, runtime):
    """The runtime role's privileges from the release's generated contract and its added rights
    (``workspaces.runtime_postgresql_schema.runtime_rights``), as preparation grants them.

    The step first revokes each table and sequence right that the role holds in the schema, in the same transaction,
    so the role ends with exactly the rights of the contract. A release before may have granted more: after a
    rollback, its grant step grants the rights that a later migration revoked, and that
    migration does not run again when the install goes forward. The runtime catalog check refuses any right that the
    contract does not name, so without this the member would refuse every call. A failure changes no right."""
    import importlib
    from psycopg import sql
    from workspaces.runtime_postgresql_schema import runtime_rights
    generated = importlib.import_module('workspaces.' + namespace + '_schema_generated')
    privileges, updates = runtime_rights(generated)
    statements = [sql.SQL('REVOKE ALL ON ALL ' + kind + ' IN SCHEMA {} FROM {}').format(
        sql.Identifier(namespace), sql.Identifier(runtime)) for kind in ('TABLES', 'SEQUENCES')]
    statements.append(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(namespace), sql.Identifier(runtime)))
    for table, rights in privileges.items():
        if rights:
            statements.append(sql.SQL('GRANT ' + ','.join(sorted(rights)) + ' ON {}.{} TO {}').format(
                sql.Identifier(namespace), sql.Identifier(table), sql.Identifier(runtime)))
        if updates.get(table):
            statements.append(sql.SQL('GRANT UPDATE({}) ON {}.{} TO {}').format(
                sql.SQL(',').join(map(sql.Identifier, sorted(updates[table]))),
                sql.Identifier(namespace), sql.Identifier(table), sql.Identifier(runtime)))
    # The functions of the generated contract (only the model audit has one, docs/editions.md).
    statements += [sql.SQL('GRANT EXECUTE ON FUNCTION {} TO {}').format(sql.SQL(function), sql.Identifier(runtime))
                   for function in generated.EXECUTABLE_FUNCTIONS]
    raw = connection.connection
    with raw.transaction(), raw.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement.as_string(raw))


def load_target(value):
    target = json.loads(value if value.startswith('{') else Path(value).read_text())
    if type(target) is not dict or not {'database', 'host', 'port'} <= set(target):
        raise ValueError('The service schema target is malformed.')
    return target


def permitted(target):
    """The command runs as the superuser's own operating-system account."""
    superuser = target.get('superuser')
    return type(superuser) is str and pwd.getpwuid(os.geteuid()).pw_name == superuser


def main(argv):
    if len(argv) < 3 or argv[2] not in ('plan', 'review', 'grant', 'migrate', 'member'):
        print('Usage: demo_root_service_schemas.py RELEASE_SOURCE TARGET plan|review|grant|migrate MEMBER',
              file=sys.stderr)
        return 2
    source, target = Path(argv[0]), load_target(argv[1])
    if not permitted(target):
        print('The service schema step needs the named superuser account.', file=sys.stderr)
        return 2
    sys.path.insert(0, str(source))
    if argv[2] == 'member':
        print(json.dumps(child(target, argv[3], argv[4], json.loads(argv[5]))))
        return 0
    found = members()
    if argv[2] == 'migrate':
        if len(argv) != 4 or argv[3] not in [name for name, *_ in found]:
            print('A fixed service member is required.', file=sys.stderr)
            return 2
        found = [item for item in found if item[0] == argv[3]]
    report = []
    environment = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
    for name, _service, _schema, runtime in found:
        result = subprocess.run([sys.executable, '-I', '-B', __file__, str(source), json.dumps(target), 'member',
                                 argv[2], name, json.dumps(runtime)],
                                cwd=source, env=environment, stdout=subprocess.PIPE, timeout=600)
        if result.returncode != 0:
            print(f'Service schema step failed: member={name}', file=sys.stderr)
            return 1
        report.append(json.loads(result.stdout))
    print(json.dumps(report))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
