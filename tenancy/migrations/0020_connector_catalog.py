# ADR 0077: the connector catalog. The ADR 0075 `ConnectorEndpoint` rows
# become the catalog's `gitlab` entries (audience everyone, every GitLab
# operation enabled, per-user credential), revision for revision, and the
# Connectors tab's test rows follow them.
import django.db.models.deletion
import tenancy.models
import uuid
from django.db import migrations, models

GITLAB_OPERATIONS = ['gitlab.issues.search', 'gitlab.issue.read', 'gitlab.merge_requests.search',
                     'gitlab.merge_request.read', 'gitlab.file.read', 'gitlab.pipelines.list']


def endpoints_into_catalog(apps, schema_editor):
    ConnectorEndpoint = apps.get_model('tenancy', 'ConnectorEndpoint')
    Connector = apps.get_model('tenancy', 'Connector')
    ConnectorEndpointTest = apps.get_model('tenancy', 'ConnectorEndpointTest')
    for endpoint in ConnectorEndpoint.objects.order_by('created_at', 'revision'):
        record = Connector.objects.create(
            organization_id=endpoint.organization_id, revision=endpoint.revision, label=endpoint.provider,
            kind=endpoint.provider, origin=endpoint.origin, ca=endpoint.ca, addresses=list(endpoint.addresses),
            allow_private=endpoint.allow_private, operations=list(GITLAB_OPERATIONS), audience='everyone',
            credential_mode='per-user', enabled=endpoint.enabled, created_by_id=endpoint.created_by_id)
        Connector.objects.filter(pk=record.pk).update(created_at=endpoint.created_at)
        ConnectorEndpointTest.objects.filter(endpoint_id=endpoint.pk).update(connector_id=record.pk)


def catalog_into_endpoints(apps, schema_editor):
    ConnectorEndpoint = apps.get_model('tenancy', 'ConnectorEndpoint')
    Connector = apps.get_model('tenancy', 'Connector')
    ConnectorEndpointTest = apps.get_model('tenancy', 'ConnectorEndpointTest')
    for record in Connector.objects.filter(kind='gitlab').order_by('created_at', 'revision'):
        endpoint = ConnectorEndpoint.objects.create(
            organization_id=record.organization_id, revision=record.revision, provider=record.kind,
            origin=record.origin, ca=record.ca, addresses=list(record.addresses), allow_private=record.allow_private,
            enabled=record.enabled, created_by_id=record.created_by_id)
        ConnectorEndpoint.objects.filter(pk=endpoint.pk).update(created_at=record.created_at)
        ConnectorEndpointTest.objects.filter(connector_id=record.pk).update(endpoint_id=endpoint.pk)


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0019_model_endpoints'),
    ]

    operations = [
        migrations.CreateModel(
            name='Connector',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('revision', models.PositiveBigIntegerField()),
                ('label', models.CharField(max_length=32)),
                ('kind', models.CharField(choices=[('gitlab', 'GitLab'), ('mcp', 'Remote MCP server')], max_length=16)),
                ('origin', models.CharField(max_length=253)),
                ('ca', models.CharField(choices=[('system', 'System trust store'), ('launcher', "The launcher's pinned CA bundle")], default='system', max_length=16)),
                ('addresses', models.JSONField(blank=True, default=list)),
                ('allow_private', models.BooleanField(default=False)),
                ('operations', models.JSONField(blank=True, default=list)),
                ('audience', models.JSONField(default=tenancy.models.everyone_audience)),
                ('credential_mode', models.CharField(choices=[('per-user', "Each member's own credential"), ('team', 'A team credential in custody'), ('none', 'No credential')], default='per-user', max_length=16)),
                ('enabled', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='connectors', to='tenancy.membership')),
                ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='connectors', to='tenancy.organization')),
            ],
            options={
                'ordering': ('organization_id', 'label', '-revision'),
                'constraints': [models.UniqueConstraint(fields=('organization', 'label', 'revision'), name='one_connector_revision_per_tenant_label')],
            },
        ),
        migrations.AddField(
            model_name='connectorendpointtest',
            name='connector',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='tests', to='tenancy.connector'),
        ),
        migrations.RunPython(endpoints_into_catalog, catalog_into_endpoints),
        migrations.RemoveField(
            model_name='connectorendpointtest',
            name='endpoint',
        ),
        migrations.AlterField(
            model_name='connectorendpointtest',
            name='provider',
            field=models.CharField(max_length=32),
        ),
        migrations.DeleteModel(
            name='ConnectorEndpoint',
        ),
    ]
