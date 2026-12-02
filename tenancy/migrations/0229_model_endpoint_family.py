from django.db import migrations, models


class Migration(migrations.Migration):
    """ADR 0289: the presentation a model with an unlisted name behaves like."""

    dependencies = [("tenancy", "0228_model_endpoint_prompt_cache")]

    operations = [
        migrations.AddField(
            model_name="modelendpoint",
            name="family",
            field=models.CharField(blank=True, default="", db_default="", max_length=32),
        ),
    ]
