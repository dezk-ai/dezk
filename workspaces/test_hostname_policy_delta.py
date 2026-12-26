"""Tests for the network policy revision delta (ADR 0120 tests 10-12 at compiler level)."""

import unittest

from .hostname_policy import HostnamePolicyError, compile_policy
from .hostname_policy import (FINDING_CLASSES, WIDENING_CLASSES, delta, widens)
from .network_platform_ranges import platform_address_rules, platform_ranges
from .hostname_policy import decide_address
from .hostname_policy import decide
from .package_egress import UBUNTU_PACKAGE_HOSTS, apply_ubuntu_package_defaults
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from .node_authority import _canonical
from .observed_policy import MAX_OBSERVED_BYTES, OBSERVED_POLICY_FILE, ObservedPolicyLoader


NOW = 2_000_000_000
AT = NOW + 1
SUFFIXES = {"com", "example"}


def rule(hostname):
    return {"hostname": hostname, "protocol": "https", "ports": [443],
            "starts_at": None, "expires_at": None}


def address_rule(cidr, protocol="tcp", port_start=443, port_end=443):
    return {"cidr": cidr, "protocol": protocol, "port_start": port_start,
            "port_end": port_end, "starts_at": None, "expires_at": None}


def compiled(mode="team-only", grants=(), defaults=(), restrictions=(), locks=(),
             address_grants=(), address_restrictions=(), address_locks=(),
             configured_ranges=(), revision=1):
    source = {
        "schema": 1, "mode": mode, "policy_revision": revision, "platform_revision": 1,
        "evaluated_at": NOW, "expires_at": NOW + 300,
        "company_defaults": [rule(name) for name in defaults],
        "company_restrictions": [rule(name) for name in restrictions],
        "company_locks": [rule(name) for name in locks],
        "teams": [{"team": "team", "grants": [rule(name) for name in grants],
                   "restrictions": []}],
        "platform_denials": [], "mandatory_mediation": [],
        "company_address_grants": list(address_grants),
        "company_address_restrictions": list(address_restrictions),
        "company_address_locks": list(address_locks),
        "platform_address_denials": platform_address_rules(platform_ranges(configured_ranges)),
    }
    return compile_policy(source, public_suffixes=SUFFIXES)


def classes(result):
    return [(item["class"], item["value"]) for item in result["findings"]]


CURRENT = {"subject": compiled(grants=["a.example.com"],
                               address_grants=[address_rule("8.8.8.0/24")])}


class DeltaClassTests(unittest.TestCase):
    """Each ADR 0120 finding class from one bounded change."""


    def test_configured_platform_range_refuses_any_overlapping_allow(self):
        for cidr in ("10.9.1.0/24", "10.9.0.0/16", "10.0.0.0/8"):
            with self.subTest(cidr=cidr):
                candidate = {"subject": compiled(
                    grants=["a.example.com"], configured_ranges=("10.9.0.0/16",),
                    address_grants=[address_rule("8.8.8.0/24"), address_rule(cidr)])}
                result = delta(CURRENT, candidate, at=AT, platform_ranges=("10.9.0.0/16",))
                self.assertTrue(result["refused"])
                self.assertIn(("platform-adjacent", cidr), classes(result))
        without_setting = delta(CURRENT, {"subject": compiled(
            grants=["a.example.com"],
            address_grants=[address_rule("8.8.8.0/24"), address_rule("10.9.1.0/24")])}, at=AT)
        self.assertFalse(without_setting["refused"])
        self.assertEqual(without_setting["counts"]["private-reach"], 1)

    def test_intrinsic_classes_refuse_without_configuration(self):
        for cidr in ("127.0.0.0/8", "224.0.0.0/4", "0.0.0.0/0", "fe80::/10"):
            with self.subTest(cidr=cidr):
                candidate = {"subject": compiled(
                    grants=["a.example.com"],
                    address_grants=[address_rule("8.8.8.0/24"), address_rule(cidr)])}
                self.assertTrue(delta(CURRENT, candidate, at=AT)["refused"])

    def test_credentialed_reach_by_wildcard_hostname_and_address_containment(self):
        candidate = {"subject": compiled(
            grants=["a.example.com", "*.example.com"],
            address_grants=[address_rule("8.8.8.0/24"), address_rule("93.184.216.0/24")])}
        result = delta(CURRENT, candidate, at=AT,
                       credentialed_hosts=["model.example.com"],
                       credentialed_addresses=["93.184.216.34", "8.8.8.9"])
        self.assertEqual(classes(result), [
            ("new-hostname", "*.example.com"),
            ("new-address", "93.184.216.0/24"),
            ("credentialed-reach", "model.example.com"),
            ("credentialed-reach", "93.184.216.0/24"),
        ])
        self.assertIn("reaches 93.184.216.34/32", result["findings"][3]["detail"])


    def test_address_denial_changes_against_a_stable_allow(self):
        allow = address_rule("8.8.8.0/24")
        plain = {"subject": compiled(address_grants=[allow])}
        partial = {"subject": compiled(address_grants=[allow],
                                       address_restrictions=[address_rule("8.8.8.128/25")])}
        whole = {"subject": compiled(address_grants=[allow],
                                     address_locks=[address_rule("8.8.8.0/24")])}
        self.assertEqual(classes(delta(plain, partial, at=AT)),
                         [("restriction", "8.8.8.128/25")])
        self.assertEqual(classes(delta(partial, plain, at=AT)),
                         [("new-address", "8.8.8.128/25")])
        self.assertEqual(classes(delta(plain, whole, at=AT)),
                         [("restriction", "8.8.8.0/24")])
        self.assertEqual(classes(delta(whole, plain, at=AT)),
                         [("new-address", "8.8.8.0/24")])


