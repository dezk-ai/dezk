"""Owner decision Q54 (docs/editions.md): the node broker roles' activities moved to the commercial node activity member.

The model leaves the state, and every runtime grant on the table is revoked. The table, its constraints and its guard
trigger stay for one release, so the catalog fingerprint does not change and a rollback to the release before finds
the schema that it checks (its grant step grants the table again). The migration first refuses, with no change, while
the table holds a row: no install writes one (only the managed wake did, in private qualification worlds).
"""
from django.db import migrations
from schema_authority.operations import VendorSQL


def refuse_retained_activities(apps, schema_editor):
    if schema_editor.collect_sql:
        return  # The offline schema compiler collects SQL and reads no rows.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute('SELECT EXISTS(SELECT 1 FROM node_process.activities)')
        if cursor.fetchone()[0]:
            raise RuntimeError('node_process.activities still holds rows; the move refuses. Keep the release and '
                               'report the rows (#1412, Q54).')


# Revoke each grant on the table from every role but its owner; a table revoke also revokes the column grants.
REVOKE = '''DO $$
DECLARE target text;
BEGIN
FOR target IN SELECT DISTINCT r.rolname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    CROSS JOIN LATERAL (SELECT (aclexplode(c.relacl)).grantee UNION
        SELECT (aclexplode(a.attacl)).grantee FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL) g
    JOIN pg_roles r ON r.oid=g.grantee
    WHERE n.nspname='node_process' AND c.relname='activities' AND g.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE ALL ON node_process.activities FROM %I', target);
END LOOP;
END $$;'''


class Migration(migrations.Migration):
    dependencies = [('node_process', '0004_run_retention_hour')]
    operations = [
        migrations.RunPython(refuse_retained_activities, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(state_operations=[migrations.DeleteModel(name='Activities')]),
        VendorSQL(sql={'postgresql': REVOKE}, reverse_sql={'postgresql': 'SELECT 1;'}),
    ]
