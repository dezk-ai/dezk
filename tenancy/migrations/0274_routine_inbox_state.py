"""Add RoutineInboxState model for member-scoped routine inbox read and archive state."""
import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenancy", "0271_saved_library"),
        ("tenancy", "0271_speech_setting_dictation_engine"),
    ]

    operations = [
        migrations.CreateModel(
            name="RoutineInboxState",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("schedule_id", models.UUIDField()),
                ("message_id", models.UUIDField()),
                ("read_at", models.DateTimeField(blank=True, null=True)),
                ("archived_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "membership",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="routine_inbox_states",
                        to="tenancy.membership",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="routine_inbox_states",
                        to="tenancy.organization",
                    ),
                ),
            ],
            options={
                "ordering": ["-updated_at"],
            },
        ),
        migrations.AddIndex(
            model_name="routineinboxstate",
            index=models.Index(
                fields=["organization", "membership", "schedule_id"],
                name="routine_inbox_org_mem_sch_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="routineinboxstate",
            constraint=models.UniqueConstraint(
                fields=("membership", "message_id"),
                name="uniq_routine_inbox_member_msg",
            ),
        ),
    ]
