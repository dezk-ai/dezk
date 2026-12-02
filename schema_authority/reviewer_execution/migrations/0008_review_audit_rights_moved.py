"""docs/editions.md: the core reviewer runtime role writes no audit acknowledgement and no review
performance.

An extension adds the column updates ``audit_acknowledgement``, ``performance`` and ``performance_bound`` of
``reviews``. The migration revokes them from every role but the table owner. The columns and the
``preserve_audit_acknowledgement`` trigger stay: the extension's acknowledgement needs the trigger.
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
    WHERE n.nspname='reviewer_execution' AND c.relname IN ('reviews') AND g.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE UPDATE (audit_acknowledgement, performance, performance_bound) ON reviewer_execution.reviews FROM %I', target);
END LOOP;
END $$;'''


class Migration(migrations.Migration):
    dependencies = [('reviewer_execution', '0007_delete_phase_and_provenance_guards')]
    operations = [VendorSQL(sql={'postgresql': REVOKE}, reverse_sql={'postgresql': 'SELECT 1;'})]
