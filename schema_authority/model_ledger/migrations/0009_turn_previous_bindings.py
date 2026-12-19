"""ADR 0316 phase 1: the bindings of a turn's earlier attempts, kept when a later attempt continues the turn."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('model_ledger', '0008_round_time_sample')]
    operations = [
        migrations.AddField(
            model_name='roundturns',
            name='previous_bindings',
            field=models.TextField(db_default='[]'),
        ),
    ]
