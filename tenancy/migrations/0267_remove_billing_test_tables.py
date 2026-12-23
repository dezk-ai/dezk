"""Remove four tables of a retired billing test. No code writes or reads them."""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [('tenancy', '0266_billing_invoice_replacement')]

    operations = [
        migrations.DeleteModel(name='BillingTestObservation'),
        migrations.DeleteModel(name='BillingTestReceipt'),
        migrations.DeleteModel(name='BillingTestExport'),
        migrations.DeleteModel(name='BillingTestCustomer'),
    ]
