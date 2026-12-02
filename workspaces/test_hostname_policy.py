"""Hostile tests for the ADR 0026 pure hostname-policy application guard."""

from copy import deepcopy
from hashlib import sha256
import json
import unittest

from .hostname_policy import (HostnamePolicyError, compile_policy, decide,
                              decide_address, decide_address_denial,
                              normalize_hostname, ADDRESS_DOCUMENT_FIELDS)


NOW = 2_000_000_000
SUFFIXES = {"com", "co.uk", "example"}


def rule(hostname, protocol="https", ports=(443,), starts_at=None, expires_at=None):
    return {
        "hostname": hostname,
        "protocol": protocol,
        "ports": list(ports),
        "starts_at": starts_at,
        "expires_at": expires_at,
    }


def address_rule(cidr, protocol="tcp", port_start=443, port_end=443,
                 starts_at=None, expires_at=None):
    return {"cidr": cidr, "protocol": protocol,
            "port_start": port_start, "port_end": port_end,
            "starts_at": starts_at, "expires_at": expires_at}


def source(mode="defaults-plus-team", **changes):
    value = {
        "schema": 1,
        "mode": mode,
        "policy_revision": 7,
        "platform_revision": 3,
        "evaluated_at": NOW,
        "expires_at": NOW + 300,
        "company_defaults": [rule("default.example.com")],
        "company_restrictions": [],
        "company_locks": [],
        "teams": [],
        "platform_denials": [],
        "mandatory_mediation": [],
    }
    value.update(changes)
    return value


def legacy_document(policy):
    body = {key: deepcopy(value) for key, value in policy.items()
            if key != "digest" and key not in ADDRESS_DOCUMENT_FIELDS}
    digest = sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True).encode("ascii")).hexdigest()
    return {**body, "digest": digest}


class HostnameNormalizationTests(unittest.TestCase):

    def test_accepts_valid_alabel_and_rejects_ambiguous_idna(self):
        self.assertEqual(normalize_hostname("xn--bcher-kva.example"),
                         "xn--bcher-kva.example")
        for value in ("faß.example", "bu\u0308cher.example", "example\u3002com",
                      "xn--.example", "-bad.example", "bad-.example"):
            with self.subTest(value=value), self.assertRaises(HostnamePolicyError):
                normalize_hostname(value)

    def test_rejects_ip_literals_and_wildcard_confusion(self):
        for value in ("127.0.0.1", "::1", "[::1]", "*example.com", "a.*.example.com",
                      "*", "example", "example..com", "example.com.."):
            with self.subTest(value=value), self.assertRaises(HostnamePolicyError):
                normalize_hostname(value)


class PublicSuffixCacheTests(unittest.TestCase):
    def test_normalized_suffixes_are_reused_and_refusals_are_not_cached(self):
        from . import hostname_policy
        hostname_policy._SUFFIX_CACHE.clear()
        first = hostname_policy._public_suffixes(["CO.UK", "com"])
        self.assertEqual(first, ("co.uk", "com"))
        self.assertIs(hostname_policy._public_suffixes(("com", "CO.UK", "com")), first)
        for bad in (["*.com"], ["com", 1], [["com"]], "com"):
            with self.subTest(bad=bad), self.assertRaises(HostnamePolicyError):
                hostname_policy._public_suffixes(bad)
        self.assertEqual(len(hostname_policy._SUFFIX_CACHE), 1)
        for index in range(5):
            hostname_policy._public_suffixes([f"example{index}"])
        self.assertLessEqual(len(hostname_policy._SUFFIX_CACHE), 4)


class HostnamePolicyCompilerTests(unittest.TestCase):
    def compile(self, value=None, **changes):
        return compile_policy(source(**changes) if value is None else value,
                              public_suffixes=SUFFIXES)

    def decision(self, policy, hostname, protocol="https", port=443, at=NOW):
        return decide(policy, hostname=hostname, protocol=protocol, port=port, at=at)

    def test_four_modes_have_closed_expected_behavior(self):
        team = {"team": "sales", "grants": [rule("team.example.com")],
                "restrictions": []}
        cases = {
            "none": (False, False, False),
            "allow-all": (True, True, True),
            "defaults-plus-team": (True, True, False),
            "team-only": (False, True, False),
        }
        for mode, expected in cases.items():
            policy = self.compile(mode=mode, teams=[team])
            actual = tuple(self.decision(policy, hostname)["decision"] == "allow"
                           for hostname in ("default.example.com", "team.example.com",
                                            "unlisted.example.com"))
            self.assertEqual(actual, expected, mode)


    def test_compiled_policy_cannot_be_applied_before_its_evaluation_time(self):
        policy = self.compile()
        self.assertEqual(self.decision(policy, "default.example.com", at=NOW - 1)["reason"],
                         "policy-not-yet-valid")


    def test_closed_schemas_and_bounds_fail_closed(self):
        invalid_sources = []
        invalid_sources.append({**source(), "guest_mode": "allow-all"})
        invalid_sources.append({**source(), "schema": True})
        invalid_sources.append({**source(), "mode": "permit"})
        invalid_sources.append({**source(), "policy_revision": True})
        invalid_sources.append({**source(), "evaluated_at": float(NOW)})
        invalid_sources.append({**source(), "expires_at": NOW})
        invalid_sources.append(source(teams=[
            {"team": "same", "grants": [], "restrictions": []},
            {"team": "same", "grants": [], "restrictions": []},
        ]))
        for value in invalid_sources:
            with self.subTest(value=value), self.assertRaises(HostnamePolicyError):
                self.compile(value)

        invalid_rules = (
            {**rule("ok.example.com"), "path": "/admin"},
            rule("ok.example.com", protocol="tcp"),
            rule("ok.example.com", ports=()),
            rule("ok.example.com", ports=(0,)),
            rule("ok.example.com", ports=(True,)),
            rule("ok.example.com", starts_at=NOW + 20, expires_at=NOW + 10),
            rule("ok.example.com", expires_at=NOW + 301),
        )
        for value in invalid_rules:
            with self.subTest(value=value), self.assertRaises(HostnamePolicyError):
                self.compile(company_defaults=[value])


class AddressPolicyCompilerTests(unittest.TestCase):
    def compile(self, **changes):
        return compile_policy(source(**changes), public_suffixes=SUFFIXES)

    def decision(self, policy, address, protocol="tcp", port=443, at=NOW):
        return decide_address(policy, address=address, protocol=protocol, port=port, at=at)


    def test_address_rules_are_canonical_deterministic_and_closed(self):
        rules = [address_rule("203.0.113.0/24", port_start=8443, port_end=8443),
                 address_rule("10.0.0.0/8", port_start=22, port_end=22)]
        first = self.compile(company_address_grants=rules)
        second = self.compile(company_address_grants=list(reversed(rules)))
        self.assertEqual(first, second)
        invalid = (
            address_rule("10.0.0.1/24"),
            address_rule("10.0.0.0/8", protocol="icmp"),
            address_rule("10.0.0.0/8", port_start=0),
            address_rule("10.0.0.0/8", port_start=100, port_end=99),
            {**address_rule("10.0.0.0/8"), "priority": 1},
        )
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(HostnamePolicyError):
                self.compile(company_address_grants=[item])
