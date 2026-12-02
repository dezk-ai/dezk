from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0051_device_file_grant')]

    operations = [
        migrations.AddField(
            model_name='membership',
            name='appearance_theme',
            field=models.CharField(default='graphite', max_length=16),
        ),
        migrations.AddField(
            model_name='membership',
            name='appearance_layout',
            field=models.CharField(default='workspace', max_length=16),
        ),
    ]
