"""Protected capability for the existing content service credential domain.

This module selects no live root and grants no tenant or effect authority.
"""
from dataclasses import dataclass

from .content_records_postgresql import ConcurrentContentRecords, PostgreSQLContentRecords
from .runtime_postgresql_primitives import CONTENT_CONNECTION_SLOTS
from .firecracker import ProviderDenied
from .runtime_postgresql_profile import (
    ServiceDatabaseProfile, ServiceProfilePolicy, read_service_profile, BoundedServiceConnectionFactory,
)

REFUSAL = 'Content database credentials or connection unavailable.'
FIELDS = frozenset({'schema', 'service', 'database', 'user', 'password', 'host', 'port', 'sslrootcert',
                    'database_identity', 'store', 'epoch', 'budget_directory', 'schema_version'})


@dataclass(frozen=True)
class ContentDatabaseProfile(ServiceDatabaseProfile):
    schema_version: int = 2


POLICY = ServiceProfilePolicy('content-service', FIELDS, ContentDatabaseProfile, REFUSAL,
    lambda value, uid: type(value['schema_version']) is int and value['schema_version'] == 2)


def read_content_profile(descriptor, *, expected_uid):
    return read_service_profile(descriptor, POLICY, expected_uid=expected_uid)


class ContentConnectionFactory(BoundedServiceConnectionFactory):
    def __init__(self, descriptor, *, expected_uid):
        # The slot files set the budget, up to one slot for each request thread and 4 more.
        super().__init__(read_content_profile(descriptor, expected_uid=expected_uid), expected_uid=expected_uid,
                         application_name='agent-platform-content', refusal=REFUSAL,
                         slots=None, max_slots=CONTENT_CONNECTION_SLOTS)

    def open_backend(self, *, concurrent=False):
        profile = self.profile
        kind = ConcurrentContentRecords if concurrent else PostgreSQLContentRecords
        return kind(self, database_identity=profile.database_identity, store=profile.store,
                    runtime_role=profile.user, epoch=profile.epoch)


def _open_content_store(configuration, expected_uid, build):
    from .runtime_postgresql_profile import protect_service_profile
    descriptor = protect_service_profile(configuration)
    factory = ContentConnectionFactory(descriptor, expected_uid=expected_uid)
    try:
        return build(factory)
    except BaseException:
        factory.close()
        raise


class ContentWake:
    """Stream wakes sent through the content credential."""
    def __init__(self, factory):
        from .stream_wake import WakeSender
        self.factory, self.records = factory, factory.open_backend()
        self.sender = WakeSender(self.records.notify)
        self.mark = self.sender.mark

    def close(self):
        try:
            self.sender.close()
        finally:
            self.records.close()
            self.factory.close()


def open_content_wake(configuration, *, expected_uid):
    return _open_content_store(configuration, expected_uid, ContentWake)


def open_content_skills(configuration, *, expected_uid):
    """Return the closed skill store from an exact protected profile, without fallback."""
    from .skill_records_postgresql import PostgreSQLSkillRecords
    from .skill_store import SkillStore
    return _open_content_store(configuration, expected_uid, lambda factory:
        # ADR 0276: each content thread runs its own skill transaction on its own connection.
        SkillStore.from_records(PostgreSQLSkillRecords(factory.open_backend(concurrent=True), owned_factory=factory)))


def open_content_bots(configuration, *, expected_uid, platform_version=None):
    """Return the closed bot store from an exact protected profile, without fallback."""
    from .bot_records_postgresql import PostgreSQLBotRecords
    from .bot_store import BotStore
    return _open_content_store(configuration, expected_uid, lambda factory:
        # ADR 0276: each content thread runs its own bot transaction on its own connection.
        BotStore.from_records(PostgreSQLBotRecords(factory.open_backend(concurrent=True), owned_factory=factory),
                             platform_version=platform_version))


def open_content_schedules(configuration, *, expected_uid):
    """Open current component records."""
    from .schedule_records_postgresql import PostgreSQLScheduleRecords
    from .schedule_store import ScheduleStore
    return _open_content_store(configuration, expected_uid, lambda factory:
        ScheduleStore.from_records(PostgreSQLScheduleRecords(factory.open_backend(), owned_factory=factory)))


def open_content_rooms(configuration, *, expected_uid):
    """Return the closed room store from the exact protected content capability."""
    from .room_records_postgresql import PostgreSQLRoomRecords
    from .room_store import RoomStore
    return _open_content_store(configuration, expected_uid, lambda factory:
        RoomStore.from_records(PostgreSQLRoomRecords(factory.open_backend(), owned_factory=factory)))


def open_content_factory(configuration, *, expected_uid):
    """One content connection factory for the stores a process opens per request.
    The caller closes it; a store opened on it does not."""
    return _open_content_store(configuration, expected_uid, lambda factory: factory)


def open_content_conversations(configuration, tenant, *, expected_uid, authorize, resolve_key,
                               observe=None, factory=None):
    """Open an already registered namespace with trusted authorization and custody.
    With ``factory``, the store uses that shared factory and leaves it open."""
    from .conversation_records_postgresql import PostgreSQLConversationRecords
    from .conversations import ConversationStore
    def build(selected, owned):
        return ConversationStore.from_records(PostgreSQLConversationRecords(selected.open_backend(), tenant,
            owned_factory=owned), authorize=authorize, resolve_key=resolve_key,
            observe=observe)
    if factory is not None:
        return build(factory, None)
    return _open_content_store(configuration, expected_uid, lambda factory: build(factory, factory))


def register_content_namespace(configuration, tenant, *, expected_uid):
    """ADR 0107: register the tenant assigned by the trusted login adapter."""
    from .conversations import identifier
    tenant = identifier(tenant)
    def register(factory):
        records = factory.open_backend()
        try:
            with records.transaction():
                records.lock_mutation()
                return records._execute('''INSERT INTO content_service.conversation_namespaces(tenant)
                    VALUES (%s) ON CONFLICT DO NOTHING''', (tenant,)).rowcount == 1
        finally:
            records.close()
            factory.close()
    return _open_content_store(configuration, expected_uid, register)


def open_content_delivery_policy(configuration, *, expected_uid, capacity):
    """Use the content role for the delivery turn reservations (ADR 0275; No policy decision rows)."""
    from .content_delivery import DeliveryTurnStore
    from .content_delivery_postgresql import PostgreSQLDeliveryPolicyRecords
    if type(capacity) is not int or capacity<1:
        raise ProviderDenied(REFUSAL)
    def build(factory):
        # ADR 0276: each content thread runs its own transaction on its own connection.
        records=PostgreSQLDeliveryPolicyRecords(factory.open_backend(concurrent=True),capacity=None,owned_factory=factory)
        return DeliveryTurnStore(records)
    return _open_content_store(configuration,expected_uid,build)
