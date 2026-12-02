from django.db import migrations

from publication.authority_triggers import statements
from publication.authority_triggers_0021 import SOURCES


class InstallEndpointTrustTriggers(migrations.RunSQL):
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
    dependencies = [('publication', '0020_google_permission_changes'), ('tenancy', '0131_endpoint_trust')]
    operations = [InstallEndpointTrustTriggers()]
