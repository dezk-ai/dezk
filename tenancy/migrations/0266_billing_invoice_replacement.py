"""A billing cycle can have more than one invoice: a void invoice, and the invoice that replaces it."""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [('tenancy', '0265_default_dark_theme_and_system_font')]

    operations = [
        migrations.AddField(
            model_name='billinginvoice',
            name='replacement',
            field=models.PositiveSmallIntegerField(db_default=0, default=0),
        ),
        migrations.AddConstraint(
            model_name='billinginvoice',
            constraint=models.UniqueConstraint(fields=('cycle', 'replacement'), name='one_billing_invoice_per_replacement'),
        ),
        migrations.AlterField(
            model_name='billinginvoice',
            name='cycle',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='invoices', to='tenancy.billingcycle'),
        ),
    ]
