"""Canonical host-model-gate schema; operator tooling only."""
from django.db import models
from django.db.models import Q


class Gate(models.Model):
    singleton = models.BooleanField(primary_key=True, db_default=True)
    database_identity = models.UUIDField()
    store = models.UUIDField()
    epoch = models.BigIntegerField()
    schema_version = models.SmallIntegerField()
    runtime_role = models.TextField()
    service_uid = models.BigIntegerField()
    lock_device = models.BigIntegerField()
    lock_inode = models.BigIntegerField()
    # 0 idle, 1 a model call was attempted and has no terminal (crash quarantine), 2 a fresh store with
    # no attempt recorded: the first holder of the exclusive gate lock clears 2 to 0.
    busy = models.BigIntegerField()

    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset(['busy'])

    class Meta:
        db_table = 'gate'
        constraints = [
            models.CheckConstraint(condition=(Q(singleton=True)), name='host_model_gate_c0'),
            models.CheckConstraint(condition=(Q(epoch__gt=0)), name='host_model_gate_c1'),
            models.CheckConstraint(condition=(Q(schema_version=2)), name='host_model_gate_c2'),
            models.CheckConstraint(condition=(Q(service_uid__gt=0,service_uid__lt=4294967295)), name='host_model_gate_c3'),
            models.CheckConstraint(condition=(Q(lock_device__gte=0)), name='host_model_gate_c4'),
            models.CheckConstraint(condition=(Q(lock_inode__gt=0)), name='host_model_gate_c5'),
            models.CheckConstraint(condition=(Q(busy__in=(0,1,2))), name='host_model_gate_c6'),
        ]
