"""HTTP response guards using explicit fake driver failures, not DB failover evidence."""
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.contrib.sessions.backends.base import UpdateError
from django.db import DatabaseError, DataError, IntegrityError, OperationalError, ProgrammingError
from django.http import Http404, HttpResponse, RawPostDataException
from django.test import SimpleTestCase, override_settings
from django.urls import path
import psycopg

from control_plane.availability import HANDLER_HEADER, MESSAGE, UNUSABLE, counted, database_unavailable, log_path
from django.test import TestCase
from tenancy.models import Organization
from . import query_volume


def wrapped(cause, wrapper=OperationalError):
    exception = wrapper('private database detail must not reach the client')
    exception.__cause__ = cause
    return exception


def source():
    return HttpResponse('available')


def view(request):
    return source()


class FailingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return source()


urlpatterns = [path('read/', view)]
handler500 = 'control_plane.availability.server_error'


class AvailabilityClassificationTests(SimpleTestCase):


    def test_schema_integrity_identity_and_unknown_errors_are_not_availability(self):
        cause = sqlite3.OperationalError('no such table');cause.sqlite_errorcode = sqlite3.SQLITE_ERROR
        for error in (wrapped(cause), OperationalError('unclassified'),
                      wrapped(psycopg.errors.QueryCanceled()),
                      wrapped(psycopg.errors.InvalidPassword()),
                      wrapped(psycopg.OperationalError(), ProgrammingError),
                      IntegrityError('constraint'), PermissionDenied('identity'), Http404(), ValueError()):
            with self.subTest(error=type(error).__name__):
                self.assertFalse(database_unavailable(error))


