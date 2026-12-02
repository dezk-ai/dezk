from django.db import migrations


def copy_group_shares(apps, schema_editor):
    """An app shared with one group by migration 0204 and with no share row gets that
    group as a share row at the app's access, before the column goes."""
    InboundApp = apps.get_model('tenancy', 'InboundApp')
    InboundAppShare = apps.get_model('tenancy', 'InboundAppShare')
    rows = InboundApp.objects.filter(team__isnull=False, shares__isnull=True).values_list('pk', 'team_id', 'access')
    InboundAppShare.objects.bulk_create([InboundAppShare(app_id=app, team_id=team, access=access)
                                         for app, team, access in rows])


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0205_inboundapp_shares'),
    ]

    operations = [
        migrations.RunPython(copy_group_shares, migrations.RunPython.noop),
        migrations.RemoveField(model_name='inboundapp', name='team'),
    ]
