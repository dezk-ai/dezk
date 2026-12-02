"""Tests for the network policy revision delta (ADR 0120 tests 10-12 at compiler level)."""

import unittest

from .hostname_policy import HostnamePolicyError, compile_policy
from .hostname_policy import (FINDING_CLASSES, MAX_FINDINGS, MAX_SUMMARY_CHARS,
                                    WIDENING_CLASSES, delta, summary_text, widens)
from .network_platform_ranges import platform_address_rules, platform_ranges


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


if __name__ == "__main__":
    unittest.main()
