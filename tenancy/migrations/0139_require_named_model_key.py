"""ADR 0199: every key version belongs to a named key."""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0138_name_existing_model_keys'),
    ]

    operations = [
        migrations.AlterField(
            model_name='modelproviderkey',
            name='named_key',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='versions', to='tenancy.modelkey'),
        ),
        migrations.AddConstraint(
            model_name='modelkey',
            constraint=models.UniqueConstraint(fields=('organization', 'name'), name='one_model_key_name_per_tenant'),
        ),
        migrations.AddConstraint(
            model_name='modelkey',
            constraint=models.UniqueConstraint(condition=models.Q(('default', True)), fields=('organization', 'provider'), name='one_default_model_key_per_tenant_provider'),
        ),
    ]
