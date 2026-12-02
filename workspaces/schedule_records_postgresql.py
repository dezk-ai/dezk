"""Fixed schedule operations on checked current PostgreSQL records."""
from contextlib import contextmanager

from .content_operation_records import PostgreSQLContentOperationRecords
from .schedule_records import ScheduleConflict, ScheduleOperation


class PostgreSQLScheduleRecords(PostgreSQLContentOperationRecords):
    operation_type = ScheduleOperation
    # docs/editions.md: the member of the providers part whose further operation types these records also take.
    operation_part = 'schedule'
    conflict = ScheduleConflict
    conflict_message = 'Schedule record conflicts with an existing record.'

    @contextmanager
    def transaction(self):
        with super().transaction(), self._records._connection.transaction():
            yield
