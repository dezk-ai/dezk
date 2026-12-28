"""Retained room state under the content service model authority (ADR 0210)."""
from django.db import models
from django.db.models import Q


class RoomSnapshot(models.Model):
    id = models.TextField(primary_key=True)
    tenant = models.TextField()
    name = models.TextField()
    visibility = models.TextField()
    instructions = models.TextField()
    instructions_version = models.BigIntegerField()
    members = models.TextField()
    bots = models.TextField()
    synced = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('name', 'visibility', 'instructions', 'instructions_version', 'members', 'bots', 'synced'))

    class Meta:
        db_table = 'rooms'
        indexes = [
            models.Index(fields=['tenant'], name='content_rooms_tenant'),
        ]

class RoomPost(models.Model):
    id = models.TextField(primary_key=True)
    room = models.TextField()
    sequence = models.BigIntegerField()
    tenant = models.TextField()
    author_kind = models.TextField()
    author = models.TextField()
    author_name = models.TextField()
    text = models.TextField()
    audience = models.TextField()
    created = models.FloatField()
    request = models.TextField()
    shared_from = models.TextField(null=True)
    files = models.TextField(db_default='[]')
    reply_to = models.TextField(null=True)
    turn = models.TextField(null=True)
    quoted = models.TextField(null=True)
    shared_routine = models.TextField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(('turn', 'files', 'text', 'quoted'))

    class Meta:
        db_table = 'posts'
        indexes = [models.Index(fields=['room', 'turn'], condition=Q(turn__isnull=False), name='content_room_post_turn')]
        constraints = [
            models.UniqueConstraint(fields=['room', 'sequence'], name='content_room_post_sequence'),
            models.UniqueConstraint(fields=['room', 'request'], name='content_room_post_request'),
        ]

class RoomTurn(models.Model):
    id = models.TextField(primary_key=True)
    room = models.TextField()
    tenant = models.TextField()
    post = models.TextField()
    room_bot = models.TextField()
    owner = models.TextField()
    bot = models.TextField()
    bot_name = models.TextField()
    asker = models.TextField()
    state = models.TextField()
    workspace = models.TextField(null=True)
    conversation = models.TextField(null=True)
    message = models.TextField(null=True)
    authority_digest = models.TextField(null=True)
    created = models.FloatField()
    decided = models.FloatField(null=True)
    instructions_version = models.BigIntegerField()
    reason = models.TextField(null=True)
    profile = models.TextField(db_default='[]')
    profile_version = models.BigIntegerField(db_default=0)
    answer = models.TextField(null=True)
    audience = models.TextField(null=True)
    sources_read = models.TextField(db_default='[]')
    routine = models.TextField(null=True)
    context_version = models.BigIntegerField(db_default=0)
    position = models.BigIntegerField(db_default=0)
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(('authority_digest', 'workspace', 'state', 'conversation', 'message', 'decided', 'reason', 'answer', 'audience', 'sources_read'))

    class Meta:
        db_table = 'turns'
        constraints = [
            models.CheckConstraint(condition=Q(position__gte=0), name='content_room_turn_position'),
            models.UniqueConstraint(fields=['post', 'position'], name='content_room_post_turn_order'),
        ]
        indexes = [
            models.Index(fields=['state', 'created'], name='content_room_turn_state'),
        ]

class RoomRoutine(models.Model):
    id = models.TextField(primary_key=True)
    room = models.TextField()
    tenant = models.TextField()
    room_bot = models.TextField()
    owner = models.TextField()
    bot = models.TextField()
    bot_name = models.TextField()
    creator = models.TextField()
    proposer_turn = models.TextField()
    prompt = models.TextField()
    due = models.FloatField()
    every = models.FloatField(null=True)
    until = models.FloatField(null=True)
    timezone = models.TextField(null=True)
    calendar = models.TextField(null=True)
    state = models.TextField()
    reason = models.TextField(null=True)
    created = models.FloatField()
    approved_at = models.FloatField(null=True)
    approved_audience = models.TextField(null=True)
    approved_profile = models.TextField(null=True)
    approved_profile_version = models.BigIntegerField(null=True)
    fired_count = models.BigIntegerField(db_default=0)
    last_turn = models.TextField(null=True)
    ended_at = models.FloatField(null=True)
    # The optional check before a run, as in ``Schedule.run_check``.
    run_check = models.TextField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(('state', 'reason', 'ended_at', 'approved_at', 'approved_audience', 'approved_profile', 'approved_profile_version', 'due', 'fired_count', 'last_turn', 'prompt', 'run_check'))

    class Meta:
        db_table = 'routines'
        indexes = [
            models.Index(fields=['room', 'state'], name='content_room_routine_state'),
        ]

