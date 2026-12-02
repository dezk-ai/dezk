"""The pasted key of a remote MCP connector's custody secret (ADR 0077).

A member's pasted MCP key is its own bearer token. A secret that starts with :data:`SECRET_PREFIX` is not a pasted
key: the core refuses it (``connector_proxy.MCPCredential``).
The secret comes from custody and its value never leaves the connector service. No check here is a boundary.
"""

# A custody secret with this start is not a pasted token.
SECRET_PREFIX = b'mcp-oauth-1:'


def signed_in(secret):
    """Whether a custody secret is not a pasted key (it starts with :data:`SECRET_PREFIX`)."""
    return bytes(secret).startswith(SECRET_PREFIX)
