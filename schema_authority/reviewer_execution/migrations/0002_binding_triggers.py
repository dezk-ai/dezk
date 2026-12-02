from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('reviewer_execution', '0001_initial')]
    operations = [
        VendorSQL(
            sql={'postgresql': "CREATE FUNCTION reviewer_execution.preserve_service_binding() RETURNS trigger\nLANGUAGE plpgsql SET search_path=pg_catalog AS $$\nBEGIN\n    IF NEW IS DISTINCT FROM OLD THEN\n        RAISE EXCEPTION 'Reviewer service binding is immutable';\n    END IF;\n    RETURN NEW;\nEND;\n$$;\nCREATE FUNCTION reviewer_execution.preserve_account_binding() RETURNS trigger\nLANGUAGE plpgsql SET search_path=pg_catalog AS $$\nBEGIN\n    IF (NEW.store,NEW.identity,NEW.initial_budget,NEW.capacity,NEW.performance_enabled)\n        IS DISTINCT FROM (OLD.store,OLD.identity,OLD.initial_budget,OLD.capacity,OLD.performance_enabled) THEN\n        RAISE EXCEPTION 'Reviewer account binding is immutable';\n    END IF;\n    RETURN NEW;\nEND;\n$$;\nCREATE TRIGGER preserve_service_binding BEFORE UPDATE ON reviewer_execution.configuration\nFOR EACH ROW EXECUTE FUNCTION reviewer_execution.preserve_service_binding();\nCREATE TRIGGER preserve_account_binding BEFORE UPDATE ON reviewer_execution.account\nFOR EACH ROW EXECUTE FUNCTION reviewer_execution.preserve_account_binding();\nREVOKE ALL ON ALL FUNCTIONS IN SCHEMA reviewer_execution FROM PUBLIC;"},
            reverse_sql={'postgresql': 'DROP TRIGGER preserve_account_binding ON reviewer_execution.account;\nDROP TRIGGER preserve_service_binding ON reviewer_execution.configuration;\nDROP FUNCTION reviewer_execution.preserve_service_binding();\nDROP FUNCTION reviewer_execution.preserve_account_binding();'},
        ),
    ]
