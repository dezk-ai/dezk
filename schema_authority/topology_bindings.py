"""Finite ordinary-stack topology plans; no SQL or credential selection.

Schema variants are explicit generation requirements, not migrated artifacts.
The active baseline assembler and exporter do not consume this module yet.
"""
from .registry import service_schema
from .topology_protocol import (
    DatabaseGroup, MemberBinding, SchemaInstanceBinding, TopologyLayout,
)


# Each tuple is (member, authoritative service, optional target namespace).
# None names the unchanged canonical schema; control-plane is not a service app.
# docs/editions.md: these are the members of the open edition. The commercial members, their bundles and the order
# of the former single table come from an extension, the named part ``topology_members`` of the providers registry.
_OPEN_MEMBERS = (
    ('control-plane', None, None),
    ('model-ledger', 'model-ledger', None),
    ('host-model-gate', 'host-model-gate', None),
    ('reviewer-execution', 'reviewer-execution', None),
    ('node-process', 'node-process', None),
    ('content-service', 'content-service', None),
    ('controller-admission', 'controller-admission', None),
    ('connector-mcp', 'connector-call-log', None),
    ('connector-web-search', 'connector-call-log', 'connector_calls_web_search'),
    ('alert-notifier', 'alert-notifier', None),
    ('browser-execution', 'browser-execution', None),
    ('hostname-component/state', 'hostname-state', None),
    ('network-observation', 'network-observation', None),
)
_OPEN_REQUIRED = frozenset(member for member, _, _ in _OPEN_MEMBERS[:8])
# A selection holds all or none of the members of each optional bundle.
_OPEN_BUNDLES = (
    frozenset({'connector-web-search'}),
    frozenset({'alert-notifier'}),
    frozenset({'browser-execution'}),
    frozenset({'hostname-component/state', 'network-observation'}),
)


def _extension():
    """The commercial topology part, or None in the open edition. A commercial edition without it refuses."""
    from workspaces.extensions import provided
    return provided('topology_members')


_PART = _extension()
_MEMBERS = (_OPEN_MEMBERS if _PART is None else
            tuple(sorted(_OPEN_MEMBERS + tuple(_PART.MEMBERS), key=lambda row: _PART.ORDER.index(row[0]))))
# The required members and the optional bundles of a commercial selection; the open edition has none.
_REQUIRED = None if _PART is None else _OPEN_REQUIRED | _PART.REQUIRED
_OPTIONAL_BUNDLES = _OPEN_BUNDLES if _PART is None else tuple(_PART.BUNDLES)
_ALL = frozenset(member for member, _, _ in _MEMBERS)
# docs/editions.md: the open edition prepares and selects only its own members; each other member comes from the
# topology part of an extension. The topology, the named baseline and the preparation read this one test.
_OPEN_NAMES = frozenset(member for member, _, _ in _OPEN_MEMBERS)


def open_member(member):
    """Whether the open edition prepares and selects this member (docs/editions.md)."""
    return member in _OPEN_NAMES


OPEN_REQUIRED = _OPEN_REQUIRED
_REFUSAL = 'Unsupported ordinary database topology.'


class OrdinaryTopologySelector:
    """Pure implementation of TopologySelector for the closed ordinary profile."""

    def bind(self, member: str) -> MemberBinding:
        if type(member) is not str:
            raise ValueError(_REFUSAL)
        for known, service, target in _MEMBERS:
            if member != known:
                continue
            instance = None
            if service is not None:
                try:
                    source = service_schema(service)
                except KeyError as error:
                    raise ValueError(_REFUSAL) from error
                instance = SchemaInstanceBinding(source, target or source.schema)
            return MemberBinding(member, 'stack', instance)
        raise ValueError(_REFUSAL)

    def select(self, members: frozenset[str]) -> TopologyLayout:
        # docs/editions.md (audit 14 SH-N3): the tree decides, not the environment. A tree without the
        # topology part selects the open members and bundles; a tree with it needs the commercial members.
        open_selection = _PART is None
        required = OPEN_REQUIRED if open_selection else _REQUIRED
        if (type(members) is not frozenset
                or any(type(member) is not str for member in members)
                or not required <= members <= _ALL
                or open_selection and not all(open_member(member) for member in members)
                or any(members & bundle and not bundle <= members
                       for bundle in (_OPEN_BUNDLES if open_selection else _OPTIONAL_BUNDLES))):
            raise ValueError(_REFUSAL)
        bindings = tuple(self.bind(member) for member in sorted(members))
        namespaces = [('public' if binding.schema_instance is None
                       else binding.schema_instance.target_schema) for binding in bindings]
        if len(set(zip((binding.group for binding in bindings), namespaces, strict=True))) != len(bindings):
            raise ValueError(_REFUSAL)
        groups = (DatabaseGroup('stack', tuple(binding.member for binding in bindings)),)
        return TopologyLayout(1, groups, bindings)
