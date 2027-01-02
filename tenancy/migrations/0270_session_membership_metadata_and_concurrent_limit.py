"""Add session metadata fields to SessionMembership and max_concurrent_sessions to SessionLimitPolicy."""
from datetime import datetime, timezone as dt_timezone
import uuid

import django.utils.timezone
from django.db import migrations, models


def populate_session_membership_fields(apps, schema_editor):
    from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
    SessionMembership = apps.get_model('tenancy', 'SessionMembership')
    Session = apps.get_model('sessions', 'Session')
    decoder = DatabaseSessionStore()
    batch_size = 500
    chunk = []
    for row in SessionMembership.objects.filter(public_id__isnull=True).iterator(chunk_size=batch_size):
        row.public_id = uuid.uuid4()
        chunk.append(row)
        if len(chunk) >= batch_size:
            SessionMembership.objects.bulk_update(chunk, ['public_id'], batch_size=batch_size)
            chunk = []
    if chunk:
        SessionMembership.objects.bulk_update(chunk, ['public_id'], batch_size=batch_size)

    def _flush_expiry_chunk(rows):
        keys = [row.session_key for row in rows]
        sessions = {
            key: (expire_date, session_data)
            for key, expire_date, session_data in Session.objects.filter(session_key__in=keys)
            .values_list('session_key', 'expire_date', 'session_data')
        }
        updated_expiry = []
        updated_created = []
        for row in rows:
            entry = sessions.get(row.session_key)
            if entry is None:
                continue
            expire_date, session_data = entry
            if expire_date is not None:
                row.expires_at = expire_date
                updated_expiry.append(row)
            try:
                decoded = decoder.decode(session_data)
            except Exception:
                decoded = None
            auth_at = decoded.get('auth_at') if isinstance(decoded, dict) else None
            if type(auth_at) in (int, float):
                row.created_at = datetime.fromtimestamp(auth_at, tz=dt_timezone.utc)
                updated_created.append(row)
        if updated_expiry:
            SessionMembership.objects.bulk_update(updated_expiry, ['expires_at'], batch_size=batch_size)
        if updated_created:
            SessionMembership.objects.bulk_update(updated_created, ['created_at'], batch_size=batch_size)

    chunk = []
    for row in SessionMembership.objects.filter(expires_at__isnull=True).iterator(chunk_size=batch_size):
        chunk.append(row)
        if len(chunk) >= batch_size:
            _flush_expiry_chunk(chunk)
            chunk = []
    if chunk:
        _flush_expiry_chunk(chunk)


class Migration(migrations.Migration):

    dependencies = [
        ('sessions', '0001_initial'),
        ('tenancy', '0269_desktop_sign_in_second_factor'),
    ]

    operations = [
        migrations.AddField(
            model_name='sessionmembership',
            name='public_id',
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='auth_method',
            field=models.CharField(blank=True, default='', max_length=32),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='sign_in_ip',
            field=models.CharField(blank=True, default='', max_length=45),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='last_ip',
            field=models.CharField(blank=True, default='', max_length=45),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='sign_in_country',
            field=models.CharField(blank=True, default='', max_length=2),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='last_country',
            field=models.CharField(blank=True, default='', max_length=2),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='ip_changed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='client_label',
            field=models.CharField(blank=True, default='', max_length=80),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='created_at',
            field=models.DateTimeField(default=django.utils.timezone.now),
        ),
        migrations.AddField(
            model_name='sessionmembership',
            name='expires_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.RunPython(populate_session_membership_fields, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='sessionmembership',
            name='public_id',
            field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
        ),
        migrations.AddIndex(
            model_name='sessionmembership',
            index=models.Index(fields=['last_ip'], name='session_membership_last_ip'),
        ),
        migrations.AddField(
            model_name='sessionlimitpolicy',
            name='max_concurrent_sessions',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
