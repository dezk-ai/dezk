"""Model authority for the service-owned current content schema."""
from django.db import models
from django.db.models import Q
from schema_authority.constraints import CompositeForeignKey
from .bot_models import (  # noqa: F401  # Django model registration
    AssistantCall, AssistantConversation, Bot, BotInstructionProposal, BotShare, BotVersion,
)
from .room_models import (  # noqa: F401  # Django model registration
    RoomContext, RoomFile, RoomPost, RoomRelay, RoomRoutine,
    RoomRoutineAlert, RoomSnapshot, RoomTurn, RoomUpload, RoomUploadChunk,
)
from .schedule_models import Schedule, ScheduleTurn  # noqa: F401  # Django model registration
from .conversation_models import (  # noqa: F401  # Django model registration
    ActiveConversation, ConversationActivity, ConversationActivityAck,
    ConversationAttachmentKey, ConversationAttachmentMessage, ConversationBot, ConversationCursor,
    ConversationExpiredAttachment, ConversationFeedback, ConversationNamespace, ConversationPerformanceCurrent,
    ConversationPerformanceOutbox, ConversationRecord, ConversationRemovedAttachment, ConversationRequest,
    ConversationTurn, ConversationTurnUsage, PackedConversationTurn,
)


class Configuration(models.Model):
    singleton = models.BooleanField(primary_key=True, db_default=True)
    database_identity = models.UUIDField()
    store = models.UUIDField()
    epoch = models.BigIntegerField()
    schema_version = models.SmallIntegerField(db_default=2)
    runtime_role = models.TextField()
    delivery_capacity = models.BigIntegerField(db_default=8388608)  # An internal issue, ADR 0227 section 3
    runtime_privileges = frozenset({'SELECT'})
    # PostgreSQL requires a column UPDATE grant to lock this row.
    # The binding trigger will refuse changes to every binding field.
    runtime_updates = frozenset({'singleton'})

    class Meta:
        db_table = 'configuration'
        constraints = [
            models.CheckConstraint(condition=Q(delivery_capacity__gt=0), name='content_positive_delivery_capacity'),
            models.CheckConstraint(condition=Q(singleton=True), name='content_binding_singleton'),
            models.CheckConstraint(condition=Q(epoch__gt=0), name='content_binding_epoch'),
            models.CheckConstraint(condition=Q(schema_version=2), name='content_binding_version'),
        ]


class SkillBundle(models.Model):
    digest = models.TextField(primary_key=True)
    files = models.TextField()
    bytes = models.BigIntegerField()
    created = models.FloatField()
    runtime_privileges = frozenset({'SELECT', 'INSERT'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'skill_bundles'
        constraints = [models.CheckConstraint(condition=Q(bytes__gt=0), name='skill_bundle_positive_bytes')]


class SkillSelection(models.Model):
    id = models.TextField(primary_key=True)
    tenant = models.TextField()
    subject = models.TextField()
    target_kind = models.TextField()
    target = models.TextField()
    kind = models.TextField()
    bound_bot = models.TextField(null=True)
    name = models.TextField()
    description = models.TextField(null=True)
    identifier = models.TextField(null=True)
    source = models.TextField(null=True)
    trust_level = models.TextField(null=True)
    scan_verdict = models.TextField(null=True)
    digest = models.TextField(null=True)
    scope = models.TextField(null=True)
    catalog_id = models.TextField(null=True)
    revision = models.BigIntegerField(null=True)
    selected_at = models.FloatField()
    ended_at = models.FloatField(null=True)
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'ended_at'})

    class Meta:
        db_table = 'skill_selections'
        constraints = [
            models.CheckConstraint(
                condition=Q(kind='bundle', description__isnull=False, identifier__isnull=False,
                    source__isnull=False, trust_level__isnull=False, scan_verdict__isnull=False,
                    digest__isnull=False, scope__isnull=True, catalog_id__isnull=True, revision__isnull=True)
                | Q(kind='catalog', description__isnull=True, identifier__isnull=True, source__isnull=True,
                    trust_level__isnull=True, scan_verdict__isnull=True, digest__isnull=False,
                    scope__in=('platform', 'company'), scope__isnull=False, catalog_id__isnull=False,
                    revision__isnull=False, revision__gt=0)
                | Q(kind='personal', description__isnull=False, identifier__isnull=True, source__isnull=True,
                    trust_level__isnull=True, scan_verdict__isnull=True, digest__isnull=True,
                    scope__isnull=True, catalog_id__isnull=True, revision__isnull=True),
                name='skill_selection_source_shape'),
            models.CheckConstraint(
                condition=Q(target_kind='bot', bound_bot__isnull=True)
                | Q(target_kind='conversation', kind='bundle', bound_bot__isnull=True)
                | Q(target_kind='conversation', kind='personal', bound_bot__isnull=False),
                name='skill_selection_target_shape'),
            models.UniqueConstraint(fields=['tenant', 'subject', 'target', 'name'],
                condition=Q(target_kind='conversation', ended_at__isnull=True),
                name='skill_conversation_active_name'),
            models.UniqueConstraint(fields=['tenant', 'subject', 'target', 'name'],
                condition=Q(target_kind='bot', kind__in=('bundle', 'catalog'), ended_at__isnull=True),
                name='skill_bot_shared_active_name'),
            models.UniqueConstraint(fields=['tenant', 'subject', 'target', 'name'],
                condition=Q(target_kind='bot', kind='personal', ended_at__isnull=True),
                name='skill_bot_personal_active_name'),
        ]
        indexes = [
            models.Index(fields=['tenant', 'subject', 'target_kind', 'target', 'kind', 'selected_at', 'id'],
                condition=Q(ended_at__isnull=True), name='skill_target_active_order'),
        ]


class DeliveryTurn(models.Model):
    """ADR 0275: the open reservation of the delivery record of one turn generation."""
    request = models.TextField(primary_key=True)
    tenant = models.TextField()
    event = models.TextField()
    budget = models.IntegerField()
    expires_at = models.FloatField()
    recorded_at = models.FloatField()
    # Set when the audit sink accepts the turn's finish (at its end or after its deadline); kept until retention.
    closed = models.FloatField(null=True)
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset({'closed', 'expires_at'})  # A long turn's later grants move its deadline

    class Meta:
        db_table = 'delivery_turns'
        indexes = [models.Index(fields=['expires_at'], name='delivery_turn_deadline'),
                   models.Index(fields=['closed'], name='delivery_turn_closed')]


class DeliveryTurnEntry(models.Model):
    """ADR 0275: one exact write of a turn, stored in the transaction of that write."""
    entry = models.TextField(primary_key=True)
    tenant = models.TextField()
    turn = models.TextField()
    operation = models.TextField()
    round = models.IntegerField(null=True)
    position = models.TextField()
    digest = models.TextField()
    result_digest = models.TextField(null=True)
    outcome = models.TextField()
    runtime_privileges = frozenset({'SELECT', 'INSERT', 'DELETE'})
    runtime_updates = frozenset()

    class Meta:
        db_table = 'delivery_turn_entries'
        constraints = [models.CheckConstraint(condition=Q(outcome__in=('confirmed', 'denied')),
                                              name='delivery_turn_entry_outcome'),
                       CompositeForeignKey(fields=('tenant',), to='content_service.ConversationNamespace',
                                           to_fields=('tenant',), name='delivery_turn_entry_namespace')]
        indexes = [models.Index(fields=['turn'], name='delivery_turn_entry_turn')]
