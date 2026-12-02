"""Canonical network-observation schema; operator tooling only."""
from django.db import models
from django.db.models import Q, F
from django.db.models.functions import Length

models.TextField.register_lookup(Length)


class Configuration(models.Model):
    store = models.UUIDField(primary_key=True)
    database_identity = models.UUIDField()
    schema_version = models.IntegerField()
    capacity = models.BigIntegerField()
    runtime_role = models.TextField()

    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset([])

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.CheckConstraint(condition=(Q(schema_version=2)), name='network_ob_configuratio_c0'),
            models.CheckConstraint(condition=(Q(capacity__gt=0)), name='network_ob_configuratio_c1'),
        ]

class TenantLocks(models.Model):
    pk = models.CompositePrimaryKey('store','tenant')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    tenant = models.TextField()

    runtime_privileges = frozenset(['INSERT', 'SELECT', 'UPDATE'])
    runtime_updates = frozenset([])

    class Meta:
        db_table = 'tenant_locks'
        constraints = [
            models.CheckConstraint(condition=(Q(tenant__regex='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')), name='network_ob_tenant_locks_c0'),
        ]

class Observations(models.Model):
    pk = models.CompositePrimaryKey('store','tenant','subject','policy_revision','policy_digest','kind','destination','reason')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    tenant = models.TextField()
    subject = models.TextField()
    policy_revision = models.BigIntegerField()
    policy_digest = models.TextField()
    kind = models.TextField()
    destination = models.TextField()
    reason = models.TextField()
    count = models.BigIntegerField()
    first_seen = models.BigIntegerField()
    last_seen = models.BigIntegerField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['count', 'last_seen'])

    class Meta:
        db_table = 'observations'
        constraints = [
            models.CheckConstraint(condition=(Q(tenant__regex='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')), name='network_ob_observations_c0'),
            models.CheckConstraint(condition=(Q(policy_revision__gt=0)), name='network_ob_observations_c1'),
            models.CheckConstraint(condition=(Q(policy_digest__regex='^[0-9a-f]{64}$')), name='network_ob_observations_c2'),
            models.CheckConstraint(condition=(Q(count__gt=0)), name='network_ob_observations_c3'),
            models.CheckConstraint(condition=(Q(first_seen__gte=0,first_seen__lt=1099511627776)), name='network_ob_observations_c4'),
            models.CheckConstraint(condition=(Q(last_seen__gte=F('first_seen'),last_seen__lt=1099511627776)), name='network_ob_observations_c5'),
            models.CheckConstraint(condition=(Q(kind='overflow',subject='',destination='',reason='') | Q(kind__in=('hostname','address'),subject__regex='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',destination__length__gte=1,destination__length__lte=260,destination__regex='^[a-z0-9.:*-]+$',reason__regex='^[a-z][a-z-]{0,31}$')), name='network_ob_observations_c6'),
        ]
        indexes = [
            models.Index(fields=['store', 'tenant', 'policy_revision', 'last_seen'], name='observations_report'),
            models.Index(fields=['store', 'last_seen'], name='observations_expiry'),
        ]
