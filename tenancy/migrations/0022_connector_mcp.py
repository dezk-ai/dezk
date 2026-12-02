# ADR 0077 step two: a remote MCP server as a connector kind. A revision
# keeps the discovered tools (untrusted metadata with fingerprints), the
# enabled operations' effect classes, the suspended operations and the
# endpoint path; the built-in GitLab adapter's rows gain empty defaults.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0021_model_endpoint_test_key_refused'),
    ]

    operations = [
        migrations.AddField(
            model_name='connector',
            name='path',
            field=models.CharField(blank=True, default='', max_length=253),
        ),
        migrations.AddField(
            model_name='connector',
            name='effects',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='connector',
            name='tools',
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name='connector',
            name='suspended',
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AlterField(
            model_name='connector',
            name='kind',
            field=models.CharField(choices=[('gitlab', 'GitLab (built-in adapter)'), ('mcp', 'MCP server')], max_length=16),
        ),
    ]
