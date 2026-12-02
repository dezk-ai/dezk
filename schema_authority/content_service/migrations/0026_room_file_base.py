# ADR 0292: a staged room file records the folder version that its writer started from,
# so a file that another turn changed in the meantime is not published over it. NULL keeps the old rule.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0025_drop_delivery_decisions'),
    ]

    operations = [
        migrations.AddField(
            model_name='roomfile',
            name='base',
            field=models.TextField(null=True),
        ),
    ]
