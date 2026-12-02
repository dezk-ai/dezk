"""Application tests for observed no-uplink hostname egress packet state."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .firecracker import ProviderDenied
from .hostname_egress_namespace import (
    NamespacePacketBoundary,
    observe_namespace_denial,
)
from .hostname_egress_runtime import generation_context


def rules(element=None):
    values = []
    for family, table, name in (
            ("inet", "browser", "sites"),
            ("inet", "browser", "dns"),
            ("inet", "browser", "address_clients"),
            ("ip", "hostname_dns", "clients")):
        record = {"family": family, "table": table, "name": name}
        if element is not None and name == "sites":
            record["elem"] = element
        values.append({"set": record})
    return {"nftables": values}


class NamespacePacketBoundaryTests(TestCase):
    def setUp(self):
        self.context = generation_context({
            "owner": {name: str(uuid4()) for name in ("tenant", "subject", "workspace")},
            "generation": 9,
        }, "allow-all")
        self.withdrawals = []
        self.observations = []
        self.boundary = NamespacePacketBoundary(
            withdraw=lambda state: self.withdrawals.append(deepcopy(state)),
            observe=lambda context: self.observations.append(deepcopy(context)) or True,
            present=lambda _state: True,
        )

    def test_denial_withdrawal_and_absence_use_the_exact_generation(self):
        for method, state in (
                ("deny", "packets-denied"),
                ("withdraw", "packets-withdrawn"),
                ("absent", "packets-absent")):
            with self.subTest(method=method):
                self.assertEqual(getattr(self.boundary, method)(self.context), {
                    "schema": 1,
                    "context_digest": self.context["context_digest"],
                    "state": state,
                })
        self.assertEqual(len(self.withdrawals), 2)
        self.assertEqual(len(self.observations), 3)
        self.assertEqual(self.withdrawals[0], {
            "owner": self.context["owner"], "generation": 9,
        })

    def test_conflicting_context_or_observation_fails_closed(self):
        conflict = deepcopy(self.context)
        conflict["generation"] = 10
        with self.assertRaisesRegex(ProviderDenied, "namespace context"):
            self.boundary.deny(conflict)
        denied = NamespacePacketBoundary(
            withdraw=lambda _state: None, observe=lambda _context: False,
            present=lambda _state: True)
        with self.assertRaisesRegex(ProviderDenied, "withdrawal is unconfirmed"):
            denied.deny(self.context)

    def test_real_observer_requires_empty_sets_original_links_and_no_default_route(self):
        replies = [
            rules(),
            [{"dst": "10.77.0.0/24", "dev": "tap0", "scope": "link"}],
            [{"ifname": "lo"}, {"ifname": "tap0"}],
        ]
        with patch("workspaces.hostname_egress_namespace.browser_network.command",
                   side_effect=[json.dumps(value) for value in replies]):
            self.assertIs(observe_namespace_denial(self.context), True)

    def test_real_observer_denies_grants_uplinks_foreign_links_and_incomplete_sets(self):
        cases = (
            (rules([{"elem": {"concat": ["198.18.0.1", 443]}}]),
             [], [{"ifname": "lo"}, {"ifname": "tap0"}]),
            (rules(), [{"dst": "default", "dev": "eth0"}],
             [{"ifname": "lo"}, {"ifname": "tap0"}]),
            (rules(), [], [{"ifname": "lo"}, {"ifname": "tap0"}, {"ifname": "eth0"}]),
            ({"nftables": list(rules()["nftables"][:-1])},
             [], [{"ifname": "lo"}, {"ifname": "tap0"}]),
        )
        for observed_rules, routes, links in cases:
            with self.subTest(routes=routes, links=links), patch(
                    "workspaces.hostname_egress_namespace.browser_network.command",
                    side_effect=[json.dumps(observed_rules), json.dumps(routes), json.dumps(links)]):
                with self.assertRaises(ProviderDenied):
                    observe_namespace_denial(self.context)
