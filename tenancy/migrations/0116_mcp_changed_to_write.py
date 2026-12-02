"""Note the MCP tools that migration 0114 changed from read to write.

Migration 0114 marked each enabled tool that its server does not call
read-only as a write. For a server such as GitLab's, which marks no tool,
pure reads then needed an approval card. This migration records, on the
newest revision of each connector, the tools 0114 changed and that are
still enabled as writes, with the date 0114 ran. The Connectors page asks
the administrator to review them. The mark is a notice; it changes no class.

0114 ran over every stored revision. A revision stored before it ran holds
`write` on an unmarked tool only because 0114 put it there, since `write`
did not exist before. A later revision keeps a tool's mark while the tool
stays enabled as a write, and loses it when the tool became a read or was
turned off.
"""
from django.db import migrations, models


def mark_changed(apps, applied):
    """Mark the newest revision of every MCP connector, given when 0114 ran."""
    Connector = apps.get_model('tenancy', 'Connector')
    on = applied.date().isoformat()
    rows = Connector.objects.filter(kind='mcp').order_by('organization_id', 'label', 'revision').only(
        'id', 'organization_id', 'label', 'revision', 'created_at', 'operations', 'effects', 'tools')
    marks, key, newest = {}, None, None

    def store():
        if newest is not None and marks:
            Connector.objects.filter(pk=newest).update(changed_to_write=dict(marks))

    for row in rows.iterator():
        if (row.organization_id, row.label) != key:
            store()
            marks, key = {}, (row.organization_id, row.label)
        effects = row.effects if isinstance(row.effects, dict) else {}
        operations = set(row.operations or [])
        if row.created_at <= applied:
            marked = {tool.get('name') for tool in (row.tools or [])
                      if isinstance(tool, dict) and tool.get('read_only') is True}
            marks = {op: on for op, effect in effects.items()
                     if effect == 'write' and op not in marked and op in operations}
        else:
            marks = {op: date for op, date in marks.items() if effects.get(op) == 'write' and op in operations}
        newest = row.pk
    store()


def mark_from_record(apps, schema_editor):
    from django.db.migrations.recorder import MigrationRecorder
    applied = MigrationRecorder(schema_editor.connection).migration_qs.filter(
        app='tenancy', name='0114_mcp_unmarked_tools_write').values_list('applied', flat=True).first()
    if applied is not None:
        mark_changed(apps, applied)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0115_merge_plan_change_and_mcp_unmarked'),
    ]

    operations = [
        migrations.AddField(
            model_name='connector',
            name='changed_to_write',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(mark_from_record, migrations.RunPython.noop),
    ]
