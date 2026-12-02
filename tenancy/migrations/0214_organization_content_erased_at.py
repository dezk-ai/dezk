# ADR 0283 slice 2: when the content-service rows of a deleted company were deleted.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenancy', '0213_organization_deleted_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='organization',
            name='content_erased_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
