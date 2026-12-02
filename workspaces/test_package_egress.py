"""Focused application tests for ADR 0026 package destinations."""

import unittest

from .hostname_policy import compile_policy, decide
from .package_egress import (
    UBUNTU_PACKAGE_HOSTS,
    apply_ubuntu_package_defaults,
    ubuntu_package_rules,
)


NOW = 2_000_000_000
SUFFIXES = {"com"}


def rule(hostname):
    return {
        "hostname": hostname,
        "protocol": "https",
        "ports": [443],
        "starts_at": None,
        "expires_at": None,
    }


def source(mode, *, company_defaults=None, teams=None):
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
        team_only = compile_policy(source("team-only"), public_suffixes=SUFFIXES)
        self.assertEqual(self.decision(team_only, "archive.ubuntu.com")["decision"], "deny")
        original = source("defaults-plus-team", company_defaults=[rule("extra.example.com")])
        once = apply_ubuntu_package_defaults(original)
        twice = apply_ubuntu_package_defaults(once)
        self.assertEqual(once, twice)
        self.assertEqual(len(once["company_defaults"]), 3)
        # The runtime compiler applies the defaults, so a defaults-plus-team
        # generation reaches the Ubuntu hosts and a team-only one does not.
        from .hostname_egress_generation_policy import compile_hostname_policy
        for mode, expected in (("defaults-plus-team", "allow"), ("team-only", "deny")):
            compiled = compile_hostname_policy(source(mode))
            for hostname in UBUNTU_PACKAGE_HOSTS:
                self.assertEqual(self.decision(compiled, hostname)["decision"], expected, (mode, hostname))
