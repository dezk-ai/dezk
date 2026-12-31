from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0039_goal_waiting_since'),
    ]

    operations = [
        migrations.AddField(
            model_name='schedule',
            name='run_now_at',
            field=models.FloatField(null=True),
        ),
    ]
