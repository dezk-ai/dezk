import django.db.models.deletion
import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0027_openai_model_endpoints")]

    operations = [
        migrations.CreateModel(
            name="GroupModelPolicy",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("revision", models.PositiveBigIntegerField()),
                ("allowed_models", models.JSONField(blank=True, null=True)),
                ("default_model", models.CharField(blank=True, default="", max_length=256)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="group_model_policies", to="tenancy.membership")),
                ("organization", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="group_model_policies", to="tenancy.organization")),
                ("team", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="model_policies", to="tenancy.team")),
            ],
            options={"ordering": ("organization_id", "team_id", "revision")},
        ),
        migrations.AddConstraint(
            model_name="groupmodelpolicy",
            constraint=models.UniqueConstraint(fields=("organization", "revision"), name="one_group_model_policy_revision_per_org"),
        ),
    ]
