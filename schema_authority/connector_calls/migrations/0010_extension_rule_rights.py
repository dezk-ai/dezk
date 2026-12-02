"""Owner decision Q58 (docs/editions.md): the open instances of the connector call schema grant no right on the rules
table and no update of ``provider_operations.review``.

The migration revokes those rights from every role but the table owner, in each instance. The table, its trigger, the
review column and the check constraint stay for one release, so the catalog fingerprint does not change and a
rollback to the release before finds the schema that it checks (its grant step grants the rights again). The grant
step of this release then grants each instance the rights of its contract: an open instance gets none, and the
instance of an extension's member gets those that the extension adds (workspaces.runtime_postgresql_schema
.runtime_rights). The migration changes no row.
"""
from django.db import migrations

# Each role but the owner that holds a right on the table (column None) or on its column.
GRANTEES = '''SELECT DISTINCT r.rolname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    CROSS JOIN LATERAL (SELECT (aclexplode(c.relacl)).grantee WHERE %(column)s::text IS NULL UNION
        SELECT (aclexplode(a.attacl)).grantee FROM pg_attribute a
        WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL
          AND (%(column)s::text IS NULL OR a.attname=%(column)s::name)) g
    JOIN pg_roles r ON r.oid=g.grantee
    WHERE n.nspname=%(schema)s AND c.relname=%(table)s AND g.grantee<>c.relowner ORDER BY 1'''


def revoke_extension_rights(apps, schema_editor):
    if schema_editor.collect_sql:
        return  # The offline schema compiler collects SQL and reads no catalog.
    from django.conf import settings
    from psycopg import sql
    # The operator's validated instance (schema_authority.settings), as migration_sql binds it; no other settings run
    # these migrations.
    namespace = settings.SCHEMA_NAMESPACE
    with schema_editor.connection.cursor() as cursor:
        for table, column, statement in (('google_approval_rules', None, 'REVOKE ALL ON {}.{} FROM {}'),
                                         ('provider_operations', 'review', 'REVOKE UPDATE (review) ON {}.{} FROM {}')):
            cursor.execute(GRANTEES, dict(column=column, schema=namespace, table=table))
            for role, in cursor.fetchall():
                cursor.execute(sql.SQL(statement).format(sql.Identifier(namespace), sql.Identifier(table),
                                                         sql.Identifier(role)).as_string(cursor.connection))


class Migration(migrations.Migration):
    dependencies = [('connector_calls', '0009_web_search_usage')]
    operations = [migrations.RunPython(revoke_extension_rights, migrations.RunPython.noop)]
