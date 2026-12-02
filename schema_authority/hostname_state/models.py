"""Operator authority for retained hostname metadata; runtime uses closed records."""
from django.db import models
from django.db.models import Q


class Configuration(models.Model):
    singleton = models.BooleanField(primary_key=True, db_default=True)
    database_identity = models.UUIDField()
    store = models.UUIDField(unique=True)
    epoch = models.BigIntegerField()
    schema_version = models.SmallIntegerField(db_default=2)
    runtime_role = models.TextField()
    runtime_privileges = frozenset({'SELECT'})
    runtime_updates = frozenset({'singleton'})

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.CheckConstraint(condition=Q(singleton=True), name='hs_singleton'),
            models.CheckConstraint(condition=Q(epoch__gte=1), name='hs_epoch'),
            models.CheckConstraint(condition=Q(schema_version=2), name='hs_version'),
        ]


class Supervisor(models.Model):
    namespace = models.TextField(primary_key=True)
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    workspace = models.TextField()
    generation = models.BigIntegerField()
    context = models.TextField()
    digest = models.TextField()
    enrollment_digest = models.TextField()
    enrollment_ack = models.TextField(null=True)
    state = models.TextField()
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    runtime_updates = frozenset({'state','enrollment_ack'})

    class Meta:
        db_table = 'supervisor'
        constraints = [
            models.UniqueConstraint(fields=('workspace','generation'), name='hs_generation_namespace'),
            models.CheckConstraint(condition=Q(generation__gte=1), name='hs_generation_positive'),
            models.CheckConstraint(condition=Q(state__in=('new','absent','starting','ready','recovering')), name='hs_supervisor_state'),
        ]


class StoreConfiguration(models.Model):
    identity = models.TextField(primary_key=True)
    namespace = models.ForeignKey(Supervisor, db_column='namespace', on_delete=models.PROTECT)
    kind = models.TextField()
    capacity = models.BigIntegerField()
    ipv4_network = models.TextField(null=True)
    ipv6_network = models.TextField(null=True)
    allocator_context_digest = models.TextField(null=True)
    next_position = models.BigIntegerField(null=True)
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    runtime_updates = frozenset({'identity', 'next_position'})

    class Meta:
        db_table = 'store_configuration'
        constraints = [
            models.UniqueConstraint(fields=('namespace','kind'), name='hs_namespace_kind'),
            models.CheckConstraint(condition=Q(capacity__gte=1) & (Q(kind='mapping') | Q(kind__in=('allocator','address-audit'), capacity__lte=65536) | Q(kind__in=('connections','gateway','gateway-audit','passthrough-dialer'), capacity__lte=1000000)), name='hs_capacity'),
            models.CheckConstraint(condition=Q(kind='address-audit', next_position__gte=1, next_position__isnull=False) | (~Q(kind='address-audit') & Q(next_position__isnull=True)), name='hs_position_kind'),
            models.CheckConstraint(condition=(
                Q(kind='mapping', ipv4_network__isnull=False, ipv6_network__isnull=False, allocator_context_digest__isnull=True)
                | Q(kind='allocator', ipv4_network__isnull=False, ipv6_network__isnull=False, allocator_context_digest__isnull=False)
                | Q(kind__in=('connections','gateway','gateway-audit','passthrough-dialer','address-audit'),
                    ipv4_network__isnull=True, ipv6_network__isnull=True, allocator_context_digest__isnull=True)
            ), name='hs_kind_fields'),
        ]


class Generation(models.Model):
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    pk = models.CompositePrimaryKey('store', 'workspace', 'generation')
    workspace = models.TextField()
    generation = models.BigIntegerField()
    context_digest = models.TextField()
    context = models.TextField()
    policy_digest = models.TextField()
    policy = models.TextField()
    state = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'state', 'context', 'context_digest', 'policy_digest', 'policy'})

    class Meta:
        db_table = 'generations'


class NodeNetworkDenial(models.Model):
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    pk = models.CompositePrimaryKey('store', 'tenant')
    tenant = models.TextField()
    revision = models.BigIntegerField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'revision'})

    class Meta:
        db_table = 'node_network_denials'


class PrunedGeneration(models.Model):
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    pk = models.CompositePrimaryKey('store', 'workspace')
    workspace = models.TextField()
    generation = models.BigIntegerField()
    runtime_privileges = frozenset({'INSERT', 'SELECT'})
    runtime_updates = frozenset({'generation'})

    class Meta:
        db_table = 'pruned_generations'


