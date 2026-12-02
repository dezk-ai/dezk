"""The open seams of the authority writes of tenancy (docs/editions.md).

These are the open emitters of the ``authority.write`` and ``authority.starting`` events
(``workspaces.extensions``, docs/editions.md amendment of 2026-11-26).
An extension may route a write of :func:`routed_write` to a writer of its own (an ``around`` hook), and may check
its own access when a process starts (:func:`starting`, a ``notify`` hook that raises to refuse the start).
The seams below are routed writes too: the context of one write (:func:`authority_change`), the reservation of
its planned result (:func:`reserve`) and the follow-up after a member loses access (:func:`revoked`).
In an open tree, which has no hook, a routed write runs as it is, the context and the reservation do nothing, the
follow-up runs after commit, and the start checks nothing more. A tree with extensions that lacks one of the two
hooks refuses the write and the start (audit 17 P2H-5); it never runs a write without its guard.
These are application guards, not a security boundary.
"""

from contextlib import nullcontext
from functools import wraps

from django.db import transaction


def starting():
    """At process start, the ``authority.starting`` hooks check their access under this process's identity."""
    from workspaces.extensions import required_run
    required_run('authority.starting')


def routed_write(function):
    """An authority write that an ``authority.write`` hook may route to the writer installed on the connection.
    The hook gets the undecorated function, whose module and name name the write, and its arguments."""
    @wraps(function)
    def write(*args, **kwargs):
        from workspaces.extensions import required_around
        return required_around('authority.write', function)(*args, **kwargs)
    return write


@routed_write
def authority_change():
    """The context of one authority write; a routed writer may give its own transaction."""
    return nullcontext()


@routed_write
def reserve(shape, *values):
    """After authorization and before its first write, a routed writer may reserve the planned result of the write
    that ``shape`` names (``member_deleted``, ``workspace_state`` or ``roles``). Without one, nothing is reserved."""


@routed_write
def revoked(member):
    """After commit, end the access of a member who is no longer active (tenancy.member_status.suspended); a routed
    writer may run it as a follow-up of its own."""
    from .member_status import suspended
    transaction.on_commit(lambda: suspended(member), robust=True)
