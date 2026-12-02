from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0028_groupmodelpolicy")]

    operations = [
        migrations.AddField(
            model_name="hostnamepolicydocument",
            name="company_address_grants",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="hostnamepolicydocument",
            name="company_address_restrictions",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="hostnamepolicydocument",
            name="company_address_locks",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="hostnamepolicydocument",
            name="team_address_grants",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
