"""ADR 0316 phase 1: the resume record of an interrupted turn, and the turn of a bot slot whose run is a later attempt."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0016_host_link_rights_moved')]
    operations = [
        migrations.AddField(model_name='turns', name='resume', field=models.TextField(null=True)),
        migrations.AddField(model_name='workspaces', name='turn', field=models.TextField(null=True)),
        migrations.AddField(model_name='coexistingbots', name='turn', field=models.TextField(null=True)),
        migrations.AddField(model_name='parallelbots', name='turn', field=models.TextField(null=True)),
    ]
