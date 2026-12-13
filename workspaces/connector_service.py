"""The connector quota ledger and the transport failures that the connector services share (ADR 0035).

The MCP, web search and route proxy services use the quota ledger, the closed failures and the identifier
checks here. A connector service of a further connector kind comes from an extension.

This module is an application guard. It grants no provider authority.
"""
from datetime import datetime, timezone
import time

from .errors import ProviderDenied
from .identifiers import canonical_uuid, workspace_owner


class GrantRevoked(Exception):
    """Raised by a transport when the provider reports the grant is no longer valid.

    Its text is one closed label, such as ``api-401``, or empty."""


class TransportFailed(Exception):
    """Raised by a transport for any provider failure; its text is never surfaced."""


class QuotaExhausted(ProviderDenied):
    """The admitted subject has exhausted the connector's local provider quota."""


def checked_uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f"Invalid connector {what}.")


_uuid = checked_uuid


def checked_owner(value):
    return workspace_owner(value, ProviderDenied, "Invalid connector owner.")


_owner = checked_owner


def checked_grant(value):
    if not isinstance(value, dict) or set(value) != {"handle", "grant_version"}:
        raise ProviderDenied("Invalid connector grant.")
    if type(value["grant_version"]) is not int or value["grant_version"] < 1:
        raise ProviderDenied("Invalid connector grant.")
    return {"handle": _uuid(value["handle"], "grant"), "grant_version": value["grant_version"]}


_grant = checked_grant


class QuotaLedger:
    """Durable per-day provider quota per (tenant, provider, subject) with reserved headroom.

    The platform never consumes the headroom: a call is denied once the day's usage plus
    its cost would exceed the limit less the headroom fraction. Days are UTC.
    """

    def __init__(self, *_args, **_options):
        # The ledger opens only from its PostgreSQL records (ADR 0198); it never falls back to SQLite.
        raise ProviderDenied('Connector quota records required.')

    def _configure(self, limits, headroom, clock):
        if not isinstance(limits, dict) or not limits or any(
                not isinstance(key, str) or not key or len(key)>128 or '\x00' in key
                or type(value) is not int or not 1 <= value < 2**63 for key,value in limits.items()):
            raise ProviderDenied("Invalid connector quota limits.")
        if not isinstance(headroom, float) or not 0 <= headroom < 1:
            raise ProviderDenied("Invalid connector quota headroom.")
        self.limits, self.headroom, self.clock = dict(limits), headroom, clock
        self._owned_factory = None

    @classmethod
    def from_records(cls, records, limits, *, headroom=0.2, clock=time.time):
        value = cls.__new__(cls)
        value._configure(limits, headroom, clock)
        value.records = records
        return value

    def close(self):
        try:
            self.records.close()
        finally:
            if self._owned_factory is not None:
                self._owned_factory.close()
                self._owned_factory = None

    def _day(self):
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%d")

    def usable(self, provider):
        if provider not in self.limits:
            raise ProviderDenied("Connector provider quota undeclared.")
        return min(self.limits[provider], int(self.limits[provider] * (1 - self.headroom)))

    @staticmethod
    def _scope(tenant, provider, subject):
        if any(not isinstance(value, str) or not value or len(value)>128 or '\x00' in value
               for value in (tenant,provider,subject)):
            raise ProviderDenied('Invalid connector quota scope.')

    def reserve(self, tenant, provider, subject, cost):
        """Account before the provider call; an unknown commit is never retried."""
        self._scope(tenant,provider,subject)
        if type(cost) is not int or not 1 <= cost < 2**63:
            raise ProviderDenied('Invalid connector quota cost.')
        used = self.records.reserve(self._day(),tenant,provider,subject,cost,self.usable(provider))
        if used is None:
            raise QuotaExhausted("Connector provider quota exhausted.")
        return used

    def used(self, tenant, provider, subject):
        self._scope(tenant,provider,subject)
        self.usable(provider)
        return self.records.used(self._day(),tenant,provider,subject)
