"""Owner decision Q59 (docs/editions.md): the open node process runtime role only reads the generation seals and the
drain and incarnation of a service group.

The core writes none of them; an extension adds the writes. The migration revokes INSERT on ``generation_seals``
and the column updates ``drain`` and ``incarnation`` of ``service_groups`` from every role but the table owner.
The grant step of this release then grants the rights of its contract, with those that an extension adds
(workspaces.runtime_postgresql_schema.runtime_rights). So the runtime role of an edition whose extension adds the
writes gets them back, and the role of the core alone does not. The tables, their rows and their guard trigger do
not change, so the catalog fingerprint does not change and a rollback to the release before grants the rights
again. The migration changes no row.
"""
from django.db import migrations
from schema_authority.operations import VendorSQL

REVOKE = '''DO $$
DECLARE target text;
BEGIN
FOR target IN SELECT DISTINCT r.rolname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    CROSS JOIN LATERAL (SELECT (aclexplode(c.relacl)).grantee UNION
        SELECT (aclexplode(a.attacl)).grantee FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attacl IS NOT NULL) g
    JOIN pg_roles r ON r.oid=g.grantee
    WHERE n.nspname='node_process' AND c.relname IN ('generation_seals','service_groups') AND g.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE INSERT ON node_process.generation_seals FROM %I', target);
  EXECUTE format('REVOKE UPDATE (drain, incarnation) ON node_process.service_groups FROM %I', target);
END LOOP;
END $$;'''


class Migration(migrations.Migration):
    dependencies = [('node_process', '0005_activities_moved')]
    operations = [VendorSQL(sql={'postgresql': REVOKE}, reverse_sql={'postgresql': 'SELECT 1;'})]
