"""Control-plane queries per minute, by caller, in each Django process.

Each query is a round trip to the shared PostgreSQL server. This counts
the queries every Django connection runs, under a label for the caller: a
publisher stage, a host service action, or a web view. Once a minute each
process that ran queries prints one line with its total and its largest labels.

Labels are fixed names only, never query text, parameters, or identifiers.
This is a measurement. It is not a limit and it does not change any query.
"""
import collections
import contextvars
import os
import sys
import threading
import time
from control_plane import dezk_env

REPORT_SECONDS = 60
TOP = 8

label = contextvars.ContextVar('query_volume_label', default='other')

_counts = collections.Counter()
_lock = threading.Lock()
_reporter = None
_stopped = threading.Event()


def labelled(name):
    """Set the label for the queries that follow in this context."""
    label.set(str(name)[:64])


def _count(execute, sql, params, many, context):
    with _lock:
        _counts[label.get()] += 1
        _start_reporter()
    return execute(sql, params, many, context)


def _start_reporter():
    global _reporter
    if _reporter is None and not _stopped.is_set():
        _reporter = threading.Thread(target=_report_forever, name='query-volume', daemon=True)
        _reporter.start()


def take():
    """The counts since the last call, and reset them."""
    with _lock:
        counts = dict(_counts)
        _counts.clear()
    return counts


def line(counts, seconds=REPORT_SECONDS):
    total = sum(counts.values())
    top = ', '.join(f'{name}={value}' for name, value in
                    sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:TOP])
    return f'{time.strftime("%H:%M:%S")} Query volume: {total} in {seconds} s; {top}'


def _report_forever():
    while not _stopped.wait(REPORT_SECONDS):
        counts = take()
        # The test runner turns the report off; the counts still reset.
        if counts and dezk_env.get('DEZK_QUERY_VOLUME') != '0':
            print(line(counts), file=sys.stderr, flush=True)


def stop():
    """Stop this process's reporter for good, before a one-thread step.

    The caller has already stopped query-producing services.
    Return only after the reporter exits; refuse a reporter that does not stop.
    Future counts cannot restart it in this retiring process.
    """
    with _lock:
        _stopped.set()
        reporter = _reporter
    if reporter is not None:
        reporter.join(timeout=3)
        if reporter.is_alive():
            raise RuntimeError('Query volume reporter did not stop.')


def _attach(sender, connection, **kwargs):
    if _count not in connection.execute_wrappers:
        connection.execute_wrappers.append(_count)


def install():
    from django.db.backends.signals import connection_created
    connection_created.connect(_attach, weak=False, dispatch_uid='control_plane.query_volume')


class LabelMiddleware:
    """Labels a web request's queries with its view name, never its path."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        labelled('web')
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        labelled('web:' + getattr(view_func, '__name__', 'view'))
