import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0016_measurement_query_sources'),
    ]

    operations = [
        migrations.CreateModel(
            name='ModelSelection',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('revision', models.PositiveBigIntegerField()),
                ('transport', models.CharField(choices=[('default', 'Runtime default (the launch flags)'), ('local', 'Local resident model (Ollama on this host)'), ('anthropic-direct', 'Anthropic direct (the registered API key)')], max_length=32)),
                ('local_model', models.CharField(blank=True, default='', max_length=128)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='model_selections', to='tenancy.membership')),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='model_selections', to='tenancy.organization')),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('organization', 'revision'), name='one_model_selection_revision_per_tenant')],
            },
        ),
    ]
