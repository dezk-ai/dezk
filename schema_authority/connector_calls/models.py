"""Connector call observations; loaded only by operator schema tooling."""
from django.db import models
from django.db.models import Q
from django.db.models.functions import Cast
from django.db.models.fields.json import KeyTextTransform


class Configuration(models.Model):
    singleton = models.BooleanField(primary_key=True, db_default=True)
    database_identity = models.UUIDField()
    store = models.UUIDField()
    epoch = models.BigIntegerField()
    schema_version = models.SmallIntegerField(db_default=2)
    runtime_role = models.TextField()
    next_id = models.BigIntegerField(db_default=0)

    runtime_privileges = frozenset({'SELECT'})
    runtime_updates = frozenset({'next_id'})

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.CheckConstraint(condition=Q(singleton=True), name='call_binding_singleton'),
            models.CheckConstraint(condition=Q(epoch__gt=0), name='call_binding_epoch'),
            models.CheckConstraint(condition=Q(schema_version=2), name='call_binding_version'),
            models.CheckConstraint(condition=Q(next_id__gte=0), name='call_binding_counter'),
        ]


class Calls(models.Model):
    id = models.BigIntegerField(primary_key=True)
    recorded_at = models.FloatField()
    tenant = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    dispatch = models.TextField()
    provider = models.TextField()
    operation = models.TextField()
    arguments = models.TextField()
    outcome = models.TextField()
    failure = models.TextField(null=True)
    citation = models.TextField(null=True)
    truncated = models.SmallIntegerField()
    result = models.TextField(null=True)
    result_sha256 = models.TextField(null=True)
    audit_event = models.TextField()
    grant_handle = models.TextField(null=True)

    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'calls'
        constraints = [
            models.CheckConstraint(condition=Q(id__gt=0), name='call_positive_id'),
            models.CheckConstraint(condition=Q(truncated__in=(0, 1)), name='call_truncation_flag'),
            models.CheckConstraint(condition=Q(outcome__in=('read', 'empty', 'denied', 'throttled',
                'credential-expired', 'provider-failed', 'unknown', 'written', 'repeat-skipped')), name='call_closed_outcome'),
        ]
        indexes = [
            models.Index(fields=['tenant', 'subject', 'id'], name='calls_owner'),
            models.Index(fields=['recorded_at'], name='calls_retention'),
            models.Index(fields=['tenant', 'subject', 'grant_handle', 'id'], name='calls_grant_health'),
        ]


class Usage(models.Model):
    pk = models.CompositePrimaryKey('day', 'tenant', 'provider', 'subject')
    day = models.TextField()
    tenant = models.TextField()
    provider = models.TextField()
    subject = models.TextField()
    units = models.BigIntegerField()
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    runtime_updates = frozenset({'units'})

    class Meta:
        db_table = 'usage'
        constraints = [models.CheckConstraint(condition=Q(units__gt=0), name='quota_positive_units')]


class WebSearchUsage(models.Model):
    pk = models.CompositePrimaryKey('day', 'tenant')
    day = models.TextField()
    tenant = models.TextField()
    units = models.BigIntegerField()

    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'units'})

    class Meta:
        db_table = 'web_search_usage'
        constraints = [models.CheckConstraint(condition=Q(units__gte=0), name='search_nonnegative_units')]


class ProviderOperation(models.Model):
    id = models.BigIntegerField(primary_key=True)
    request = models.TextField(unique=True)
    nonce = models.TextField(unique=True)
    revision = models.BigIntegerField(db_default=1)
    owner = models.TextField()
    run = models.TextField()
    value = models.TextField()
    context = models.TextField(null=True)
    recorded_at = models.FloatField()
    expires_at = models.FloatField()
    state = models.TextField(db_default='waiting')
    decision = models.TextField(null=True)
    audit_event = models.TextField(unique=True)
    outcome = models.TextField(null=True)
    kind = models.TextField()
    review = models.TextField(null=True)
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    # Owner decision Q58: the open instances do not let the runtime role write ``review``. Only the
    # instance of an extension's member adds that right (workspaces.runtime_postgresql_schema.runtime_rights).
    runtime_updates = frozenset({'state', 'decision', 'outcome'})

    class Meta:
        db_table = 'provider_operations'
        constraints = [
            models.CheckConstraint(condition=Q(id__gt=0), name='mcp_proposal_positive_id'),
            models.CheckConstraint(condition=Q(revision__gt=0), name='mcp_proposal_revision'),
            models.CheckConstraint(condition=Q(expires_at__gte=models.F('recorded_at')), name='mcp_proposal_window'),
            models.CheckConstraint(condition=Q(state__in=('waiting','approved','denied','expired','refused','attempted','completed')),
                                   name='mcp_proposal_state'),
            models.CheckConstraint(condition=Q(kind='mcp',review__isnull=True) |
                Q(kind='google',context__isnull=False,state__in=('waiting','approved','denied','attempted','completed')),
                name='provider_operation_shape'),
        ]
        indexes = [
            models.Index(fields=['kind','owner','id'], name='provider_operation_listing'),
            models.Index(fields=['kind','owner','run','state','id'], name='provider_operation_completed'),
            models.Index('kind',KeyTextTransform('tenant',Cast('owner',models.JSONField())),'id',
                         name='provider_operation_activity'),
        ]


class GoogleApprovalRule(models.Model):
    id = models.TextField(primary_key=True)
    owner = models.TextField()
    scope = models.TextField()
    created_at = models.FloatField()
    active = models.BooleanField(db_default=True)
    approval = models.ForeignKey(ProviderOperation,to_field='nonce',db_column='approval',on_delete=models.PROTECT)
    # Owner decision Q58 (docs/editions.md): an extension's instance holds these rules. The table, its trigger and the
    # matching arm of ``provider_operation_shape`` stay in each instance for one release, so that the catalog
    # fingerprint does not change and the release before can grant them again after a rollback. The open instances
    # grant the runtime role no right on the table (migration 0010); the extension adds the rights of its instance
    # (workspaces.runtime_postgresql_schema.runtime_rights).
    runtime_privileges = frozenset()
    runtime_updates = frozenset()

    class Meta:
        db_table = 'google_approval_rules'
        indexes = [models.Index(fields=['owner','active','created_at'],name='google_rules_owner')]
