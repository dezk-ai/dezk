from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0233_model_endpoint_strict_tool_rules'),
    ]

    operations = [
        migrations.AddField(
            model_name='modelendpoint',
            name='skill_list',
            field=models.CharField(choices=[('described', 'Full list'), ('matches', 'Names plus matches')],
                                   db_default='described', default='described', max_length=16),
        ),
    ]
