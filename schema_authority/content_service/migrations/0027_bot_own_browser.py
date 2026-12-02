# ADR 0300 amendment, rule A4: an agent's owner can give the agent its own browser session.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0026_room_file_base'),
    ]

    operations = [
        migrations.AddField(
            model_name='bot',
            name='own_browser',
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
