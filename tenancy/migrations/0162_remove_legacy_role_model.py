"""Every company uses the product role mapping (ADR 0149 amendment, 2026-10-28).

The migration refuses while a company still uses the legacy mapping, because
version 0 grants other capabilities for the same role names. A company moves
to version 1 only through its own reviewed role switch, never here.
The cutover receipts go with the legacy mapping; the security audit keeps the
company.roles.cutover records.

The organization authority-change trigger names every concrete column, so it
is dropped before the column goes and installed again from the new model.
"""
from django.db import migrations
from django.db.migrations.recorder import MigrationRecorder

from publication.authority_triggers import TriggerSource, statements, trigger_names


def refuse_legacy_role_model(apps, schema_editor):
    connection = schema_editor.connection
    if not connection.in_atomic_block:
        raise RuntimeError('The role model removal requires an atomic migration.')
    Organization = apps.get_model('tenancy', 'Organization')
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout='1s'")
            cursor.execute('LOCK TABLE "tenancy_organization" IN SHARE ROW EXCLUSIVE MODE')
    legacy = Organization.objects.using(connection.alias).exclude(role_model_version=1).count()
    if legacy:
        raise RuntimeError(f'{legacy} company or companies still use the legacy role mapping. '
                           'Each must complete its reviewed role switch before this migration runs.')


def restore_product_mapping(apps, schema_editor):
    # Every company used the product mapping before this migration ran, so a
    # rollback restores version 1, never the legacy default of 0.
    apps.get_model('tenancy', 'Organization').objects.using(schema_editor.connection.alias).update(role_model_version=1)


# Frozen here so the migration does not follow later runtime code.
_ORGANIZATION = TriggerSource('organization', 'tenancy.Organization', 'SELECT {row}."id" AS tenant')


def _triggered(schema_editor):
    return ('publication', '0017_authority_change') in MigrationRecorder(schema_editor.connection).applied_migrations()


def drop_organization_trigger(apps, schema_editor):
    # SQLite refuses to drop a column that a trigger body names.
    if not _triggered(schema_editor):
        return
    vendor = schema_editor.connection.vendor
    table = '"' + apps.get_model(_ORGANIZATION.model)._meta.db_table + '"'
    for name in trigger_names(_ORGANIZATION, vendor):
        schema_editor.execute(f'DROP TRIGGER IF EXISTS "{name}" ON {table};')
        schema_editor.execute(f'DROP FUNCTION IF EXISTS "{name}_fn"();')


def install_organization_trigger(apps, schema_editor):
    if not _triggered(schema_editor):
        return
    vendor = schema_editor.connection.vendor
    forward, _ = statements(_ORGANIZATION, apps.get_model(_ORGANIZATION.model), vendor)
    for sql in forward:
        schema_editor.execute(sql)
    if vendor == 'postgresql':
        # Keep publication 0024's hardening: a recreated function gets PUBLIC EXECUTE by default.
        quote = schema_editor.quote_name
        for name in trigger_names(_ORGANIZATION, vendor):
            schema_editor.execute(f'REVOKE EXECUTE ON FUNCTION {quote("public")}.{quote(name + "_fn")}() FROM PUBLIC')


def replace_organization_trigger(apps, schema_editor):
    # Rolling back re-adds the column; SQLite rebuilds the table and drops its
    # triggers, so the trigger is installed again from the restored model.
    drop_organization_trigger(apps, schema_editor)
    install_organization_trigger(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0161_session_limit_policy'),
        ('publication', '0024_authority_trigger_permissions'),
    ]

    operations = [
        migrations.RunPython(refuse_legacy_role_model, restore_product_mapping),
        migrations.RunPython(drop_organization_trigger, replace_organization_trigger),
        migrations.RemoveField(
            model_name='organization',
            name='role_model_version',
        ),
        migrations.DeleteModel(
            name='CompanyRoleModelChange',
        ),
        migrations.RunPython(install_organization_trigger, migrations.RunPython.noop),
    ]
