"""Use the cohort name without replacing retained invitations."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0158_merge_20261027_1416')]
    operations = [migrations.RenameModel('PilotInvitation', 'CohortInvitation')]
