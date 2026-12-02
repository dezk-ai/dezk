"""Owner, 2026-11-07: a new member gets a "Getting Started" agent once.

The page makes the agent when the member's preferences say it is due. Existing rows
are not due, and each existing membership without a preferences row gets one that is
not due, so only members who join after this migration get the agent."""
from django.db import migrations, models


def not_due_for_existing(apps, schema_editor):
    Membership = apps.get_model('tenancy', 'Membership')
    TextPreferences = apps.get_model('tenancy', 'TextPreferences')
    missing = Membership.objects.filter(text_preferences__isnull=True).values_list('pk', flat=True)
    TextPreferences.objects.bulk_create(
        [TextPreferences(membership_id=pk, getting_started_due=False) for pk in missing], batch_size=500)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0201_invitation_password_sign_in'),
    ]

    operations = [
        migrations.AddField(
            model_name='textpreferences',
            name='getting_started_due',
            field=models.BooleanField(db_default=False, default=True),
        ),
        migrations.RunPython(not_due_for_existing, migrations.RunPython.noop),
    ]
