# No table changes. A release applies a schema's runtime grants only when the
# schema has a pending migration, and this one carries the grants of member erase.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0016_workspace_notes'),
    ]

    operations = []
