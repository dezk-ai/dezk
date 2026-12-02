from django.db import migrations, models


class Migration(migrations.Migration):
    """ADR 0244: the Google admin audit connection, a new choice with no column change."""

    dependencies = [
        ('tenancy', '0186_organization_host_turn_bots'),
    ]

    operations = [
        migrations.AlterField(
            model_name='connectorgrant',
            name='provider',
            field=models.CharField(choices=[('google', 'Google Workspace'), ('gitlab', 'GitLab'),
                                            ('google-admin', 'Google Workspace admin audit')],
                                   default='google', max_length=32),
        ),
    ]
