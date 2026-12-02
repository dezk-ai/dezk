"""docs/editions.md: the core model ledger runtime role appends no performance observation.

The core reads the performance outbox, and its namespace cleanup deletes it, so SELECT and DELETE stay; an extension
adds the append. The migration revokes INSERT on ``performance_outbox`` and the column update ``next_outbox_position``
of ``configuration`` from every role but the table owner.
The grant step of this release then grants the rights of its contract, with those that an extension adds
(workspaces.runtime_postgresql_schema.runtime_rights). So the runtime role of an edition whose extension adds the
writes gets them back, and the role of the core alone does not. The tables, their rows and their guard triggers do
not change, so the catalog fingerprint does not change and a rollback to the release before grants the rights
again. The migration changes no row."""
from django.db import migrations
from schema_authority.operations import VendorSQL

REVOKE = '''DO $$
DECLARE target text;
BEGIN
FOR target IN SELECT DISTINCT r.rolname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    CROSS JOIN LATERAL (SELECT (aclexplode(c.relacl)).grantee UNION
        SELECT (aclexplode(a.attacl)).grantee FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL) g
    JOIN pg_roles r ON r.oid=g.grantee
    WHERE n.nspname='model_ledger' AND c.relname IN ('performance_outbox','configuration') AND g.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE INSERT ON model_ledger.performance_outbox FROM %I', target);
  EXECUTE format('REVOKE UPDATE (next_outbox_position) ON model_ledger.configuration FROM %I', target);
END LOOP;
END $$;'''


class Migration(migrations.Migration):
    dependencies = [('model_ledger', '0006_delete_phase_guards')]
    operations = [VendorSQL(sql={'postgresql': REVOKE}, reverse_sql={'postgresql': 'SELECT 1;'})]
