"""ADR 0316 section 3: the content service's copy of each background job of an agent.

One row for each job: its owner, agent, origin turn and call, its task encrypted as an agent message is, its hidden
conversation and task turn once woken, its limits and authority, and the host's copy of its state. A new table, so
no stored row changes.
"""
import schema_authority.constraints
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0033_retention_update_revoked'),
    ]

    operations = [
        migrations.CreateModel(
            name='AgentJob',
            fields=[
                ('pk', models.CompositePrimaryKey('tenant', 'id', blank=True, editable=False, primary_key=True, serialize=False)),
                ('tenant', models.TextField()),
                ('id', models.TextField()),
                ('subject', models.TextField()),
                ('workspace', models.TextField()),
                ('agent', models.TextField()),
                ('conversation', models.TextField()),
                ('message', models.TextField()),
                ('call', models.TextField()),
                ('task_index', models.SmallIntegerField()),
                ('nonce', models.BinaryField()),
                ('ciphertext', models.BinaryField()),
                ('job_conversation', models.TextField(null=True)),
                ('job_turn', models.TextField(null=True)),
                ('limits', models.TextField()),
                ('state', models.TextField()),
                ('run', models.TextField()),
                ('session_digest', models.TextField()),
                ('permission_revision', models.BigIntegerField()),
                ('created', models.FloatField()),
                ('authority_digest', models.TextField(null=True)),
                ('ended', models.FloatField(null=True)),
                ('outcome', models.TextField(null=True)),
            ],
            options={
                'db_table': 'agent_jobs',
                'indexes': [models.Index(fields=['tenant', 'subject', 'agent', 'state'], name='agent_job_agent'), models.Index(fields=['tenant', 'message'], name='agent_job_origin_turn'), models.Index(fields=['job_turn'], name='agent_job_turn'), models.Index(fields=['state'], name='agent_job_state')],
                'constraints': [models.CheckConstraint(condition=models.Q(('state__in', ('pending', 'queued', 'running', 'resume_pending', 'finished', 'failed', 'stopped', 'expired'))), name='agent_job_closed_states'), models.CheckConstraint(condition=models.Q(('task_index__gte', 0), ('task_index__lt', 3)), name='agent_job_task_index'), models.CheckConstraint(condition=models.Q(models.Q(('ended__isnull', False), ('state__in', ('finished', 'failed', 'stopped', 'expired'))), models.Q(('ended__isnull', True), ('state__in', ('pending', 'queued', 'running', 'resume_pending'))), _connector='OR'), name='agent_job_ended_state'), models.CheckConstraint(condition=models.Q(models.Q(('job_conversation__isnull', True), ('job_turn__isnull', True)), models.Q(('job_conversation__isnull', False), ('job_turn__isnull', False)), _connector='OR'), name='agent_job_woken'), schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='agent_job_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',))],
            },
        ),
    ]
