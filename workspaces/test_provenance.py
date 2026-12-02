"""Hostile tests for the ADR 0028 provenance application guard."""

from copy import deepcopy
import hashlib
from unittest import TestCase
from uuid import uuid4

from .desktop_authority import canonical_bytes
from .firecracker import ProviderDenied
from .provenance import (
    MAX_SOURCES,
    accumulate_provenance,
    compile_source_record,
)


def digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


class ProvenanceTests(TestCase):
    def setUp(self):
        self.owner = {name: str(uuid4())
                      for name in ("tenant", "subject", "workspace")}
        self.revisions = {"audience": 3, "company": 4, "workspace": 7}
        self.shared_audience = {
            "kind": "shared", "scope": "room:finance",
            "membership_revision": 3,
            "members": sorted([self.owner["subject"], str(uuid4())]),
        }

    def source(self, access="subject-private", **changes):
        label = deepcopy(access) if isinstance(access, dict) else {"kind": access}
        if access == "subject-private":
            label["subject"] = self.owner["subject"]
        elif access == "audience-authorized":
            label.update(audience_digest=digest(self.shared_audience),
                         policy_revision=3)
        values = {
            "source": str(uuid4()), "owner": self.owner,
            "source_class": "history", "access": label,
            "operation": "history.read", "acquired_at": 100.0,
            "policy_revisions": self.revisions,
            "content_digest": "a" * 64,
        }
        values.update(changes)
        return compile_source_record(**values)

    def accumulated(self, *sources):
        return accumulate_provenance(
            list(sources), owner=self.owner,
            current_policy_revisions=self.revisions)


    def test_conflicting_cross_owner_stale_and_missing_sources_fail_closed(self):
        source = self.source()
        conflict = self.source(source=source["source"], content_digest="b" * 64)
        foreign_owner = {**self.owner, "subject": str(uuid4())}
        foreign = self.source(
            owner=foreign_owner,
            access={"kind": "subject-private",
                    "subject": foreign_owner["subject"]})
        for sets, revisions, message in (
            (([source], [conflict]), self.revisions, "Conflicting"),
            (([source, foreign],), self.revisions, "Cross-owner"),
            (([source],), {**self.revisions, "company": 5}, "Stale"),
            (([],), self.revisions, "unavailable"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(
                    ProviderDenied, message):
                accumulate_provenance(
                    *sets, owner=self.owner,
                    current_policy_revisions=revisions)


    def test_source_schema_access_owner_and_bounds_are_closed(self):
        source = self.source()
        hostile = (
            {**source, "extra": True},
            {**source, "access": {"kind": "unknown-access", "subject": self.owner["subject"]}},
            {**source, "access": {"kind": "subject-private", "subject": str(uuid4())}},
            {**source, "source_class": "model-asserted"},
        )
        for value in hostile:
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                accumulate_provenance(
                    [value], owner=self.owner,
                    current_policy_revisions=self.revisions)
        with self.assertRaisesRegex(ProviderDenied, "bound exceeded"):
            accumulate_provenance(
                [source] * (MAX_SOURCES + 1), owner=self.owner,
                current_policy_revisions=self.revisions)
