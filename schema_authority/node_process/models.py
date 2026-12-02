"""Operator-only authority for one complete node process metadata domain."""
from django.db import models
from django.db.models import Q


class Configuration(models.Model):
    store = models.UUIDField(primary_key=True)
    database_identity = models.UUIDField()
    schema_version = models.IntegerField()
    epoch = models.BigIntegerField()
    runtime_role = models.TextField()
    node = models.UUIDField()
    launch_binding = models.TextField()

    runtime_privileges = frozenset({'SELECT'})
    # Row admission requires UPDATE; the migration keeps the value immutable.
    runtime_updates = frozenset({'launch_binding'})

    class Meta:
        db_table = 'configuration'
        constraints = [models.CheckConstraint(condition=Q(schema_version=2), name='node_process_version'),
                       models.CheckConstraint(condition=Q(epoch__gt=0), name='node_process_epoch')]


class Authorities(models.Model):
    tenant = models.UUIDField(primary_key=True)
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    binding = models.TextField()
    required_revision = models.BigIntegerField()
    candidate = models.BinaryField(null=True)

    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    runtime_updates = frozenset({'required_revision', 'candidate'})

    class Meta:
        db_table = 'authorities'
        constraints = [models.CheckConstraint(condition=Q(required_revision__gte=0), name='node_authority_revision')]


class ServiceGroups(models.Model):
    role = models.TextField(primary_key=True)
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    identity = models.UUIDField(unique=True)
    service = models.TextField()
    incarnation = models.UUIDField(null=True)
    drain = models.UUIDField(null=True)

    # Owner decision Q59 (docs/editions.md): the core binds and drains no group, so its runtime role only reads them
    # (migration 0006); an extension adds the writes, the two updates
    # (workspaces.runtime_postgresql_schema.runtime_rights). The rows stay here: the dispatch reads the drain and the
    # seal in the transaction that admits a run, so the two checks stay in one store.
    runtime_privileges = frozenset({'SELECT'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'service_groups'
        constraints = [models.CheckConstraint(condition=Q(role__in=('dispatch', 'model', 'dispatcher')), name='node_group_role'),
                       models.CheckConstraint(condition=Q(drain__isnull=True) | Q(incarnation__isnull=False), name='node_group_drain')]


class Runs(models.Model):
    run = models.UUIDField(primary_key=True)
    owner = models.TextField(null=True)
    generation = models.BigIntegerField(null=True)
    claim = models.TextField()
    grant = models.TextField()
    retired = models.BooleanField()
    # ADR 0281 amendment of 2026-11-12 (decision G): when the run retired, in epoch seconds. A retired row
    # is the fence against a second admit of its run; it may go an hour later (the delete guard of 0004).
    retired_at = models.FloatField(null=True)

    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'owner', 'generation', 'claim', 'grant', 'retired', 'retired_at'})

    class Meta:
        db_table = 'runs'
        constraints = [models.CheckConstraint(
            condition=(Q(owner__isnull=False, generation__isnull=False, generation__gte=1) |
                       Q(owner__isnull=True, generation__isnull=True, claim='{}', grant='{}', retired=True)),
            name='node_run_scope')]
        indexes = [models.Index(fields=('owner', 'generation', 'run'), name='node_run_owner_generation'),
                   models.Index(fields=('retired_at',), name='node_run_retired_at', condition=Q(retired=True))]


class GenerationSeals(models.Model):
    pk = models.CompositePrimaryKey('group', 'owner', 'generation')
    group = models.ForeignKey(ServiceGroups, on_delete=models.DO_NOTHING, db_column='group_role', db_index=False)
    owner = models.TextField()
    generation = models.BigIntegerField()
    command = models.UUIDField()
    incarnation = models.UUIDField()

    # Note: the core seals no generation, so its runtime role only reads seals; an extension adds the
    # writes.
    runtime_privileges = frozenset({'SELECT'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'generation_seals'
        constraints = [models.CheckConstraint(condition=Q(generation__gte=1), name='node_seal_generation')]


# Owner decision Q54 (docs/editions.md): the activities of the node broker roles are in the commercial node activity
# member. Migration 0005 removes the ``activities`` model and its runtime grants; its empty table stays for one release,
# so that a rollback to the release before finds the catalog that it checks.
