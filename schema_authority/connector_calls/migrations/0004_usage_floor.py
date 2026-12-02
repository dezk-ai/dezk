from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('connector_calls', '0003_usage')]
    operations = [VendorSQL(sql={
        'postgresql': '''CREATE FUNCTION connector_calls.preserve_usage() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS $$
            BEGIN
                IF NEW.units<OLD.units THEN
                    RAISE EXCEPTION 'Quota consumption regressed' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER connector_calls_floor BEFORE UPDATE ON connector_calls.usage
                FOR EACH ROW EXECUTE FUNCTION connector_calls.preserve_usage();
            REVOKE ALL ON ALL FUNCTIONS IN SCHEMA connector_calls FROM PUBLIC;''',
    }, reverse_sql={
        'postgresql': 'DROP TRIGGER connector_calls_floor ON connector_calls.usage; DROP FUNCTION connector_calls.preserve_usage();',
    })]
