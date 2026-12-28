"""Retained standing schedules and their turn links (ADRs 0042 and 0210)."""
from django.db import models
from django.db.models import Q


class Schedule(models.Model):
    id = models.TextField(primary_key=True)
    tenant = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    conversation = models.TextField()
    session_digest = models.TextField()
    permission_revision = models.BigIntegerField()
    proposer_run = models.TextField()
    prompt = models.TextField()
    due = models.FloatField()
    every = models.FloatField(null=True)
    until = models.FloatField(null=True)
    state = models.TextField()
    created = models.FloatField()
    fired_at = models.FloatField(null=True)
    fired_message = models.TextField(null=True)
    fired_count = models.BigIntegerField(db_default=0)
    reason = models.TextField(null=True)
    authority_digest = models.TextField(null=True)
    calendar = models.TextField(null=True)
    timezone = models.TextField(null=True)
    bot = models.TextField(null=True)
    preload_tools = models.TextField(db_default='[]')
    continuations = models.BigIntegerField(db_default=1)
    continuation_seconds = models.BigIntegerField(db_default=1800)
    stopped_reason = models.TextField(null=True)
    stopped_at = models.FloatField(null=True)
    ended_at = models.FloatField(null=True)
    paused_at = models.FloatField(null=True)
    revision = models.BigIntegerField(db_default=0)
    name = models.TextField(null=True)
    # The optional check before a run, as the JSON text of ``workspaces.routine_checks``. NULL is no check.
    run_check = models.TextField(null=True)
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'conversation', 'authority_digest', 'state', 'reason', 'ended_at',
        'paused_at', 'due', 'fired_at', 'fired_message', 'fired_count', 'prompt', 'name', 'every',
        'until', 'calendar', 'timezone', 'revision', 'stopped_reason', 'stopped_at', 'run_check'})

    class Meta:
        db_table = 'schedules'
        indexes = [
            models.Index(fields=['state', 'due'], name='content_schedule_due'),
            models.Index(fields=['tenant', 'subject', 'state'], name='content_schedule_owner'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(state__in=('pending', 'fired', 'canceled', 'expired')),
                name='content_schedule_state'),
            models.CheckConstraint(condition=Q(fired_count__gte=0), name='content_schedule_fired_count'),
            models.CheckConstraint(condition=Q(revision__gte=0), name='content_schedule_revision'),
        ]


class ScheduleTurn(models.Model):
    message = models.TextField(primary_key=True)
    origin = models.TextField()
    sequence = models.BigIntegerField()
    started = models.FloatField()
    schedule = models.ForeignKey(Schedule, on_delete=models.DO_NOTHING,
        db_column='schedule', db_index=False)
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'schedule_turns'
        indexes = [models.Index(fields=['schedule'], name='content_schedule_turn_parent')]
        constraints = [models.CheckConstraint(condition=Q(sequence__gte=0), name='content_schedule_turn_sequence')]
