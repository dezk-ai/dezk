from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0238_model_endpoint_check_ending'),
    ]

    operations = [
        migrations.AddField(
            model_name='membership',
            name='conversation_key_retired_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
