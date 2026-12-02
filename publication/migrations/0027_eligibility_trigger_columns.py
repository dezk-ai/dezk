"""The change trigger of an eligibility row names each column of the row again.

The trigger compares each column that the eligibility row had when publication 0017 installed it.
Publication 0026 added the app wake column, and a change of only that column recorded no change and did not
wake the publisher. The change then reached published settings only at the publisher's next full read.

This migration installs the trigger again from the current eligibility row, with the hardening of publication 0024.
It changes no row and no column. The trigger is an application guard, not a boundary.
"""
from django.db import migrations

from publication.authority_triggers import TriggerSource
from publication.authority_triggers_0027 import reinstall

# Frozen here so the migration does not follow later runtime code.
_MEMBER = 'SELECT "organization_id" AS tenant FROM "tenancy_membership" WHERE "id" = {row}."membership_id"'
_ELIGIBILITY = TriggerSource('eligibility', 'publication.DesktopEligibility', _MEMBER,
                             ('revision', 'validated_at', 'valid_until'))
# The attributes that the row gained after 0017; the reverse leaves them out again.
_ADDED = ('app_wake_id',)


def install_eligibility_trigger(apps, schema_editor):
    reinstall(apps, schema_editor, _ELIGIBILITY)


def install_earlier_trigger(apps, schema_editor):
    reinstall(apps, schema_editor, _ELIGIBILITY, _ADDED)


class Migration(migrations.Migration):

    dependencies = [
        ('publication', '0026_app_wake_authority'),
    ]

    operations = [
        migrations.RunPython(install_eligibility_trigger, install_earlier_trigger),
    ]
