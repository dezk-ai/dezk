from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('reviewer_execution', '0006_account_execution_provenance')]
    operations = [VendorSQL(
        sql={
            'postgresql': '''CREATE FUNCTION reviewer_execution.require_delete_phase() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM reviewer_execution.account AS parent
        WHERE parent.store=OLD.store AND parent.closed_at IS NOT NULL
        AND parent.cleanup_page>0 AND NOT parent.cleanup_acknowledged
        AND parent.cleanup_result::jsonb->>'state'='prepared') THEN
        RAISE EXCEPTION 'Namespace evidence delete phase refused' USING ERRCODE='23514';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER require_delete_phase BEFORE DELETE ON reviewer_execution.reviews FOR EACH ROW EXECUTE FUNCTION reviewer_execution.require_delete_phase();
CREATE FUNCTION reviewer_execution.preserve_execution_provenance() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NEW.execution_provenance IS DISTINCT FROM OLD.execution_provenance THEN
        RAISE EXCEPTION 'Reviewer execution provenance changed' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER preserve_execution_provenance BEFORE UPDATE ON reviewer_execution.account
FOR EACH ROW EXECUTE FUNCTION reviewer_execution.preserve_execution_provenance();
REVOKE ALL ON FUNCTION reviewer_execution.preserve_execution_provenance() FROM PUBLIC;
REVOKE ALL ON FUNCTION reviewer_execution.require_delete_phase() FROM PUBLIC;
''',
        },
        reverse_sql={
            'postgresql': '''DROP TRIGGER require_delete_phase ON reviewer_execution.reviews;
DROP FUNCTION reviewer_execution.require_delete_phase();
DROP TRIGGER preserve_execution_provenance ON reviewer_execution.account; DROP FUNCTION reviewer_execution.preserve_execution_provenance();
''',
        },
    )]
