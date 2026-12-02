"""Each change trigger of a company setting names each column of its table again.

A change trigger compares only the columns that its table had when a migration installed it. Later migrations
added columns, for example the round limit and the skill list of a model endpoint and the effort of an agent's
model choice. A change of only such a column recorded no change and sent no notice, so it reached published
settings only at the publisher's next full read, and an open page did not show it.

This migration installs those publication triggers (publication 0017 and 0022) and page triggers (0167) again
from the current tables, with the hardening of publication 0024. It changes no row and no column.
The triggers are application guards, not a boundary.
"""
from django.db import migrations

from publication.authority_triggers import TriggerSource
from publication.authority_triggers_0027 import reinstall
from tenancy.page_change_triggers_0167 import PageSource, statements as page_statements, trigger_name

# Frozen here so the migration does not follow later runtime code. Each source names the attributes that its
# table gained after its trigger was installed; the reverse leaves them out again, as before.
_AUTHORITY = (
    (TriggerSource('membership', 'tenancy.Membership'), ('content_erased_at', 'conversation_key_retired_at')),
    (TriggerSource('model_endpoint', 'tenancy.ModelEndpoint'), (
        'prompt_cache', 'family', 'reads_images', 'round_limit', 'run_seconds', 'sampling', 'strict_tool_rules',
        'compact_at', 'cache_warmup', 'check_ending', 'correction_limit', 'skill_list')),
    (TriggerSource('bot_model_choice', 'tenancy.BotModelChoice'), ('effort',)),
    (TriggerSource('connector', 'tenancy.Connector'), ('vpn_review', 'sign_in', 'name_rules')),
    (TriggerSource('connector_grant', 'tenancy.ConnectorGrant'), ('external_tenant', 'signed_in')),
    (TriggerSource('model_key', 'tenancy.ModelKey'), ('deleted_at',)),
)
_COMPANY = 'SELECT {row}."organization_id"::text AS tenant'
_PAGE = (
    (PageSource('model_modelendpoint', 'tenancy.ModelEndpoint', ('model',), _COMPANY), (
        'effort', 'prompt_cache', 'family', 'reads_images', 'round_limit', 'run_seconds', 'sampling',
        'strict_tool_rules', 'compact_at', 'cache_warmup', 'check_ending', 'correction_limit', 'skill_list')),
    (PageSource('model_modelendpointtest', 'tenancy.ModelEndpointTest', ('model',), _COMPANY), (
        'thinking', 'efforts', 'api', 'generation')),
)


def reinstall_page(apps, schema_editor, source, without):
    if schema_editor.connection.vendor != 'postgresql':
        return
    model = apps.get_model(source.model)
    name, table = trigger_name(source), '"' + model._meta.db_table + '"'
    with schema_editor.connection.cursor() as cursor:
        # Only a database whose migration 0167 installed the trigger has one to replace.
        cursor.execute('SELECT count(*) FROM pg_trigger WHERE tgname = %s AND tgrelid = %s::regclass',
                       [name, model._meta.db_table])
        if not cursor.fetchone()[0]:
            return
    if without:
        source = PageSource(source.name, source.model, source.topics, source.targets, source.member, tuple(
            field.attname for field in model._meta.concrete_fields if field.attname not in without))
    schema_editor.execute(f'DROP TRIGGER IF EXISTS "{name}" ON {table};')
    schema_editor.execute(f'DROP FUNCTION IF EXISTS "{name}_fn"();')
    # The page statements end with the REVOKE of publication 0024.
    forward, _ = page_statements(source, model, schema_editor.connection.vendor)
    for sql in forward:
        schema_editor.execute(sql)


def install_current_triggers(apps, schema_editor):
    for source, _added in _AUTHORITY:
        reinstall(apps, schema_editor, source)
    for source, _added in _PAGE:
        reinstall_page(apps, schema_editor, source, ())


def install_earlier_triggers(apps, schema_editor):
    for source, added in _AUTHORITY:
        reinstall(apps, schema_editor, source, added)
    for source, added in _PAGE:
        reinstall_page(apps, schema_editor, source, added)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0248_organization_trigger_columns'),
    ]

    operations = [
        migrations.RunPython(install_current_triggers, install_earlier_triggers),
    ]
