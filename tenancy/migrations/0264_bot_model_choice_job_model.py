"""The model of an agent's background jobs beside its own model pick (ADR 0316)."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0263_modelendpoint_x_search')]

    operations = [
        migrations.AddField(
            model_name='botmodelchoice',
            name='job_model_key',
            field=models.CharField(blank=True, db_default='', default='', max_length=256),
        ),
    ]
