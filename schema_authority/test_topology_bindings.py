"""Pure operator binding controls; no PostgreSQL or migration qualification.

docs/editions.md: these are the members of the open edition, which both editions have. The members of an extension,
their bundles and their selection are tested with the tests of that extension.
"""
from dataclasses import FrozenInstanceError, dataclass
from unittest import TestCase
from unittest.mock import patch

from . import topology_bindings
from .registry import CURRENT
from .topology_bindings import OPEN_REQUIRED, OrdinaryTopologySelector
from .topology_protocol import MemberBinding, TopologyLayout
from testing import edition_test_support


def open_selection():
    """A patch under which the selector decides as an open tree does: no topology part (docs/editions.md SH-N3)."""
    return patch.multiple(topology_bindings, _PART=None, _MEMBERS=topology_bindings._OPEN_MEMBERS)


# Note: formerly in schema_authority/topology_protocol.py; only tests use it
# (a commercial test imports it from here).
@dataclass(frozen=True)
class FixedTopologyFake:
    """A declared test double; it does not validate PostgreSQL privileges."""
    members: frozenset[str]
    layout: TopologyLayout

    def bind(self, member: str) -> MemberBinding:
        if type(member) is str:
            for binding in self.layout.bindings:
                if binding.member == member:
                    return binding
        raise ValueError('Unsupported ordinary database topology.')

    def select(self, members: frozenset[str]) -> TopologyLayout:
        if type(members) is not frozenset or members != self.members:
            raise ValueError('Unsupported ordinary database topology.')
        return self.layout


OPTIONS = (
    frozenset({'connector-web-search'}),
    frozenset({'alert-notifier'}),
    frozenset({'browser-execution'}),
    frozenset({'hostname-component/state', 'network-observation'}),
)
MAXIMUM = OPEN_REQUIRED.union(*OPTIONS)
VARIANTS = {
    'connector-web-search': ('connector-call-log', 'connector_calls_web_search'),
}


class TopologyBindingTests(TestCase):
    def setUp(self):
        self.selector = OrdinaryTopologySelector()

    def test_all_fixed_variants_retain_exact_current_model_authority(self):
        for member, (service, schema) in VARIANTS.items():
            with self.subTest(member=member):
                instance = self.selector.bind(member).schema_instance
                self.assertIs(instance.source, CURRENT[service])
                self.assertEqual(instance.target_schema, schema)
                self.assertTrue(instance.requires_instance_generation)
                self.assertNotEqual(instance.source.schema, schema)
                with self.assertRaises(FrozenInstanceError):
                    instance.target_schema = 'foreign'
        # docs/editions.md: the open edition binds no member that it does not have.
        if edition_test_support.open_edition():
            # Note: the connector effect journal is a member of an extension too.
            for member in ('connector-google', 'custody-effect-journal', 'connector-effect-journal', 'unknown'):
                with self.subTest(open=member), self.assertRaises(ValueError):
                    self.selector.bind(member)

    def test_missing_authority_refuses_individual_and_complete_selection(self):
        with patch('schema_authority.topology_bindings.service_schema', side_effect=KeyError('missing')), \
                open_selection():
            with self.assertRaises(ValueError):
                self.selector.bind('connector-mcp')
            with self.assertRaises(ValueError):
                self.selector.select(OPEN_REQUIRED)
        self.assertIsNone(self.selector.bind('control-plane').schema_instance)
        # The open hostname component is the state database and the network observation only.
        hostname = frozenset({'hostname-component/state', 'network-observation'})
        with open_selection():
            # docs/editions.md: the open topology needs only the open members.
            self.assertEqual({binding.member for binding in self.selector.select(OPEN_REQUIRED).bindings},
                             set(OPEN_REQUIRED))
            self.assertEqual({binding.member for binding in self.selector.select(OPEN_REQUIRED | hostname).bindings},
                             set(OPEN_REQUIRED | hostname))
            # A bundle is whole or absent; a missing required member or an unknown member refuses.
            for members in (OPEN_REQUIRED | {'hostname-component/state'}, OPEN_REQUIRED - {'connector-mcp'},
                            OPEN_REQUIRED | {'unknown'}):
                with self.subTest(members=len(members)), self.assertRaises(ValueError):
                    self.selector.select(members)

    def test_fixed_fake_uses_same_binding_and_selection_ports(self):
        with open_selection():
            layout = self.selector.select(OPEN_REQUIRED)
            self.assertEqual({binding.member for binding in self.selector.select(MAXIMUM).bindings}, set(MAXIMUM))
        fake = FixedTopologyFake(OPEN_REQUIRED, layout)
        self.assertIs(fake.select(OPEN_REQUIRED), layout)
        self.assertEqual(fake.bind('connector-mcp'), self.selector.bind('connector-mcp'))
        with self.assertRaises(ValueError):
            fake.select(MAXIMUM)
        with self.assertRaises(ValueError):
            fake.bind('connector-web-search')
