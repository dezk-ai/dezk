"""Fixed failure responses for database-dependent web reads, for requests that ran no statement,
for lock contention that rolled back a request that committed no write, and for request data that
the application could not use.

This application guard does not authorize a request or replay an operation.
Mutation outcome reconciliation and database failover are outside its scope.
"""
import contextvars
import logging
import re
import sqlite3
import sys
import traceback
from pathlib import Path

from django.db import DatabaseError, DataError, OperationalError
from django.http import HttpResponse, JsonResponse, RawPostDataException
from django.views.defaults import server_error as default_server_error
import psycopg


ROOT = str(Path(__file__).resolve().parents[1]) + '/'
MESSAGE = 'The service is temporarily unavailable. Try again in a moment.'
# The answer for a request whose data the application could not use.
UNUSABLE = 'The request is not valid.'
# The mark of an answer that this handler made. The chat edge reads it, so that
# its log tells a Django 500 from the WSGI server's own error page; the edge does not pass it on.
HANDLER_HEADER = 'X-Dezk-Error-Handler'
# The database statements that this request ran to their end.
statements = contextvars.ContextVar('availability_statements', default=0)
# The writes of this request, as (committed, first open transaction), where
# committed says that a write ran outside a transaction and the transaction is the number
# of the first one that wrote and stayed open. None outside a request.
writes = contextvars.ContextVar('availability_writes', default=None)
# The number of the database transaction that this request's last statement ran in.
transactions = contextvars.ContextVar('availability_transactions', default=0)
# The first words of statements that change no stored row. A SELECT of a function that
# writes is not one of them; this application runs none in a web request.
READS = frozenset(('SELECT', 'SHOW', 'SET', 'SAVEPOINT', 'RELEASE', 'ROLLBACK'))
# A deadlock or a serialization failure: the database ended the transaction and
# rolled it back. Nothing that this transaction wrote is kept.
CONTENTION = frozenset(('40P01', '40001'))


def request_started(**kwargs):
    statements.set(0)
    transactions.set(0)
    writes.set((False, None))


def request_finished(**kwargs):
    writes.set(None)


def _status(context):
    """The PostgreSQL driver's transaction status of this statement's connection, or None."""
    connection = context.get('connection')
    raw = getattr(connection, 'connection', None) if getattr(connection, 'vendor', None) == 'postgresql' else None
    return raw.info.transaction_status if raw is not None else None


def counted(execute, sql, params, many, context):
    """A Django execute wrapper: it counts a statement only once the database ran it.

    In a request it also records the writes: no hook is added to the transaction. A statement
    that starts on an idle connection starts a new transaction (or is one, in autocommit)."""
    tracked = writes.get()
    if tracked is not None and _status(context) == psycopg.pq.TransactionStatus.IDLE:
        transactions.set(transactions.get() + 1)
    result = execute(sql, params, many, context)
    statements.set(statements.get() + 1)
    if tracked is not None and not tracked[0]:
        # A statement whose first word is not seen here counts as a write.
        word = sql[:24].split(None, 1)[:1] if isinstance(sql, str) else []
        if not word or word[0].upper() not in READS:
            status = _status(context)
            if status in (psycopg.pq.TransactionStatus.INTRANS, psycopg.pq.TransactionStatus.INERROR):
                if tracked[1] is None:
                    writes.set((False, transactions.get()))
            else:
                # Autocommit, or a connection that is not PostgreSQL: count the write as committed.
                writes.set((True, tracked[1]))
    return result


def rolled_back_only():
    """Whether every write of this request ran in its last transaction, which a
    deadlock or serialization failure has rolled back."""
    tracked = writes.get()
    return tracked is not None and not tracked[0] and tracked[1] in (None, transactions.get())


def attach(sender, connection, **kwargs):
    if counted not in connection.execute_wrappers:
        connection.execute_wrappers.append(counted)


def install():
    from django.core.signals import request_finished as finished, request_started as started
    from django.db.backends.signals import connection_created
    started.connect(request_started, weak=False, dispatch_uid='control_plane.availability.request')
    finished.connect(request_finished, weak=False, dispatch_uid='control_plane.availability.finished')
    connection_created.connect(attach, weak=False, dispatch_uid='control_plane.availability.statements')


