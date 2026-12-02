"""Recording fake for the operator login check, not an OS proof."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase

from psycopg.pq import TransactionStatus

from .transfer_operator_login import checked_operator_login


class RecordingOperator:
    """The concrete connection call shape before target producer extraction."""

    autocommit = True

    def __init__(self, database='synthetic', role='operator', session='operator', login='operator'):
        self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE, user=login)
        self.identity = database, role, session
        self.calls = []

    @contextmanager
    def transaction(self):
        self.calls.append(('enter',))
        try:
            yield
        except BaseException as error:
            self.calls.append(('exit', type(error)))
            raise
        else:
            self.calls.append(('exit', None))

    def execute(self, statement):
        self.calls.append(('execute', statement))
        return SimpleNamespace(fetchone=lambda: self.identity)


class OperatorLoginTests(TestCase):
    """The established login check of the operator transactions (an internal issue removed the host gate copy)."""

    def test_the_established_operator_login_is_admitted_with_one_query(self):
        operator=RecordingOperator()
        self.assertIsNone(checked_operator_login(operator,database='synthetic',runtime_role='runtime'))
        self.assertEqual(operator.calls,[('execute','SELECT current_database(),current_user,session_user')])

    def test_invalid_identity_refuses(self):
        for changes in (dict(database='foreign'),dict(role='assumed'),
                        dict(role='assumed',session='assumed'),dict(role='runtime',session='runtime',login='runtime')):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                checked_operator_login(RecordingOperator(**changes),database='synthetic',runtime_role='runtime')
