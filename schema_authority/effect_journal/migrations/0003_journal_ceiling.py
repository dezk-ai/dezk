# An internal issue, ADR 0227 section 3: the ceiling of an effect journal may rise and never fall, and the runtime role of the
# store cannot change it. A role other than the runtime role that has the UPDATE right on the row can raise it.
# An existing journal at the shared launcher ceiling (262,144) rises to 16,777,216 (2^24).

from django.db import migrations
from schema_authority.operations import VendorSQL


def guard(journals_rule):
    return f'''CREATE OR REPLACE FUNCTION effect_journal.preserve_journal() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 /* current_user is the caller only while this function runs with the rights of the caller: never make it SECURITY DEFINER. */
 IF TG_TABLE_NAME IN ('configuration','reconciliations') THEN
  IF NEW IS DISTINCT FROM OLD THEN
   RAISE EXCEPTION 'Journal binding or reconciliation changed' USING ERRCODE='23514';
  END IF;
 ELSIF TG_TABLE_NAME='journals' THEN
  IF {journals_rule} THEN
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
END; $$;'''


RAISE = ('''ROW(NEW.journal,NEW.store,NEW.source_sha256,NEW.executor_identity)
     IS DISTINCT FROM ROW(OLD.journal,OLD.store,OLD.source_sha256,OLD.executor_identity)
     OR NEW.capacity<OLD.capacity OR (NEW.capacity<>OLD.capacity AND current_user::text IN
      (SELECT c.runtime_role FROM effect_journal.configuration c WHERE c.store=OLD.store))''')
FIXED = 'NEW IS DISTINCT FROM OLD'


class Migration(migrations.Migration):

    dependencies = [
        ('effect_journal', '0002_journal_guards'),
    ]

    operations = [
        VendorSQL(sql={'postgresql': guard(RAISE) + '\nUPDATE effect_journal.journals SET capacity=16777216 WHERE capacity=262144;'},
                  reverse_sql={'postgresql': guard(FIXED)}),
    ]
