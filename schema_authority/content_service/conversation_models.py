"""Tenant-bound conversation records under the content service authority."""
from django.db import models
from django.db.models import Q
from schema_authority.constraints import CompositeForeignKey


class ConversationNamespace(models.Model):
    tenant = models.TextField(primary_key=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'conversation_namespaces'


class ConversationRecord(models.Model):
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    id = models.BigAutoField(primary_key=True)
    conversation = models.TextField()
    subject = models.TextField()
    message = models.TextField()
    kind = models.TextField()
    sequence = models.BigIntegerField()
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'content'
        indexes = [
            models.Index(fields=['tenant', 'subject', 'conversation', 'id'], name='content_record_owner'),
            models.Index(fields=['tenant', 'id'], name='content_record_user_stamp', condition=Q(kind='user')),
            models.Index(fields=['tenant', 'conversation', 'subject', 'message'], name='content_record_user_message', condition=Q(kind='user')),
        ]
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'conversation', 'message', 'kind', 'sequence'], name='content_record_position'),
        ]


class ConversationRequest(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'subject', 'request')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    subject = models.TextField()
    request = models.TextField()
    conversation = models.TextField()
    message = models.TextField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'requests'
        indexes = [
            models.Index(fields=['tenant', 'subject', 'conversation', 'message'], name='content_request_turn'),
        ]


class ConversationActivity(models.Model):
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    id = models.BigAutoField(primary_key=True)
    recorded_at = models.FloatField()
    subject = models.TextField()
    operation = models.TextField()
    outcome = models.TextField()
    conversation = models.TextField()
    message = models.TextField(null=True)
    target = models.TextField(null=True)
    alert_text = models.TextField(null=True)
    alert_markdown = models.TextField(null=True)
    alert_severity = models.TextField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('alert_text', 'alert_markdown', 'alert_severity'))

    class Meta:
        db_table = 'tenant_activity'
        indexes = [
            models.Index(fields=['tenant', 'message', 'operation'], name='content_activity_message'),
            models.Index(fields=['tenant', 'subject', 'conversation', 'recorded_at'], name='content_activity_conversation'),
            models.Index(fields=['tenant', 'operation', 'recorded_at'], name='content_activity_retention'),
            models.Index(fields=['tenant', 'recorded_at'], name='content_activity_alert_expiry', condition=Q(alert_text__isnull=False)),
        ]


class ConversationActivityAck(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'subject', 'bot', 'failed_at')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    subject = models.TextField()
    bot = models.TextField()
    failed_at = models.FloatField()
    acknowledged_at = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'activity_ack'


class ConversationBot(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'conversation')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    conversation = models.TextField()
    subject = models.TextField()
    bot = models.TextField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'conversation_bots'
        indexes = [
            models.Index(fields=['tenant', 'bot', 'subject', 'conversation'], name='content_conversation_bot'),
        ]


class ActiveConversation(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'subject', 'bot')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    subject = models.TextField()
    bot = models.TextField()
    conversation = models.TextField()
    created_id = models.BigIntegerField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('conversation', 'created_id'))

    class Meta:
        db_table = 'active_conversations'


class PackedConversationTurn(models.Model):
    """ADR 0229 amendment of 2026-11-03: the encrypted pieces of one finished turn in one
    frame, moved without a key. Each piece keeps its nonce, ciphertext and associated data."""
    pk = models.CompositePrimaryKey('tenant', 'conversation', 'subject', 'message')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    conversation = models.TextField()
    subject = models.TextField()
    message = models.TextField()
    finished_at = models.FloatField()
    activity = models.BigIntegerField()
    packed_at = models.FloatField()
    pieces = models.IntegerField()
    # JSON rows [id, kind, sequence, nonce hex, offset, length]: the plain fields that
    # content rows already show, so SQL reads a packed turn's shape without its frame.
    directory = models.TextField()
    # The ciphertexts in row order, stored external and uncompressed for range reads.
    frame = models.BinaryField()
    # Set when the former content rows of this turn leave, 24 hours after the pack.
    rows_removed_at = models.FloatField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('rows_removed_at',))

    class Meta:
        db_table = 'packed_turns'
        indexes = [
            models.Index(fields=['tenant', 'finished_at', 'activity'], name='content_packed_turn_order'),
            models.Index(fields=['tenant', 'packed_at'], name='content_packed_turn_rows',
                         condition=Q(rows_removed_at__isnull=True)),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(pieces__gte=1), name='content_packed_turn_pieces'),
        ]


