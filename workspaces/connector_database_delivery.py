"""Closed root connector capability seam; no SQL, credentials or activation."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ConnectorDatabaseInput:
    """Trusted root input. Each provider entry has profile, digest and binding."""
    owner: str
    providers: dict
