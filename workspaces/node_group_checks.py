"""Closed service-group reads over independently selected leaf records.

These functions share behavior, never profiles, connections or table grants.
The open node dispatch reads the drain and the seals of a node service group, so it fails closed on a database where
an extension set them. The open edition sets none.
"""
from .admission_owner import owner_checked
from .firecracker import ProviderDenied


def require_group_open(records, role, owner, generation):
    if records.group(role)['drain'] is not None:
        raise ProviderDenied('Node service fleet is draining.')
    if records.seal(role,owner_checked(owner),generation) is not None:
        raise ProviderDenied('Workspace authority generation is sealed.')


class ServiceGenerationSeals:
    """Closed compatibility argument for shared generation checks; not SQL."""
    def __init__(self, records, role):
        self.records,self.role=records,role

    def close(self):
        self.records.close()
