from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('host_model_gate', '0001_initial')]
    operations = [
        VendorSQL(
            sql={'postgresql': "CREATE FUNCTION host_model_gate.preserve_gate_binding() RETURNS trigger\nLANGUAGE plpgsql SET search_path=pg_catalog AS $$\nBEGIN\n    IF (NEW.singleton,NEW.database_identity,NEW.store,NEW.epoch,NEW.schema_version,\n        NEW.runtime_role,NEW.service_uid,NEW.lock_device,NEW.lock_inode)\n        IS DISTINCT FROM (OLD.singleton,OLD.database_identity,OLD.store,OLD.epoch,OLD.schema_version,\n        OLD.runtime_role,OLD.service_uid,OLD.lock_device,OLD.lock_inode) THEN\n        RAISE EXCEPTION 'Host model gate binding is immutable';\n    END IF;\n    RETURN NEW;\nEND;\n$$;\nCREATE TRIGGER preserve_gate_binding BEFORE UPDATE ON host_model_gate.gate\nFOR EACH ROW EXECUTE FUNCTION host_model_gate.preserve_gate_binding();\nREVOKE ALL ON ALL FUNCTIONS IN SCHEMA host_model_gate FROM PUBLIC;"},
            reverse_sql={'postgresql': 'DROP TRIGGER preserve_gate_binding ON host_model_gate.gate;\nDROP FUNCTION host_model_gate.preserve_gate_binding();'},
        ),
    ]
