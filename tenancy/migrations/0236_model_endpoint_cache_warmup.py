from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0235_model_endpoint_compact_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='modelendpoint',
            name='cache_warmup',
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
