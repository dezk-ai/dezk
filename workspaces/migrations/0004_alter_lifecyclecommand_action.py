from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("workspaces", "0003_alter_workspace_options_and_more")]

    operations = [
        migrations.AlterField(
            model_name="lifecyclecommand",
            name="action",
            field=models.CharField(
                choices=[
                    ("provision", "Provision"),
                    ("wake", "Wake"),
                    ("hibernate", "Hibernate"),
                    ("stop", "Stop"),
                    ("suspend", "Suspend"),
                    ("repair", "Repair system"),
                    ("reset", "Reset"),
                    ("delete", "Delete"),
                ],
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="lifecyclecommand",
            name="status",
            field=models.CharField(
                choices=[
                    ("recorded", "Recorded"),
                    ("applying", "Applying"),
                    ("applied", "Applied"),
                    ("failed", "Failed"),
                    ("unresolved", "Unresolved"),
                ],
                default="recorded",
                max_length=16,
            ),
        ),
    ]
