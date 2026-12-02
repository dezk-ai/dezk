# An app may be paused by its owner.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0217_published_page_bot'),
    ]

    operations = [
        migrations.AlterField(
            model_name='inboundapp',
            name='state',
            field=models.CharField(choices=[('active', 'Active'), ('paused', 'Paused'), ('stopped', 'Stopped')], default='active', max_length=16),
        ),
    ]
