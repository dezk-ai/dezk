"""Canonical model-ledger schema; operator tooling only."""
from django.db import models
from django.db.models import Q, F


class Configuration(models.Model):
    store = models.UUIDField(primary_key=True)
    database_identity = models.UUIDField()
    schema_version = models.SmallIntegerField()
    epoch = models.BigIntegerField()
    runtime_role = models.TextField()
    next_review_position = models.BigIntegerField(db_default=0)
    next_outbox_position = models.BigIntegerField(db_default=0)
    next_round_position = models.BigIntegerField(db_default=0)
    closed_at = models.FloatField(null=True)
    retired_at = models.FloatField(null=True)
    cleanup_page = models.BigIntegerField(db_default=0)
    cleanup_result = models.TextField(null=True)
    cleanup_acknowledged = models.BooleanField(db_default=True)

    runtime_privileges = frozenset(['SELECT'])
    # docs/editions.md: the core appends no performance observation, so an extension adds the
    # next_outbox_position update (workspaces.runtime_postgresql_schema.runtime_rights, migration 0007).
    runtime_updates = frozenset(['next_review_position', 'next_round_position', 'closed_at', 'retired_at', 'cleanup_page', 'cleanup_result', 'cleanup_acknowledged'])

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.CheckConstraint(condition=Q(closed_at__isnull=True, retired_at__isnull=True) | Q(closed_at__gte=0, retired_at__isnull=True) | Q(closed_at__gte=0, retired_at__gte=F('closed_at')), name='model_ledg_lifecycle_time'),
            models.CheckConstraint(condition=Q(cleanup_page__gte=0), name='model_ledg_cleanup_page'),
            models.CheckConstraint(condition=(Q(schema_version=2)), name='model_ledg_configuratio_c0'),
            models.CheckConstraint(condition=(Q(epoch__gt=0)), name='model_ledg_configuratio_c1'),
            models.CheckConstraint(condition=(Q(next_review_position__gte=0)), name='model_ledg_configuratio_c2'),
            models.CheckConstraint(condition=(Q(next_outbox_position__gte=0)), name='model_ledg_configuratio_c3'),
            models.CheckConstraint(condition=(Q(next_round_position__gte=0)), name='model_ledg_configuratio_c4'),
        ]

class Budget(models.Model):
    pk = models.CompositePrimaryKey('store','tenant')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    tenant = models.TextField()
    available = models.BigIntegerField()
    units = models.TextField()
    remaining = models.BigIntegerField(null=True)
    limit_value = models.BigIntegerField(null=True)

    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset(['available', 'remaining'])

    class Meta:
        db_table = 'budget'
        constraints = [
            models.UniqueConstraint(fields=['store'], name='model_ledg_budget_u0'),
            models.CheckConstraint(condition=(Q(available__gte=0)), name='model_ledg_budget_c0'),
            models.CheckConstraint(condition=(Q(remaining__gte=0, remaining__lte=F('limit_value'))), name='model_ledg_budget_c1'),
            models.CheckConstraint(condition=(Q(units='tokens')), name='model_ledg_budget_c2'),
        ]

class Calls(models.Model):
    pk = models.CompositePrimaryKey('store','subject','message')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    subject = models.TextField()
    message = models.TextField()
    binding = models.TextField()
    request = models.TextField()
    profile = models.TextField()
    context_digest = models.TextField()
    reserved = models.BigIntegerField()
    state = models.TextField()
    audit_event = models.TextField()
    audit_acknowledgement = models.TextField(null=True)
    usage = models.TextField(null=True)
    charged = models.BigIntegerField(null=True)

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['charged', 'state', 'usage', 'audit_acknowledgement'])

    class Meta:
        db_table = 'calls'

class RoundTurns(models.Model):
    pk = models.CompositePrimaryKey('store','subject','message')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    subject = models.TextField()
    message = models.TextField()
    binding = models.TextField()
    profile = models.TextField()
    expected_round = models.BigIntegerField()
    state = models.TextField()
    base_cursor = models.BigIntegerField(null=True)
    round_limit = models.BigIntegerField(db_default=8)
    wrapup_round = models.BigIntegerField(null=True)
    final_round = models.BigIntegerField(null=True)
    correction_limit = models.BigIntegerField(db_default=1)
    # ADR 0316: the bindings of the turn's earlier attempts, oldest first, as a JSON list.
    previous_bindings = models.TextField(db_default='[]')

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['binding', 'expected_round', 'final_round', 'previous_bindings', 'state', 'wrapup_round'])

    class Meta:
        db_table = 'round_turns'

