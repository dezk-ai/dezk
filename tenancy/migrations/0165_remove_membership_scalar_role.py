"""Remove the scalar Membership.role column.

MembershipRole rows are the only role form since 0164.
The migration refuses while a membership has a real scalar role and no role row, so no role is lost.
It does not change a role row or role_revision.

The membership authority-change trigger names every concrete column, so it
is dropped before the column goes and installed again from the new model.

A rollback adds the column again.
It sets the scalar to the single role row when that role was a scalar role, and to 'role_set' otherwise.
The role rows stay as they are, so a rolled-back deployment reads the same roles.
"""
from django.db import migrations, models
from django.db.migrations.recorder import MigrationRecorder

from publication.authority_triggers import TriggerSource, statements, trigger_names

# Frozen here so the migration does not follow later runtime code.
ROLE_SET = 'role_set'
LEGACY_ROLES = frozenset({'member', 'hold_owner', 'security_admin', 'billing_admin', 'auditor', 'network_admin'})
_MEMBERSHIP = TriggerSource('membership', 'tenancy.Membership')


def _lock(connection):
    if not connection.in_atomic_block:
        raise RuntimeError('The scalar role removal requires an atomic migration.')
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout='1s'")
            cursor.execute('LOCK TABLE "tenancy_membership", "tenancy_membershiprole" IN SHARE ROW EXCLUSIVE MODE')


def refuse_scalar_only_roles(apps, schema_editor):
    connection = schema_editor.connection
    _lock(connection)
    Membership = apps.get_model('tenancy', 'Membership')
    MembershipRole = apps.get_model('tenancy', 'MembershipRole')
    alias = connection.alias
    held = MembershipRole.objects.using(alias).filter(membership_id=models.OuterRef('pk'))
    missing = (Membership.objects.using(alias).filter(role__in=sorted(LEGACY_ROLES))
               .exclude(models.Exists(held)).count())
    if missing:
        raise RuntimeError(f'{missing} membership(s) have a scalar role and no role row. '
                           'Run tenancy 0164 or review each one before this migration runs.')


def restore_scalar_roles(apps, schema_editor):
    connection = schema_editor.connection
    _lock(connection)
    Membership = apps.get_model('tenancy', 'Membership')
    MembershipRole = apps.get_model('tenancy', 'MembershipRole')
    alias = connection.alias
    assigned = {}
    for membership_id, role in MembershipRole.objects.using(alias).values_list('membership_id', 'role'):
        assigned.setdefault(membership_id, []).append(role)
    single = {}
    for membership_id, roles in assigned.items():
        if len(roles) == 1 and roles[0] in LEGACY_ROLES:
            single.setdefault(roles[0], []).append(membership_id)
    Membership.objects.using(alias).update(role=ROLE_SET)
    for role, identifiers in single.items():
        for start in range(0, len(identifiers), 500):
            Membership.objects.using(alias).filter(pk__in=identifiers[start:start + 500]).update(role=role)


def _triggered(schema_editor):
    return ('publication', '0017_authority_change') in MigrationRecorder(schema_editor.connection).applied_migrations()


def drop_membership_trigger(apps, schema_editor):
    # SQLite refuses to drop a column that a trigger body names.
    if not _triggered(schema_editor):
        return
    vendor = schema_editor.connection.vendor
    table = '"' + apps.get_model(_MEMBERSHIP.model)._meta.db_table + '"'
    for name in trigger_names(_MEMBERSHIP, vendor):
        schema_editor.execute(f'DROP TRIGGER IF EXISTS "{name}" ON {table};')
        schema_editor.execute(f'DROP FUNCTION IF EXISTS "{name}_fn"();')


def install_membership_trigger(apps, schema_editor):
    if not _triggered(schema_editor):
        return
    vendor = schema_editor.connection.vendor
    forward, _ = statements(_MEMBERSHIP, apps.get_model(_MEMBERSHIP.model), vendor)
    for sql in forward:
        schema_editor.execute(sql)
    if vendor == 'postgresql':
        # Keep publication 0024's hardening: a recreated function gets PUBLIC EXECUTE by default.
        quote = schema_editor.quote_name
        for name in trigger_names(_MEMBERSHIP, vendor):
            schema_editor.execute(f'REVOKE EXECUTE ON FUNCTION {quote("public")}.{quote(name + "_fn")}() FROM PUBLIC')


def replace_membership_trigger(apps, schema_editor):
    # Rolling back re-adds the column; SQLite rebuilds the table and drops its
    # triggers, so the trigger is installed again from the restored model.
    drop_membership_trigger(apps, schema_editor)
    install_membership_trigger(apps, schema_editor)


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ('tenancy', '0164_membership_role_rows'),
        ('publication', '0024_authority_trigger_permissions'),
    ]

    operations = [
        migrations.RunPython(refuse_scalar_only_roles, restore_scalar_roles),
        migrations.RunPython(drop_membership_trigger, replace_membership_trigger),
        migrations.RemoveField(
            model_name='membership',
            name='role',
        ),
        migrations.AlterField(
            model_name='membershiprole',
            name='role',
            field=models.CharField(choices=[('member', 'Member'), ('hold_owner', 'Incident hold owner'), ('security_admin', 'Security administrator'), ('company_admin', 'Company administrator'), ('billing_admin', 'Billing administrator'), ('auditor', 'Auditor'), ('network_admin', 'Network administrator'), ('company_owner', 'Company owner'), ('activity_viewer', 'Activity viewer')], max_length=32),
        ),
        migrations.RunPython(install_membership_trigger, migrations.RunPython.noop),
    ]
