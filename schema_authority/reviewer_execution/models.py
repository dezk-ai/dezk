"""Canonical reviewer-execution schema; operator tooling only."""
from django.db import models
from django.db.models import Q, F


class Configuration(models.Model):
    singleton = models.BooleanField(primary_key=True, db_default=True)
    database_identity = models.UUIDField()
    service_store = models.UUIDField()
    epoch = models.BigIntegerField()
    schema_version = models.SmallIntegerField()
    runtime_role = models.TextField()

    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset([])

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.CheckConstraint(condition=(Q(singleton=True)), name='reviewer_e_configuratio_c0'),
            models.CheckConstraint(condition=(Q(epoch__gt=0)), name='reviewer_e_configuratio_c1'),
            models.CheckConstraint(condition=(Q(schema_version=2)), name='reviewer_e_configuratio_c2'),
        ]

class Account(models.Model):
    store = models.UUIDField(primary_key=True)
    identity = models.TextField()
    initial_budget = models.BigIntegerField()
    available = models.BigIntegerField()
    capacity = models.BigIntegerField()
    performance_enabled = models.BooleanField()
    lifecycle_binding = models.TextField(null=True)
    execution_provenance = models.TextField(null=True)
    closed_at = models.FloatField(null=True)
    retired_at = models.FloatField(null=True)
    cleanup_page = models.BigIntegerField(db_default=0)
    cleanup_result = models.TextField(null=True)
    cleanup_acknowledged = models.BooleanField(db_default=True)

    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset(['available', 'closed_at', 'retired_at', 'cleanup_page', 'cleanup_result', 'cleanup_acknowledged'])

    class Meta:
        db_table = 'account'
        constraints = [
            models.CheckConstraint(condition=Q(closed_at__isnull=True, retired_at__isnull=True) | Q(closed_at__gte=0, retired_at__isnull=True) | Q(closed_at__gte=0, retired_at__gte=F('closed_at')), name='reviewer_e_lifecycle_time'),
            models.CheckConstraint(condition=Q(cleanup_page__gte=0), name='reviewer_e_cleanup_page'),
            models.CheckConstraint(condition=(Q(identity__regex='^[0-9a-f]{64}$')), name='reviewer_e_account_c0'),
            models.CheckConstraint(condition=(Q(initial_budget__gte=0)), name='reviewer_e_account_c1'),
            models.CheckConstraint(condition=(Q(available__gte=0, available__lte=F('initial_budget'))), name='reviewer_e_account_c2'),
            models.CheckConstraint(condition=(Q(capacity__gte=0)), name='reviewer_e_account_c3'),
        ]

class Reviews(models.Model):
    pk = models.CompositePrimaryKey('store','nonce')
    store = models.ForeignKey('Account', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    nonce = models.TextField()
    digest = models.TextField()
    state = models.TextField()
    reserved = models.BigIntegerField()
    charged = models.BigIntegerField()
    result = models.TextField(null=True)
    usage = models.TextField(null=True)
    terminal = models.BigIntegerField()
    performance = models.TextField(null=True)
    performance_bound = models.BigIntegerField(db_default=0)
    audit_acknowledgement = models.TextField(null=True)

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    # docs/editions.md: the core writes no audit acknowledgement and no review performance, so an extension
    # adds those three updates (workspaces.runtime_postgresql_schema.runtime_rights, migration 0008). The columns
    # and the preserve_audit_acknowledgement trigger stay shared schema until an internal issue: the extension's writes need
    # the trigger, and both editions share one catalog fingerprint.
    runtime_updates = frozenset(['charged', 'result', 'state', 'terminal', 'usage'])

    class Meta:
        db_table = 'reviews'
        constraints = [
            models.CheckConstraint(condition=(Q(state__in=('reserved','unknown','completed','denied','failed'))), name='reviewer_e_reviews_c0'),
            models.CheckConstraint(condition=(Q(reserved__gte=0)), name='reviewer_e_reviews_c1'),
            models.CheckConstraint(condition=(Q(charged__gte=0, charged__lte=F('reserved'))), name='reviewer_e_reviews_c2'),
            models.CheckConstraint(condition=(Q(terminal__in=(0,1))), name='reviewer_e_reviews_c3'),
            models.CheckConstraint(condition=(Q(performance_bound__in=(0,1))), name='reviewer_e_reviews_c4'),
        ]
