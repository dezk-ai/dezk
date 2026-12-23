"""ADR 0316 section 8: the goals of an agent, each a chain of background jobs.

A new table with one row for each goal, and three nullable columns on ``agent_jobs``: the goal whose run a job is,
what the run said of the goal, and the run's estimated cost. No stored row changes.
"""
import schema_authority.constraints
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0036_bot_job_spend'),
    ]

    operations = [
        migrations.CreateModel(
            name='AgentGoal',
            fields=[
                ('pk', models.CompositePrimaryKey('tenant', 'id', blank=True, editable=False, primary_key=True, serialize=False)),
                ('tenant', models.TextField()),
                ('id', models.TextField()),
                ('subject', models.TextField()),
                ('workspace', models.TextField()),
                ('agent', models.TextField()),
                ('conversation', models.TextField()),
                ('nonce', models.BinaryField()),
                ('ciphertext', models.BinaryField()),
                ('limits', models.TextField()),
                ('state', models.TextField()),
                ('reason', models.TextField(null=True)),
                ('runs', models.IntegerField(db_default=0)),
                ('idle', models.SmallIntegerField(db_default=0)),
                ('spent_micros', models.BigIntegerField(db_default=0)),
                ('job', models.TextField(null=True)),
                ('settled', models.BooleanField(db_default=True)),
                ('next_run', models.FloatField(null=True)),
                ('run', models.TextField()),
                ('session_digest', models.TextField()),
                ('permission_revision', models.BigIntegerField()),
                ('created', models.FloatField()),
                ('authority_digest', models.TextField(null=True)),
                ('ended', models.FloatField(null=True)),
            ],
            options={
                'db_table': 'agent_goals',
            },
        ),
        migrations.AddField(
            model_name='agentjob',
            name='cost_micros',
            field=models.BigIntegerField(null=True),
        ),
        migrations.AddField(
            model_name='agentjob',
            name='goal',
            field=models.TextField(null=True),
        ),
        migrations.AddField(
            model_name='agentjob',
            name='goal_result',
            field=models.TextField(null=True),
        ),
        migrations.AddConstraint(
            model_name='agentjob',
            constraint=models.CheckConstraint(condition=models.Q(('goal_result__isnull', True), models.Q(('goal__isnull', False), ('goal_result__in', ('progress', 'complete', 'blocked'))), _connector='OR'), name='agent_job_goal_result'),
        ),
        migrations.AddIndex(
            model_name='agentgoal',
            index=models.Index(fields=['state'], name='agent_goal_state'),
        ),
        migrations.AddConstraint(
            model_name='agentgoal',
            constraint=models.CheckConstraint(condition=models.Q(('state__in', ('proposed', 'active', 'paused', 'blocked', 'limited', 'complete', 'cleared'))), name='agent_goal_closed_states'),
        ),
        migrations.AddConstraint(
            model_name='agentgoal',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('ended__isnull', False), ('state__in', ('complete', 'cleared'))), models.Q(('ended__isnull', True), ('state__in', ('proposed', 'active', 'paused', 'blocked', 'limited'))), _connector='OR'), name='agent_goal_ended_state'),
        ),
        migrations.AddConstraint(
            model_name='agentgoal',
            constraint=models.CheckConstraint(condition=models.Q(('idle__gte', 0), ('runs__gte', 0), ('spent_micros__gte', 0)), name='agent_goal_counts'),
        ),
        migrations.AddConstraint(
            model_name='agentgoal',
            constraint=models.UniqueConstraint(condition=models.Q(('ended__isnull', True)), fields=('tenant', 'subject', 'agent'), name='agent_goal_open'),
        ),
        migrations.AddConstraint(
            model_name='agentgoal',
            constraint=schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='agent_goal_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ),
    ]
