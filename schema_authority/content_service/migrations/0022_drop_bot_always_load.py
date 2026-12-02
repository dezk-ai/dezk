# An internal issue removed always-load, and the pilot release 2026.11.9.3 and later never read
# or write this column. control_plane/release_migration_class.py reviews the dropped values.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0021_bot_catalog_skills'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='botversion',
            name='always_load',
        ),
    ]
