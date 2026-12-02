"""Preserve the parallel bot slots (ADR 0300 step 4); a row never changes."""
from django.db import migrations
from schema_authority.operations import VendorSQL

FIXED = ('store', 'workspace', 'owner', 'generation', 'slot', 'context')
CHANGED = ' OR '.join('(NEW.%s IS DISTINCT FROM OLD.%s)' % (column, column) for column in FIXED)


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0013_parallel_bots')]
    operations = [VendorSQL(
        sql={'postgresql': (
            'CREATE FUNCTION controller_execution.preserve_parallel_bots() RETURNS trigger\n'
            'LANGUAGE plpgsql SET search_path=pg_catalog AS $$\n'
            'BEGIN\n'
            '    IF %s THEN\n'
            "        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';\n"
            '    END IF;\n'
            '    RETURN NEW;\n'
            'END;\n'
            '$$;\n'
            'CREATE TRIGGER preserve_records BEFORE UPDATE ON controller_execution.parallel_bots\n'
            'FOR EACH ROW EXECUTE FUNCTION controller_execution.preserve_parallel_bots();\n'
            'REVOKE ALL ON FUNCTION controller_execution.preserve_parallel_bots() FROM PUBLIC;\n' % CHANGED)},
        reverse_sql={'postgresql': (
            'DROP TRIGGER preserve_records ON controller_execution.parallel_bots;\n'
            'DROP FUNCTION controller_execution.preserve_parallel_bots();\n')},
    )]
