from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('alert_notifier', '0001_initial')]
    operations = [
        VendorSQL(
            sql={'postgresql': "CREATE FUNCTION alert_notifier.preserve_binding() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$\nBEGIN\n    IF (NEW.store,NEW.database_identity,NEW.schema_version,NEW.epoch,NEW.runtime_role,NEW.singleton)\n        IS DISTINCT FROM (OLD.store,OLD.database_identity,OLD.schema_version,OLD.epoch,OLD.runtime_role,OLD.singleton)\n        OR NEW.next_position<OLD.next_position THEN\n        RAISE EXCEPTION 'Alert binding or history floor changed' USING ERRCODE='23514';\n    END IF;\n    RETURN NEW;\nEND;\n$$;\nCREATE FUNCTION alert_notifier.preserve_cursor() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$\nBEGIN\n    IF NEW.source<>OLD.source OR NEW.position<OLD.position THEN\n        RAISE EXCEPTION 'Alert cursor regressed' USING ERRCODE='23514';\n    END IF;\n    RETURN NEW;\nEND;\n$$;\nCREATE TRIGGER alert_binding BEFORE UPDATE ON alert_notifier.configuration\n    FOR EACH ROW EXECUTE FUNCTION alert_notifier.preserve_binding();\nCREATE TRIGGER alert_cursor BEFORE UPDATE ON alert_notifier.cursors\n    FOR EACH ROW EXECUTE FUNCTION alert_notifier.preserve_cursor();\nREVOKE ALL ON ALL FUNCTIONS IN SCHEMA alert_notifier FROM PUBLIC;"},
            reverse_sql={'postgresql': 'DROP TRIGGER alert_cursor ON alert_notifier.cursors;\nDROP TRIGGER alert_binding ON alert_notifier.configuration;\nDROP FUNCTION alert_notifier.preserve_binding();\nDROP FUNCTION alert_notifier.preserve_cursor();'},
        ),
    ]
