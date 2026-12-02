"""Usage tracking and spend caps are commercial (docs/editions.md decision 2c, changed 2026-11-22).
No code writes or reads the open usage ledger, so 0029's usage_rounds table goes.
control_plane/release_migration_class.py reviews the dropped rows."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('content_service', '0029_usage_rounds')]
    operations = [
        migrations.DeleteModel(name='UsageRound'),
    ]
