"""Keep authority bindings and original evidence immutable on both backends."""
from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('effect_journal', '0001_initial')]
    operations = [VendorSQL(sql={
        'postgresql': '''
CREATE FUNCTION effect_journal.preserve_journal() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF TG_TABLE_NAME IN ('configuration','journals','reconciliations') THEN
  IF NEW IS DISTINCT FROM OLD THEN
   RAISE EXCEPTION 'Journal binding or reconciliation changed' USING ERRCODE='23514';
  END IF;
 ELSE
  IF ROW(NEW.journal,NEW.attempt,NEW.body,NEW.recorded_at) IS DISTINCT FROM
     ROW(OLD.journal,OLD.attempt,OLD.body,OLD.recorded_at)
     OR (OLD.phase='terminal' AND NEW IS DISTINCT FROM OLD) THEN
   RAISE EXCEPTION 'Original journal evidence changed' USING ERRCODE='23514';
  END IF;
 END IF;
 RETURN NEW;
END; $$;
CREATE TRIGGER effect_journal_binding BEFORE UPDATE ON effect_journal.configuration
 FOR EACH ROW EXECUTE FUNCTION effect_journal.preserve_journal();
CREATE TRIGGER effect_journal_namespace BEFORE UPDATE ON effect_journal.journals
 FOR EACH ROW EXECUTE FUNCTION effect_journal.preserve_journal();
CREATE TRIGGER effect_journal_attempt BEFORE UPDATE ON effect_journal.attempts
 FOR EACH ROW EXECUTE FUNCTION effect_journal.preserve_journal();
CREATE TRIGGER effect_journal_reconciliation BEFORE UPDATE ON effect_journal.reconciliations
 FOR EACH ROW EXECUTE FUNCTION effect_journal.preserve_journal();
ALTER TABLE effect_journal.reconciliations ADD CONSTRAINT effect_journal_attempt_link
 FOREIGN KEY(journal,attempt) REFERENCES effect_journal.attempts(journal,attempt);
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA effect_journal FROM PUBLIC;
''',
    }, reverse_sql={
        'postgresql': '''ALTER TABLE effect_journal.reconciliations DROP CONSTRAINT effect_journal_attempt_link;
DROP TRIGGER effect_journal_binding ON effect_journal.configuration;
DROP TRIGGER effect_journal_namespace ON effect_journal.journals;
DROP TRIGGER effect_journal_attempt ON effect_journal.attempts;
DROP TRIGGER effect_journal_reconciliation ON effect_journal.reconciliations;
DROP FUNCTION effect_journal.preserve_journal();''',
    })]
