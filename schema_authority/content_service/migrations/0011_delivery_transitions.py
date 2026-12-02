"""Enforce the closed policy and optional-attempt transitions in storage."""
from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('content_service', '0010_delivery_guards')]
    operations = [VendorSQL(sql={
        'postgresql': '''CREATE FUNCTION content_service.check_delivery_transition() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.state IS DISTINCT FROM OLD.state AND NOT
    ((OLD.state='reserved' AND NEW.state='decided') OR (OLD.state='decided' AND NEW.state='finished')) THEN
  RAISE EXCEPTION 'Delivery policy state cannot move backward' USING ERRCODE='23514';
 END IF;
 IF NEW.attempt_state IS DISTINCT FROM OLD.attempt_state AND NOT COALESCE(
    (OLD.state='decided' AND NEW.state='decided' AND
     ((OLD.attempt_state IS NULL AND NEW.attempt_state='reserved')
      OR (OLD.attempt_state IN ('reserved','lapsed') AND NEW.attempt_state IN ('attempted','denied'))
      OR (OLD.attempt_state='attempted' AND NEW.attempt_state='lapsed'))),FALSE) THEN
  RAISE EXCEPTION 'Delivery attempt transition refused' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END; $$;
CREATE TRIGGER check_delivery_transition BEFORE UPDATE ON content_service.delivery_decisions
 FOR EACH ROW EXECUTE FUNCTION content_service.check_delivery_transition();
REVOKE ALL ON FUNCTION content_service.check_delivery_transition() FROM PUBLIC;''',
    }, reverse_sql={
        'postgresql': 'DROP TRIGGER check_delivery_transition ON content_service.delivery_decisions; '
                      'DROP FUNCTION content_service.check_delivery_transition();',
    })]
