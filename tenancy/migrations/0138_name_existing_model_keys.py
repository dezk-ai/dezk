"""ADR 0199: each existing provider key sequence becomes that provider's default
named key. Version rows, handles, custody bindings and endpoint bindings are unchanged."""
from django.db import migrations

LABELS = {'anthropic': 'Anthropic', 'openai': 'OpenAI-compatible', 'openai-api': 'OpenAI API'}


def name_existing_keys(apps, schema_editor):
    ModelProviderKey = apps.get_model('tenancy', 'ModelProviderKey')
    ModelKey = apps.get_model('tenancy', 'ModelKey')
    pairs = ModelProviderKey.objects.order_by().values_list('organization_id', 'provider').distinct()
    for organization_id, provider in pairs:
        named = ModelKey.objects.create(organization_id=organization_id, provider=provider,
                                        name=LABELS[provider], default=True)
        ModelProviderKey.objects.filter(organization_id=organization_id, provider=provider).update(named_key=named)


def unname_keys(apps, schema_editor):
    apps.get_model('tenancy', 'ModelProviderKey').objects.update(named_key=None)
    apps.get_model('tenancy', 'ModelKey').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0137_named_model_keys'),
    ]

    operations = [
        migrations.RunPython(name_existing_keys, unname_keys),
    ]
