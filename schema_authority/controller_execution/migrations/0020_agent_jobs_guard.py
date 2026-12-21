"""ADR 0316 phase 2: preserve the fixed facts of a job, and keep an ended job unchanged.

The runtime role can update only the state columns of a job (``runtime_updates``).
This trigger also refuses a change to a fixed column, any change to a job that ended, fewer attempts,
and a change to a hidden conversation or a start that the job already has.
A job can be deleted, which the retention of ended jobs needs.
These are application guards in the database, not a security boundary.
"""
from django.db import migrations
from schema_authority.operations import VendorSQL

FIXED = ('store', 'id', 'owner', 'agent', 'origin_conversation', 'kind', 'limits', 'trigger_key', 'created')
CHANGED = ' OR '.join('(NEW.%s IS DISTINCT FROM OLD.%s)' % (column, column) for column in FIXED)
ENDED = "('finished','failed','stopped','expired')"


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0019_agent_jobs')]
    operations = [VendorSQL(
        sql={'postgresql': (
            'CREATE FUNCTION controller_execution.preserve_jobs() RETURNS trigger\n'
            'LANGUAGE plpgsql SET search_path=pg_catalog AS $$\n'
            'BEGIN\n'
            '    IF %s THEN\n'
            "        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';\n"
            '    END IF;\n'
            '    IF OLD.state IN %s THEN\n'
            "        RAISE EXCEPTION 'Controller ended job changed' USING ERRCODE='23514';\n"
            '    END IF;\n'
            '    IF NEW.attempts<OLD.attempts THEN\n'
            "        RAISE EXCEPTION 'Controller job attempts decreased' USING ERRCODE='23514';\n"
            '    END IF;\n'
            '    IF (OLD.conversation IS NOT NULL AND NEW.conversation IS DISTINCT FROM OLD.conversation)\n'
            '            OR (OLD.started IS NOT NULL AND NEW.started IS DISTINCT FROM OLD.started) THEN\n'
            "        RAISE EXCEPTION 'Controller job binding changed' USING ERRCODE='23514';\n"
            '    END IF;\n'
            '    RETURN NEW;\n'
            'END;\n'
            '$$;\n'
            'CREATE TRIGGER preserve_records BEFORE UPDATE ON controller_execution.jobs\n'
            'FOR EACH ROW EXECUTE FUNCTION controller_execution.preserve_jobs();\n'
            'REVOKE ALL ON FUNCTION controller_execution.preserve_jobs() FROM PUBLIC;\n' % (CHANGED, ENDED))},
        reverse_sql={'postgresql': (
            'DROP TRIGGER preserve_records ON controller_execution.jobs;\n'
            'DROP FUNCTION controller_execution.preserve_jobs();\n')},
    )]
