# ADR 0270 amendment: an agent can load matching catalog skills that it has not selected.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0020_delivery_turns'),
    ]

    operations = [
        migrations.AddField(
            model_name='botversion',
            name='catalog_skills',
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