class ConversationTurn(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'conversation', 'subject', 'message')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    conversation = models.TextField()
    subject = models.TextField()
    message = models.TextField()
    cursor = models.BigIntegerField()
    position = models.BigIntegerField()
    expired_at = models.FloatField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(('expired_at',))

    class Meta:
        db_table = 'conversation_turns'
        indexes = [
            models.Index(fields=['tenant', 'subject', 'conversation', 'cursor'], name='content_live_turn_cursor', condition=Q(expired_at__isnull=True)),
        ]
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'conversation', 'subject', 'cursor'], name='content_turn_cursor'),
            models.UniqueConstraint(fields=['tenant', 'position'], name='content_turn_position'),
            models.CheckConstraint(condition=Q(cursor__gte=1), name='content_turn_positive_cursor'),
            models.CheckConstraint(condition=Q(position__gte=1), name='content_turn_positive_position'),
        ]


class ConversationCursor(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'conversation', 'subject')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    conversation = models.TextField()
    subject = models.TextField()
    last_cursor = models.BigIntegerField()
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(('last_cursor',))

    class Meta:
        db_table = 'conversation_cursors'
        constraints = [
            models.CheckConstraint(condition=Q(last_cursor__gte=1), name='content_cursor_positive_floor'),
        ]


class ConversationAttachmentMessage(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'attachment', 'message')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    attachment = models.TextField()
    subject = models.TextField()
    conversation = models.TextField()
    message = models.TextField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'attachment_messages'
        indexes = [
            models.Index(fields=['tenant', 'subject', 'conversation', 'message'], name='content_attachment_turn'),
        ]


class ConversationAttachmentKey(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'attachment')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    attachment = models.TextField()
    subject = models.TextField()
    size = models.BigIntegerField()
    sha256 = models.TextField()
    nonce = models.BinaryField()
    wrapped = models.BinaryField()
    created = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'attachment_keys'
        indexes = [
            models.Index(fields=['tenant', 'subject'], name='content_attachment_owner'),
        ]


class ConversationExpiredAttachment(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'attachment')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    attachment = models.TextField()
    subject = models.TextField()
    conversation = models.TextField()
    message = models.TextField()
    expired_at = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'expired_attachments'


class ConversationRemovedAttachment(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'attachment')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    attachment = models.TextField()
    removed_at = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'expired_attachment_files_removed'


class ConversationFeedback(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'conversation', 'subject', 'message')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    conversation = models.TextField()
    subject = models.TextField()
    message = models.TextField()
    rating = models.TextField()
    updated_at = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('rating', 'updated_at'))

    class Meta:
        db_table = 'answer_feedback'
        constraints = [
            models.CheckConstraint(condition=Q(rating__in=('useful', 'incorrect', 'missing-source')), name='content_feedback_rating'),
            models.CheckConstraint(condition=Q(updated_at__gte=0), name='content_feedback_time'),
        ]


