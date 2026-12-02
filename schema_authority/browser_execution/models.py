"""Operator-only browser evidence models; runtime code uses generated records."""
from django.db import models
from django.db.models import Q


class Configuration(models.Model):
    store = models.UUIDField(primary_key=True)
    database_identity = models.UUIDField()
    schema_version = models.SmallIntegerField()
    epoch = models.BigIntegerField()
    runtime_role = models.TextField()
    singleton = models.BooleanField(db_default=True, unique=True)
    runtime_privileges = frozenset({'SELECT'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'configuration'
        constraints = [models.CheckConstraint(condition=Q(schema_version=1), name='browser_config_version'),
            models.CheckConstraint(condition=Q(epoch__gt=0), name='browser_config_epoch'),
            models.CheckConstraint(condition=Q(singleton=True), name='browser_config_singleton')]


class Namespaces(models.Model):
    namespace = models.UUIDField(primary_key=True)
    epoch = models.BigIntegerField()
    tenant = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    run = models.TextField()
    generation = models.BigIntegerField()
    statement = models.TextField()
    review_capacity = models.BigIntegerField()
    policy_capacity = models.BigIntegerField()
    closed_at = models.FloatField(null=True)
    retired_at = models.FloatField(null=True)
    cleanup_page = models.BigIntegerField(db_default=0)
    cleanup_result = models.TextField(null=True)
    cleanup_acknowledged = models.BooleanField(db_default=True)
    runtime_privileges = frozenset({'SELECT','INSERT'})
    runtime_updates = frozenset({'closed_at','retired_at','cleanup_page','cleanup_result','cleanup_acknowledged'})

    class Meta:
        db_table = 'namespaces'
        constraints = [models.CheckConstraint(condition=Q(epoch__gt=0), name='browser_namespace_epoch'),
            models.UniqueConstraint(fields=['tenant','subject','workspace','run','generation'], name='browser_namespace_owner'),
            models.CheckConstraint(condition=Q(generation__gte=0), name='browser_namespace_generation'),
            models.CheckConstraint(condition=Q(review_capacity=4096,policy_capacity=128), name='browser_namespace_capacities'),
            models.CheckConstraint(condition=Q(cleanup_page__gte=0), name='browser_namespace_page'),
            models.CheckConstraint(condition=Q(retired_at__isnull=True)|Q(closed_at__isnull=False), name='browser_retired_closed')]


class Reviews(models.Model):
    pk = models.CompositePrimaryKey('namespace','request')
    namespace = models.ForeignKey(Namespaces,on_delete=models.DO_NOTHING,db_column='namespace',db_index=False)
    request = models.TextField()
    binding_digest = models.TextField()
    proposal = models.TextField()
    proposal_digest = models.TextField()
    result = models.TextField()
    result_digest = models.TextField()
    state = models.TextField(db_default='reviewed')
    response = models.TextField(null=True)
    recorded_at = models.FloatField()
    audit_prepared = models.TextField(null=True)
    audit_acknowledgement = models.TextField(null=True)
    runtime_privileges = frozenset({'SELECT','INSERT','DELETE'})
    runtime_updates = frozenset({'state','response','audit_prepared','audit_acknowledgement'})

    class Meta:
        db_table = 'reviews'
        constraints = [models.CheckConstraint(condition=Q(state__in=['reviewed','attempted','created','denied','unknown','abandoned']), name='browser_review_state')]
        indexes = [models.Index(fields=['namespace','recorded_at','request'],name='browser_review_retention')]


class PolicyDecisions(models.Model):
    pk = models.CompositePrimaryKey('namespace','request')
    namespace = models.ForeignKey(Namespaces,on_delete=models.DO_NOTHING,db_column='namespace',db_index=False)
    request = models.TextField()
    policy_input = models.TextField()
    policy_input_digest = models.TextField()
    decision = models.TextField(null=True)
    result_digest = models.TextField(null=True)
    state = models.TextField()
    outcome = models.TextField(null=True)
    recorded_at = models.FloatField()
    abandoned = models.BooleanField(db_default=False)
    runtime_privileges = frozenset({'SELECT','INSERT','DELETE'})
    runtime_updates = frozenset({'decision','result_digest','state','outcome','abandoned'})

    class Meta:
        db_table = 'policy_decisions'
        constraints = [models.CheckConstraint(condition=Q(state__in=['reserved','decided','finished']), name='browser_policy_state')]
        indexes = [models.Index(fields=['namespace','recorded_at','request'],name='browser_policy_retention')]
