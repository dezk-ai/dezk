from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('content_service', '0006_conversation_records')]
    operations = [VendorSQL(sql={
        'postgresql': '''CREATE FUNCTION content_service.preserve_conversation_turn() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS $$
            BEGIN
                IF OLD.expired_at IS NOT NULL AND NEW.expired_at IS DISTINCT FROM OLD.expired_at THEN
                    RAISE EXCEPTION 'Expired conversation turn changed' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER conversation_turn_expiry BEFORE UPDATE ON content_service.conversation_turns
                FOR EACH ROW EXECUTE FUNCTION content_service.preserve_conversation_turn();
            CREATE FUNCTION content_service.preserve_conversation_cursor() RETURNS trigger
            LANGUAGE plpgsql SET search_path=pg_catalog AS $$
            BEGIN
                IF NEW.last_cursor < OLD.last_cursor THEN
                    RAISE EXCEPTION 'Conversation cursor decreased' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER conversation_cursor_floor BEFORE UPDATE ON content_service.conversation_cursors
                FOR EACH ROW EXECUTE FUNCTION content_service.preserve_conversation_cursor();
            REVOKE ALL ON FUNCTION content_service.preserve_conversation_turn() FROM PUBLIC;
            REVOKE ALL ON FUNCTION content_service.preserve_conversation_cursor() FROM PUBLIC;''',
    }, reverse_sql={
        'postgresql': '''DROP TRIGGER conversation_cursor_floor ON content_service.conversation_cursors;
            DROP FUNCTION content_service.preserve_conversation_cursor();
            DROP TRIGGER conversation_turn_expiry ON content_service.conversation_turns;
            DROP FUNCTION content_service.preserve_conversation_turn();''',
    })]
