"""Every membership holds its roles as MembershipRole rows.

Role reads use only the rows after this migration.
A membership with one scalar role and no rows gets one row for that role.
This includes suspended and deleted memberships, so history reads stay consistent.
The migration refuses an ambiguous state and never changes role_revision.
The scalar column stays until phase 3 removes it.
"""
from django.db import migrations

# Frozen here so the migration does not follow later runtime code.
ROLE_SET = 'role_set'
LEGACY_ROLES = frozenset({'member', 'hold_owner', 'security_admin', 'billing_admin', 'auditor', 'network_admin'})


def backfill_role_rows(apps, schema_editor):
    connection = schema_editor.connection
    if not connection.in_atomic_block:
        raise RuntimeError('The role row backfill requires an atomic migration.')
    alias = connection.alias
    Membership = apps.get_model('tenancy', 'Membership')
    MembershipRole = apps.get_model('tenancy', 'MembershipRole')
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout='1s'")
            cursor.execute('LOCK TABLE "tenancy_membership", "tenancy_membershiprole" IN SHARE ROW EXCLUSIVE MODE')
    assigned = {}
    for membership_id, role in MembershipRole.objects.using(alias).values_list('membership_id', 'role'):
        assigned.setdefault(membership_id, set()).add(role)
    mismatched, unknown, ambiguous, missing = 0, 0, 0, []
    for membership_id, role, revision in Membership.objects.using(alias).values_list('pk', 'role', 'role_revision'):
        rows = assigned.get(membership_id)
        if role == ROLE_SET:
            if revision == 0 and rows:
                ambiguous += 1
        elif role not in LEGACY_ROLES:
            unknown += 1
        elif rows is None:
            missing.append(MembershipRole(membership_id=membership_id, role=role))
        elif rows != {role}:
            mismatched += 1
    if mismatched or unknown or ambiguous:
        raise RuntimeError(
            f'Role rows cannot be made exact: {mismatched} scalar membership(s) with different role rows, '
            f'{unknown} scalar membership(s) with an unsupported role, and {ambiguous} role-set '
            'membership(s) at revision 0 with role rows. Review each one before this migration runs.')
    MembershipRole.objects.using(alias).bulk_create(missing, batch_size=500)


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ('tenancy', '0163_platform_skill_unverified_publication'),
    ]

    operations = [
        # The rows mirror the scalar column, which still exists, so a rollback keeps them.
        migrations.RunPython(backfill_role_rows, migrations.RunPython.noop),
    ]
