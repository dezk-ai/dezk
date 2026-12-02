"""Bounded guest-declared turn diagnostics containing no conversation data."""
from contextlib import contextmanager
import json
import os
import time

from .console_launcher import CONSOLE_FD_ENV, STAGES

from .protocol import HostProtocolError


def _failure_kind(error):
    for kind in (HostProtocolError, TimeoutError, ConnectionError, OSError,
                 ImportError, ValueError):
        if isinstance(error, kind):
            return kind.__name__
    return 'Exception'


def _console_sink(line):
    descriptor = int(os.environ[CONSOLE_FD_ENV])
    if descriptor < 3:
        raise ValueError('Invalid diagnostic descriptor.')
    payload = (line + '\n').encode('ascii')
    if os.write(descriptor, payload) != len(payload):
        raise OSError('Incomplete diagnostic write.')


def _write_record(line):
    try:
        _console_sink(line)
        return
    except Exception:
        pass  # Diagnostics must never become a prerequisite for a turn.
    try:
        print(line, flush=True)  # The service journal is the safe fallback.
    except Exception:
        pass


def _reason(error):
    """A bounded slug of a protocol rule's fixed message; nothing else qualifies.

    Bridge and protocol denials carry fixed literal text naming the rule that
    fired ("Every observed tool call requires one local result."); a slug of it
    names the rule to the host without carrying tool names, identifiers, or any
    content. Other exception types have no reason.
    """
    if not isinstance(error, HostProtocolError):
        return None
    text = str(error).lower()
    slug = ''.join(character if character.isalnum() else '-' for character in text).strip('-')
    while '--' in slug:
        slug = slug.replace('--', '-')
    return slug[:64].strip("-") or None


def emit(stage, status, error=None, *, elapsed_ms=None):
    # Never serialize error text, arbitrary class names, tool names, or IDs.
    record = {'event': 'hermes-guest-stage', 'schema': 1, 'trust': 'guest-declared',
              'stage': stage if stage in STAGES else 'unknown',
              'status': status if status in {'started', 'completed', 'failed'} else 'unknown'}
    if (status in {'completed', 'failed'} and type(elapsed_ms) is int
            and 0 <= elapsed_ms <= 86400000):
        record['elapsed_ms'] = elapsed_ms
    if error is not None:
        record['error_class'] = _failure_kind(error)
        reason = _reason(error)
        if reason:
            record['reason'] = reason
    _write_record(json.dumps(record, sort_keys=True, separators=(',', ':')))


def _clock():
    try:
        return time.monotonic_ns()
    except Exception:
        return None


def _elapsed(began):
    ended = _clock()
    return None if began is None or ended is None else min(86400000, max(0, (ended - began) // 1000000))


@contextmanager
def stage(name):
    began = _clock()
    emit(name, 'started')
    try:
        yield
    except Exception as error:
        emit(name, 'failed', error, elapsed_ms=_elapsed(began))
        raise
    else:
        emit(name, 'completed', elapsed_ms=_elapsed(began))
