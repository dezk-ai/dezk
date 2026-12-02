"""The provider configuration of the connector delivery tests. The private real-UID exec proof of the delivery is a
test of an extension (docs/editions.md)."""

def provider_config(root, provider='mcp'):
    value = dict(provider=provider, socket=str(root/(provider+'.sock')), audit='/unused/audit',
        custody='/unused/custody', authority='/unused/authority', allowed_uid=100,
        quota=dict(database=str(root/(provider+'-quota.db')),limits={provider:100}),
        call_log=str(root/(provider+'-calls.db')), call_log_export_uid=101)
    if provider == 'mcp':
        value['endpoints']=dict(registry='/unused/registry',registry_uid=102,ca_choices=['system'],private_allowed=False)
    return value
