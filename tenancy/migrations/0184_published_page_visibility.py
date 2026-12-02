from django.db import migrations, models

CHOICES = [('company', 'Company members'), ('public', 'Anyone with the link')]


class Migration(migrations.Migration):
    """A page published before the members-only amendment stays public; a new one is
    for company members by default. A row that the former release inserts during an upgrade
    takes the database default, so it stays public too."""

    dependencies = [
        ('tenancy', '0183_inbound_app_visibility'),
    ]

    operations = [
        migrations.AddField(
            model_name='publishedpage',
            name='visibility',
            field=models.CharField(choices=CHOICES, db_default='public', default='company', max_length=16),
        ),
    ]
