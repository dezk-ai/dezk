"""Remove foreign routine exposure without changing historical trigger SQL."""
from django.db import migrations

from publication.authority_triggers import SOURCES as SOURCES_0017, trigger_names
from publication.authority_triggers_0018 import SOURCES as SOURCES_0018
from publication.authority_triggers_0019 import SOURCES as SOURCES_0019
from publication.authority_triggers_0020 import SOURCES as SOURCES_0020
from publication.authority_triggers_0021 import SOURCES as SOURCES_0021
from publication.authority_triggers_0022 import SOURCES as SOURCES_0022
from publication.authority_triggers_0023 import SOURCES as SOURCES_0023


# These manifests are frozen migration inputs, not a live runtime registry.
FUNCTIONS = tuple(sorted({trigger_names(source, 'postgresql')[0] + '_fn'
    for sources in (SOURCES_0017, SOURCES_0018, SOURCES_0019, SOURCES_0020,
                    SOURCES_0021, SOURCES_0022, SOURCES_0023) for source in sources}))


def permissions(schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT p.proname,p.pronargs,p.prokind,p.prorettype='trigger'::regtype "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
            "WHERE n.nspname='public' AND p.proname=ANY(%s) ORDER BY p.proname,p.oid", [list(FUNCTIONS)])
        functions = cursor.fetchall()
    # Removed historical sources need not retain their function. A conflicting
    # overload or replacement is not permission to alter an arbitrary routine.
    if any((arguments, kind, trigger) != (0, 'f', True) for _name,arguments,kind,trigger in functions):
        raise ValueError('Authority trigger function identity conflicts.')
    quote = schema_editor.quote_name
    for name, _arguments, _kind, _trigger in functions:
        target = quote('public') + '.' + quote(name) + '()'
        schema_editor.execute('REVOKE EXECUTE ON FUNCTION ' + target + ' FROM PUBLIC')


def forwards(apps, schema_editor):
    permissions(schema_editor)


def backwards(apps, schema_editor):
    # Do not invent the previous ACL. An operator may have revoked it already.
    pass


class Migration(migrations.Migration):
    dependencies = [('publication', '0023_assistant_summary_changes'),
                    ('tenancy', '0156_retire_legacy_skill_tables')]
    operations = [migrations.RunPython(forwards, backwards)]
