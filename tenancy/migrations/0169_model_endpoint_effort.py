"""An administrator's model effort, and the effort levels an endpoint test records."""
from django.db import migrations, models
from django.db.migrations.recorder import MigrationRecorder

from publication.authority_triggers import TriggerSource, statements, trigger_names


# SQLite rebuilds both tables and drops their publication triggers.
# Freeze these sources and restore installed triggers in both directions, as 0136 does.
_TRIGGERED = (
    (("publication", "0017_authority_change"), TriggerSource("model_endpoint", "tenancy.ModelEndpoint")),
    (("publication", "0017_authority_change"), TriggerSource("model_endpoint_test", "tenancy.ModelEndpointTest")),
)


def drop_authority_triggers(apps, schema_editor):
    connection = schema_editor.connection
    applied = MigrationRecorder(connection).applied_migrations()
    vendor = connection.vendor
    for installed_by, source in _TRIGGERED:
        if installed_by not in applied:
            continue
        model = apps.get_model(source.model)
        table = '"' + model._meta.db_table + '"'
        for name in trigger_names(source, vendor):
            schema_editor.execute(f'DROP TRIGGER IF EXISTS "{name}" ON {table};')
            schema_editor.execute(f'DROP FUNCTION IF EXISTS "{name}_fn"();')


def reinstall_authority_triggers(apps, schema_editor):
    drop_authority_triggers(apps, schema_editor)
    connection = schema_editor.connection
    applied = MigrationRecorder(connection).applied_migrations()
    for installed_by, source in _TRIGGERED:
        if installed_by not in applied:
            continue
        model = apps.get_model(source.model)
        forward, _ = statements(source, model, connection.vendor)
        for sql in forward:
            schema_editor.execute(sql)
        if connection.vendor == 'postgresql':
            # Keep publication 0024's hardening: a recreated function gets PUBLIC EXECUTE by default.
            quote = schema_editor.quote_name
            for name in trigger_names(source, connection.vendor):
                schema_editor.execute(f'REVOKE EXECUTE ON FUNCTION {quote("public")}.{quote(name + "_fn")}() FROM PUBLIC')


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0168_model_endpoint_test_thinking'),
    ]

    operations = [
        migrations.RunPython(drop_authority_triggers, reinstall_authority_triggers),
        migrations.AddField(
            model_name='modelendpoint',
            name='effort',
            field=models.CharField(blank=True, default='', max_length=8),
        ),
        migrations.AddField(
            model_name='modelendpointtest',
            name='efforts',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.RunPython(reinstall_authority_triggers, drop_authority_triggers),
    ]
