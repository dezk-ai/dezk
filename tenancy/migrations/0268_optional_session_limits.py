"""Allow disabling sign-in idle and maximum session limits."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [('tenancy', '0267_remove_billing_test_tables')]

    operations = [
        migrations.AlterField(
            model_name='sessionlimitpolicy',
            name='idle_seconds',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='sessionlimitpolicy',
            name='absolute_seconds',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
