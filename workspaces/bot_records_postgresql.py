"""Closed bot operations on the model-defined current content schema."""
from contextlib import contextmanager

from .bot_records import BotConflict, BotOperation
from .content_operation_records import PostgreSQLContentOperationRecords


class PostgreSQLBotRecords(PostgreSQLContentOperationRecords):
    operation_type = BotOperation
    operation_part = 'bot'
    conflict = BotConflict
    conflict_message = 'Agent record conflicts with an existing record.'

    @contextmanager
    def transaction(self):
        with super().transaction(), self._records._connection.transaction():
            yield

    def executemany(self, operation, parameters):
        for values in parameters:
            self.execute(operation, values)
