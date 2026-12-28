from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0038_goal_authority'),
    ]

    operations = [
        migrations.AddField(
            model_name='agentgoal',
            name='waiting_since',
            field=models.FloatField(null=True),
        ),
    ]
