"""ADR 0316 phase 2: the job record, and the job of a turn that is one attempt of a job."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('controller_execution', '0018_resumed_turn_generation'),
    ]

    operations = [
        migrations.AddField(
            model_name='turns',
            name='job',
            field=models.TextField(null=True),
        ),
        migrations.CreateModel(
            name='Jobs',
            fields=[
                ('pk', models.CompositePrimaryKey('store', 'id', blank=True, editable=False, primary_key=True, serialize=False)),
                ('id', models.TextField()),
                ('owner', models.TextField()),
                ('agent', models.TextField()),
                ('origin_conversation', models.TextField()),
                ('conversation', models.TextField(null=True)),
                ('kind', models.TextField()),
                ('state', models.TextField()),
                ('attempts', models.BigIntegerField(db_default=0)),
                ('limits', models.TextField()),
                ('trigger_key', models.TextField(null=True)),
                ('created', models.FloatField()),
                ('started', models.FloatField(null=True)),
                ('ended', models.FloatField(null=True)),
                ('outcome', models.TextField(null=True)),
                ('store', models.ForeignKey(db_column='store', db_index=False, on_delete=django.db.models.deletion.DO_NOTHING, to='controller_execution.configuration')),
            ],
            options={
                'db_table': 'jobs',
                'indexes': [models.Index(fields=['store', 'owner', 'agent', 'state'], name='controller_jobs_agent'), models.Index(fields=['store', 'ended'], name='controller_jobs_retention')],
                'constraints': [models.CheckConstraint(condition=models.Q(('kind__in', ['turn', 'background', 'event', 'goal'])), name='controller_jobs_c0'), models.CheckConstraint(condition=models.Q(('state__in', ['queued', 'running', 'resume_pending', 'finished', 'failed', 'stopped', 'expired'])), name='controller_jobs_c1'), models.CheckConstraint(condition=models.Q(('attempts__gte', 0), ('created__gt', 0)), name='controller_jobs_c2'), models.CheckConstraint(condition=models.Q(models.Q(('ended__isnull', False), ('state__in', ['finished', 'failed', 'stopped', 'expired'])), models.Q(('ended__isnull', True), ('state__in', ['queued', 'running', 'resume_pending'])), _connector='OR'), name='controller_jobs_c3')],
            },
        ),
    ]
