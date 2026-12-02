"""docs/editions.md: the core content runtime role has no right on the turn performance tables.

The core records no turn performance; an extension adds the rights. The migration revokes every right on
``turn_performance_current`` and ``turn_performance_outbox`` from every role but the table owner.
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
    WHERE n.nspname='content_service' AND c.relname IN ('turn_performance_current','turn_performance_outbox') AND g.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE ALL ON content_service.turn_performance_current, content_service.turn_performance_outbox FROM %I', target);
END LOOP;
END $$;'''


class Migration(migrations.Migration):
    dependencies = [('content_service', '0031_turn_usage')]
    operations = [VendorSQL(sql={'postgresql': REVOKE}, reverse_sql={'postgresql': 'SELECT 1;'})]
