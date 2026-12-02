from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('model_ledger', '0005_namespace_lifecycle_triggers')]
    operations = [VendorSQL(
        sql={
            'postgresql': '''CREATE FUNCTION model_ledger.require_delete_phase() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM model_ledger.configuration AS parent
        WHERE parent.store=OLD.store AND parent.closed_at IS NOT NULL
        AND parent.cleanup_page>0 AND NOT parent.cleanup_acknowledged
        AND parent.cleanup_result::jsonb->>'state'='prepared') THEN
        RAISE EXCEPTION 'Namespace evidence delete phase refused' USING ERRCODE='23514';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.browser_call_attempts FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.calls FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.observation_batches FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.observation_gaps FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.observation_generations FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.round_tool_reviews FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.round_turns FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
CREATE TRIGGER require_delete_phase BEFORE DELETE ON model_ledger.rounds FOR EACH ROW EXECUTE FUNCTION model_ledger.require_delete_phase();
REVOKE ALL ON FUNCTION model_ledger.require_delete_phase() FROM PUBLIC;
''',
        },
        reverse_sql={
            'postgresql': '''DROP TRIGGER require_delete_phase ON model_ledger.browser_call_attempts;
DROP TRIGGER require_delete_phase ON model_ledger.calls;
DROP TRIGGER require_delete_phase ON model_ledger.observation_batches;
DROP TRIGGER require_delete_phase ON model_ledger.observation_gaps;
DROP TRIGGER require_delete_phase ON model_ledger.observation_generations;
DROP TRIGGER require_delete_phase ON model_ledger.round_tool_reviews;
DROP TRIGGER require_delete_phase ON model_ledger.round_turns;
DROP TRIGGER require_delete_phase ON model_ledger.rounds;
DROP FUNCTION model_ledger.require_delete_phase();
''',
        },
    )]
