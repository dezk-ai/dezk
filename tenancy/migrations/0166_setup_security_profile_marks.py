"""Remove wrong completed marks of the security profile setup step.

Before this fix the step counted any company security settings revision as a profile.
The setup list then kept a completed mark for companies that never applied a profile.
This removes that mark when the company has no applied profile and no legacy regulated overlay row.
It does not touch other steps or other actions.
A rollback does nothing; the next setup read records a mark again only where it is due.
"""
from django.db import migrations


def remove_wrong_marks(apps, schema_editor):
    Event = apps.get_model('tenancy', 'SetupStepEvent')
    Application = apps.get_model('tenancy', 'SecurityProfileApplication')
    Revision = apps.get_model('tenancy', 'RegulatedProfileRevision')
    profiled = set(Application.objects.values_list('organization_id', flat=True))
    profiled |= set(Revision.objects.filter(controls__isnull=True).values_list('organization_id', flat=True))
    Event.objects.filter(step='security_profile', action='completed').exclude(organization_id__in=profiled).delete()


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0165_remove_membership_scalar_role')]
    operations = [migrations.RunPython(remove_wrong_marks, migrations.RunPython.noop)]
