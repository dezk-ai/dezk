from django.db import migrations
from schema_authority.operations import VendorSQL


BINDING = 'singleton,database_identity,store,epoch,schema_version,runtime_role'
NEW = ','.join('NEW.' + field for field in BINDING.split(','))
OLD = ','.join('OLD.' + field for field in BINDING.split(','))


class Migration(migrations.Migration):
    dependencies = [('connector_calls', '0001_initial')]
    operations = [VendorSQL(sql={
        'postgresql': f'''CREATE FUNCTION connector_calls.preserve_binding() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS $$
            BEGIN
                IF ROW({NEW}) IS DISTINCT FROM ROW({OLD}) OR NEW.next_id<OLD.next_id THEN
                    RAISE EXCEPTION 'Call binding or id floor changed' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER connector_call_binding BEFORE UPDATE ON connector_calls.configuration
                FOR EACH ROW EXECUTE FUNCTION connector_calls.preserve_binding();
            REVOKE ALL ON ALL FUNCTIONS IN SCHEMA connector_calls FROM PUBLIC;''',
    }, reverse_sql={
        'postgresql': 'DROP TRIGGER connector_call_binding ON connector_calls.configuration; DROP FUNCTION connector_calls.preserve_binding();',
    })]
