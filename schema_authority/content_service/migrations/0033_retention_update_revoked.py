"""docs/editions.md, audit 17 N17-MA-F2-3: the content runtime role does not change a bot's stored retention period.

No code of either edition changes ``bots.retention_days`` (the member page no longer writes an assistant period),
and no runtime reader uses the stored value. The migration revokes the column update ``retention_days`` of ``bots``
from every role but the table owner; no extension adds it back. The grant step of this release grants the rights of
its contract, which lacks it. The column, its check and its rows do not change, so the catalog fingerprint does not
change and a rollback to the release before grants the update again. The migration changes no row.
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
    WHERE n.nspname='content_service' AND c.relname IN ('bots') AND g.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE UPDATE (retention_days) ON content_service.bots FROM %I', target);
END LOOP;
END $$;'''


class Migration(migrations.Migration):
    dependencies = [('content_service', '0032_turn_performance_rights_moved')]
    operations = [VendorSQL(sql={'postgresql': REVOKE}, reverse_sql={'postgresql': 'SELECT 1;'})]
