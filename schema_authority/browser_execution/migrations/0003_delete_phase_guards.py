from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('browser_execution', '0002_evidence_guards')]
    operations = [VendorSQL(
        sql={
            'postgresql': '''CREATE FUNCTION browser_execution.require_delete_phase() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM browser_execution.namespaces AS parent
        WHERE parent.namespace=OLD.namespace AND parent.closed_at IS NOT NULL
        AND parent.cleanup_page>0 AND NOT parent.cleanup_acknowledged
        AND parent.cleanup_result::jsonb->>'phase'='prepared') THEN
        RAISE EXCEPTION 'Namespace evidence delete phase refused' USING ERRCODE='23514';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER require_delete_phase BEFORE DELETE ON browser_execution.policy_decisions FOR EACH ROW EXECUTE FUNCTION browser_execution.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON browser_execution.reviews FOR EACH ROW EXECUTE FUNCTION browser_execution.require_delete_phase();
REVOKE ALL ON FUNCTION browser_execution.require_delete_phase() FROM PUBLIC;
''',
        },
        reverse_sql={
            'postgresql': '''DROP TRIGGER require_delete_phase ON browser_execution.policy_decisions;
DROP TRIGGER require_delete_phase ON browser_execution.reviews;
DROP FUNCTION browser_execution.require_delete_phase();
''',
        },
    )]
