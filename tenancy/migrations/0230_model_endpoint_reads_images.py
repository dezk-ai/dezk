from django.db import migrations, models


class Migration(migrations.Migration):
    """ADR 0289: whether an OpenAI-compatible or llama-server model reads images."""

    dependencies = [("tenancy", "0229_model_endpoint_family")]

    operations = [
        migrations.AddField(
            model_name="modelendpoint",
            name="reads_images",
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
