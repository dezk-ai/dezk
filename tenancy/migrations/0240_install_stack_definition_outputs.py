# ADR 0291 decision 6: the install definition outputs that the support role path needs.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0239_member_conversation_key_retired'),
    ]

    operations = [
        migrations.AddField(
            model_name='installstack',
            name='host_instance',
            field=models.CharField(blank=True, db_default='', default='', max_length=19),
        ),
        migrations.AddField(
            model_name='installstack',
            name='release_bucket',
            field=models.CharField(blank=True, db_default='', default='', max_length=63),
        ),
        migrations.AddField(
            model_name='installstack',
            name='upgrade_document',
            field=models.CharField(blank=True, db_default='', default='', max_length=128),
        ),
    ]
