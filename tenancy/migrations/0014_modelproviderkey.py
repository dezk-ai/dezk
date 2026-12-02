import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0013_hostnamepolicydocument'),
    ]

    operations = [
        migrations.CreateModel(
            name='ModelProviderKey',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('provider', models.CharField(choices=[('anthropic', 'Anthropic')], default='anthropic', max_length=32)),
                ('handle', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('provider_workspace', models.CharField(max_length=256)),
                ('key_id', models.CharField(max_length=256)),
                ('key_version', models.PositiveBigIntegerField(default=1)),
                ('state', models.CharField(choices=[('active', 'Active'), ('retiring', 'Retiring (custody retire not yet confirmed)'), ('retired', 'Retired')], default='active', max_length=16)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('retired_at', models.DateTimeField(blank=True, null=True)),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='tenancy.organization')),
                ('registered_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='registered_model_keys', to='tenancy.membership')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('organization', 'provider', 'key_version'), name='one_model_key_version_per_tenant_provider')],
            },
        ),
    ]
