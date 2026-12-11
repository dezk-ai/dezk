"""CASA 1.1.2 (owner decision 2026-12-11): cap the codes that were issued before the 48-hour rule.

Each open company invitation and each unused operator sign-up code that expires later than 48 hours after this
migration now expires 48 hours after it.
A code that already expires sooner, an accepted invitation and a used code keep their values.
Each table changes in one update in the database, not in a loop over its rows.
The reverse does nothing: a longer life is not given back.

This migration does not change a membership row, which an upgrade keeps unchanged as company configuration.
An edition that stores a setup expiry on the membership caps it when the account is next read.
"""
from datetime import timedelta

from django.db import migrations
from django.utils import timezone

LIFETIME = timedelta(hours=48)  # Frozen here so the migration does not follow later runtime code.


def cap_open_codes(apps, schema_editor, now=None):
    cap = (now or timezone.now()) + LIFETIME
    alias = schema_editor.connection.alias
    apps.get_model('tenancy', 'CohortInvitation').objects.using(alias).filter(
        accepted_at__isnull=True, expires_at__gt=cap).update(expires_at=cap)
    apps.get_model('tenancy', 'SignUpCode').objects.using(alias).filter(
        used_at__isnull=True, expires_at__gt=cap).update(expires_at=cap)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0255_recovery_code_created_at'),
    ]

    operations = [
        migrations.RunPython(cap_open_codes, migrations.RunPython.noop),
    ]
