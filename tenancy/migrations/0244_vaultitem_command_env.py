from django.db import migrations, models


class Migration(migrations.Migration):
    """A Vault token's optional environment variable for the agent's own commands."""

    dependencies = [("tenancy", "0243_connector_name_rules")]

    operations = [
        migrations.AddField(
            model_name="vaultitem",
            name="command_env",
            field=models.CharField(blank=True, db_default="", default="", max_length=64),
        ),
    ]
