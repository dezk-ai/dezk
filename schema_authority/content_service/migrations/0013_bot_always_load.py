# Skills a bot always loads, as Hermes skills.auto_load.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0012_generic_measurement_tables'),
    ]

    operations = [
        migrations.AddField(
            model_name='botversion',
            name='always_load',
            field=models.TextField(null=True),
        ),
    ]
