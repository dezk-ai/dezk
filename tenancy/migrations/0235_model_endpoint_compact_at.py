from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0234_model_endpoint_skill_list'),
    ]

    operations = [
        migrations.AddField(
            model_name='modelendpoint',
            name='compact_at',
            field=models.PositiveSmallIntegerField(db_default=0, default=0),
        ),
    ]
