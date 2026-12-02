import uuid
from importlib import import_module
from django.db import migrations, models


def identify_database(apps, schema_editor):
    apps.get_model('tenancy', 'ControlPlaneDatabaseIdentity').objects.using(
        schema_editor.connection.alias).get_or_create(id=1)


def refuse_incomplete_rollback(apps, schema_editor):
    # A migration plan commits each migration separately. Check the known
    # dependency guard before removing this database's identity, so a later
    # refusal cannot leave the original audited rows without that identity.
    import_module('tenancy.migrations.0117_operator_action_width').refuse_lossy_rollback(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0119_billing_cycle_ledger')]

    operations = [
        migrations.CreateModel(
            name='ControlPlaneDatabaseIdentity',
            fields=[('id', models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False)),
                    ('identity', models.UUIDField(default=uuid.uuid4, editable=False, unique=True))],
            options={'constraints': [models.CheckConstraint(condition=models.Q(id=1),
                                                            name='one_control_plane_database_identity')]},
        ),
        migrations.RunPython(identify_database, refuse_incomplete_rollback),
    ]
