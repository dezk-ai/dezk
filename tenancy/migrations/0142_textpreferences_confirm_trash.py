from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0141_alter_connectorgrant_provider_revocation'),
    ]

    operations = [
        migrations.AddField(
            model_name='textpreferences',
            name='confirm_trash',
            field=models.BooleanField(default=True),
        ),
    ]
