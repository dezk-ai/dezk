# ADR 0260 slice 3: the delivery of a message and its one reply.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0018_agent_messages'),
    ]

    operations = [
        migrations.RemoveConstraint(model_name='agentmessage', name='agent_message_closed_state'),
        migrations.AddField('agentmessage', 'workspace', models.TextField(db_default='')),
        migrations.AddField('agentmessage', 'run', models.TextField(db_default='')),
        migrations.AddField('agentmessage', 'session_digest', models.TextField(db_default='')),
        migrations.AddField('agentmessage', 'permission_revision', models.BigIntegerField(db_default=0)),
        migrations.AddField('agentmessage', 'sender_name', models.TextField(db_default='')),
        migrations.AddField('agentmessage', 'target_name', models.TextField(db_default='')),
        migrations.AddField('agentmessage', 'authority_digest', models.TextField(null=True)),
        migrations.AddField('agentmessage', 'target_conversation', models.TextField(null=True)),
        migrations.AddField('agentmessage', 'target_turn', models.TextField(null=True)),
        migrations.AddField('agentmessage', 'reply_turn', models.TextField(null=True)),
        migrations.AddField('agentmessage', 'reply_nonce', models.BinaryField(null=True)),
        migrations.AddField('agentmessage', 'reply_ciphertext', models.BinaryField(null=True)),
        migrations.AddIndex('agentmessage', models.Index(fields=['state'], name='agent_message_state')),
        migrations.AddIndex('agentmessage', models.Index(fields=['target_turn'], name='agent_message_target_turn')),
        migrations.AddIndex('agentmessage', models.Index(fields=['reply_turn'], name='agent_message_reply_turn')),
        migrations.AddConstraint(
            model_name='agentmessage',
            constraint=models.CheckConstraint(
                condition=models.Q(('state__in', ('pending', 'running', 'answered', 'replying', 'done', 'failed',
                                                  'expired', 'canceled'))),
                name='agent_message_closed_states'),
        ),
    ]