class SupersededPolicy(models.Model):
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    pk = models.CompositePrimaryKey('store', 'workspace', 'generation', 'policy_digest')
    workspace = models.TextField()
    generation = models.BigIntegerField()
    policy_digest = models.TextField()
    policy = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset(set())

    class Meta:
        db_table = 'superseded_policies'


class BindingWorkspace(models.Model):
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    pk = models.CompositePrimaryKey('store', 'workspace')
    workspace = models.TextField()
    tenant = models.TextField()
    subject = models.TextField()
    generation_hwm = models.BigIntegerField()
    binding = models.TextField(null=True)
    state = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'SELECT'})
    runtime_updates = frozenset({'state', 'generation_hwm', 'binding'})

    class Meta:
        db_table = 'binding_workspaces'


class BindingWindow(models.Model):
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    pk = models.CompositePrimaryKey('store', 'window')
    window = models.TextField()
    workspace = models.TextField()
    generation = models.BigIntegerField()
    binding_digest = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'SELECT'})
    runtime_updates = frozenset({'binding_digest'})

    class Meta:
        db_table = 'binding_windows'


class SupersededWindow(models.Model):
    store = models.ForeignKey(Configuration, to_field='store', db_column='store', on_delete=models.PROTECT)
    pk = models.CompositePrimaryKey('store', 'window')
    window = models.TextField()
    workspace = models.TextField()
    generation = models.BigIntegerField()
    binding = models.TextField()
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset(set())

    class Meta:
        db_table = 'superseded_windows'


class MappingWorkspace(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='mapping')
    pk = models.CompositePrimaryKey('configuration', 'workspace')
    workspace = models.TextField()
    tenant = models.TextField()
    subject = models.TextField()
    generation_hwm = models.BigIntegerField()
    runtime_privileges = frozenset({'INSERT', 'SELECT'})
    runtime_updates = frozenset({'generation_hwm'})

    class Meta:
        db_table = 'mapping_workspaces'
        constraints = [
            models.CheckConstraint(condition=Q(kind='mapping'), name='hs_mapping_workspaces_kind'),
        ]


class Mapping(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='mapping')
    pk = models.CompositePrimaryKey('configuration', 'mapping_digest')
    mapping_digest = models.TextField()
    workspace = models.TextField()
    generation = models.BigIntegerField()
    route = models.TextField()
    synthetic_ipv4 = models.TextField(null=True)
    synthetic_ipv6 = models.TextField(null=True)
    body = models.TextField()
    state = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'state', 'body', 'synthetic_ipv4', 'synthetic_ipv6'})

    class Meta:
        db_table = 'mappings'
        constraints = [
            models.CheckConstraint(condition=Q(kind='mapping'), name='hs_mappings_kind'),
            models.UniqueConstraint(fields=('configuration', 'synthetic_ipv4'), name='hs_mappings_synthetic_ipv4'),
            models.UniqueConstraint(fields=('configuration', 'synthetic_ipv6'), name='hs_mappings_synthetic_ipv6'),
        ]


class MappingRoute(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='mapping')
    pk = models.CompositePrimaryKey('configuration', 'route')
    route = models.TextField()
    mapping_digest = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'mapping_digest'})

    class Meta:
        db_table = 'routes'
        constraints = [
            models.CheckConstraint(condition=Q(kind='mapping'), name='hs_routes_kind'),
        ]


class Allocation(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='allocator')
    pk = models.CompositePrimaryKey('configuration', 'route')
    route = models.TextField()
    ordinal = models.BigIntegerField()
    ipv4 = models.TextField()
    ipv6 = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset(set())

    class Meta:
        db_table = 'allocations'
        constraints = [
            models.CheckConstraint(condition=Q(kind='allocator'), name='hs_allocations_kind'),
            models.UniqueConstraint(fields=('configuration', 'ordinal'), name='hs_allocations_ordinal'),
            models.UniqueConstraint(fields=('configuration', 'ipv4'), name='hs_allocations_ipv4'),
            models.UniqueConstraint(fields=('configuration', 'ipv6'), name='hs_allocations_ipv6'),
        ]


