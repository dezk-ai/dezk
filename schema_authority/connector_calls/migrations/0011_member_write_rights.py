"""#1712: each instance of the connector call schema keeps only the writes that its member does.

Only the web search member writes `web_search_usage`, and the web search member writes no `provider_operations`
(workspaces.runtime_postgresql_schema.member_writes_removed). The migration revokes INSERT, DELETE and UPDATE on the
table that the member of this instance does not write, from every role but the table owner. A table-level REVOKE also
revokes the column UPDATE rights. SELECT stays. The tables and the catalog fingerprint do not change, so a rollback
to the release before finds the schema that it checks, and its grant step grants the rights again.
The migration changes no row.
"""
from django.db import migrations

# Each role but the owner that holds a right on the table or on one of its columns.
GRANTEES = '''SELECT DISTINCT r.rolname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    CROSS JOIN LATERAL (SELECT (aclexplode(c.relacl)).grantee UNION
        SELECT (aclexplode(a.attacl)).grantee FROM pg_attribute a
        WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL) g
    JOIN pg_roles r ON r.oid=g.grantee
    WHERE n.nspname=%(schema)s AND c.relname=%(table)s AND g.grantee<>c.relowner ORDER BY 1'''
WEB_SEARCH = 'connector_calls_web_search'


def revoke_member_writes(apps, schema_editor):
    if schema_editor.collect_sql:
        return  # The offline schema compiler collects SQL and reads no catalog.
    from django.conf import settings
    from psycopg import sql
    # The operator's validated instance (schema_authority.settings), as migration_sql binds it.
    namespace = settings.SCHEMA_NAMESPACE
    table = 'provider_operations' if namespace == WEB_SEARCH else 'web_search_usage'
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(GRANTEES, dict(schema=namespace, table=table))
        for role, in cursor.fetchall():
            cursor.execute(sql.SQL('REVOKE INSERT, DELETE, UPDATE ON {}.{} FROM {}').format(
                sql.Identifier(namespace), sql.Identifier(table), sql.Identifier(role)).as_string(cursor.connection))


class Migration(migrations.Migration):
    dependencies = [('connector_calls', '0010_extension_rule_rights')]
    operations = [migrations.RunPython(revoke_member_writes, migrations.RunPython.noop)]
