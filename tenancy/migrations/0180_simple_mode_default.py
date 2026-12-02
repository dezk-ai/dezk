"""The owner (2026-11-03): Simple mode is the default for new members.

Members who never chose a mode had Full by default. Each existing membership
without a preferences row gets one that keeps Full, so only members who join
after this migration start in Simple."""
from django.db import migrations, models


def keep_full_for_existing(apps, schema_editor):
    Membership = apps.get_model('tenancy', 'Membership')
    TextPreferences = apps.get_model('tenancy', 'TextPreferences')
    missing = Membership.objects.filter(text_preferences__isnull=True).values_list('pk', flat=True)
    TextPreferences.objects.bulk_create(
        [TextPreferences(membership_id=pk, interface_mode='full') for pk in missing], batch_size=500)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0179_vault_items'),
    ]

    operations = [
        migrations.RunPython(keep_full_for_existing, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='textpreferences',
            name='interface_mode',
            field=models.CharField(default='simple', max_length=8),
        ),
    ]
