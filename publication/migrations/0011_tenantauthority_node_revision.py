from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('publication', '0010_schedule_authority'),
    ]

    operations = [
        migrations.AddField(
            model_name='tenantauthority',
            name='node_revision',
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]
