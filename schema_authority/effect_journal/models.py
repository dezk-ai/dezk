"""Canonical owner-side effect recovery journal metadata; no key tables.

Owner decision Q19 (audit 17 N17-P2G-1): only an extension writes these tables; the app, its tables, triggers
and runtime grants stay one release and go when the ``owner-effect-journal`` entry leaves ``schema_authority.registry``.
"""
from django.db import models
from django.db.models import Q


class Configuration(models.Model):
    store = models.UUIDField(primary_key=True)
    database_identity = models.UUIDField()
    schema_version = models.IntegerField()
    epoch = models.BigIntegerField()
    runtime_role = models.TextField()
    service = models.TextField()

    runtime_privileges = frozenset({'SELECT'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.CheckConstraint(condition=Q(schema_version=2), name='effect_journal_version'),
            models.CheckConstraint(condition=Q(epoch__gt=0), name='effect_journal_epoch'),
            models.CheckConstraint(condition=Q(service__in=('custody', 'connector')), name='effect_journal_service'),
        ]


class Journals(models.Model):
    journal = models.UUIDField(primary_key=True)
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    source_sha256 = models.TextField()
    executor_identity = models.UUIDField()
    capacity = models.BigIntegerField()

    runtime_privileges = frozenset({'SELECT'})
    # PostgreSQL row admission needs one UPDATE column; the trigger keeps it immutable.
    runtime_updates = frozenset({'capacity'})

    class Meta:
        db_table = 'journals'
        constraints = [
            models.UniqueConstraint(fields=('store', 'source_sha256'), name='effect_journal_source'),
            models.CheckConstraint(condition=Q(capacity__gte=1, capacity__lt=2**31), name='effect_journal_capacity'),
            models.CheckConstraint(condition=Q(source_sha256__regex='^[0-9a-f]{64}$'), name='effect_journal_source_digest'),
        ]


class Attempts(models.Model):
    pk = models.CompositePrimaryKey('journal', 'attempt')
    journal = models.ForeignKey(Journals, on_delete=models.DO_NOTHING, db_column='journal', db_index=False)
    attempt = models.UUIDField()
    body = models.TextField()
    phase = models.TextField()
    exclusion = models.TextField(null=True)
    terminal = models.TextField(null=True)
    recorded_at = models.FloatField()

    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'phase', 'exclusion', 'terminal'})

    class Meta:
        db_table = 'attempts'
        constraints = [
            models.CheckConstraint(condition=Q(phase__in=('planned', 'reserving', 'reserved', 'started', 'recovering', 'terminal')), name='effect_journal_phase'),
            models.CheckConstraint(condition=(Q(phase='terminal', terminal__isnull=False) | (~Q(phase='terminal') & Q(terminal__isnull=True))), name='effect_journal_terminal'),
        ]
        indexes = [models.Index(fields=('journal', 'recorded_at', 'attempt'), name='effect_journal_expiry')]


class Reconciliations(models.Model):
    pk = models.CompositePrimaryKey('journal', 'reconciliation')
    journal = models.ForeignKey(Journals, on_delete=models.DO_NOTHING, db_column='journal', db_index=False)
    reconciliation = models.UUIDField()
    attempt = models.UUIDField()
    body = models.TextField()

    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'reconciliations'
        indexes = [models.Index(fields=('journal', 'attempt'), name='effect_journal_reconcile')]
