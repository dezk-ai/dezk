from django.db import migrations, models
from django.db.models.functions import Length


def refuse_lossy_rollback(apps, schema_editor):
    actions = apps.get_model('tenancy', 'OperatorAction').objects.using(schema_editor.connection.alias)
    if actions.annotate(action_length=Length('action')).filter(action_length__gt=32).exists():
        raise RuntimeError('Operator action names exceed the old field limit; rollback would lose audit data.')


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0116_mcp_changed_to_write')]

    operations = [
        migrations.AlterField(
            model_name='operatoraction',
            name='action',
            field=models.CharField(max_length=96),
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_lossy_rollback),
    ]
