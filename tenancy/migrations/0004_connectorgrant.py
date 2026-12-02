import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0003_companystatement'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConnectorGrant',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('provider', models.CharField(choices=[('google', 'Google Workspace')], default='google', max_length=32)),
                ('handle', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('grant_version', models.PositiveBigIntegerField(default=1)),
                ('scopes', models.JSONField(default=list)),
                ('account', models.CharField(blank=True, max_length=320)),
                ('status', models.CharField(choices=[('active', 'Active'), ('revoked', 'Revoked')], default='active', max_length=16)),
                ('provider_revocation', models.CharField(blank=True, choices=[('', 'Not requested'), ('confirmed', 'Confirmed by the provider'), ('failed', 'Provider revocation failed'), ('unsupported', 'Provider did not recognise the grant')], default='', max_length=16)),
                ('granted_at', models.DateTimeField(auto_now_add=True)),
                ('revoked_at', models.DateTimeField(blank=True, null=True)),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='tenancy.organization')),
                ('subject', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='tenancy.membership')),
            ],
            options={
                'ordering': ('subject_id', 'provider', '-granted_at'),
            },
        ),
    ]
