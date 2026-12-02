"""The observations that the core announces (docs/editions.md amendment of 2026-11-26).

Each call below is an ``observe`` event of ``workspaces.extensions``: :func:`observe` gives a kind and its values
to the ``around`` hooks of the event, and the innermost call gives the answer of a core with no observer.
An extension may observe an event, a job, a sign-in, a computer start or an authority read, and may give a value
for its observations: the events of a content write.
With no hook, each call is a real no-op: no event is sent, a job or a sign-in is not observed, and a decorated call
runs as it is.
These calls are best-effort observations, not controls. This is an application guard, not a security boundary.
"""
from contextlib import nullcontext
import functools


def _passed(value):
    return value


# The answer of each kind when no extension observes it.
UNOBSERVED = {
    'event': lambda *args, **kwargs: False,
    'turn.staged': lambda: False,
    'turn.events': lambda *args: [],
    'turn.committed': lambda *args: False,
    'computer.start': _passed,
    'job': lambda group: nullcontext([True]),
    'sign_in.outcome': lambda request, value: None,
    'sign_in': lambda request, method: nullcontext(),
    'authority.published': lambda store: None,
    'authority.read': _passed,
}


def _unobserved(kind, *args, **kwargs):
    return UNOBSERVED[kind](*args, **kwargs)


def observe(kind, *args, **kwargs):
    """The answer of the ``observe`` hooks for ``kind``, one of :data:`UNOBSERVED`, with these values."""
    if kind not in UNOBSERVED:
        raise ValueError(f'Unknown observation {kind!r}.')
    from .extensions import around
    return around('observe', _unobserved)(kind, *args, **kwargs)


def _observed_call(kind, function):
    """``function``, observed as ``kind`` each time that it runs."""
    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        return observe(kind, function)(*args, **kwargs)
    return wrapped


def record(kind, outcome, started, *, group=None, pending=None):
    """Send one application event; False when no event is sent."""
    return observe('event', kind, outcome, started, group=group, pending=pending)


def turn_events_staged():
    """True when a content write stages turn events."""
    return observe('turn.staged')


def turn_write_events(records, kind, sequence, outcome, recorded_at, subject, conversation, message):
    """The numeric turn events of one content write of ``message`` in its transaction on the conversation
    ``records``; none with no observer."""
    return observe('turn.events', records, kind, sequence, outcome, recorded_at, subject, conversation, message)


def emit_committed_turn(group, outcome, seconds):
    return observe('turn.committed', group, outcome, seconds)


def backend_start_observed(function):
    """Observe a computer start; with no observer the start runs as it is."""
    return _observed_call('computer.start', function)


def auth_outcome(request, value):
    observe('sign_in.outcome', request, value)


def auth_observed(request, method):
    return observe('sign_in', request, method)


def publish_authority_state(store):
    """Publish the numeric state of a node authority store for an observer; with none, nothing."""
    observe('authority.published', store)


def authority_read_observed(function):
    """Observe the refused authority reads; with no observer the read runs as it is."""
    return _observed_call('authority.read', function)
