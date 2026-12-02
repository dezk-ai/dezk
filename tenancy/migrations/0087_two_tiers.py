"""ADR 0147 (2026-10-10): Team and Business become Small Business.

Both granted the same features, so no organization gains or loses anything.
The entitlement keeps its revision history; this move is recorded by the
catalog revision, not as an operator's EntitlementChange.
"""
from django.db import migrations


def forward(apps, schema_editor):
    apps.get_model('tenancy', 'OrganizationEntitlement').objects.filter(
        tier__in=('team', 'business')).update(tier='small_business', catalog_revision=2)


def backward(apps, schema_editor):
    apps.get_model('tenancy', 'OrganizationEntitlement').objects.filter(
        tier='small_business').update(tier='team', catalog_revision=1)


class Migration(migrations.Migration):
    # Also joins the two 0085 branches: billing statements and ADR 0148 spend caps.
    dependencies = [('tenancy', '0085_billingstatement'), ('tenancy', '0086_multi_roles_and_owner')]
    operations = [migrations.RunPython(forward, backward)]
