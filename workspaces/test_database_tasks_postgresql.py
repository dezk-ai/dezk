"""Actual small-budget PostgreSQL sessions held by reusable executor threads."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import threading
import time
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from django.conf import settings
from django.db import connections, transaction, OperationalError

from .database_tasks import database_task


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires private PostgreSQL.')
class DatabaseTaskPostgreSQLTests(TestCase):
    def setUp(self):
        default = connections['default']
        self.operator = psycopg.connect(**default.get_connection_params(), autocommit=True)
        self.token = uuid4().hex
        self.role, self.database = 'task_role_'+self.token, 'task_db_'+self.token
        self.alias = 'task_'+self.token
        password = uuid4().hex
        self.operator.execute(sql.SQL('CREATE ROLE {} LOGIN CONNECTION LIMIT 4 PASSWORD {}').format(
            sql.Identifier(self.role), sql.Literal(password)))
        self.operator.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
            sql.Identifier(self.database), sql.Identifier(self.role)))
        self.config = deepcopy(default.settings_dict)
        self.config.update(NAME=self.database, USER=self.role, PASSWORD=password, CONN_MAX_AGE=0)
        connections.databases[self.alias] = self.config
        with connections[self.alias].cursor() as cursor:
            cursor.execute('CREATE TABLE django_session (session_key varchar(40) PRIMARY KEY, session_data text, expire_date timestamptz)')
            cursor.execute("INSERT INTO django_session VALUES ('controlled-session', 'controlled-data', now()+interval '1 day')")
        connections[self.alias].close()
        params = default.get_connection_params() | dict(dbname=self.database, user=self.role, password=password)
        # This independent service-owned handle must remain open after cleanup.
        self.service = psycopg.connect(**params, autocommit=True)
        self.params = params

    def tearDown(self):
        connections[self.alias].close()
        del connections.databases[self.alias]
        del connections[self.alias]
        self.service.close()
        # All worker sessions must have exited before database cleanup.
        self.operator.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(self.database)))
        self.operator.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(self.role)))
        self.operator.close()

    def count(self):
        return self.operator.execute('SELECT count(*) FROM pg_stat_activity WHERE usename=%s', (self.role,)).fetchone()[0]

    def session_read(self):
        from django.contrib.sessions.models import Session
        return Session.objects.using(self.alias).get(session_key='controlled-session').session_data

    def wait_count(self, count):
        deadline = time.monotonic()+3
        while self.count() != count and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.count(), count)

    async def cohort(self, runner, *, fail=False, cancel=False):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=3))
        entered = threading.Barrier(4); release = threading.Event()
        def callback():
            # Transaction remains live until callback exit, including cancellation.
            with transaction.atomic(using=self.alias):
                self.assertEqual(self.session_read(), 'controlled-data')
                entered.wait(5)
                if not release.wait(5):
                    raise TimeoutError('Worker release missing.')
                self.assertEqual(self.session_read(), 'controlled-data')
                if fail:
                    raise ValueError('controlled callback error')
            return 'completed'
        tasks = [asyncio.create_task(runner(callback)) for _ in range(3)]
        try:
            # Do not consume one of the three worker slots to wait for entry.
            deadline = loop.time()+5
            while entered.n_waiting != 3 and loop.time() < deadline:
                await asyncio.sleep(.01)
            entered.wait(1)
            self.assertEqual(self.count(), 4)
            if cancel:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                self.assertEqual(self.count(), 4)
        finally:
            release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return results

    def test_original_bare_threads_exhaust_session_reads(self):
        async def baseline():
            await self.cohort(asyncio.to_thread)
            self.wait_count(4)
            with self.assertRaisesRegex(OperationalError, 'too many connections'):
                # A new request/thread cannot open its session connection.
                with ThreadPoolExecutor(max_workers=1) as request_thread:
                    request_thread.submit(self.session_read).result(timeout=3)
            barrier = threading.Barrier(3)
            def close_own():
                barrier.wait(3)
                connections.close_all()
            await asyncio.gather(*(asyncio.to_thread(close_own) for _ in range(3)))
            self.wait_count(1)
        asyncio.run(baseline())

    def test_owned_tasks_release_on_success_error_and_cancel(self):
        for options in ({}, {'fail': True}, {'cancel': True}):
            with self.subTest(options=options):
                results = asyncio.run(self.cohort(database_task, **options))
                if options.get('cancel'):
                    self.assertTrue(all(isinstance(value, asyncio.CancelledError) for value in results))
                elif options.get('fail'):
                    self.assertTrue(all(isinstance(value, ValueError) for value in results))
                else:
                    self.assertEqual(results, ['completed']*3)
                self.wait_count(1)
                self.assertEqual(self.service.execute('SELECT 1').fetchone(), (1,))
                for _ in range(10):
                    self.assertEqual(self.session_read(), 'controlled-data')
                    connections[self.alias].close()
                self.wait_count(1)


class DatabaseTaskTests(IsolatedAsyncioTestCase):

    async def test_unconfigured_django_needs_no_connection_access(self):
        with patch('workspaces.database_tasks.settings') as settings, \
                patch('workspaces.database_tasks.close_old_connections') as before, \
                patch('workspaces.database_tasks.connections.close_all') as after:
            settings.configured = False
            self.assertEqual(await database_task(lambda: 'no database'), 'no database')
            before.assert_not_called(); after.assert_not_called()
