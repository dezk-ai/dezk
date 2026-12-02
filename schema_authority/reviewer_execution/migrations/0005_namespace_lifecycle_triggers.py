from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('reviewer_execution', '0004_namespace_constraints')]
    operations = [VendorSQL(
        sql={'postgresql': 'CREATE FUNCTION reviewer_execution.preserve_namespace_lifecycle() RETURNS trigger LANGUAGE '
               'plpgsql SET search_path=pg_catalog AS $$\n'
               'BEGIN\n'
               ' IF (OLD.closed_at IS NOT NULL AND NEW.closed_at IS DISTINCT FROM OLD.closed_at) OR '
               '(OLD.retired_at IS NOT NULL AND NEW.retired_at IS DISTINCT FROM OLD.retired_at) OR '
               'NEW.cleanup_page<OLD.cleanup_page OR NEW.lifecycle_binding IS DISTINCT FROM '
               "OLD.lifecycle_binding THEN RAISE EXCEPTION 'Namespace lifecycle is monotonic' USING "
               "ERRCODE='23514'; END IF;\n"
               ' RETURN NEW;\n'
               'END;\n'
               '$$;\n'
               'CREATE TRIGGER preserve_namespace_lifecycle BEFORE UPDATE ON reviewer_execution.account FOR '
               'EACH ROW EXECUTE FUNCTION reviewer_execution.preserve_namespace_lifecycle();\n'
               'CREATE FUNCTION reviewer_execution.preserve_audit_acknowledgement() RETURNS trigger LANGUAGE '
               'plpgsql SET search_path=pg_catalog AS $$\n'
               'BEGIN\n'
               ' IF OLD.audit_acknowledgement IS NOT NULL AND NEW.audit_acknowledgement IS DISTINCT FROM '
               'OLD.audit_acknowledgement THEN\n'
               "  RAISE EXCEPTION 'Audit acknowledgement is immutable' USING ERRCODE='23514';\n"
               ' END IF;\n'
               ' RETURN NEW;\n'
               'END;\n'
               '$$;\n'
               'CREATE TRIGGER preserve_audit_acknowledgement BEFORE UPDATE ON reviewer_execution.reviews '
               'FOR EACH ROW EXECUTE FUNCTION reviewer_execution.preserve_audit_acknowledgement();\n'
               'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA reviewer_execution FROM PUBLIC;',
},
        reverse_sql={'postgresql': 'DROP TRIGGER preserve_namespace_lifecycle ON reviewer_execution.account; DROP FUNCTION '
               'reviewer_execution.preserve_namespace_lifecycle(); DROP TRIGGER '
               'preserve_audit_acknowledgement ON reviewer_execution.reviews; DROP FUNCTION '
               'reviewer_execution.preserve_audit_acknowledgement();',
},
    )]
