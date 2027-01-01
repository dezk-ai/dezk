"""Compatibility re-export of ``workspaces.client_address``."""
from workspaces.client_address import (
    ADDRESS_LENGTH,
    CLIENT_ADDRESS_HEADER,
    CLIENT_ADDRESS_SETTING,
    TRUSTED_CLIENT_ADDRESS_HEADERS,
    edge_client_address,
    recovery_address,
    request_peer_address,
    trusted_client_address_header,
)

__all__ = (
    'ADDRESS_LENGTH',
    'CLIENT_ADDRESS_HEADER',
    'CLIENT_ADDRESS_SETTING',
    'TRUSTED_CLIENT_ADDRESS_HEADERS',
    'edge_client_address',
    'recovery_address',
    'request_peer_address',
    'trusted_client_address_header',
)