class ConversationTurnUsage(models.Model):
    """docs/editions.md decision 2g: the tokens of one model call of a turn, for the line under its answer.

    Only the open edition writes it. An extension that keeps usage in its own record leaves this table
    empty. A row holds metadata only: no prompt, no reply and no key. It leaves with its turn."""
    pk = models.CompositePrimaryKey('tenant', 'event')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    event = models.TextField()
    subject = models.TextField()
    conversation = models.TextField()
    message = models.TextField()
    run = models.TextField()
    model = models.TextField()
    recorded_at = models.FloatField()
    input_tokens = models.BigIntegerField()
    output_tokens = models.BigIntegerField()
    cache_read_tokens = models.BigIntegerField(null=True)
    cache_write_tokens = models.BigIntegerField(null=True)
    cost_micro_usd = models.BigIntegerField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'turn_usage'
        indexes = [
            models.Index(fields=['tenant', 'subject', 'run'], name='content_turn_usage_run'),
            models.Index(fields=['tenant', 'subject', 'conversation', 'message'], name='content_turn_usage_turn'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(input_tokens__gte=0, output_tokens__gte=0), name='content_turn_usage_tokens'),
            models.CheckConstraint(condition=Q(cache_read_tokens__isnull=True, cache_write_tokens__isnull=True)
                                   | Q(cache_read_tokens__gte=0, cache_write_tokens__gte=0), name='content_turn_usage_cache'),
            models.CheckConstraint(condition=Q(cost_micro_usd__gte=0), name='content_turn_usage_cost'),
        ]


class ConversationPerformanceCurrent(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'subject', 'message')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    subject = models.TextField()
    message = models.TextField()
    conversation = models.TextField()
    workspace = models.TextField()
    started_at = models.FloatField()
    revision = models.BigIntegerField()
    outcome = models.TextField()
    # docs/editions.md: the core records no turn performance, so its runtime role has no right on this
    # table or the outbox below (content_service migration 0032); an extension adds them
    # (workspaces.runtime_postgresql_schema.runtime_rights). The tables stay shared schema until an internal issue.
    runtime_privileges = frozenset()
    runtime_updates = frozenset()

    class Meta:
        db_table = 'turn_performance_current'
        indexes = [
            models.Index(fields=['tenant', 'started_at'], name='content_turn_outcome_expiry'),
        ]


class ConversationPerformanceOutbox(models.Model):
    pk = models.CompositePrimaryKey('tenant', 'subject', 'message', 'revision')
    tenant = models.ForeignKey(ConversationNamespace, on_delete=models.DO_NOTHING, db_column='tenant', db_index=False)
    subject = models.TextField()
    message = models.TextField()
    revision = models.BigIntegerField()
    started_at = models.FloatField()
    observation = models.TextField()
    runtime_privileges = frozenset()
    runtime_updates = frozenset()

    class Meta:
        db_table = 'turn_performance_outbox'
        indexes = [
            models.Index(fields=['tenant', 'started_at'], name='content_turn_pending_expiry'),
        ]


class WorkspaceNote(models.Model):
    """ADR 0243 section 5: one note of a member's workspace, encrypted under the member's key.
    ``bot`` is empty for the shared note and the profile."""
    pk = models.CompositePrimaryKey('tenant', 'subject', 'scope', 'bot')
    tenant = models.TextField()
    subject = models.TextField()
    scope = models.TextField()
    bot = models.TextField()
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    updated = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('nonce', 'ciphertext', 'updated'))

    class Meta:
        db_table = 'workspace_notes'
        constraints = [
            models.CheckConstraint(condition=models.Q(scope='bot', bot__gt='')
                                   | models.Q(scope__in=('shared', 'profile'), bot=''),
                                   name='workspace_note_closed_scope'),
            CompositeForeignKey(fields=('tenant',), to='content_service.ConversationNamespace',
                                to_fields=('tenant',), name='workspace_note_namespace'),
        ]


class WorkspaceNoteImport(models.Model):
    """ADR 0243 section 5: this member's notes came from their computer, once."""
    pk = models.CompositePrimaryKey('tenant', 'subject')
    tenant = models.TextField()
    subject = models.TextField()
    imported = models.FloatField()
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(())

    class Meta:
        db_table = 'workspace_note_imports'
        constraints = [CompositeForeignKey(fields=('tenant',), to='content_service.ConversationNamespace',
                                           to_fields=('tenant',), name='workspace_note_import_namespace')]


