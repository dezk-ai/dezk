from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0226_inbound_app_owner_only'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='publishedpage',
            name='body',
        ),
        migrations.RemoveField(
            model_name='publishedpage',
            name='slides',
        ),
        migrations.AddField(
            model_name='publishedpage',
            name='pending_digest',
            field=models.CharField(blank=True, db_default='', default='', max_length=64),
        ),
        migrations.AddField(
            model_name='publishedpage',
            name='pending_size',
            field=models.PositiveBigIntegerField(db_default=0, default=0),
        ),
        migrations.AddField(
            model_name='publishedpage',
            name='previous_digest',
            field=models.CharField(blank=True, db_default='', default='', max_length=64),
        ),
        migrations.AddField(
            model_name='publishedpage',
            name='size',
            field=models.PositiveBigIntegerField(db_default=0, default=0),
        ),
        migrations.AddField(
            model_name='publishedpage',
            name='slides_digest',
            field=models.CharField(blank=True, db_default='', default='', max_length=64),
        ),
        migrations.AddField(
            model_name='publishedpage',
            name='slides_size',
            field=models.PositiveBigIntegerField(db_default=0, default=0),
        ),
    ]
