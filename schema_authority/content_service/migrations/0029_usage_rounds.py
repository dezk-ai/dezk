# docs/editions.md decision 2c: the open usage ledger of Dezk Community Edition, one row for each priced model round.
# Only the open edition writes it; the commercial edition keeps usage in the model audit.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0028_drop_measurement_tables'),
    ]

    operations = [
        migrations.CreateModel(
            name='UsageRound',
            fields=[
                ('event', models.TextField(primary_key=True, serialize=False)),
                ('tenant', models.TextField()),
                ('subject', models.TextField()),
                ('payer', models.TextField(null=True)),
                ('run', models.TextField(null=True)),
                ('room_turn', models.TextField(null=True)),
                ('bot_version', models.TextField(null=True)),
                ('model', models.TextField()),
                ('kind', models.TextField()),
                ('key_source', models.TextField(null=True)),
                ('recorded_at', models.FloatField()),
                ('outcome', models.TextField()),
                ('reserved_micro_usd', models.BigIntegerField(null=True)),
                ('rates', models.TextField(null=True)),
                ('input_tokens', models.BigIntegerField(null=True)),
                ('output_tokens', models.BigIntegerField(null=True)),
                ('cache_read_tokens', models.BigIntegerField(null=True)),
                ('cache_write_tokens', models.BigIntegerField(null=True)),
                ('cost_micro_usd', models.BigIntegerField(null=True)),
            ],
            options={
                'db_table': 'usage_rounds',
                'indexes': [models.Index(fields=['tenant', 'recorded_at'], name='usage_round_period'), models.Index(fields=['recorded_at'], name='usage_round_expiry')],
                'constraints': [models.CheckConstraint(condition=models.Q(('kind__in', ('agent', 'reviewer', 'admin'))), name='usage_round_kind'), models.CheckConstraint(condition=models.Q(('reserved_micro_usd__gte', 0)), name='usage_round_reserved'), models.CheckConstraint(condition=models.Q(('cost_micro_usd__gte', 0)), name='usage_round_cost')],
            },
        ),
    ]
