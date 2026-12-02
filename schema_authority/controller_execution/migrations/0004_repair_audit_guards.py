"""Preserve repair facts and restore the configuration guard after SQLite rebuild."""
from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0003_repair_audit_events')]
    operations = [VendorSQL(sql={'postgresql': 'CREATE OR REPLACE FUNCTION controller_execution.preserve_configuration() RETURNS trigger\n'
               'LANGUAGE plpgsql SET search_path=pg_catalog AS $$\n'
               'BEGIN\n'
               '    IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.database_identity IS DISTINCT FROM '
               'OLD.database_identity) OR (NEW.singleton IS DISTINCT FROM OLD.singleton) OR '
               '(NEW.schema_version IS DISTINCT FROM OLD.schema_version) OR (NEW.epoch IS DISTINCT FROM '
               'OLD.epoch) OR (NEW.runtime_role IS DISTINCT FROM OLD.runtime_role) OR (NEW.policy_capacity '
               'IS DISTINCT FROM OLD.policy_capacity) OR (NEW.repair_capacity IS DISTINCT FROM '
               'OLD.repair_capacity) THEN\n'
               "        RAISE EXCEPTION 'Controller identity or retained fact changed' USING "
               "ERRCODE='23514';\n"
               '    END IF;\n'
               '    RETURN NEW;\n'
               'END;\n'
               '$$;\n'
               '\n'
               'CREATE FUNCTION controller_execution.preserve_repair_audit_events() RETURNS trigger\n'
               'LANGUAGE plpgsql SET search_path=pg_catalog AS $$\n'
               'BEGIN\n'
               "    IF TG_OP='DELETE' THEN\n"
               "        RAISE EXCEPTION 'Retained repair event deletion refused' USING ERRCODE='23514';\n"
               '    END IF;\n'
               '    IF NEW.store IS DISTINCT FROM OLD.store OR NEW.event IS DISTINCT FROM OLD.event\n'
               '       OR NEW.request IS DISTINCT FROM OLD.request OR NEW.binding IS DISTINCT FROM '
               'OLD.binding\n'
               '       OR NEW.binding_digest IS DISTINCT FROM OLD.binding_digest\n'
               "       OR (OLD.status IN ('completed','failed') AND\n"
               '           (NEW.status IS DISTINCT FROM OLD.status OR NEW.reason IS DISTINCT FROM '
               'OLD.reason))\n'
               "       OR (OLD.status='unresolved' AND NEW.status='reserved') THEN\n"
               "        RAISE EXCEPTION 'Repair event binding or outcome changed' USING ERRCODE='23514';\n"
               '    END IF;\n'
               '    RETURN NEW;\n'
               'END;\n'
               '$$;\n'
               'CREATE TRIGGER preserve_records BEFORE UPDATE OR DELETE ON '
               'controller_execution.repair_audit_events\n'
               'FOR EACH ROW EXECUTE FUNCTION controller_execution.preserve_repair_audit_events();\n'
               'REVOKE ALL ON FUNCTION controller_execution.preserve_repair_audit_events() FROM PUBLIC;\n'
               'CREATE FUNCTION controller_execution.require_repair_capacity() RETURNS trigger\n'
               'LANGUAGE plpgsql SET search_path=pg_catalog AS $$\n'
               'DECLARE capacity bigint;\n'
               'BEGIN\n'
               '    SELECT repair_capacity INTO capacity FROM controller_execution.configuration WHERE '
               'store=NEW.store FOR UPDATE;\n'
               '    IF capacity IS NULL OR (SELECT count(*) FROM controller_execution.repair_audit_events '
               'WHERE store=NEW.store)>=capacity THEN\n'
               "        RAISE EXCEPTION 'Repair audit capacity unavailable' USING ERRCODE='23514';\n"
               '    END IF;\n'
               '    RETURN NEW;\n'
               'END;\n'
               '$$;\n'
               'CREATE TRIGGER require_capacity BEFORE INSERT ON controller_execution.repair_audit_events\n'
               'FOR EACH ROW EXECUTE FUNCTION controller_execution.require_repair_capacity();\n'
               'REVOKE ALL ON FUNCTION controller_execution.require_repair_capacity() FROM PUBLIC;\n',
}, reverse_sql={'postgresql': 'DROP TRIGGER require_capacity ON controller_execution.repair_audit_events;\n'
               'DROP FUNCTION controller_execution.require_repair_capacity();\n'
               'DROP TRIGGER preserve_records ON controller_execution.repair_audit_events;\n'
               'DROP FUNCTION controller_execution.preserve_repair_audit_events();\n'
               'CREATE OR REPLACE FUNCTION controller_execution.preserve_configuration() RETURNS trigger\n'
               'LANGUAGE plpgsql SET search_path=pg_catalog AS $$\n'
               'BEGIN\n'
               '    IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.database_identity IS DISTINCT FROM '
               'OLD.database_identity) OR (NEW.singleton IS DISTINCT FROM OLD.singleton) OR '
               '(NEW.schema_version IS DISTINCT FROM OLD.schema_version) OR (NEW.epoch IS DISTINCT FROM '
               'OLD.epoch) OR (NEW.runtime_role IS DISTINCT FROM OLD.runtime_role) OR (NEW.policy_capacity '
               'IS DISTINCT FROM OLD.policy_capacity) THEN\n'
               "        RAISE EXCEPTION 'Controller identity or retained fact changed' USING "
               "ERRCODE='23514';\n"
               '    END IF;\n'
               '    RETURN NEW;\n'
               'END;\n'
               '$$;\n',
})]
