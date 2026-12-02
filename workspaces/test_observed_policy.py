"""The observed candidate loader (ADR 0120 observe mode, host side)."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from .hostname_policy import compile_policy
from .node_authority import _canonical
from .observed_policy import MAX_OBSERVED_BYTES, OBSERVED_POLICY_FILE, ObservedPolicyLoader


NOW = 2_000_000_000


def compiled(hostname="portal.example.com", revision=2):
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
        first = compiled()
        self.write(_canonical(first))
        self.assertEqual(self.loader.current(), first)
        self.assertEqual(self.loader.current(), first)
        self.clock.now += 2
        self.assertEqual(self.loader.current(), first)
        self.assertEqual(self.loader.counts["loads"], 1)
        second = compiled("other.example.com", revision=3)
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
        tampered = dict(compiled())
        tampered["digest"] = "0" * 64
        self.write(_canonical(tampered))
        self.assertIsNone(self.loader.current())
        self.assertEqual(self.loader.counts["invalid"], 3)
        self.clock.now += 2
        self.write(_canonical(compiled()))
        self.assertIsNotNone(self.loader.current())
