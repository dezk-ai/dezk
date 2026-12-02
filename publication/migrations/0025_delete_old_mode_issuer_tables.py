"""Delete the issuer tables of the old non-node authority mode (ADR 0210).

The owner retired the old mode on 2026-10-31 and decided to drop these
tables and their rows. No row is imported or kept. Node authority never reads
them.

This migration is not additive. A dev release that holds it needs the reviewed
non-additive path: scripts/demo_migrate_release.py with --allow-non-additive.
A pilot release needs the full upgrade gate. The three tables are in
REVIEWED_ROW_DISPOSALS, so the pilot review accepts their dropped rows.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('publication', '0024_authority_trigger_permissions'),
    ]

    operations = [
        migrations.DeleteModel(
            name='DesktopConsumerRetirement',
        ),
        migrations.DeleteModel(
            name='DesktopConsumerProof',
        ),
        migrations.DeleteModel(
            name='AuthorityConsumer',
        ),
    ]
