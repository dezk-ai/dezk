"""Reconcile the concurrent API and generation-result additions."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ('tenancy', '0170_model_endpoint_test_api'),
        ('tenancy', '0170_model_endpoint_test_generation'),
    ]
    operations = []
