"""ADR 0199: named company model keys; existing key versions are named in 0138."""
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0136_model_endpoint_display_and_removal'),
    ]

    operations = [
        migrations.CreateModel(
            name='ModelKey',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('provider', models.CharField(choices=[('anthropic', 'Anthropic'), ('openai', 'OpenAI-compatible'), ('openai-api', 'OpenAI API')], max_length=32)),
                ('name', models.CharField(max_length=64)),
                ('default', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='created_model_keys', to='tenancy.membership')),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='model_keys', to='tenancy.organization')),
            ],
        ),
        migrations.AddField(
            model_name='modelproviderkey',
            name='named_key',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='versions', to='tenancy.modelkey'),
        ),
    ]
