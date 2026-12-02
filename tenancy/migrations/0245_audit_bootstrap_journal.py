from django.db import migrations, models


def open_on_a_fresh_database(apps, schema_editor):
    """Open the journal only on a database with no user, company or operator action."""
    alias = schema_editor.connection.alias
    if any(apps.get_model(*name).objects.using(alias).exists()
           for name in (('tenancy', 'User'), ('tenancy', 'Organization'), ('tenancy', 'OperatorAction'))):
        return
    apps.get_model('tenancy', 'AuditBootstrapJournal').objects.using(alias).create(id=1)


class Migration(migrations.Migration):
    """The security audit journal of a fresh install's first database preparation."""

    dependencies = [("tenancy", "0244_vaultitem_command_env")]

    operations = [
        migrations.CreateModel(
            name="AuditBootstrapJournal",
            fields=[
                ("id", models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False)),
                ("opened_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name="PendingAuditRecord",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("record", models.JSONField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.RunPython(open_on_a_fresh_database, migrations.RunPython.noop),
    ]
