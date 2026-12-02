"""No code installs a pilot measurement window or reads the admission counts (ADR 0063 amendment of
2026-11-21). control_plane/release_migration_class.py reviews the dropped rows."""
from importlib import import_module

from django.db import migrations
from schema_authority.operations import VendorSQL

# The reverse recreates the four guards exactly as migration 0002 created them, on the tables that 0005
# renamed, after DeleteModel's reverse has recreated the tables.
_GUARDS = import_module('schema_authority.controller_execution.migrations.0002_record_guards')
_CREATED = _GUARDS.Migration.operations[0].sql['postgresql']
_FIRST = 'CREATE FUNCTION controller_execution.preserve_pilot_measurement_windows()'
_RECREATE = _CREATED[_CREATED.index(_FIRST):_CREATED.index('CREATE FUNCTION controller_execution.preserve_policy_decisions()')]
_RECREATE = _RECREATE.replace('controller_execution.pilot_measurement_', 'controller_execution.measurement_')
_TABLES = ('windows', 'subjects', 'admissions', 'cancellations')
_DROP = ''.join(f'DROP TRIGGER preserve_records ON controller_execution.measurement_{table};\n'
                f'DROP FUNCTION controller_execution.preserve_pilot_measurement_{table}();\n' for table in _TABLES)


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0014_parallel_bots_guard')]
    operations = [
        VendorSQL(sql={'postgresql': _DROP}, reverse_sql={'postgresql': _RECREATE}),
        migrations.DeleteModel(name='MeasurementCancellations'),
        migrations.DeleteModel(name='MeasurementAdmissions'),
        migrations.DeleteModel(name='MeasurementSubjects'),
        migrations.DeleteModel(name='MeasurementWindows'),
    ]
