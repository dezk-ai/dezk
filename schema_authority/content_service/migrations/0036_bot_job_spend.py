# ADR 0316: an agent's owner can set the spend limit of the agent's background jobs.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0035_agent_job_reports'),
    ]

    operations = [
        migrations.AddField(
            model_name='bot',
            name='job_spend_micros',
            field=models.BigIntegerField(null=True),
        ),
    ]
