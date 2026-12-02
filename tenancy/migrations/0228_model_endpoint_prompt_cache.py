from django.db import migrations, models


class Migration(migrations.Migration):
    """ADR 0289: prompt caching becomes a setting of each model, on by default."""

    dependencies = [("tenancy", "0227_published_file_store")]

    operations = [
        migrations.AddField(
            model_name="modelendpoint",
            name="prompt_cache",
            field=models.BooleanField(default=True, db_default=True),
        ),
    ]
