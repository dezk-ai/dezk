"""An agent's own model effort beside its model pick."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('tenancy', '0210_published_artifact_follows')]

    operations = [
        migrations.AddField(
            model_name='botmodelchoice',
            name='effort',
            field=models.CharField(blank=True, db_default='', default='', max_length=8),
        ),
    ]
