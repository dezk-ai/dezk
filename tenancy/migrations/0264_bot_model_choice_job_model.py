"""The model of an agent's background jobs beside its own model pick (ADR 0316).

The publication's change trigger names each column of its table, so this migration installs it again with the new
column. Without that, a change of only this pick would reach published settings only at the publisher's next full
read. The trigger is an application guard, not a boundary.
"""
from django.db import migrations, models

from publication.authority_triggers import TriggerSource
from publication.authority_triggers_0027 import reinstall

# Frozen here so the migration does not follow later runtime code.
_PICK = TriggerSource('bot_model_choice', 'tenancy.BotModelChoice')
# The attribute that the table gains here; the reverse leaves it out again.
_ADDED = ('job_model_key',)


def install_trigger(apps, schema_editor):
    reinstall(apps, schema_editor, _PICK)


def install_earlier_trigger(apps, schema_editor):
    reinstall(apps, schema_editor, _PICK, _ADDED)


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0263_modelendpoint_x_search'), ('publication', '0027_eligibility_trigger_columns')]

    operations = [
        migrations.AddField(
            model_name='botmodelchoice',
            name='job_model_key',
            field=models.CharField(blank=True, db_default='', default='', max_length=256),
        ),
        migrations.RunPython(install_trigger, install_earlier_trigger),
    ]
