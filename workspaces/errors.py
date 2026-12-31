"""Shared runtime refusal and transient-freshness exceptions.

This module has zero internal project dependencies so control-plane,
publication, schema-authority, and data-plane modules can share error types
without importing the Firecracker hypervisor module.
"""


class ProviderDenied(Exception):
    """Missing, foreign, corrupt, stale, or unsupported provider state."""


class StartupCapacityUnavailable(ProviderDenied):
    """No preparation slot or guest memory is free; no new boot effect has started."""

    # ADR 0316: the bot slot whose turn returns to the queue and waits there, set by the host that prepared it.
    waiting_slot = None


class FreshnessUnavailable(ProviderDenied):
    """A denial that is transient by construction: the consumer's published
    authority is not current (a lease lapsed, a barrier is pending). Nothing
    may run on it, and nothing about the request is wrong; a caller may wait
    a bounded time and ask again."""
