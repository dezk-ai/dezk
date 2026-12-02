"""The change trigger of the company row names each column of the company row again.

The trigger compares each column that the company row had when the trigger was installed (0162). The columns
that later migrations added (0188, 0189, 0213, 0214 and the company prices of 0247) were not compared, so a change
of only those columns recorded no change and did not wake the publisher. The company's first price then reached
the next turn only at the publisher's next full read, up to a minute later.

This migration installs the trigger again from the current company row, with the hardening of publication 0024.
It changes no row and no column. The trigger is an application guard, not a boundary.
"""
from django.db import migrations

from publication.authority_triggers import TriggerSource, statements, trigger_names

# Frozen here so the migration does not follow later runtime code.
_ORGANIZATION = TriggerSource('organization', 'tenancy.Organization', 'SELECT {row}."id" AS tenant')
# The columns that the company row gained after 0162 installed the trigger; the reverse leaves them out again, so a
# rollback past their migrations finds a trigger that names none of them.
_ADDED = ('conversation_expiry_on', 'deferred_turn_bots', 'deleted_at', 'content_erased_at', 'model_prices',
          'model_prices_revision')


def install_organization_trigger(apps, schema_editor, source=_ORGANIZATION):
    vendor = schema_editor.connection.vendor
    model = apps.get_model(source.model)
    table, quote = '"' + model._meta.db_table + '"', schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        # Only a database whose publication migrations installed the trigger has one to replace.
        cursor.execute('SELECT count(*) FROM pg_trigger WHERE tgname = ANY(%s) AND tgrelid = %s::regclass',
                       [list(trigger_names(source, vendor)), model._meta.db_table])
        if not cursor.fetchone()[0]:
            return
    for name in trigger_names(source, vendor):
        schema_editor.execute(f'DROP TRIGGER IF EXISTS "{name}" ON {table};')
        schema_editor.execute(f'DROP FUNCTION IF EXISTS "{name}_fn"();')
    forward, _ = statements(source, model, vendor)
    for sql in forward:
        schema_editor.execute(sql)
    # Keep publication 0024's hardening: a recreated function gets PUBLIC EXECUTE by default.
    for name in trigger_names(source, vendor):
        schema_editor.execute(f'REVOKE EXECUTE ON FUNCTION {quote("public")}.{quote(name + "_fn")}() FROM PUBLIC')


def install_earlier_trigger(apps, schema_editor):
    """The trigger as 0162 installed it: the columns of the company row without the later ones."""
    install_organization_trigger(apps, schema_editor, TriggerSource(
        _ORGANIZATION.name, _ORGANIZATION.model, _ORGANIZATION.tenants, ignored=_ADDED))


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0247_company_model_prices'),
        ('publication', '0024_authority_trigger_permissions'),
    ]

    operations = [
        migrations.RunPython(install_organization_trigger, install_earlier_trigger),
    ]