class RoundDeclarations(models.Model):
    """Deduplicated tool declaration sets stored once per (store, SHA-256 digest)."""
    pk = models.CompositePrimaryKey('store', 'declarations_digest')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    declarations_digest = models.TextField()
    declarations = models.TextField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset([])

    class Meta:
        db_table = 'round_declarations'

class Rounds(models.Model):
    pk = models.CompositePrimaryKey('store','subject','message','round_number')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    subject = models.TextField()
    message = models.TextField()
    round_number = models.BigIntegerField()
    binding = models.TextField()
    request = models.TextField()
    request_digest = models.TextField()
    profile = models.TextField()
    payload_digest = models.TextField()
    reserved = models.BigIntegerField()
    state = models.TextField()
    audit_event = models.TextField()
    audit_acknowledgement = models.TextField(null=True)
    usage = models.TextField(null=True)
    charged = models.BigIntegerField(null=True)
    base_cursor = models.BigIntegerField(null=True)
    transcript_start = models.BigIntegerField(null=True)
    transcript_end = models.BigIntegerField(null=True)
    declarations_digest = models.TextField(null=True)
    observed_calls = models.TextField(null=True)
    observed_call_count = models.BigIntegerField(null=True)
    input_receipts = models.TextField(null=True)
    observation_start = models.BigIntegerField(null=True)
    observation_end = models.BigIntegerField(null=True)
    observation_receipts = models.TextField(null=True)
    receipt_digests = models.TextField(null=True)
    performance_schema = models.BigIntegerField(db_default=1)
    performance_deployment = models.TextField(null=True)
    terminal_diagnostic = models.TextField(null=True)
    timings = models.TextField(null=True)
    time_sample = models.TextField(null=True)
    kind = models.TextField(null=True)
    position = models.BigIntegerField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['audit_acknowledgement', 'charged', 'observation_end', 'observation_receipts', 'observation_start', 'observed_call_count', 'observed_calls', 'receipt_digests', 'state', 'terminal_diagnostic', 'timings', 'usage'])

    class Meta:
        db_table = 'rounds'
        constraints = [
            models.UniqueConstraint(fields=['store', 'audit_event'], name='model_ledg_rounds_u0'),
            models.UniqueConstraint(fields=['store', 'position'], name='model_ledg_rounds_u1'),
            models.UniqueConstraint(fields=['store', 'subject', 'message', 'request'], name='model_ledg_rounds_u2'),
            models.CheckConstraint(condition=(Q(position__gt=0)), name='model_ledg_rounds_c0'),
        ]

class PerformanceOutbox(models.Model):
    pk = models.CompositePrimaryKey('store','call')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    call = models.TextField()
    subject = models.TextField()
    message = models.TextField()
    event = models.TextField()
    observation = models.TextField()
    started_at = models.FloatField()
    position = models.BigIntegerField()

    # docs/editions.md: the core reads the outbox and its namespace cleanup deletes it, but the core appends
    # no observation, so an extension adds INSERT (workspaces.runtime_postgresql_schema.runtime_rights, migration
    # 0007).
    runtime_privileges = frozenset(['DELETE', 'SELECT'])
    runtime_updates = frozenset([])

    class Meta:
        db_table = 'performance_outbox'
        constraints = [
            models.UniqueConstraint(fields=['store', 'position'], name='model_ledg_performance__u0'),
            models.CheckConstraint(condition=(Q(position__gt=0)), name='model_ledg_performance__c0'),
        ]
        indexes = [
            models.Index(fields=['store', 'subject', 'position'], name='ledger_outbox_owner'),
            models.Index(fields=['store', 'started_at'], name='ledger_outbox_expiry'),
        ]

