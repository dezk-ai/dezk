"""Retained bot and assistant records in the content service credential domain."""
from django.db import models
from django.db.models import Q


class Bot(models.Model):
    id = models.TextField(primary_key=True)
    tenant = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    is_default = models.SmallIntegerField(db_default=0)
    created = models.FloatField()
    suspended = models.FloatField(null=True)
    deleted = models.FloatField(null=True)
    icon = models.TextField(null=True)
    kind = models.TextField(null=True)
    retention_days = models.BigIntegerField(null=True)
    # ADR 0300 amendment, rule A4: an automated turn of this agent browses in the agent's
    # own session, not in the member's shared browser. Off unless the agent's owner turns it on.
    own_browser = models.BooleanField(default=False, db_default=False)
    # ADR 0316: the spend limit of each background job of this agent, in millionths of a US dollar; null is the default.
    job_spend_micros = models.BigIntegerField(null=True)
    current_version = models.ForeignKey('BotVersion', on_delete=models.DO_NOTHING,
        db_column='current_version', related_name='+', db_index=False)
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    # docs/editions.md, audit 17 N17-MA-F2-3: no code changes a stored assistant period, so the runtime role has no
    # retention_days update (migration 0033). The column stays shared schema.
    runtime_updates = frozenset({'current_version', 'suspended', 'deleted', 'icon', 'own_browser', 'job_spend_micros'})

    class Meta:
        db_table = 'bots'
        constraints = [
            models.CheckConstraint(condition=Q(is_default__in=(0, 1)), name='bot_default_flag'),
            models.CheckConstraint(condition=Q(kind__isnull=True) |
                Q(kind__in=('admin_assistant', 'audit_assistant')), name='bot_closed_kind'),
            models.CheckConstraint(condition=Q(retention_days__isnull=True) | Q(retention_days__gte=0),
                name='bot_retention_nonnegative'),
            models.UniqueConstraint(fields=['tenant', 'subject', 'kind'],
                condition=Q(kind__isnull=False, deleted__isnull=True), name='bot_assistant_kind'),
            models.UniqueConstraint(fields=['tenant', 'subject'],
                condition=Q(is_default=1, deleted__isnull=True), name='bot_owner_default'),
        ]
        indexes = [models.Index(fields=['tenant', 'subject'], name='content_bots_owner')]


class BotVersion(models.Model):
    id = models.TextField(primary_key=True)
    bot = models.ForeignKey(Bot, on_delete=models.DO_NOTHING, db_column='bot', db_index=False)
    name = models.TextField()
    instructions = models.TextField()
    tools = models.TextField(null=True)
    model = models.TextField(null=True)
    created = models.FloatField()
    # ADR 0270 amendment: the keywords of catalog skills that this agent has not
    # selected can load one of them for a turn. Off unless the agent's owner turns it on.
    catalog_skills = models.BooleanField(default=False, db_default=False)
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    # Erase of a deleted member blanks these columns; nothing else changes a version.
    runtime_updates = frozenset({'name', 'instructions', 'tools'})

    class Meta:
        db_table = 'bot_versions'
        indexes = [models.Index(fields=['bot', 'created'], name='content_bot_versions_bot')]


class BotShare(models.Model):
    pk = models.CompositePrimaryKey('bot', 'subject')
    bot = models.ForeignKey(Bot, on_delete=models.DO_NOTHING, db_column='bot', db_index=False)
    subject = models.TextField()
    created = models.FloatField()
    revoked = models.FloatField(null=True)
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    runtime_updates = frozenset({'created', 'revoked'})

    class Meta:
        db_table = 'bot_shares'
        indexes = [models.Index(fields=['subject'], name='content_bot_shares_subject')]


class BotInstructionProposal(models.Model):
    id = models.TextField(primary_key=True)
    bot = models.ForeignKey(Bot, on_delete=models.DO_NOTHING, db_column='bot', db_index=False)
    tenant = models.TextField()
    subject = models.TextField()
    base_version = models.ForeignKey(BotVersion, on_delete=models.DO_NOTHING,
        db_column='base_version', related_name='+', db_index=False)
    instructions = models.TextField()
    reason = models.TextField()
    conversation = models.TextField()
    state = models.TextField()
    created = models.FloatField()
    decided = models.FloatField(null=True)
    applied_version = models.ForeignKey(BotVersion, null=True, on_delete=models.DO_NOTHING,
        db_column='applied_version', related_name='+', db_index=False)
    announced_message = models.TextField(null=True)
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'state', 'decided', 'applied_version', 'announced_message'})

    class Meta:
        db_table = 'bot_instruction_proposals'
        constraints = [
            models.CheckConstraint(condition=Q(state__in=('pending', 'approved', 'declined', 'superseded')),
                name='bot_proposal_closed_state'),
        ]
        indexes = [models.Index(fields=['bot', 'state'], name='content_bot_proposal_state')]


class AssistantCall(models.Model):
    call = models.TextField(primary_key=True)
    tenant = models.TextField()
    subject = models.TextField()
    bot = models.ForeignKey(Bot, on_delete=models.DO_NOTHING, db_column='bot', db_index=False)
    conversation = models.TextField()
    run = models.TextField()
    kind = models.TextField()
    name = models.TextField()
    event = models.TextField()
    key = models.TextField()
    state = models.TextField()
    answer = models.TextField(null=True)
    deadline_ms = models.BigIntegerField()
    created = models.FloatField()
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'state', 'answer'})

    class Meta:
        db_table = 'assistant_calls'
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=('admin_assistant', 'audit_assistant')),
                name='assistant_call_closed_kind'),
            models.CheckConstraint(condition=Q(state__in=('pending', 'answered', 'failed', 'expired')),
                name='assistant_call_closed_state'),
            models.CheckConstraint(condition=Q(deadline_ms__gt=0), name='assistant_call_deadline'),
        ]
        indexes = [
            models.Index(fields=['tenant', 'subject', 'state'], name='content_assistant_call_owner'),
            models.Index(fields=['created'], name='content_assistant_call_expiry'),
        ]


class AssistantConversation(models.Model):
    conversation = models.TextField(primary_key=True)
    tenant = models.TextField()
    subject = models.TextField()
    outside = models.TextField()
    closed = models.SmallIntegerField(db_default=0)
    updated = models.FloatField()
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'outside', 'closed', 'updated'})

    class Meta:
        db_table = 'assistant_conversations'
        constraints = [models.CheckConstraint(condition=Q(closed__in=(0, 1)), name='assistant_mark_closed_flag')]
        indexes = [
            models.Index(fields=['tenant', 'subject', 'closed'], name='content_assistant_mark_owner'),
            models.Index(fields=['tenant', 'conversation'], name='content_assistant_mark_page'),
        ]