class AgentMessage(models.Model):
    """ADR 0260: one message from an agent to a different agent of the same member, encrypted
    under the member's key. The owner reads the text in the two conversations, not here."""
    pk = models.CompositePrimaryKey('tenant', 'id')
    tenant = models.TextField()
    id = models.TextField()
    subject = models.TextField()
    sender_bot = models.TextField()
    sender_version = models.TextField()
    target_bot = models.TextField()
    conversation = models.TextField()
    message = models.TextField()
    state = models.TextField()
    created = models.FloatField()
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    workspace = models.TextField(db_default='')
    run = models.TextField(db_default='')
    session_digest = models.TextField(db_default='')
    permission_revision = models.BigIntegerField(db_default=0)
    sender_name = models.TextField(db_default='')
    target_name = models.TextField(db_default='')
    authority_digest = models.TextField(null=True)
    target_conversation = models.TextField(null=True)
    target_turn = models.TextField(null=True)
    reply_turn = models.TextField(null=True)
    reply_nonce = models.BinaryField(null=True)
    reply_ciphertext = models.BinaryField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('state', 'authority_digest', 'target_conversation', 'target_turn', 'reply_turn',
                                 'reply_nonce', 'reply_ciphertext'))

    class Meta:
        db_table = 'agent_messages'
        indexes = [
            models.Index(fields=['tenant', 'subject', 'created'], name='agent_message_member_day'),
            models.Index(fields=['tenant', 'message'], name='agent_message_turn'),
            models.Index(fields=['state'], name='agent_message_state'),
            models.Index(fields=['target_turn'], name='agent_message_target_turn'),
            models.Index(fields=['reply_turn'], name='agent_message_reply_turn'),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(state__in=(
                'pending', 'running', 'answered', 'replying', 'done', 'failed', 'expired', 'canceled')),
                name='agent_message_closed_states'),
            CompositeForeignKey(fields=('tenant',), to='content_service.ConversationNamespace',
                                to_fields=('tenant',), name='agent_message_namespace'),
        ]


class AgentJob(models.Model):
    """ADR 0316 section 3: one background job that an agent's turn started, and the host's copy of its state.

    The task is encrypted under the key of the conversation that started the job, as an agent message is. The
    wake writes it as the first turn of the job's own hidden conversation under the job's bound authority, and
    records that conversation and turn here. The controller's job record is the source of the state once the host
    queued the job; until then the job is ``pending`` here."""
    pk = models.CompositePrimaryKey('tenant', 'id')
    tenant = models.TextField()
    id = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    agent = models.TextField()
    conversation = models.TextField()
    message = models.TextField()
    call = models.TextField()
    task_index = models.SmallIntegerField()
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    job_conversation = models.TextField(null=True)
    job_turn = models.TextField(null=True)
    limits = models.TextField()
    state = models.TextField()
    run = models.TextField()
    session_digest = models.TextField()
    permission_revision = models.BigIntegerField()
    created = models.FloatField()
    authority_digest = models.TextField(null=True)
    ended = models.FloatField(null=True)
    outcome = models.TextField(null=True)
    # ADR 0316 section 4: the report of an ended job to its origin conversation, and the turn that carries it.
    report = models.TextField(null=True)
    report_turn = models.TextField(null=True)
    # ADR 0316 section 8: the goal whose run this job is, what the run said of the goal, and its estimated cost.
    goal = models.TextField(null=True)
    goal_result = models.TextField(null=True)
    cost_micros = models.BigIntegerField(null=True)
    # ADR 0316 section 5: the event trigger that started this job. Its turn is in the member's own conversation, and
    # it makes no report.
    subscription = models.TextField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('state', 'authority_digest', 'ended', 'outcome', 'job_conversation', 'job_turn',
                                 'report', 'report_turn', 'goal_result', 'cost_micros'))

    class Meta:
        db_table = 'agent_jobs'
        indexes = [
            models.Index(fields=['tenant', 'subject', 'agent', 'state'], name='agent_job_agent'),
            models.Index(fields=['tenant', 'message'], name='agent_job_origin_turn'),
            models.Index(fields=['job_turn'], name='agent_job_turn'),
            models.Index(fields=['state'], name='agent_job_state'),
            models.Index(fields=['report'], name='agent_job_report'),
            models.Index(fields=['report_turn'], name='agent_job_report_turn'),
        ]
        constraints = [
            models.CheckConstraint(condition=(
                models.Q(goal_result__isnull=True)
                | models.Q(goal__isnull=False, goal_result__in=('progress', 'complete', 'blocked'))),
                name='agent_job_goal_result'),
            models.CheckConstraint(condition=models.Q(state__in=(
                'pending', 'queued', 'running', 'resume_pending', 'finished', 'failed', 'stopped', 'expired')),
                name='agent_job_closed_states'),
            models.CheckConstraint(condition=models.Q(task_index__gte=0) & models.Q(task_index__lt=3),
                                   name='agent_job_task_index'),
            models.CheckConstraint(condition=(
                models.Q(state__in=('finished', 'failed', 'stopped', 'expired'), ended__isnull=False)
                | models.Q(state__in=('pending', 'queued', 'running', 'resume_pending'), ended__isnull=True)),
                name='agent_job_ended_state'),
            # The wake records the hidden conversation and its task turn together.
            models.CheckConstraint(condition=(
                models.Q(job_conversation__isnull=True, job_turn__isnull=True)
                | models.Q(job_conversation__isnull=False, job_turn__isnull=False)),
                name='agent_job_woken'),
            models.CheckConstraint(condition=(
                models.Q(report__isnull=True, report_turn__isnull=True)
                | models.Q(report__in=('pending', 'delivered', 'undeliverable'), ended__isnull=False)),
                name='agent_job_report_states'),
            CompositeForeignKey(fields=('tenant',), to='content_service.ConversationNamespace',
                                to_fields=('tenant',), name='agent_job_namespace'),
        ]


