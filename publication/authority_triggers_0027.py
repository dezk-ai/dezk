"""Frozen reinstall step for publication 0027 and tenancy 0249. Do not change after release.

A change trigger compares only the columns that its table had when a migration installed it.
This step installs the trigger again from the table of the migration state, with the hardening of
publication 0024. The trigger is an application guard, not a boundary.
"""
from dataclasses import replace

from .authority_triggers import statements, trigger_names


def reinstall(apps, schema_editor, source, without=()):
    """Install the authority trigger of ``source`` again; ``without`` names attributes to leave out, as before."""
    connection = schema_editor.connection
    if connection.vendor != 'postgresql':
        return
    source = replace(source, ignored=tuple(source.ignored) + tuple(without))
    model = apps.get_model(source.model)
    table, quote = '"' + model._meta.db_table + '"', schema_editor.quote_name
    names = trigger_names(source, connection.vendor)
    with connection.cursor() as cursor:
        # Only a database whose publication migrations installed the trigger has one to replace.
        cursor.execute('SELECT count(*) FROM pg_trigger WHERE tgname = ANY(%s) AND tgrelid = %s::regclass',
                       [list(names), model._meta.db_table])
        if not cursor.fetchone()[0]:
            return
    for name in names:
        schema_editor.execute(f'DROP TRIGGER IF EXISTS "{name}" ON {table};')
        schema_editor.execute(f'DROP FUNCTION IF EXISTS "{name}_fn"();')
    forward, _ = statements(source, model, connection.vendor)
    for sql in forward:
        schema_editor.execute(sql)
    # Keep publication 0024's hardening: a recreated function gets PUBLIC EXECUTE by default.
    for name in names:
        schema_editor.execute(f'REVOKE EXECUTE ON FUNCTION {quote("public")}.{quote(name + "_fn")}() FROM PUBLIC')
