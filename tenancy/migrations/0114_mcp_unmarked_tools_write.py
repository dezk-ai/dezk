"""The amendment of ADR 0127 for an internal issue: an enabled MCP tool that its
server does not mark read-only is a write unless an administrator chose Read.

Before this change `read` was the only class an administrator could give a
tool, so a stored `read` on an unmarked tool was not a choice. Each stored
revision is changed once, here, so those tools ask for an approval of each
call. A tool the server marks read-only keeps `read`. This is the only
change to stored revisions; application code still never edits one.
"""
from django.db import migrations


def unmarked_tools_write(apps, schema_editor):
    Connector = apps.get_model('tenancy', 'Connector')
    for record in Connector.objects.filter(kind='mcp').only('id', 'tools', 'effects').iterator():
        effects = record.effects if isinstance(record.effects, dict) else {}
        marked = {tool.get('name') for tool in (record.tools or [])
                  if isinstance(tool, dict) and tool.get('read_only') is True}
        changed = {name: ('write' if effect == 'read' and name not in marked else effect)
                   for name, effect in effects.items()}
        if changed != effects:
            Connector.objects.filter(pk=record.pk).update(effects=changed)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0113_adminconnectordiscovery'),
    ]

    operations = [
        # Reversing would turn approved-write tools back into silent reads.
        migrations.RunPython(unmarked_tools_write, migrations.RunPython.noop),
    ]
