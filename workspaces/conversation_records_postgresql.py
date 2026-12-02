"""Closed conversations and outcomes on one checked content connection."""
from .content_operation_records import PostgreSQLContentOperationRecords
from .conversation_records import ConversationConflict
from .conversation_records_current import CurrentConversationRecords


class PostgreSQLConversationRecords(CurrentConversationRecords, PostgreSQLContentOperationRecords):
    conflict = ConversationConflict
    conflict_message = 'Conversation record conflicts with an existing record.'

    def __init__(self, checked_records, tenant, *, owned_factory=None):
        from .conversations import identifier
        super().__init__(checked_records, owned_factory=owned_factory)
        self._tenant = identifier(tenant)
