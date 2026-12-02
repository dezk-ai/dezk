"""The shared names of the hostname window stores (docs/editions.md decision 1 and its amendment of 2026-11-23).

The open window store keeps no window record and no archive.
The open window store (``workspaces.hostname_window_sink.SinkWindowStore``), the window store of an extension and
the DNS path use the same limits, errors, digests and window identity, so these names are here.
This module records nothing, keeps no state and grants no DNS, connection or packet authority.
The window stores and their checks are application guards, not a security boundary.
"""
from .hostname_policy_binding import _owner, _uuid
from .identifiers import is_hex_digest, validators

# The most windows that one window store holds at once; exhaustion refuses admission.
MAX_WINDOWS = 65536
TERMINAL_OUTCOMES = frozenset({"closed", "failed", "fenced"})


class HostnameWindowError(ValueError):
    """Window audit capacity or durable state is invalid."""


class HostnameWindowAuditDenied(HostnameWindowError):
    """No reserved capacity exists for this exact window."""


_integer = validators(HostnameWindowError).integer


def _policy_digest(policy):
    try:
        value = policy["digest"]
    except (KeyError, TypeError) as exc:
        raise HostnameWindowError("Invalid hostname policy digest.") from exc
    if not is_hex_digest(value):
        raise HostnameWindowError("Invalid hostname policy digest.")
    return value


def window_identity(owner, generation, policy, window, expires_at):
    """The checked identity of one window: tenant, subject, workspace, generation, policy digest, window, expiry."""
    owner = _owner(owner)
    return (
        owner["tenant"], owner["subject"], owner["workspace"],
        _integer(generation, "workspace generation", minimum=1),
        _policy_digest(policy), _uuid(window, "access window"),
        _integer(expires_at, "window expiry"),
    )