class DeltaResultTests(unittest.TestCase):
    def test_findings_are_deterministic_across_input_order(self):
        current = {"b": compiled(grants=["a.example.com"]), "a": None}
        candidate = {"a": compiled(grants=["z.example.com", "b.example.com"]),
                     "b": compiled(grants=[])}
        first = delta(current, candidate, at=AT)
        second = delta(dict(reversed(list(current.items()))),
                       dict(reversed(list(candidate.items()))), at=AT)
        self.assertEqual(first, second)
        self.assertEqual([(item["class"], item["subject"], item["value"])
                          for item in first["findings"]], [
            ("mode-widened", "a", "none->team-only"),
            ("new-hostname", "a", "b.example.com"),
            ("new-hostname", "a", "z.example.com"),
            ("restriction", "b", "a.example.com"),
        ])


    def test_widens_follows_the_widening_classes_only(self):
        self.assertEqual(WIDENING_CLASSES, {"mode-widened", "new-hostname", "new-address"})
        for cls in FINDING_CLASSES:
            counts = {name: 0 for name in FINDING_CLASSES}
            counts[cls] = 1
            result = {"schema": 1, "findings": [], "counts": counts,
                      "refused": False, "truncated": False}
            with self.subTest(cls=cls):
                self.assertEqual(widens(result), cls in WIDENING_CLASSES)
        with self.assertRaises(HostnamePolicyError):
            widens({"schema": 1, "counts": {}, "refused": False, "truncated": False})


    def test_invalid_inputs_raise_the_compiler_error(self):
        document = compiled()
        tampered = {**document, "mode": "allow-all"}
        cases = (
            dict(current=[], candidate={}, at=AT),
            dict(current={"": document}, candidate={}, at=AT),
            dict(current={"s": tampered}, candidate={}, at=AT),
            dict(current={"s": {"mode": "none"}}, candidate={}, at=AT),
            dict(current={"s": document}, candidate={}, at=NOW - 1),
            dict(current={"s": document}, candidate={}, at=NOW + 300),
            dict(current={}, candidate={}, at="now"),
            dict(current={}, candidate={}, at=AT, credentialed_hosts=["*.example.com"]),
            dict(current={}, candidate={}, at=AT, credentialed_hosts="api.example.com"),
            dict(current={}, candidate={}, at=AT, credentialed_addresses=["10.0.0.1/8"]),
            dict(current={}, candidate={}, at=AT, credentialed_addresses=["host"]),
            dict(current={}, candidate={}, at=AT, platform_ranges=["10.9.1.0/16"]),
            dict(current={}, candidate={}, at=AT, platform_ranges="10.9.0.0/16"),
        )
        for index, case in enumerate(cases):
            with self.subTest(case=index), self.assertRaises(HostnamePolicyError):
                delta(**case)


# --- Merged from workspaces/test_network_platform_ranges.py ---

def _range_source(platform_rules, grants):
    return {
        "schema": 1, "mode": "team-only", "policy_revision": 1, "platform_revision": 1,
        "evaluated_at": NOW, "expires_at": NOW + 300,
        "company_defaults": [], "company_restrictions": [], "company_locks": [],
        "teams": [], "platform_denials": [], "mandatory_mediation": [],
        "company_address_grants": grants,
        "platform_address_denials": platform_rules,
    }

class PlatformRangeTests(unittest.TestCase):

    def test_configuration_is_strict_canonical_and_bounded(self):
        for value in ("10.9.1.5/16", "10.9.0.0", "not-a-range", "", "010.9.0.0/16",
                      "FE80::/10", "::ffff:10.0.0.0/104x", 7, None):
            with self.subTest(value=value), self.assertRaises(HostnamePolicyError):
                platform_ranges((value,))
        with self.assertRaises(HostnamePolicyError):
            platform_ranges("10.9.0.0/16")
        with self.assertRaises(HostnamePolicyError):
            platform_ranges(tuple(f"10.{index}.0.0/16" for index in range(257)))


    def test_compiled_rules_deny_the_metadata_endpoint_over_any_tenant_allow(self):
        rules = platform_address_rules(platform_ranges(("10.9.0.0/16",)))
        grants = [{"cidr": "0.0.0.0/0", "protocol": "tcp", "port_start": 1,
                   "port_end": 65535, "starts_at": None, "expires_at": None}]
        compiled = compile_policy(_range_source(rules, grants), public_suffixes={"com"})
        self.assertEqual(len(compiled["address_platform_denials"]), len(rules))
        for address, protocol in (("169.254.169.254", "tcp"), ("10.9.1.4", "udp"),
                                  ("127.0.0.1", "tcp")):
            with self.subTest(address=address):
                decision = decide_address(compiled, address=address, protocol=protocol,
                                          port=80, at=NOW + 1)
                self.assertEqual((decision["decision"], decision["reason"]),
                                 ("deny", "platform-denied"))
        self.assertEqual(decide_address(compiled, address="10.8.0.1", protocol="tcp",
                                        port=80, at=NOW + 1)["decision"], "allow")


