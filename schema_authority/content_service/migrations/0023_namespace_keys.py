# An internal issue, ADR 0276 amendment "namespace foreign keys": the last four tables that the conversation
# records use get a key to conversation_namespaces, so the records check the namespace once.

import schema_authority.constraints
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0022_drop_bot_always_load'),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='agentmessage',
            constraint=schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='agent_message_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ),
        migrations.AddConstraint(
            model_name='deliveryturnentry',
            constraint=schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='delivery_turn_entry_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ),
        migrations.AddConstraint(
            model_name='workspacenote',
            constraint=schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='workspace_note_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ),
        migrations.AddConstraint(
            model_name='workspacenoteimport',
            constraint=schema_authority.constraints.CompositeForeignKey(fields=('tenant',), name='workspace_note_import_namespace', to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ),
    ]
