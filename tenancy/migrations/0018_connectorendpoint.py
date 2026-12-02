import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0017_modelselection'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConnectorEndpoint',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('revision', models.PositiveBigIntegerField()),
                ('provider', models.CharField(choices=[('gitlab', 'GitLab')], max_length=32)),
                ('origin', models.CharField(max_length=253)),
                ('ca', models.CharField(choices=[('system', 'System trust store'), ('launcher', "The launcher's pinned CA bundle")], default='system', max_length=16)),
                ('addresses', models.JSONField(blank=True, default=list)),
                ('allow_private', models.BooleanField(default=False)),
                ('enabled', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='connector_endpoints', to='tenancy.membership')),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='connector_endpoints', to='tenancy.organization')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('organization', 'provider', 'revision'), name='one_connector_endpoint_revision_per_tenant_provider')],
            },
        ),
    ]
