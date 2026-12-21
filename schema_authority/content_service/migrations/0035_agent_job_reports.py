"""ADR 0316 section 4: the report of each ended background job to the conversation that started it.

Two nullable columns on ``agent_jobs``: the report's state (pending, delivered or undeliverable) and the turn that
carries it. A job that ended before this migration has no report, so no stored row changes.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0034_agent_jobs'),
    ]

    operations = [
        migrations.AddField(model_name='agentjob', name='report', field=models.TextField(null=True)),
        migrations.AddField(model_name='agentjob', name='report_turn', field=models.TextField(null=True)),
        migrations.AddIndex(model_name='agentjob', index=models.Index(fields=['report'], name='agent_job_report')),
        migrations.AddIndex(model_name='agentjob',
                            index=models.Index(fields=['report_turn'], name='agent_job_report_turn')),
        migrations.AddConstraint(model_name='agentjob', constraint=models.CheckConstraint(
            condition=models.Q(models.Q(('report__isnull', True), ('report_turn__isnull', True)),
                               models.Q(('ended__isnull', False),
                                        ('report__in', ('pending', 'delivered', 'undeliverable'))),
                               _connector='OR'),
            name='agent_job_report_states')),
    ]
