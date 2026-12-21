"""Canonical controller metadata; loaded by operator tooling only."""
from django.db import models
from django.db.models import Q


class Configuration(models.Model):
    store = models.UUIDField(primary_key=True)
    database_identity = models.UUIDField()
    singleton = models.BooleanField(unique=True, db_default=True)
    schema_version = models.SmallIntegerField()
    epoch = models.BigIntegerField()
    runtime_role = models.TextField()
    policy_capacity = models.BigIntegerField(db_default=2097152)  # An internal issue, ADR 0227 section 3
    repair_capacity = models.BigIntegerField(db_default=1024)
    runtime_privileges = frozenset(['SELECT'])
    # PostgreSQL FOR UPDATE needs one UPDATE column; the migration guard
    # keeps this fixed capacity immutable even for the owning runtime role.
    runtime_updates = frozenset(['policy_capacity'])
    class Meta:
        db_table = 'configuration'
        constraints = [models.CheckConstraint(condition=Q(singleton=True, schema_version=2, epoch__gt=0, policy_capacity__gte=65536, repair_capacity=1024), name='controller_configuration_c0')]


class FleetAdmission(models.Model):
    store = models.OneToOneField(Configuration, primary_key=True, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    identity = models.UUIDField()
    incarnation = models.UUIDField(null=True)
    drain = models.UUIDField(null=True)
    next_turn_position = models.BigIntegerField(db_default=0)
    # docs/editions.md: the core admission advances next_turn_position; it binds and drains no fleet, so an
    # extension adds the incarnation and drain updates (workspaces.runtime_postgresql_schema.runtime_rights,
    # migration 0016).
    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset(['next_turn_position'])
    class Meta:
        db_table = 'fleet_admission'
        constraints = [models.CheckConstraint(condition=Q(next_turn_position__gte=0), name='controller_fleet_admission_c0'),
                       models.CheckConstraint(condition=Q(drain__isnull=True) | Q(incarnation__isnull=False), name='controller_fleet_admission_c1')]


class Workspaces(models.Model):
    pk = models.CompositePrimaryKey('store', 'workspace')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    workspace = models.TextField()
    owner = models.TextField()
    generation = models.BigIntegerField()
    slot = models.TextField(null=True)
    kind = models.TextField(null=True)
    # ADR 0316: the turn of a bot slot; NULL when the slot is the turn's own identifier (its first attempt).
    turn = models.TextField(null=True)
    runtime_privileges = frozenset(['INSERT', 'SELECT'])
    runtime_updates = frozenset(['generation', 'slot', 'kind', 'turn'])
    class Meta:
        db_table = 'workspaces'
        constraints = [models.CheckConstraint(condition=Q(generation__gte=0), name='controller_workspaces_c0'),
                       models.CheckConstraint(condition=Q(slot__isnull=True, kind__isnull=True) | Q(slot__isnull=False, kind__in=['desktop', 'bot', 'repair']), name='controller_workspaces_c1')]


class Turns(models.Model):
    pk = models.CompositePrimaryKey('store', 'id')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    id = models.TextField()
    owner = models.TextField()
    context = models.TextField()
    state = models.TextField()
    position = models.BigIntegerField()
    conversation = models.TextField(null=True)
    diagnostic = models.TextField(null=True)
    member_cancellation_prior = models.BigIntegerField(null=True)
    administrator_cancellation_prior = models.BigIntegerField(null=True)
    # ADR 0316: the closed resume record {attempt, reason, since} of a turn that a restart interrupted.
    resume = models.TextField(null=True)
    # ADR 0316 phase 2: the job of which this turn is one attempt; NULL for a turn without a job record.
    job = models.TextField(null=True)
    runtime_privileges = frozenset(['INSERT', 'SELECT'])
    runtime_updates = frozenset(['state', 'diagnostic', 'member_cancellation_prior', 'administrator_cancellation_prior',
                                 'resume'])
    class Meta:
        db_table = 'turns'
        constraints = [models.UniqueConstraint(fields=['store', 'position'], name='controller_turns_u0'),
                       models.CheckConstraint(condition=Q(position__gt=0), name='controller_turns_c0'),
                       models.CheckConstraint(condition=Q(state__in=['queued', 'admitted', 'canceling', 'canceled', 'retired']), name='controller_turns_c1'),
                       models.CheckConstraint(condition=Q(member_cancellation_prior__isnull=True) | Q(member_cancellation_prior__in=[0, 1]), name='controller_turns_c2'),
                       models.CheckConstraint(condition=Q(administrator_cancellation_prior__isnull=True) | Q(administrator_cancellation_prior__in=[0, 1]), name='controller_turns_c3')]
        indexes = [models.Index(fields=['store', 'owner', 'state', 'position'], name='controller_turns_queue'),
                   models.Index(fields=['store', 'owner', 'conversation', 'position'], name='controller_turns_conversation')]


class RepairClaims(models.Model):
    pk = models.CompositePrimaryKey('store', 'workspace', 'command')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    workspace = models.TextField()
    command = models.TextField()
    owner = models.TextField()
    generation = models.BigIntegerField()
    context = models.TextField()
    runtime_privileges = frozenset(['INSERT', 'SELECT', 'DELETE'])
    runtime_updates = frozenset(['generation'])
    class Meta:
        db_table = 'repair_claims'
        constraints = [models.CheckConstraint(condition=Q(generation__gte=0), name='controller_repair_claims_c0')]


class RepairReleases(models.Model):
    pk = models.CompositePrimaryKey('store', 'workspace', 'command')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    workspace = models.TextField()
    command = models.TextField()
    owner = models.TextField()
    result = models.TextField()
    runtime_privileges = frozenset(['INSERT', 'SELECT'])
    runtime_updates = frozenset()
    class Meta:
        db_table = 'repair_releases'


class CoexistingBots(models.Model):
    pk = models.CompositePrimaryKey('store', 'workspace')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    workspace = models.TextField()
    owner = models.TextField()
    generation = models.BigIntegerField()
    slot = models.TextField()
    context = models.TextField()
    # ADR 0316: the turn of the slot; NULL when the slot is the turn's own identifier.
    turn = models.TextField(null=True)
    runtime_privileges = frozenset(['INSERT', 'SELECT', 'DELETE'])
    runtime_updates = frozenset()
    class Meta:
        db_table = 'coexisting_bots'
        constraints = [models.UniqueConstraint(fields=['store', 'slot'], name='controller_coexisting_bots_u0'),
                       models.CheckConstraint(condition=Q(generation__gte=1), name='controller_coexisting_bots_c0')]


class ParallelBots(models.Model):
    """ADR 0300 step 4: the extra bot slots of a workspace whose primary slot holds a bot.
    A busy conversation is one with an admitted or canceling turn; a row never changes."""
    pk = models.CompositePrimaryKey('store', 'slot')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    workspace = models.TextField()
    owner = models.TextField()
    generation = models.BigIntegerField()
    slot = models.TextField()
    context = models.TextField()
    # ADR 0316: the turn of the slot; NULL when the slot is the turn's own identifier.
    turn = models.TextField(null=True)
    runtime_privileges = frozenset(['INSERT', 'SELECT', 'DELETE'])
    runtime_updates = frozenset()
    class Meta:
        db_table = 'parallel_bots'
        indexes = [models.Index(fields=['store', 'workspace'], name='controller_parallel_bots_ws')]
        constraints = [models.CheckConstraint(condition=Q(generation__gte=1), name='controller_parallel_bots_c0')]


JOB_KINDS = ['turn', 'background', 'event', 'goal']
JOB_STATES = ['queued', 'running', 'resume_pending', 'finished', 'failed', 'stopped', 'expired']


class Jobs(models.Model):
    """ADR 0316 phase 2: one durable unit of agent work; each attempt is one turn.
    The record holds no conversation text, tool result or model output: content stays in the content service,
    and rounds stay in the model ledger. Its fixed columns never change, and an ended job never changes."""
    pk = models.CompositePrimaryKey('store', 'id')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    id = models.TextField()
    owner = models.TextField()
    agent = models.TextField()
    origin_conversation = models.TextField()
    # The hidden conversation of the job's task and transcript in the content service.
    conversation = models.TextField(null=True)
    kind = models.TextField()
    state = models.TextField()
    attempts = models.BigIntegerField(db_default=0)
    # The closed limits {run_seconds, spend_micros, rounds} that trusted host code writes.
    limits = models.TextField()
    trigger_key = models.TextField(null=True)
    created = models.FloatField()
    started = models.FloatField(null=True)
    ended = models.FloatField(null=True)
    # A closed diagnostics catalog code of an ended job.
    outcome = models.TextField(null=True)
    runtime_privileges = frozenset(['INSERT', 'SELECT', 'DELETE'])
    runtime_updates = frozenset(['conversation', 'state', 'attempts', 'started', 'ended', 'outcome'])
    class Meta:
        db_table = 'jobs'
        constraints = [models.CheckConstraint(condition=Q(kind__in=JOB_KINDS), name='controller_jobs_c0'),
                       models.CheckConstraint(condition=Q(state__in=JOB_STATES), name='controller_jobs_c1'),
                       models.CheckConstraint(condition=Q(attempts__gte=0, created__gt=0), name='controller_jobs_c2'),
                       models.CheckConstraint(condition=(
                           Q(state__in=['finished', 'failed', 'stopped', 'expired'], ended__isnull=False)
                           | Q(state__in=['queued', 'running', 'resume_pending'], ended__isnull=True)),
                           name='controller_jobs_c3')]
        indexes = [models.Index(fields=['store', 'owner', 'agent', 'state'], name='controller_jobs_agent'),
                   models.Index(fields=['store', 'ended'], name='controller_jobs_retention')]


class PolicyDecisions(models.Model):
    pk = models.CompositePrimaryKey('store', 'request')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    request = models.TextField()
    policy_input = models.TextField()
    policy_input_digest = models.TextField()
    decision = models.TextField(null=True)
    result_digest = models.TextField(null=True)
    state = models.TextField()
    outcome = models.TextField(null=True)
    recorded_at = models.FloatField()
    runtime_privileges = frozenset(['INSERT', 'SELECT', 'DELETE'])
    runtime_updates = frozenset(['decision', 'result_digest', 'state', 'outcome'])
    class Meta:
        db_table = 'policy_decisions'
        constraints = [models.CheckConstraint(condition=Q(state__in=['reserved', 'decided', 'finished'], recorded_at__gte=0), name='controller_policy_decisions_c0')]
        indexes = [models.Index(fields=['store', 'state', 'recorded_at'], name='controller_policy_retention')]


class RepairAuditEvents(models.Model):
    pk = models.CompositePrimaryKey('store', 'event')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    event = models.TextField()
    request = models.TextField()
    binding = models.TextField()
    binding_digest = models.TextField()
    status = models.TextField()
    reason = models.TextField(null=True)
    runtime_privileges = frozenset(['INSERT', 'SELECT'])
    runtime_updates = frozenset(['status', 'reason'])
    class Meta:
        db_table = 'repair_audit_events'
        constraints = [
            models.UniqueConstraint(fields=['store', 'request'], name='controller_repair_audit_request'),
            models.CheckConstraint(condition=(
                Q(status='reserved', reason__isnull=True)
                | Q(status='completed', reason='completed')
                | Q(status='unresolved', reason='unknown')
                | Q(status='failed', reason__in=[
                    'invalid_request', 'revision_conflict', 'missing_authority',
                    'active_lease', 'audit_unavailable', 'incompatible_home',
                    'replacement_failed', 'readiness_failed', 'fenced'])
            ) & (Q(status='reserved') | Q(reason__isnull=False)), name='controller_repair_audit_outcome'),
        ]


# Shared schema (docs/editions.md): the host link rows of an install with more than one host (ADR 0246); open code reads
# none of them. Placement names a computer's home host for routing; it is not an access authority.
# The core runtime role has no right on the four host link tables (migration 0016); an extension
# adds them (workspaces.runtime_postgresql_schema.runtime_rights). The tables and their guard triggers stay shared
# schema until an internal issue.
class LinkHosts(models.Model):
    pk = models.CompositePrimaryKey('store', 'host')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    host = models.TextField()
    install = models.TextField()
    join_digest = models.TextField(null=True)
    join_expires_at = models.BigIntegerField(null=True)
    join_used = models.BooleanField()
    incarnation = models.TextField(null=True)
    # The guest memory that placement may commit on this host; 0 takes no new computer.
    budget_mib = models.BigIntegerField(db_default=0)
    runtime_privileges = frozenset()
    runtime_updates = frozenset()
    class Meta:
        db_table = 'link_hosts'
        constraints = [models.CheckConstraint(condition=(
            Q(join_digest__isnull=True, join_expires_at__isnull=True)
            | Q(join_digest__regex='^[0-9a-f]{64}$', join_expires_at__gt=0)), name='controller_link_hosts_c0'),
            models.CheckConstraint(condition=Q(budget_mib__gte=0), name='controller_link_hosts_c1')]


class LinkPlacements(models.Model):
    pk = models.CompositePrimaryKey('store', 'workspace')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    workspace = models.TextField()
    host = models.TextField()
    tenant = models.TextField()
    subject = models.TextField()
    size = models.TextField()
    generation = models.BigIntegerField()
    runtime_privileges = frozenset()
    runtime_updates = frozenset()
    class Meta:
        db_table = 'link_placements'
        constraints = [models.CheckConstraint(condition=Q(generation__gte=0), name='controller_link_placements_c0'),
                       models.CheckConstraint(condition=Q(size__in=['small', 'medium', 'large']),
                                              name='controller_link_placements_c1')]
        indexes = [models.Index(fields=['store', 'host'], name='controller_link_placement_host')]


class LinkReplays(models.Model):
    pk = models.CompositePrimaryKey('store', 'request')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    request = models.TextField()
    digest = models.TextField()
    expires_at = models.BigIntegerField()
    reply = models.TextField(null=True)
    runtime_privileges = frozenset()
    runtime_updates = frozenset()
    class Meta:
        db_table = 'link_replays'
        constraints = [models.CheckConstraint(condition=Q(expires_at__gt=0), name='controller_link_replays_c0')]
        indexes = [models.Index(fields=['store', 'expires_at'], name='controller_link_replay_expiry')]


class LinkEgressRecords(models.Model):
    """Shared schema (docs/editions.md): the egress records that other hosts of an install push (ADR 0246); open code reads
    none of them. Each row is keyed by its record, so a repeated push changes nothing."""
    pk = models.CompositePrimaryKey('store', 'kind', 'host', 'workspace', 'item')
    store = models.ForeignKey(Configuration, on_delete=models.DO_NOTHING, db_column='store', db_index=False)
    kind = models.TextField()
    host = models.TextField()
    workspace = models.TextField()
    item = models.TextField()
    generation = models.BigIntegerField()
    tenant = models.TextField()
    subject = models.TextField()
    body = models.TextField()
    batch = models.TextField()
    received_at = models.BigIntegerField()
    dns_used = models.BigIntegerField(db_default=0)
    connection_used = models.BigIntegerField(db_default=0)
    runtime_privileges = frozenset()
    runtime_updates = frozenset()
    class Meta:
        db_table = 'link_egress_records'
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=['gateway', 'address', 'succession', 'total']),
                                   name='controller_link_egress_records_c0'),
            models.CheckConstraint(condition=Q(generation__gte=0, received_at__gt=0, dns_used__gte=0,
                                               connection_used__gte=0), name='controller_link_egress_records_c1')]
        indexes = [models.Index(fields=['store', 'workspace', 'generation'], name='controller_link_egress_owner')]
