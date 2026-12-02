"""Fixed instance catalog digests exported from their Django migrations.

docs/editions.md: the schema instances of this edition are the instances of the open members of the topology and those
of the members of an extension (a named part of the providers registry). The dezk export leaves out the generated
modules of an extension's instances. An instance without its module has no fingerprint
here, so its reader refuses it (``schema_instance_policy``, ``scripts.current_database_snapshot``).
"""
from importlib import import_module
from importlib.util import find_spec

# The instances of the open members of the topology (``schema_authority.topology_bindings``).
OPEN_INSTANCES = ('connector_calls_web_search',)


def _instances():
    from .extensions import provided
    part = provided('topology_members')
    added = () if part is None else tuple(target for _name, _service, target in part.MEMBERS if target is not None)
    return frozenset((*OPEN_INSTANCES, *added))


# The fixed instance names of this edition; ``schema_instance_policy`` loads only these.
INSTANCES = _instances()
FINGERPRINTS = {schema: import_module('.' + schema + '_schema_generated', __package__).CATALOG_FINGERPRINT
    for schema in sorted(INSTANCES)
    if find_spec(__package__ + '.' + schema + '_schema_generated') is not None}