class AgentGoal(models.Model):
    """ADR 0316 section 8: one objective that an agent works on in a chain of background jobs.

    The objective and the check are encrypted under the key of the conversation where the member set the goal, as a
    job's task is. ``job`` is the newest run and ``settled`` says whether its end is counted. A goal that is active
    has its own standing authority, bound as a job's is. ``authority`` names it, or it has the goal's identifier: an
    authority that ended never stands again, so a resume makes a new one. Only a member's action confirms or resumes
    a goal."""
    pk = models.CompositePrimaryKey('tenant', 'id')
    tenant = models.TextField()
    id = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    agent = models.TextField()
    conversation = models.TextField()
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    limits = models.TextField()
    state = models.TextField()
    reason = models.TextField(null=True)
    runs = models.IntegerField(db_default=0)
    idle = models.SmallIntegerField(db_default=0)
    spent_micros = models.BigIntegerField(db_default=0)
    job = models.TextField(null=True)
    settled = models.BooleanField(db_default=True)
    next_run = models.FloatField(null=True)
    run = models.TextField()
    session_digest = models.TextField()
    permission_revision = models.BigIntegerField()
    created = models.FloatField()
    authority = models.TextField(null=True)
    authority_digest = models.TextField(null=True)
    ended = models.FloatField(null=True)
    waiting_since = models.FloatField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('nonce', 'ciphertext', 'limits', 'state', 'reason', 'runs', 'idle', 'spent_micros',
                                 'job', 'settled', 'next_run', 'run', 'session_digest', 'permission_revision',
                                 'authority', 'authority_digest', 'ended', 'waiting_since'))

    class Meta:
        db_table = 'agent_goals'
        indexes = [models.Index(fields=['state'], name='agent_goal_state')]
        constraints = [
            models.CheckConstraint(condition=models.Q(state__in=(
                'proposed', 'active', 'paused', 'blocked', 'limited', 'complete', 'cleared')),
                name='agent_goal_closed_states'),
            models.CheckConstraint(condition=(
                models.Q(state__in=('complete', 'cleared'), ended__isnull=False)
                | models.Q(state__in=('proposed', 'active', 'paused', 'blocked', 'limited'), ended__isnull=True)),
                name='agent_goal_ended_state'),
            models.CheckConstraint(condition=models.Q(runs__gte=0, idle__gte=0, spent_micros__gte=0),
                                   name='agent_goal_counts'),
            # An agent has at most one goal that has not ended for each owner.
            models.UniqueConstraint(fields=['tenant', 'subject', 'agent'], condition=models.Q(ended__isnull=True),
                                    name='agent_goal_open'),
            CompositeForeignKey(fields=('tenant',), name='agent_goal_namespace',
                                to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ]


class EventSubscription(models.Model):
    """ADR 0316 section 5: one event trigger that a member made for an agent of theirs.

    The subscription, never the event, gives the owner, the agent, the instruction and the authority. Its name,
    instruction, event types and signature secret are encrypted under the key of the conversation where the member
    made it, as a goal is. An active trigger has its own standing authority, bound as a goal's is. ``authority`` names
    it, and a resume makes a new one, because an authority that ended never stands again. ``approved`` is the time of
    the member's latest approval, which ends after a fixed time."""
    pk = models.CompositePrimaryKey('tenant', 'id')
    tenant = models.TextField()
    id = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    agent = models.TextField()
    conversation = models.TextField()
    nonce = models.BinaryField()
    ciphertext = models.BinaryField()
    limits = models.TextField()
    state = models.TextField()
    reason = models.TextField(null=True)
    session_digest = models.TextField()
    permission_revision = models.BigIntegerField()
    created = models.FloatField()
    approved = models.FloatField()
    authority = models.TextField()
    authority_digest = models.TextField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('conversation', 'state', 'reason', 'session_digest', 'permission_revision',
                                 'approved', 'authority', 'authority_digest'))

    class Meta:
        db_table = 'event_subscriptions'
        indexes = [models.Index(fields=['id'], name='event_subscription_id'),
                   models.Index(fields=['tenant', 'subject', 'agent'], name='event_subscription_agent')]
        constraints = [
            models.CheckConstraint(condition=(models.Q(state='active', reason__isnull=True)
                                              | models.Q(state='paused', reason__isnull=False)),
                                   name='event_subscription_states'),
            CompositeForeignKey(fields=('tenant',), name='event_subscription_namespace',
                                to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ]


class EventDelivery(models.Model):
    """ADR 0316 section 5: one delivery of an event trigger, kept for 7 days so that a repeat is dropped.

    ``delivery`` is a digest of the sender's delivery identifier. A trigger has at most one ``waiting`` delivery, the
    latest of a burst; ``first`` is the time of the burst's first event and ``joined`` counts the earlier ones. The
    event text is encrypted as the trigger's instruction is, and only a waiting delivery holds it."""
    pk = models.CompositePrimaryKey('tenant', 'subscription', 'delivery')
    tenant = models.TextField()
    subscription = models.TextField()
    delivery = models.TextField()
    subject = models.TextField()
    received = models.FloatField()
    first = models.FloatField()
    joined = models.IntegerField(db_default=0)
    state = models.TextField()
    started = models.FloatField(null=True)
    job = models.TextField(null=True)
    nonce = models.BinaryField(null=True)
    ciphertext = models.BinaryField(null=True)
    runtime_privileges = frozenset(('SELECT', 'INSERT', 'DELETE'))
    runtime_updates = frozenset(('state', 'started', 'job', 'nonce', 'ciphertext'))

    class Meta:
        db_table = 'event_deliveries'
        indexes = [models.Index(fields=['received'], name='event_delivery_received')]
        constraints = [
            models.CheckConstraint(condition=(
                models.Q(state='waiting', nonce__isnull=False, ciphertext__isnull=False)
                | models.Q(state__in=('joined', 'filtered', 'started', 'over-limit', 'missed', 'dropped'),
                           nonce__isnull=True, ciphertext__isnull=True)), name='event_delivery_states'),
            models.CheckConstraint(condition=(
                models.Q(state='started', started__isnull=False, job__isnull=False)
                | (~models.Q(state='started') & models.Q(started__isnull=True, job__isnull=True))),
                name='event_delivery_started'),
            models.UniqueConstraint(fields=['tenant', 'subscription'], condition=models.Q(state='waiting'),
                                    name='event_delivery_waiting'),
            CompositeForeignKey(fields=('tenant',), name='event_delivery_namespace',
                                to='content_service.ConversationNamespace', to_fields=('tenant',)),
        ]
