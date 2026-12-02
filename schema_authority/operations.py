"""Explicit backend-specific migrations behind the common model history."""
from django.db import migrations


def _bound_sql(schema_editor, sqls):
    if schema_editor.connection.vendor != 'postgresql':
        return sqls
    from .instances import migration_sql
    if isinstance(sqls, (list, tuple)):
        bound = []
        for item in sqls:
            if isinstance(item, (list, tuple)):
                text, params = item
                bound.append((migration_sql(text), params))
            else:
                bound.append(migration_sql(item))
        return bound
    return migration_sql(sqls)


class PostgreSQLSQL(migrations.RunSQL):
    def _run_sql(self, schema_editor, sqls):
        super()._run_sql(schema_editor, _bound_sql(schema_editor, sqls))

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == 'postgresql':
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == 'postgresql':
            super().database_backwards(app_label, schema_editor, from_state, to_state)


class VendorSQL(migrations.RunSQL):
    """One migration operation with an explicit PostgreSQL implementation."""
    def _run_sql(self, schema_editor, sqls):
        if not isinstance(sqls, dict) or schema_editor.connection.vendor not in sqls:
            raise ValueError('The service migration requires an explicit supported vendor.')
        super()._run_sql(schema_editor, _bound_sql(schema_editor, sqls[schema_editor.connection.vendor]))


class OrderedRenameField(migrations.RenameField):
    """Keep declared column order when a backend renames the column in place."""
    def state_forwards(self, app_label, state):
        key = (app_label, self.model_name_lower)
        order = list(state.models[key].fields)
        super().state_forwards(app_label, state)
        model = state.models[key]
        model.fields = {self.new_name if name == self.old_name else name:
                        model.fields[self.new_name if name == self.old_name else name] for name in order}
        state.reload_model(app_label, self.model_name_lower, delay=True)
