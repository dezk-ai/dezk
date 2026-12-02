"""No code installs a pilot measurement window or reads the completion and feedback counts (ADR 0063
amendment of 2026-11-21). control_plane/release_migration_class.py reviews the dropped rows."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('content_service', '0027_bot_own_browser')]
    operations = [
        migrations.DeleteModel(name='ConversationAssessmentFeedback'),
        migrations.DeleteModel(name='ConversationAssessmentCompletion'),
        migrations.DeleteModel(name='ConversationAssessmentSubject'),
        migrations.DeleteModel(name='ConversationAssessment'),
    ]
