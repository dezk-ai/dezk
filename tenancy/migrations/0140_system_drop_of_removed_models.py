
import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.recorder import MigrationRecorder

from publication.authority_triggers import TriggerSource, statements, trigger_names


# ADR 0200: the system's audited drop of a removed built-in model choice writes
# a revision without a member actor. SQLite rebuilds these four tables and
# drops their publication triggers; freeze the sources and restore installed
# triggers in both directions, as 0136 does for the endpoint table.
_TRIGGERED = (
    (("publication", "0017_authority_change"), TriggerSource("model_selection", "tenancy.ModelSelection")),
    (("publication", "0017_authority_change"), TriggerSource("model_access_policy", "tenancy.ModelAccessPolicy")),
    (("publication", "0017_authority_change"), TriggerSource("group_model_policy", "tenancy.GroupModelPolicy")),
    (("publication", "0021_endpoint_trust_changes"),
     TriggerSource("model_endpoint_trust", "tenancy.ModelEndpointTrust")),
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


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0139_require_named_model_key'),
    ]

    operations = [
        migrations.RunPython(drop_authority_triggers, reinstall_authority_triggers),
        migrations.AlterField(
            model_name='groupmodelpolicy',
            name='created_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='group_model_policies', to='tenancy.membership'),
        ),
        migrations.AlterField(
            model_name='modelaccesspolicy',
            name='created_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='tenancy.membership'),
        ),
        migrations.AlterField(
            model_name='modelendpointtrust',
            name='created_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='tenancy.membership'),
        ),
        migrations.AlterField(
            model_name='modelselection',
            name='created_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='model_selections', to='tenancy.membership'),
        ),
        migrations.RunPython(reinstall_authority_triggers, drop_authority_triggers),
    ]
