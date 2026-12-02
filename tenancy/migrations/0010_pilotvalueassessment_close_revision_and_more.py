import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0009_alter_pilotvalueassessment_state_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='close_revision',
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='collection_failure',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='handling_gate_passed',
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='measurement_authority_revision',
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='measurement_definition',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='measurement_definition_sha256',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='measurement_issuer_incarnation',
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='pilotvalueassessment',
            name='technical_gate_passed',
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name='PilotValueMeasurementSource',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('service', models.CharField(choices=[('admission', 'Admission'), ('content', 'Content')], max_length=16)),
                ('consumer_id', models.UUIDField()),
                ('consumer_incarnation', models.UUIDField()),
                ('installation_acknowledgment', models.JSONField(blank=True, default=dict)),
                ('installed_at', models.DateTimeField(blank=True, null=True)),
                ('close_request', models.JSONField(blank=True, default=dict)),
                ('summary', models.JSONField(blank=True, default=dict)),
                ('summary_sha256', models.CharField(blank=True, max_length=64)),
                ('summarized_at', models.DateTimeField(blank=True, null=True)),
                ('last_failure', models.CharField(blank=True, max_length=64)),
                ('assessment', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='measurement_sources', to='tenancy.pilotvalueassessment')),
            ],
            options={
                'ordering': ('assessment_id', 'service'),
                'constraints': [models.UniqueConstraint(fields=('assessment', 'service'), name='one_pilot_value_measurement_source_per_service')],
            },
        ),
    ]
