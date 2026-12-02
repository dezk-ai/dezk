# ADR 0283: a deleted company keeps its row.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0212_install_operations_api'),
    ]

    operations = [
        migrations.AddField(
            model_name='organization',
            name='deleted_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
