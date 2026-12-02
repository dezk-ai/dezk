"""ADR 0225: control-plane writes that a page shows send its topic key on runtime_change."""
from django.db import migrations

from tenancy.page_change_triggers_0167 import SOURCES, statements


class InstallPageChangeTriggers(migrations.RunSQL):
    """Run vendor-specific SQL against the migration state, not live models."""

    def __init__(self):
        super().__init__(sql=migrations.RunSQL.noop, reverse_sql=migrations.RunSQL.noop)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        for source in SOURCES:
            forward, _ = statements(source, to_state.apps.get_model(source.model), schema_editor.connection.vendor)
            for sql in forward:
                schema_editor.execute(sql)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        for source in reversed(SOURCES):
            _, reverse = statements(source, from_state.apps.get_model(source.model), schema_editor.connection.vendor)
            for sql in reverse:
                schema_editor.execute(sql)


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0166_setup_security_profile_marks'),
                    ('publication', '0024_authority_trigger_permissions')]
    operations = [InstallPageChangeTriggers()]
