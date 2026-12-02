# ADR 0260: messages between one member's agents.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0017_member_erase_grants'),
    ]

    operations = [
        migrations.CreateModel(
            name='AgentMessage',
            fields=[
                ('pk', models.CompositePrimaryKey('tenant', 'id', blank=True, editable=False,
                                                  primary_key=True, serialize=False)),
                ('tenant', models.TextField()),
                ('id', models.TextField()),
                ('subject', models.TextField()),
                ('sender_bot', models.TextField()),
                ('sender_version', models.TextField()),
                ('target_bot', models.TextField()),
                ('conversation', models.TextField()),
                ('message', models.TextField()),
                ('state', models.TextField()),
                ('created', models.FloatField()),
                ('nonce', models.BinaryField()),
                ('ciphertext', models.BinaryField()),
            ],
            options={'db_table': 'agent_messages'},
        ),
        migrations.AddIndex(
            model_name='agentmessage',
            index=models.Index(fields=['tenant', 'subject', 'created'], name='agent_message_member_day'),
        ),
        migrations.AddIndex(
            model_name='agentmessage',
            index=models.Index(fields=['tenant', 'message'], name='agent_message_turn'),
        ),
        migrations.AddConstraint(
            model_name='agentmessage',
            constraint=models.CheckConstraint(
                condition=models.Q(('state__in', ('pending', 'delivered', 'failed', 'expired', 'canceled'))),
                name='agent_message_closed_state'),
        ),
    ]
