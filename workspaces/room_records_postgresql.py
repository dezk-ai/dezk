"""Fixed room operations on checked current PostgreSQL content records."""
from contextlib import contextmanager

from .content_operation_records import PostgreSQLContentOperationRecords
from .room_records import RoomConflict, RoomOperation


class PostgreSQLRoomRecords(PostgreSQLContentOperationRecords):
    operation_type = RoomOperation
    # docs/editions.md: the member of the providers part whose further operation types these records also take.
    operation_part = 'room'
    conflict = RoomConflict
    conflict_message = 'Room record conflicts with an existing record.'

    @contextmanager
    def transaction(self):
        with super().transaction(), self._records._connection.transaction():
            yield
