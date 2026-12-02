from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('model_ledger', '0001_initial')]
    operations = [
        VendorSQL(
            sql={'postgresql': "CREATE FUNCTION model_ledger.preserve_binding() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$\nBEGIN\n    IF (NEW.store,NEW.database_identity,NEW.schema_version,NEW.epoch,NEW.runtime_role)\n        IS DISTINCT FROM (OLD.store,OLD.database_identity,OLD.schema_version,OLD.epoch,OLD.runtime_role)\n        OR NEW.next_review_position<OLD.next_review_position OR NEW.next_outbox_position<OLD.next_outbox_position OR NEW.next_round_position<OLD.next_round_position THEN\n        RAISE EXCEPTION 'Model ledger binding or history floor changed' USING ERRCODE='23514';\n    END IF;\n    RETURN NEW;\nEND;\n$$;\nCREATE FUNCTION model_ledger.preserve_worker_binding() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$\nBEGIN\n    IF ROW(NEW.store,NEW.tenant,NEW.subject,NEW.workspace,NEW.run,NEW.policy_capacity)\n        IS DISTINCT FROM ROW(OLD.store,OLD.tenant,OLD.subject,OLD.workspace,OLD.run,OLD.policy_capacity)\n        OR NEW.next_gap_id<OLD.next_gap_id THEN\n        RAISE EXCEPTION 'Model worker binding or gap floor changed' USING ERRCODE='23514';\n    END IF;\n    RETURN NEW;\nEND;\n$$;\nCREATE TRIGGER model_ledger_binding BEFORE UPDATE ON model_ledger.configuration\n    FOR EACH ROW EXECUTE FUNCTION model_ledger.preserve_binding();\nCREATE TRIGGER model_worker_binding BEFORE UPDATE ON model_ledger.worker_configuration\n    FOR EACH ROW EXECUTE FUNCTION model_ledger.preserve_worker_binding();\nREVOKE ALL ON ALL FUNCTIONS IN SCHEMA model_ledger FROM PUBLIC;"},
            reverse_sql={'postgresql': 'DROP TRIGGER model_worker_binding ON model_ledger.worker_configuration;\nDROP TRIGGER model_ledger_binding ON model_ledger.configuration;\nDROP FUNCTION model_ledger.preserve_binding();\nDROP FUNCTION model_ledger.preserve_worker_binding();'},
        ),
    ]