class ConnectionWorkspace(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='connections')
    pk = models.CompositePrimaryKey('configuration', 'workspace')
    workspace = models.TextField()
    tenant = models.TextField()
    subject = models.TextField()
    generation_hwm = models.BigIntegerField()
    state = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'SELECT'})
    runtime_updates = frozenset({'state', 'generation_hwm'})

    class Meta:
        db_table = 'connection_workspaces'
        constraints = [
            models.CheckConstraint(condition=Q(kind='connections'), name='hs_connection_workspaces_kind'),
        ]


class Connection(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='connections')
    pk = models.CompositePrimaryKey('configuration', 'connection_id')
    connection_id = models.TextField()
    workspace = models.TextField()
    generation = models.BigIntegerField()
    body = models.TextField()
    state = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'state', 'body'})

    class Meta:
        db_table = 'connections'
        constraints = [
            models.CheckConstraint(condition=Q(kind='connections'), name='hs_connections_kind'),
        ]


class GatewayAttempt(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='gateway')
    pk = models.CompositePrimaryKey('configuration', 'attempt_id')
    attempt_id = models.TextField()
    connection_id = models.TextField()
    workspace = models.TextField()
    generation = models.BigIntegerField()
    body = models.TextField(null=True)
    state = models.TextField()
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'state', 'body'})

    class Meta:
        db_table = 'gateway_attempts'
        constraints = [
            models.CheckConstraint(condition=Q(kind='gateway'), name='hs_gateway_attempts_kind'),
            models.UniqueConstraint(fields=('configuration', 'connection_id'), name='hs_gateway_attempts_connection_id'),
            models.CheckConstraint(condition=Q(state='reserved', body__isnull=True) | (Q(body__isnull=False) & ~Q(state='reserved')), name='hs_gateway_body'),
        ]


class GatewayEvent(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='gateway-audit')
    pk = models.CompositePrimaryKey('configuration', 'attempt_id')
    attempt_id = models.TextField()
    connection_id = models.TextField()
    workspace = models.TextField()
    reservation = models.TextField()
    reservation_digest = models.TextField()
    binding = models.TextField(null=True)
    binding_digest = models.TextField(null=True)
    state = models.TextField()
    terminal = models.TextField(null=True)
    terminal_digest = models.TextField(null=True)
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'state', 'binding_digest', 'terminal_digest', 'binding', 'terminal'})

    class Meta:
        db_table = 'gateway_events'
        constraints = [
            models.CheckConstraint(condition=Q(kind='gateway-audit'), name='hs_gateway_events_kind'),
            models.UniqueConstraint(fields=('configuration', 'connection_id'), name='hs_gateway_events_connection_id'),
        ]


class DialAttempt(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='passthrough-dialer')
    pk = models.CompositePrimaryKey('configuration', 'idempotency_key')
    idempotency_key = models.TextField()
    request = models.TextField()
    request_digest = models.TextField()
    state = models.TextField()
    receipt = models.TextField(null=True)
    close_receipt = models.TextField(null=True)
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'state', 'receipt', 'close_receipt'})

    class Meta:
        db_table = 'dial_attempts'
        constraints = [
            models.CheckConstraint(condition=Q(kind='passthrough-dialer'), name='hs_dial_attempts_kind'),
        ]


class AddressAttempt(models.Model):
    configuration = models.ForeignKey(StoreConfiguration, db_column='configuration', on_delete=models.PROTECT)
    kind = models.TextField(db_default='address-audit')
    pk = models.CompositePrimaryKey('configuration', 'attempt')
    attempt = models.TextField()
    position = models.BigIntegerField()
    tenant = models.TextField()
    subject = models.TextField()
    workspace = models.TextField()
    generation = models.BigIntegerField()
    policy_digest = models.TextField()
    address = models.TextField()
    address_class = models.TextField()
    protocol = models.TextField()
    port = models.BigIntegerField()
    rule = models.TextField(null=True)
    decision = models.TextField()
    reason = models.TextField()
    started_at = models.BigIntegerField()
    outcome = models.TextField(null=True)
    bytes = models.BigIntegerField(null=True)
    runtime_privileges = frozenset({'INSERT', 'DELETE', 'SELECT'})
    runtime_updates = frozenset({'bytes', 'outcome'})

    class Meta:
        db_table = 'address_attempts'
        constraints = [
            models.UniqueConstraint(fields=('configuration','position'), name='hs_address_position'),
            models.CheckConstraint(condition=Q(position__gte=1), name='hs_address_positive'),
            models.CheckConstraint(condition=Q(kind='address-audit'), name='hs_address_attempts_kind'),
        ]
