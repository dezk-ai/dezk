"""The install operations API port and its pinned server certificate digest (ADR 0234 amendment of 2026-11-11)."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0211_bot_model_choice_effort'),
    ]

    operations = [
        migrations.AddField(
            model_name='installstack',
            name='api_cert_sha256',
            field=models.CharField(blank=True, db_default='', default='', max_length=64),
        ),
        migrations.AddField(
            model_name='installstack',
            name='api_port',
            field=models.PositiveIntegerField(db_default=8744, default=8744),
        ),
    ]
