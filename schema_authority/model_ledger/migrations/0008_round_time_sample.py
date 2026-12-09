"""Record one round's bound turn-time sample on the durable round row for exact replay."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('model_ledger', '0007_performance_append_rights_moved')]
    operations = [
        migrations.AddField(
            model_name='rounds',
            name='time_sample',
            field=models.TextField(null=True),
        ),
    ]
