from django.db import migrations

from publication.authority_triggers import statements
from publication.authority_triggers_0022 import SOURCES


class InstallNamedModelKeyTriggers(migrations.RunSQL):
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
    dependencies = [('publication', '0021_endpoint_trust_changes'), ('tenancy', '0139_require_named_model_key')]
    operations = [InstallNamedModelKeyTriggers()]
