"""Rename measurement models and tables in the same controller domain."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0004_repair_audit_guards')]
    operations = [
        migrations.RenameModel('PilotMeasurementWindows', 'MeasurementWindows'),
        migrations.AlterModelTable('measurementwindows', 'measurement_windows'),
        migrations.RenameModel('PilotMeasurementSubjects', 'MeasurementSubjects'),
        migrations.AlterModelTable('measurementsubjects', 'measurement_subjects'),
        migrations.RenameModel('PilotMeasurementAdmissions', 'MeasurementAdmissions'),
        migrations.AlterModelTable('measurementadmissions', 'measurement_admissions'),
        migrations.RenameModel('PilotMeasurementCancellations', 'MeasurementCancellations'),
        migrations.AlterModelTable('measurementcancellations', 'measurement_cancellations'),
    ]
