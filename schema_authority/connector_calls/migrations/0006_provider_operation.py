from django.db import migrations, models
from schema_authority.operations import OrderedRenameField


class Migration(migrations.Migration):
    dependencies = [('connector_calls','0005_mcpwriteoperation')]
    operations = [
        migrations.RenameModel('MCPWriteOperation','ProviderOperation'),
        migrations.AlterModelTable('ProviderOperation','provider_operations'),
        OrderedRenameField('ProviderOperation','invocation','context'),
        migrations.AddField('ProviderOperation','kind',models.TextField(default='mcp'),preserve_default=False),
        migrations.AddField('ProviderOperation','review',models.TextField(null=True)),
    ]