@override_settings(ROOT_URLCONF=__name__, DEBUG=False, DEBUG_PROPAGATE_EXCEPTIONS=False, MIDDLEWARE=[])
class AvailabilityHttpTests(SimpleTestCase):
    def setUp(self):
        self.client.raise_request_exception = False

    def test_read_failure_returns_fixed_uncacheable_503_without_replay(self):
        failure = wrapped(psycopg.errors.AdminShutdown('private detail'))
        # Django loads a session inside its `except AttributeError` cache miss; that
        # context is not part of the failure, and the summary leaves it out.
        failure.__cause__.__context__ = AttributeError('_session_cache')
        with patch(__name__+'.source', side_effect=failure) as operation, \
                self.assertLogs('control_plane.availability', 'ERROR') as logs:
            response = self.client.get('/read/', HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 503)
        # Django logs an uncaught failure only with DEBUG on; this line names it, without its message.
        line = view.__code__.co_firstlineno + 1
        self.assertEqual(logs.output, ['ERROR:control_plane.availability:Server error: method=GET path=/read/ '
                                       f'exception=OperationalError<-AdminShutdown sqlstate=57P01 at=control_plane/test_availability.py:{line}'])
        self.assertEqual(json.loads(response.content), {'error':MESSAGE})
        self.assertEqual(response['Retry-After'], '5')
        self.assertEqual(response['Cache-Control'], 'no-store')
        operation.assert_called_once_with()
        # The line keeps the route words of a path and no value of the request: a recovery link, a public
        # link and a record identifier lose their values, and the longest route word stays.
        self.assertEqual([log_path(path) for path in (
            '/accounts/password/recovery/Mg/d1x2y3-0123456789abcdef0123456789abcdef/', '/p/Zk3vQ0aBcDeFgHiJkLmNoP/file',
            '/p/abcdefghijklmnopqrstu/', '/connectors/6f1c2d3e-0000-4000-8000-000000000001/revoke',
            '/manifest.webmanifest', '/account/files-preferences')], [
            '/accounts/password/recovery/*/*/', '/p/*/file', '/p/*/', '/connectors/*/revoke',
            '/manifest.webmanifest', '/account/files-preferences'])


    @override_settings(MIDDLEWARE=[__name__+'.FailingMiddleware'])
    def test_failure_before_view_also_returns_503(self):
        with patch(__name__+'.source', side_effect=wrapped(psycopg.errors.ConnectionFailure())) as operation:
            response = self.client.get('/read/')
        self.assertEqual((response.status_code, response[HANDLER_HEADER]), (503, '1'))
        operation.assert_called_once_with()
        # A write whose database connection failed before any statement changed nothing,
        # so it answers 503 too. A write that ran a statement first has an unknown outcome: 500.
        def after_statement():
            counted(lambda *args: None, 'SELECT 1', None, False, {})
            raise wrapped(psycopg.errors.ConnectionFailure())
        # A deadlock or serialization failure rolled its transaction back: 503 after reads or after writes
        # of that transaction, also when the session store raised from it, but 500 once a write committed.
        Status = psycopg.pq.TransactionStatus
        class Connection:  # the driver's transaction status, which the execute wrapper reads
            vendor = 'postgresql'
            def __init__(self): self.connection = SimpleNamespace(info=SimpleNamespace(transaction_status=Status.IDLE))
            def run(self, sql, after):
                counted(lambda *args: setattr(self.connection.info, 'transaction_status', after),
                        sql, None, False, {'connection': self})
        def deadlock_after(*steps, commit=False):
            def run():
                connection = Connection()
                for sql, after in steps:
                    connection.run(sql, after)
                if commit:  # Django commits through the driver, not through a statement
                    connection.connection.info.transaction_status = Status.IDLE
                try:
                    connection.run('SELECT 1 FOR UPDATE', Status.INTRANS)
                    raise wrapped(psycopg.errors.DeadlockDetected())
                except DatabaseError as exc:
                    raise UpdateError from exc
            return run
        written = ('UPDATE "django_session" SET', Status.INTRANS)
        for side_effect, status in ((wrapped(psycopg.errors.ConnectionFailure()), 503), (after_statement, 500),
                                    (wrapped(psycopg.errors.TooManyConnections()), 503), (ValueError(), 500),
                                    (wrapped(psycopg.errors.SerializationFailure()), 503),
                                    (deadlock_after((' SELECT 1', Status.IDLE)), 503), (deadlock_after(written, written), 503),
                                    (deadlock_after(('UPDATE "tenancy_user" SET', Status.IDLE)), 500),
                                    (deadlock_after(written, commit=True), 500),
                                    (wrapped(psycopg.errors.UniqueViolation(), IntegrityError), 500),
                                    # Data of the request that the database or the view could not use: a fixed 400.
                                    (wrapped(psycopg.DataError('private value'), DataError), 400),
                                    (RawPostDataException('body'), 400)):
            with self.subTest(status=status), patch(__name__+'.source', side_effect=side_effect), \
                    self.assertLogs('control_plane.availability', 'ERROR'):
                response = self.client.post('/read/')
            self.assertEqual((response.status_code, response[HANDLER_HEADER]), (status, '1'))
            self.assertEqual(response.get('Retry-After'), '5' if status == 503 else None)
            if status == 400:
                self.assertEqual(response.content.decode(), UNUSABLE)


# --- Merged from control_plane/test_query_volume.py ---

class QueryVolumeTests(TestCase):
    def setUp(self):
        query_volume.take()
        self.addCleanup(query_volume.labelled, 'other')

    def test_queries_are_counted_under_the_current_label(self):
        query_volume.labelled('publisher:node-authority')
        list(Organization.objects.all())
        list(Organization.objects.all())
        query_volume.labelled('web:home')
        list(Organization.objects.all())
        counts = query_volume.take()
        self.assertEqual((counts['publisher:node-authority'], counts['web:home']), (2, 1))
        self.assertEqual(query_volume.take(), {})
        report = query_volume.line({'a': 1, 'b': 5})
        self.assertIn('Query volume: 6 in 60 s; b=5, a=1', report)