# --- Merged from workspaces/test_package_egress.py ---

def _package_source(mode, *, company_defaults=None, teams=None):
    return {
        "schema": 1,
        "mode": mode,
        "policy_revision": 1,
        "platform_revision": 1,
        "evaluated_at": NOW,
        "expires_at": NOW + 300,
        "company_defaults": list(company_defaults or []),
        "company_restrictions": [],
        "company_locks": [],
        "teams": list(teams or []),
        "platform_denials": [],
        "mandatory_mediation": [],
    }

class PackageEgressTests(unittest.TestCase):
    def decision(self, policy, hostname):
        return decide(policy, hostname=hostname, protocol="https", port=443, at=NOW)


    def test_team_only_has_no_implicit_ubuntu_grants_and_defaults_are_idempotent(self):
        team_only = compile_policy(_package_source("team-only"), public_suffixes=SUFFIXES)
        self.assertEqual(self.decision(team_only, "archive.ubuntu.com")["decision"], "deny")
        original = _package_source("defaults-plus-team", company_defaults=[rule("extra.example.com")])
        once = apply_ubuntu_package_defaults(original)
        twice = apply_ubuntu_package_defaults(once)
        self.assertEqual(once, twice)
        self.assertEqual(len(once["company_defaults"]), 3)
        # The runtime compiler applies the defaults, so a defaults-plus-team
        # generation reaches the Ubuntu hosts and a team-only one does not.
        from .hostname_egress_generation_policy import compile_hostname_policy
        for mode, expected in (("defaults-plus-team", "allow"), ("team-only", "deny")):
            compiled = compile_hostname_policy(_package_source(mode))
            for hostname in UBUNTU_PACKAGE_HOSTS:
                self.assertEqual(self.decision(compiled, hostname)["decision"], expected, (mode, hostname))


# --- Merged from workspaces/test_observed_policy.py ---

def _observed_compiled(hostname="portal.example.com", revision=2):
    return compile_policy({
        "schema": 1, "mode": "defaults-plus-team", "policy_revision": revision, "platform_revision": 1,
        "evaluated_at": NOW, "expires_at": NOW + 300,
        "company_defaults": [{"hostname": hostname, "protocol": "https", "ports": [443],
                              "starts_at": None, "expires_at": None}],
        "company_restrictions": [], "company_locks": [], "teams": [], "platform_denials": [],
        "mandatory_mediation": [],
    }, public_suffixes={"com"})

class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

class ObservedPolicyLoaderTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.path = self.root / OBSERVED_POLICY_FILE
        self.clock = Clock()
        self.loader = ObservedPolicyLoader(self.root, clock=self.clock)

    def write(self, raw):
        temporary = self.root / "tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
        os.replace(temporary, self.path)


    def test_a_valid_file_loads_once_and_reloads_only_when_it_changes(self):
        first = _observed_compiled()
        self.write(_canonical(first))
        self.assertEqual(self.loader.current(), first)
        self.assertEqual(self.loader.current(), first)
        self.clock.now += 2
        self.assertEqual(self.loader.current(), first)
        self.assertEqual(self.loader.counts["loads"], 1)
        second = _observed_compiled("other.example.com", revision=3)
        self.write(_canonical(second))
        os.utime(self.path, ns=(1, 1))  # distinct identity even inside one second
        self.assertEqual(self.loader.current(), first)  # within the stat interval
        self.clock.now += 2
        self.assertEqual(self.loader.current(), second)
        self.assertEqual(self.loader.counts["loads"], 2)


    def test_an_oversized_or_invalid_file_reads_as_absent_and_is_counted(self):
        self.write(b"x" * (MAX_OBSERVED_BYTES + 1))
        self.assertIsNone(self.loader.current())
        self.assertEqual(self.loader.counts["invalid"], 1)
        self.clock.now += 2
        self.write(b'{"not": "a policy"}')
        self.assertIsNone(self.loader.current())
        self.assertEqual(self.loader.counts["invalid"], 2)
        self.clock.now += 2
        tampered = dict(_observed_compiled())
        tampered["digest"] = "0" * 64
        self.write(_canonical(tampered))
        self.assertIsNone(self.loader.current())
        self.assertEqual(self.loader.counts["invalid"], 3)
        self.clock.now += 2
        self.write(_canonical(_observed_compiled()))
        self.assertIsNotNone(self.loader.current())


if __name__ == "__main__":
    unittest.main()
