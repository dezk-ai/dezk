"""Tests for the deployment-named platform address ranges (ADR 0089, ADR 0120)."""

import unittest

from .hostname_policy import HostnamePolicyError, compile_policy, decide_address
from .network_platform_ranges import (INTRINSIC_PLATFORM_RANGES, platform_address_rules,
                                      platform_ranges)


NOW = 2_000_000_000


def source(platform_rules, grants):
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
        compiled = compile_policy(source(rules, grants), public_suffixes={"com"})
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


if __name__ == "__main__":
    unittest.main()
