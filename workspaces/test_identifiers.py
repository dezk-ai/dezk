"""Shared identifier, integer and canonical JSON validators.

The migration tests pin each copy that the shared helpers strengthened.
"""
import math
from uuid import uuid1, uuid4

from django.test import SimpleTestCase

from . import (
    bot_store, connector_grant_authority,
    connector_service, connector_tool_config,
    managed_policy_contract, observations,
    schedule_store, skill_store,
)
from .firecracker import ProviderDenied
from .identifiers import (
    DuplicateKeyError, StrictJSONError, bounded_int, canonical_json, canonical_uuid,
    strict_loads, workspace_owner,
)


class _ComparesEqual(str):
    """A str subclass whose inequality always reports a match."""

    def __ne__(self, other):
        return False


def _deep(depth=200000):
    value = []
    for _ in range(depth):
        value = [value]
    return value


class CanonicalUUIDTests(SimpleTestCase):


    def test_callable_refusal_raises_its_own_error(self):
        def deny():
            raise ProviderDenied("Denied here.")
        with self.assertRaisesMessage(ProviderDenied, "Denied here."):
            canonical_uuid("x", deny)


class WorkspaceOwnerTests(SimpleTestCase):
    def test_closed_owner_of_canonical_identifiers(self):
        owner = {"workspace": str(uuid4()), "subject": str(uuid4()), "tenant": str(uuid4())}
        result = workspace_owner(owner, ProviderDenied, "Invalid owner.")
        self.assertEqual(result, owner)
        self.assertEqual(list(result), ["tenant", "subject", "workspace"])
        for bad in ({**owner, "extra": str(uuid4())}, {"tenant": owner["tenant"]},
                    {**owner, "tenant": owner["tenant"].upper()}, [owner]):
            with self.subTest(bad=bad), self.assertRaisesMessage(ProviderDenied, "Invalid owner."):
                workspace_owner(bad, ProviderDenied, "Invalid owner.")


class CanonicalJSONTests(SimpleTestCase):

    def test_refusals(self):
        for bad in ({"x": math.nan}, {"x": math.inf}, {"x": object()}, _deep()):
            with self.subTest(kind=type(bad)):
                with self.assertRaisesMessage(ProviderDenied, "Bad."):
                    canonical_json(bad, ProviderDenied, "Bad.")
        with self.assertRaisesMessage(ProviderDenied, "Big."):
            canonical_json("x" * 10, ProviderDenied, "Bad.", maximum=8, oversized="Big.")


class StrengthenedCopyTests(SimpleTestCase):
    """Each case passed on main before the copies were consolidated."""

    def test_uuid_copies_refuse_str_subclass(self):
        disguised = _ComparesEqual(str(uuid4()).upper())
        cases = (
            (bot_store._uuid, ProviderDenied), (connector_grant_authority._uuid, ProviderDenied),
            (connector_service._uuid, ProviderDenied), (connector_tool_config._uuid, ProviderDenied),
            (observations._uuid, ProviderDenied), (schedule_store._uuid, ProviderDenied),
        )
        for check, error in cases:
            with self.subTest(module=check.__module__), self.assertRaises(error):
                check(disguised, "owner")

    def test_canonical_copies_refuse_deep_nesting_with_their_own_error(self):
        value = _deep()
        # docs/editions.md decision 2e: the open tree checks its one copy of the canonical encoder here.
        cases = (
            (managed_policy_contract._canonical, ProviderDenied),
        )
        for encode, error in cases:
            with self.subTest(module=encode.__module__), self.assertRaises(error):
                encode(value)

    def test_plain_canonical_copies_refuse_non_finite_numbers(self):
        # docs/editions.md: the other copies are checked in their own tests.
        for encode in (canonical_json,):
            for number in (math.nan, math.inf):
                with self.subTest(module=encode.__module__, number=number):
                    with self.assertRaises(ValueError):
                        encode({"x": number})
        # json_copy gives the private copy that deepcopy gives. Each dict, list and tuple is new at
        # every level, and a value of another type keeps its type.
        from collections import OrderedDict
        from .identifiers import json_copy
        source = {"owner": {"tenant": "t"}, "ceiling": ["a", ["b"]], "pair": ({"k": 1}, 2), "n": None, "f": 1.5,
                  "ordered": OrderedDict(z=[1]), "raw": b"x"}
        copied = json_copy(source)
        self.assertEqual(copied, source)
        for path in (lambda v: v, lambda v: v["owner"], lambda v: v["ceiling"], lambda v: v["ceiling"][1],
                     lambda v: v["pair"][0], lambda v: v["ordered"], lambda v: v["ordered"]["z"]):
            self.assertIsNot(path(copied), path(source))
        self.assertEqual((type(copied["pair"]), type(copied["ordered"])), (tuple, OrderedDict))
        copied["owner"]["tenant"], copied["ceiling"][1][0] = "other", "c"
        self.assertEqual((source["owner"]["tenant"], source["ceiling"][1]), ("t", ["b"]))

    def test_skill_owner_without_subject_is_denied_not_key_error(self):
        with self.assertRaisesMessage(ProviderDenied, "Invalid owner."):
            skill_store._owner({"tenant": str(uuid4()), "workspace": str(uuid4())})
