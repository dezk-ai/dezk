"""ADR 0316 section 5: the event triggers and their deliveries.

Two new tables, and one nullable column on ``agent_jobs``: the trigger that started a job. No stored row changes.
"""
import schema_authority.constraints
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0039_goal_waiting_since'),
    ]

    operations = [
        migrations.AddField(
            model_name='agentjob',
            name='subscription',
            field=models.TextField(null=True),
        ),
        migrations.CreateModel(
            name='EventDelivery',
            fields=[
                ('pk', models.CompositePrimaryKey('tenant', 'subscription', 'delivery', blank=True, editable=False, primary_key=True, serialize=False)),
                ('tenant', models.TextField()),
                ('subscription', models.TextField()),
                ('delivery', models.TextField()),
                ('subject', models.TextField()),
                ('received', models.FloatField()),
                ('first', models.FloatField()),
                ('joined', models.IntegerField(db_default=0)),
                ('state', models.TextField()),
                ('started', models.FloatField(null=True)),
                ('job', models.TextField(null=True)),
                ('nonce', models.BinaryField(null=True)),
                ('ciphertext', models.BinaryField(null=True)),
            ],
            options={
                'db_table': 'event_deliveries',
                'indexes': [models.Index(fields=['received'], name='event_delivery_received')],
                'constraints': [models.CheckConstraint(condition=models.Q(models.Q(('ciphertext__isnull', False), ('nonce__isnull', False), ('state', 'waiting')), models.Q(('ciphertext__isnull', True), ('nonce__isnull', True), ('state__in', ('joined', 'filtered', 'started', 'over-limit', 'missed', 'dropped'))), _connector='OR'), name='event_delivery_states'), models.CheckConstraint(condition=models.Q(models.Q(('job__isnull', False), ('started__isnull', False), ('state', 'started')), models.Q(models.Q(('state', 'started'), _negated=True), ('job__isnull', True), ('started__isnull', True)), _connector='OR'), name='event_delivery_started'), models.UniqueConstraint(condition=models.Q(('state', 'waiting')), fields=('tenant', 'subscription'), name='event_delivery_waiting'), schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='event_delivery_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',))],
            },
        ),
        migrations.CreateModel(
            name='EventSubscription',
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
                ('session_digest', models.TextField()),
                ('permission_revision', models.BigIntegerField()),
                ('created', models.FloatField()),
                ('approved', models.FloatField()),
                ('authority', models.TextField()),
                ('authority_digest', models.TextField(null=True)),
            ],
            options={
                'db_table': 'event_subscriptions',
                'indexes': [models.Index(fields=['id'], name='event_subscription_id'), models.Index(fields=['tenant', 'subject', 'agent'], name='event_subscription_agent')],
                'constraints': [models.CheckConstraint(condition=models.Q(models.Q(('reason__isnull', True), ('state', 'active')), models.Q(('reason__isnull', False), ('state', 'paused')), _connector='OR'), name='event_subscription_states'), schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='event_subscription_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',))],
            },
        ),
    ]
