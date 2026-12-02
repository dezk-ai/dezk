"""Closed MCP proposal storage contract; trusted host adapters supply the owner."""
from dataclasses import dataclass


@dataclass(frozen=True)
class MCPProposal:
    request: str
    nonce: str
    owner: str
    run: str
    value: str
    invocation: str | None
    recorded_at: float
    expires_at: float
    audit_event: str
