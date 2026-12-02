"""docs/editions.md decision 2g: the open per-turn usage record, one row for each model call of a turn.
An additive CreateModel: no existing row changes. Only the open edition writes the table."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0030_drop_usage_rounds'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConversationTurnUsage',
            fields=[
                ('pk', models.CompositePrimaryKey('tenant', 'event', blank=True, editable=False, primary_key=True, serialize=False)),
                ('event', models.TextField()),
                ('subject', models.TextField()),
                ('conversation', models.TextField()),
                ('message', models.TextField()),
                ('run', models.TextField()),
                ('model', models.TextField()),
                ('recorded_at', models.FloatField()),
                ('input_tokens', models.BigIntegerField()),
                ('output_tokens', models.BigIntegerField()),
                ('cache_read_tokens', models.BigIntegerField(null=True)),
                ('cache_write_tokens', models.BigIntegerField(null=True)),
                ('cost_micro_usd', models.BigIntegerField(null=True)),
                ('tenant', models.ForeignKey(db_column='tenant', db_index=False, on_delete=django.db.models.deletion.DO_NOTHING, to='content_service.conversationnamespace')),
            ],
            options={
                'db_table': 'turn_usage',
                'indexes': [models.Index(fields=['tenant', 'subject', 'run'], name='content_turn_usage_run'), models.Index(fields=['tenant', 'subject', 'conversation', 'message'], name='content_turn_usage_turn')],
                'constraints': [models.CheckConstraint(condition=models.Q(('input_tokens__gte', 0), ('output_tokens__gte', 0)), name='content_turn_usage_tokens'), models.CheckConstraint(condition=models.Q(models.Q(('cache_read_tokens__isnull', True), ('cache_write_tokens__isnull', True)), models.Q(('cache_read_tokens__gte', 0), ('cache_write_tokens__gte', 0)), _connector='OR'), name='content_turn_usage_cache'), models.CheckConstraint(condition=models.Q(('cost_micro_usd__gte', 0)), name='content_turn_usage_cost')],
            },
        ),
    ]