def database_unavailable(exception):
    """Recognize driver availability errors without parsing messages or probing DBs."""
    if not isinstance(exception, OperationalError):
        return False
    cause = exception.__cause__
    if isinstance(cause, psycopg.OperationalError):
        state = cause.sqlstate
        # libpq connection failures can have no SQLSTATE. A fixed 503 does
        # not assert that operator intervention will be unnecessary.
        return state is None or state.startswith('08') or state in {
            '57P01', '57P02', '57P03', '53300',
        }
    if isinstance(cause, sqlite3.OperationalError):
        code = getattr(cause, 'sqlite_errorcode', None)
        return type(code) is int and (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return False


def contention(exception):
    """A deadlock or serialization failure that the database reported, in the
    failure or in the one that it raised from, such as the session store's UpdateError."""
    seen = exception
    for _depth in range(4):
        if seen is None:
            return False
        if isinstance(seen, DatabaseError) and getattr(seen.__cause__, 'sqlstate', None) in CONTENTION:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def unusable_request(exception):
    """A request whose data the application could not use, and not a failure of the service.

    The database refused a value of the request: a text with a NUL character, a text longer than its
    column or a number out of range (`DataError`). Or the view read the body of a request that has
    another content type than the view takes, such as a multipart form to a JSON route
    (`RawPostDataException`). The answer is a fixed 400. A write that the request made before the refused
    statement, outside its transaction, is kept, as it is for a 500."""
    return isinstance(exception, (DataError, RawPostDataException))


def frame_path(filename):
    """The last two parts of a source path, such as tenancy/views.py."""
    return filename.replace('\\', '/').split('/')[-2:]


def failure_summary(exception):
    """The exception classes of a chain, a database SQLSTATE and the innermost
    line of this application's code that the failure passed, each '-' when absent.

    No message is given, because a message can carry request values."""
    chain, seen = [], exception
    while seen is not None and len(chain) < 4:
        chain.append(type(seen).__name__)
        following = seen.__cause__ or seen.__context__
        # A driver error's implicit context is the code that it ran from, not a cause: Django
        # loads a session inside its own `except AttributeError` cache miss, so a refused
        # connection there read OperationalError<-OperationalError<-AttributeError.
        if isinstance(seen, psycopg.Error) and seen.__cause__ is None and \
                not isinstance(following, (DatabaseError, psycopg.Error)):
            following = None
        seen = following
    state = next((getattr(item, 'sqlstate', None) for item in (exception, getattr(exception, '__cause__', None))
                  if getattr(item, 'sqlstate', None)), None)
    # The innermost frame of this application's own code, not of a library.
    frames = [frame for frame in (traceback.extract_tb(exception.__traceback__) if exception is not None else [])
              if frame.filename.startswith(ROOT) and '/site-packages/' not in frame.filename]
    where = f'{"/".join(frame_path(frames[-1].filename))}:{frames[-1].lineno}' if frames else '-'
    return '<-'.join(chain) or '-', state or '-', where


# A path part that a log line keeps: a word of a route, such as `sign-in-sessions`.
ROUTE_WORD = re.compile(r'[a-z]+(?:[-._][a-z]+)*')
# The longest route word of this application has 20 characters; a link secret has more.
ROUTE_WORD_LENGTH = 20


def log_path(path):
    """The path for a log line, at most 80 characters: each part that is not a route word becomes `*`.

    A recovery link, an invitation link, a proposal link and a public link hold their secret as a part of
    the path. A part with a digit, an upper-case letter or more than 20 characters is a value of the
    request, so the line never holds it."""
    return '/'.join(part if not part or len(part) <= ROUTE_WORD_LENGTH and ROUTE_WORD.fullmatch(part) else '*'
                    for part in path.split('/'))[:80]


def log_server_error(request, exception):
    """One line for each uncaught failure, which Django logs only with DEBUG on."""
    logging.getLogger(__name__).error('Server error: method=%s path=%s exception=%s sqlstate=%s at=%s',
                                      request.method, log_path(request.path), *failure_summary(exception))


def server_error(request):
    """Django's uncaught-exception hook includes view and middleware failures.

    Django invokes this inside its active exception handler, after the failed
    operation unwinds. No request identity, template context or DB is read here.

    A read with an unavailable database answers 503. So does any other
    method when this request ran no database statement, such as a connection that
    the database refused or did not open in time, because then the request changed
    nothing in the database. After a statement, a write's outcome is unknown, and it
    keeps the 500.

    A request with data that the application could not use answers 400 (`unusable_request`).

    A deadlock or serialization failure also answers 503 when each write of this request ran
    in the transaction that failed. The database reported the failure and rolled that
    transaction back, so it kept nothing; a write in autocommit or in an earlier transaction
    keeps the 500, because that one can have committed. A retry
    then runs the request again from the same stored state. A connection failure after a
    statement is different: there the outcome of a commit can be unknown. As for a
    connection failure, an effect outside the database, such as a host call, is not recorded.
    """
    exception = sys.exception()
    log_server_error(request, exception)
    if unusable_request(exception):
        # The log line above keeps the class and the place, so a defect that reads as bad data still shows.
        if 'application/json' in request.headers.get('Accept', ''):
            response = JsonResponse({'error': UNUSABLE}, status=400)
        else:
            response = HttpResponse(UNUSABLE, status=400, content_type='text/plain; charset=utf-8')
        response['Cache-Control'] = 'no-store'
        response[HANDLER_HEADER] = '1'
        return response
    retryable = (request.method in ('GET', 'HEAD') or statements.get() == 0) and database_unavailable(exception)
    if not retryable and not (contention(exception) and rolled_back_only()):
        response = default_server_error(request)
        response[HANDLER_HEADER] = '1'
        return response
    if 'application/json' in request.headers.get('Accept', ''):
        response = JsonResponse({'error': MESSAGE}, status=503)
    else:
        response = HttpResponse(MESSAGE, status=503, content_type='text/plain; charset=utf-8')
    response['Retry-After'] = '5'
    response['Cache-Control'] = 'no-store'
    response[HANDLER_HEADER] = '1'
    return response
