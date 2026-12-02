"""Preserve the host link records' identities; a reply is written once."""
from django.db import migrations
from schema_authority.operations import VendorSQL


def preserve(table, fixed, extra=''):
    changed = ' OR '.join('(NEW.%s IS DISTINCT FROM OLD.%s)' % (column, column) for column in fixed)
    return ('CREATE FUNCTION controller_execution.preserve_%s() RETURNS trigger\n'
            'LANGUAGE plpgsql SET search_path=pg_catalog AS $$\n'
            'BEGIN\n'
            '    IF %s%s THEN\n'
            "        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';\n"
            '    END IF;\n'
            '    RETURN NEW;\n'
            'END;\n'
            '$$;\n'
            'CREATE TRIGGER preserve_records BEFORE UPDATE ON controller_execution.%s\n'
            'FOR EACH ROW EXECUTE FUNCTION controller_execution.preserve_%s();\n'
            'REVOKE ALL ON FUNCTION controller_execution.preserve_%s() FROM PUBLIC;\n'
            % (table, changed, extra, table, table, table))


TABLES = {
    'link_hosts': (('store', 'host', 'install'), ''),
    'link_placements': (('store', 'workspace', 'tenant', 'subject'), ''),
    'link_replays': (('store', 'request', 'digest', 'expires_at'),
                     ' OR (OLD.reply IS NOT NULL AND NEW.reply IS DISTINCT FROM OLD.reply)'),
}


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0009_host_link_records')]
    operations = [VendorSQL(
        sql={'postgresql': ''.join(preserve(table, fixed, extra) for table, (fixed, extra) in TABLES.items())},
        reverse_sql={'postgresql': ''.join(
            'DROP TRIGGER preserve_records ON controller_execution.%s;\n'
            'DROP FUNCTION controller_execution.preserve_%s();\n' % (table, table) for table in TABLES)},
    )]
