"""Canonical alert-notifier schema; operator tooling only."""
from django.db import models
from django.db.models import Q


class Configuration(models.Model):
    store = models.UUIDField(primary_key=True)
    database_identity = models.UUIDField()
    schema_version = models.SmallIntegerField()
    epoch = models.BigIntegerField()
    runtime_role = models.TextField()
    next_position = models.BigIntegerField(db_default=0)
    singleton = models.BooleanField(db_default=True)

    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset(['next_position'])

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.UniqueConstraint(fields=['singleton'], name='alert_noti_configuratio_u0'),
            models.CheckConstraint(condition=(Q(schema_version=2)), name='alert_noti_configuratio_c0'),
            models.CheckConstraint(condition=(Q(epoch__gt=0)), name='alert_noti_configuratio_c1'),
            models.CheckConstraint(condition=(Q(next_position__gte=0)), name='alert_noti_configuratio_c2'),
            models.CheckConstraint(condition=(Q(singleton=True)), name='alert_noti_configuratio_c3'),
        ]

class Subscriptions(models.Model):
    pk = models.CompositePrimaryKey('tenant','subject','device')
    tenant = models.TextField()
    subject = models.TextField()
    device = models.TextField()
    endpoint = models.TextField()
    p256dh = models.TextField()
    auth = models.TextField()
    session = models.TextField()
    created = models.FloatField()
    expires = models.FloatField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['auth', 'endpoint', 'expires', 'p256dh', 'session'])

    class Meta:
        db_table = 'subscriptions'

class Events(models.Model):
    id = models.TextField(primary_key=True)
    source = models.TextField()
    source_row = models.BigIntegerField()
    tenant = models.TextField()
    subject = models.TextField()
    kind = models.TextField()
    conversation = models.TextField(null=True)
    created = models.FloatField()
    text = models.TextField(null=True)
    markdown = models.TextField(null=True)
    severity = models.TextField(null=True)
    read_at = models.FloatField(null=True)
    resolved_at = models.FloatField(null=True)
    routine = models.TextField(null=True)
    grant_handle = models.TextField(null=True)
    position = models.BigIntegerField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['read_at', 'resolved_at'])

    class Meta:
        db_table = 'events'
        constraints = [
            models.UniqueConstraint(fields=['position'], name='alert_noti_events_u0'),
            models.UniqueConstraint(fields=['source', 'source_row'], name='alert_noti_events_u1'),
            models.CheckConstraint(condition=(Q(position__gt=0)), name='alert_noti_events_c0'),
        ]
        indexes = [
            models.Index(fields=['tenant', 'subject', '-position'], name='alert_owner_history'),
        ]

class Deliveries(models.Model):
    pk = models.CompositePrimaryKey('event','device')
    event = models.TextField()
    tenant = models.TextField()
    subject = models.TextField()
    device = models.TextField()
    attempts = models.IntegerField()
    next_at = models.FloatField()
    state = models.TextField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['attempts', 'next_at', 'state'])

    class Meta:
        db_table = 'deliveries'
        constraints = [
            models.CheckConstraint(condition=(Q(attempts__gte=0)), name='alert_noti_deliveries_c0'),
            models.CheckConstraint(condition=(Q(state__in=('pending','sent','ended','failed'))), name='alert_noti_deliveries_c1'),
        ]
        indexes = [
            models.Index(fields=['next_at'], name='alert_due', condition=Q(state='pending')),
        ]

class Cursors(models.Model):
    source = models.TextField(primary_key=True)
    position = models.BigIntegerField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['position'])

    class Meta:
        db_table = 'cursors'
