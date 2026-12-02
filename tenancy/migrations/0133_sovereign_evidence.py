from django.db import migrations, models


class Migration(migrations.Migration):
    """ADR 0194: Sovereign declaration evidence. A nullable column without a
    default, so SQLite adds it in place and keeps the ADR 0162 triggers."""

    dependencies = [
        ('tenancy', '0132_pin_trust'),
    ]

    operations = [
        migrations.AddField(
            model_name='modelendpointtrust',
            name='evidence',
            field=models.JSONField(blank=True, null=True),
        ),
    ]
