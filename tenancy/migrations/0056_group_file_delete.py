from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0055_group_file_update')]

    operations = [migrations.AddField(
        model_name='groupdevicefilepolicy', name='delete_enabled',
        field=models.BooleanField(default=False))]
