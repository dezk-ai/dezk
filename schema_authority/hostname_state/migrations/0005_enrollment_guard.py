"""Retain the first exact independent acknowledgement without replacement."""
from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('hostname_state','0004_supervisor_enrollment_ack')]
    operations = [VendorSQL(sql={
        'postgresql': '''
CREATE FUNCTION hostname_state.preserve_enrollment() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF OLD.enrollment_ack IS NOT NULL AND NEW.enrollment_ack IS DISTINCT FROM OLD.enrollment_ack THEN RAISE EXCEPTION 'Hostname enrollment acknowledgement changed' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END; $$;
CREATE TRIGGER preserve_enrollment BEFORE UPDATE ON hostname_state.supervisor FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_enrollment();
REVOKE ALL ON FUNCTION hostname_state.preserve_enrollment() FROM PUBLIC;
''',
    })]