class RoomRelay(models.Model):
    id = models.TextField(primary_key=True)
    room = models.TextField()
    tenant = models.TextField()
    owner = models.TextField()
    conversation = models.TextField()
    bot_name = models.TextField()
    state = models.TextField()
    reason = models.TextField(null=True)
    created = models.FloatField()
    approved_at = models.FloatField(null=True)
    approved_audience = models.TextField(null=True)
    posted_count = models.BigIntegerField(db_default=0)
    ended_at = models.FloatField(null=True)
    routine_name = models.TextField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(('state', 'reason', 'ended_at', 'approved_at', 'approved_audience', 'routine_name', 'posted_count'))

    class Meta:
        db_table = 'relays'
        indexes = [
            models.Index(fields=['tenant', 'owner', 'state'], name='content_relay_owner'),
            models.Index(fields=['state'], name='content_relay_state'),
        ]

class RoomFile(models.Model):
    id = models.TextField(primary_key=True)
    room = models.TextField()
    tenant = models.TextField()
    name = models.TextField()
    type = models.TextField()
    size = models.BigIntegerField()
    sha256 = models.TextField()
    data = models.BinaryField()
    author_kind = models.TextField()
    author = models.TextField()
    author_name = models.TextField()
    state = models.TextField()
    turn = models.TextField(null=True)
    updated = models.FloatField()
    # ADR 0292: the SHA-256 of the folder file that a staged write started from, '' when it expected
    # no file, or NULL for a write with no check. A staged file whose base no longer matches is not published.
    base = models.TextField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('state', 'turn', 'updated'))

    class Meta:
        db_table = 'room_files'
        constraints = [
            models.UniqueConstraint(fields=['room', 'name'], condition=Q(state='live'), name='content_room_file_live'),
            models.UniqueConstraint(fields=['turn', 'name'], condition=Q(state='staged'), name='content_room_file_staged'),
        ]

class RoomUpload(models.Model):
    id = models.TextField(primary_key=True)
    room = models.TextField()
    room_bot = models.TextField()
    tenant = models.TextField()
    owner = models.TextField()
    data = models.BinaryField()
    created = models.FloatField()
    received = models.BigIntegerField(db_default=0)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('received',))

    class Meta:
        db_table = 'room_uploads'
        indexes = [
            models.Index(fields=['tenant', 'owner'], name='content_room_upload_owner'),
            models.Index(fields=['created'], name='content_room_upload_expiry'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(received__gte=0), name='content_room_upload_received'),
        ]

class RoomUploadChunk(models.Model):
    pk = models.CompositePrimaryKey('upload', 'offset')
    upload = models.ForeignKey(RoomUpload, on_delete=models.DO_NOTHING, db_column='upload', db_index=False)
    offset = models.BigIntegerField()
    data = models.BinaryField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'room_upload_chunks'
        constraints = [
            models.CheckConstraint(condition=Q(offset__gte=0), name='content_room_chunk_offset'),
        ]

class RoomRoutineAlert(models.Model):
    id = models.BigAutoField(primary_key=True)
    tenant = models.TextField()
    owner = models.TextField()
    routine = models.TextField()
    state = models.TextField()
    text = models.TextField(null=True)
    conversation = models.TextField(null=True)
    created = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'routine_alerts'
        indexes = [
            models.Index(fields=['tenant', 'id'], name='content_room_alert_tenant'),
            models.Index(fields=['routine', 'id'], name='content_room_alert_routine'),
        ]

class RoomContext(models.Model):
    pk = models.CompositePrimaryKey('room', 'room_bot')
    room = models.TextField()
    room_bot = models.TextField()
    tenant = models.TextField()
    owner = models.TextField()
    notes = models.TextField()
    version = models.BigIntegerField()
    updated = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('notes', 'version', 'updated'))

    class Meta:
        db_table = 'room_contexts'