class RoundToolReviews(models.Model):
    pk = models.CompositePrimaryKey('store','subject','message','round_number','call_id')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    subject = models.TextField()
    message = models.TextField()
    round_number = models.BigIntegerField()
    call_id = models.TextField()
    call_record_digest = models.TextField()
    proposal_digest = models.TextField()
    review_request_digest = models.TextField()
    checker_version = models.BigIntegerField()
    statement_version = models.BigIntegerField()
    decision = models.TextField()
    mode = models.TextField()
    result_digest = models.TextField()
    audit_projected = models.BigIntegerField(db_default=0)
    position = models.BigIntegerField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['audit_projected'])

    class Meta:
        db_table = 'round_tool_reviews'
        constraints = [
            models.UniqueConstraint(fields=['store', 'position'], name='model_ledg_round_tool_r_u0'),
            models.CheckConstraint(condition=(Q(position__gt=0)), name='model_ledg_round_tool_r_c0'),
        ]

class BrowserCallAttempts(models.Model):
    pk = models.CompositePrimaryKey('store','subject','message','call_id')
    store = models.ForeignKey('Configuration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    subject = models.TextField()
    message = models.TextField()
    call_id = models.TextField()
    binding = models.TextField()
    round_number = models.BigIntegerField()
    request = models.TextField()
    call_digest = models.TextField()
    outcome = models.TextField()
    reason = models.TextField()

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['outcome', 'reason'])

    class Meta:
        db_table = 'browser_call_attempts'

class WorkerConfiguration(models.Model):
    store = models.OneToOneField('Configuration', on_delete=models.DO_NOTHING, db_column='store', primary_key=True)
    tenant = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    run = models.TextField()
    policy_capacity = models.BigIntegerField()
    next_gap_id = models.BigIntegerField(db_default=0)

    runtime_privileges = frozenset(['SELECT'])
    runtime_updates = frozenset(['next_gap_id'])

    class Meta:
        db_table = 'worker_configuration'
        constraints = [
            models.CheckConstraint(condition=(Q(policy_capacity__gt=0)), name='model_ledg_worker_confi_c0'),
            models.CheckConstraint(condition=(Q(next_gap_id__gte=0)), name='model_ledg_worker_confi_c1'),
        ]

class PolicyDecisions(models.Model):
    pk = models.CompositePrimaryKey('store','request')
    store = models.ForeignKey('WorkerConfiguration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    request = models.TextField()
    policy_input = models.TextField()
    policy_input_digest = models.TextField()
    decision = models.TextField(null=True)
    result_digest = models.TextField(null=True)
    state = models.TextField()
    outcome = models.TextField(null=True)
    recorded_at = models.FloatField(null=True)

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['decision', 'outcome', 'result_digest', 'state'])

    class Meta:
        db_table = 'policy_decisions'

class ObservationGenerations(models.Model):
    pk = models.CompositePrimaryKey('store','generation')
    store = models.ForeignKey('WorkerConfiguration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    generation = models.BigIntegerField()
    run = models.TextField()
    booted_at = models.FloatField()
    readiness_budget = models.FloatField()
    fenced = models.BigIntegerField(db_default=0)
    sensor_expected = models.BigIntegerField(db_default=1)

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['fenced'])

    class Meta:
        db_table = 'observation_generations'

class ObservationBatches(models.Model):
    pk = models.CompositePrimaryKey('store','generation','sequence')
    store = models.ForeignKey('WorkerConfiguration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    generation = models.BigIntegerField()
    sequence = models.BigIntegerField()
    round_number = models.BigIntegerField()
    sensor_started_at = models.FloatField()
    observations = models.TextField()
    received_at = models.FloatField()
    late = models.BigIntegerField(db_default=0)

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset([])

    class Meta:
        db_table = 'observation_batches'

class ObservationGaps(models.Model):
    pk = models.CompositePrimaryKey('store','gap_id')
    store = models.ForeignKey('WorkerConfiguration', on_delete=models.DO_NOTHING, db_index=False, db_column='store')
    gap_id = models.BigIntegerField(db_column='id')
    generation = models.BigIntegerField()
    kind = models.TextField()
    detail = models.TextField()
    state = models.TextField()
    recorded_at = models.FloatField()
    reviewer = models.TextField(null=True)
    resolved_at = models.FloatField(null=True)

    runtime_privileges = frozenset(['DELETE', 'INSERT', 'SELECT'])
    runtime_updates = frozenset(['resolved_at', 'reviewer', 'state'])

    class Meta:
        db_table = 'observation_gaps'
        constraints = [
            models.CheckConstraint(condition=(Q(gap_id__gt=0)), name='model_ledg_observation__c0'),
        ]
