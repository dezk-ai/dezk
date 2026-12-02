from django.db import migrations
from schema_authority.operations import VendorSQL


BINDING = ('singleton', 'database_identity', 'store', 'epoch', 'schema_version', 'runtime_role')
NEW = ','.join('NEW.' + field for field in BINDING)
OLD = ','.join('OLD.' + field for field in BINDING)


class Migration(migrations.Migration):
    dependencies = [('content_service', '0001_initial')]
    operations = [VendorSQL(sql={
        'postgresql': f'''CREATE FUNCTION content_service.preserve_binding() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS $$
            BEGIN
                IF ROW({NEW}) IS DISTINCT FROM ROW({OLD}) THEN
                    RAISE EXCEPTION 'Content binding changed' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER content_binding BEFORE UPDATE ON content_service.configuration
                FOR EACH ROW EXECUTE FUNCTION content_service.preserve_binding();
            CREATE FUNCTION content_service.preserve_skill_end() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS $$
            BEGIN
                IF OLD.ended_at IS NOT NULL AND NEW.ended_at IS DISTINCT FROM OLD.ended_at THEN
                    RAISE EXCEPTION 'Ended skill selection changed' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER skill_selection_end BEFORE UPDATE ON content_service.skill_selections
                FOR EACH ROW EXECUTE FUNCTION content_service.preserve_skill_end();
            REVOKE ALL ON ALL FUNCTIONS IN SCHEMA content_service FROM PUBLIC;''',
    }, reverse_sql={
        'postgresql': '''DROP TRIGGER skill_selection_end ON content_service.skill_selections;
            DROP FUNCTION content_service.preserve_skill_end();
            DROP TRIGGER content_binding ON content_service.configuration;
            DROP FUNCTION content_service.preserve_binding();''',
    })]
