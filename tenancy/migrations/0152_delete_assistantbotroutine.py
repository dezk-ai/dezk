"""ADR 0209 section 7, amended 2026-10-23: no routine registration of an assistant bot.

The owner rejected the control-plane answer worker for routine turns of the
assistant bots, so its registration table goes. The table came in 0151 behind
ASSISTANT_BOTS_ENABLED, which is off everywhere, so it is expected to be empty.
The migration refuses to run while it holds a row, so no registration is
dropped without review.

This migration is not additive. A release that holds it needs the reviewed
non-additive path of the install upgrade.
"""
from django.db import migrations


def refuse_rows(apps, schema_editor):
    model = apps.get_model('tenancy', 'AssistantBotRoutine')
    count = model.objects.using(schema_editor.connection.alias).count()
    if count:
        raise RuntimeError(
            f'tenancy_assistantbotroutine holds {count} row(s). ADR 0209 removed assistant bot routines; '
            'review and delete these registrations before this migration runs.')


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0151_assistant_bots'),
    ]

    operations = [
        migrations.RunPython(refuse_rows, migrations.RunPython.noop),
        migrations.DeleteModel(
            name='AssistantBotRoutine',
        ),
    ]
