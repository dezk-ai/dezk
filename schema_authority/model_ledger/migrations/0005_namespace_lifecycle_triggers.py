from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('model_ledger', '0004_namespace_constraints')]
    operations = [VendorSQL(
        sql={'postgresql': 'CREATE FUNCTION model_ledger.preserve_namespace_lifecycle() RETURNS trigger LANGUAGE plpgsql '
               'SET search_path=pg_catalog AS $$\n'
               'BEGIN\n'
               ' IF (OLD.closed_at IS NOT NULL AND NEW.closed_at IS DISTINCT FROM OLD.closed_at) OR '
               '(OLD.retired_at IS NOT NULL AND NEW.retired_at IS DISTINCT FROM OLD.retired_at) OR '
               "NEW.cleanup_page<OLD.cleanup_page THEN RAISE EXCEPTION 'Namespace lifecycle is monotonic' "
               "USING ERRCODE='23514'; END IF;\n"
               ' RETURN NEW;\n'
               'END;\n'
               '$$;\n'
               'CREATE TRIGGER preserve_namespace_lifecycle BEFORE UPDATE ON model_ledger.configuration FOR '
               'EACH ROW EXECUTE FUNCTION model_ledger.preserve_namespace_lifecycle();\n'
               'CREATE FUNCTION model_ledger.preserve_audit_acknowledgement() RETURNS trigger LANGUAGE '
               'plpgsql SET search_path=pg_catalog AS $$\n'
               'BEGIN\n'
               ' IF OLD.audit_acknowledgement IS NOT NULL AND NEW.audit_acknowledgement IS DISTINCT FROM '
               'OLD.audit_acknowledgement THEN\n'
               "  RAISE EXCEPTION 'Audit acknowledgement is immutable' USING ERRCODE='23514';\n"
               ' END IF;\n'
               ' RETURN NEW;\n'
               'END;\n'
               '$$;\n'
               'CREATE TRIGGER preserve_audit_acknowledgement BEFORE UPDATE ON model_ledger.calls FOR EACH '
               'ROW EXECUTE FUNCTION model_ledger.preserve_audit_acknowledgement();\n'
               'CREATE TRIGGER preserve_audit_acknowledgement BEFORE UPDATE ON model_ledger.rounds FOR EACH '
               'ROW EXECUTE FUNCTION model_ledger.preserve_audit_acknowledgement();\n'
               'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA model_ledger FROM PUBLIC;',
},
        reverse_sql={'postgresql': 'DROP TRIGGER preserve_namespace_lifecycle ON model_ledger.configuration; DROP FUNCTION '
               'model_ledger.preserve_namespace_lifecycle(); DROP TRIGGER preserve_audit_acknowledgement ON '
               'model_ledger.calls; DROP TRIGGER preserve_audit_acknowledgement ON model_ledger.rounds; DROP '
               'FUNCTION model_ledger.preserve_audit_acknowledgement();',
},
    )]
