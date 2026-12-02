"""Closed worker-call fake for issue433; implementation follows this contract."""
import threading
import asyncio
from contextvars import ContextVar
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from typing import Protocol, TypeVar


Result = TypeVar('Result', covariant=True)


class OwnedCallback(Protocol[Result]):
    def __call__(self) -> Result: ...


class CallbackFake:
    def __init__(self, *, result=None, error=None):
        self.result, self.error = result, error
        self.entered, self.release, self.exited = (threading.Event() for _ in range(3))
        self.thread = None

    def __call__(self):
        self.thread = threading.get_ident()
        self.entered.set()
        try:
            if not self.release.wait(5):
                raise TimeoutError('Test callback was not released.')
            if self.error is not None:
                raise self.error
            return self.result
        finally:
            self.exited.set()


class DatabaseTaskTests(IsolatedAsyncioTestCase):


    async def test_unconfigured_django_needs_no_connection_access(self):
        from .database_tasks import database_task
        with patch('workspaces.database_tasks.settings') as settings, \
                patch('workspaces.database_tasks.close_old_connections') as before, \
                patch('workspaces.database_tasks.connections.close_all') as after:
            settings.configured = False
            self.assertEqual(await database_task(lambda: 'no database'), 'no database')
            before.assert_not_called(); after.assert_not_called()
