# ADR 0243 section 5: the notes of a member's workspace move to the host.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('content_service', '0015_packed_turn_rows'),
    ]

    operations = [
        migrations.CreateModel(
            name='WorkspaceNote',
            fields=[
                ('pk', models.CompositePrimaryKey('tenant', 'subject', 'scope', 'bot', blank=True, editable=False,
                                                  primary_key=True, serialize=False)),
                ('tenant', models.TextField()),
                ('subject', models.TextField()),
                ('scope', models.TextField()),
                ('bot', models.TextField()),
                ('nonce', models.BinaryField()),
                ('ciphertext', models.BinaryField()),
                ('updated', models.FloatField()),
            ],
            options={'db_table': 'workspace_notes'},
        ),
        migrations.CreateModel(
            name='WorkspaceNoteImport',
            fields=[
                ('pk', models.CompositePrimaryKey('tenant', 'subject', blank=True, editable=False,
                                                  primary_key=True, serialize=False)),
                ('tenant', models.TextField()),
                ('subject', models.TextField()),
                ('imported', models.FloatField()),
            ],
            options={'db_table': 'workspace_note_imports'},
        ),
        migrations.AddConstraint(
            model_name='workspacenote',
            constraint=models.CheckConstraint(
                condition=models.Q(models.Q(('bot__gt', ''), ('scope', 'bot')),
                                   models.Q(('bot', ''), ('scope__in', ('shared', 'profile'))), _connector='OR'),
                name='workspace_note_closed_scope'),
        ),
    ]
