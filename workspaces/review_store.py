"""One durable store of exact independent review evidence (D3).

The automation and browser review stores repeated one store and drifted:
the browser copy validated neither its binding digest nor the proposal
shape. Both now share this base. It is an application guard that records
exact proposals and results; it grants no authority and performs no effect.
"""

from contextlib import contextmanager
import hashlib
import json

from .alignment import action_proposal, verify_result
from .conversations import identifier
from .desktop_authority import canonical_bytes, digest_checked
from .firecracker import ProviderDenied


class ReviewStore:
    """Retain one exact required review for each request.

    A subclass names the review ``KIND`` used in its closed messages, the
    ``ACTION_CLASS`` its proposals carry, the ``BINDING`` column, the replay
    ``CONFLICT`` message, and any ``EXTRA_COLUMNS`` with their initial values.
    The records object holds the rows. The runtime keeps browser reviews in
    the PostgreSQL ``browser_execution.reviews`` table of one run namespace
    (ADR 0198). No SQLite review backend exists.
    """

    KIND = None
    ACTION_CLASS = None
    BINDING = None
    CONFLICT = None
    EXTRA_COLUMNS = {}

    def __init__(self, records, statement, *, capacity=4096):
        try:
            self.records = records
            self.statement = json.loads(canonical_bytes(statement))
            self.capacity = capacity
            if type(capacity) is not int or capacity < 1 or records.review_configuration() != (
                    capacity, canonical_bytes(self.statement).decode("ascii")):
                raise ProviderDenied(f"{self.KIND.capitalize()} review configuration changed.")
        except BaseException:
            records.close()
            raise

    def close(self):
        self.records.close()

    @contextmanager
    def transaction(self):
        with self.records.transaction():
            yield

    def _public(self, row):
        return {
            "request": row["request"],
            self.BINDING: row[self.BINDING],
            "proposal": json.loads(row["proposal"]),
            "proposal_digest": row["proposal_digest"],
            "result": json.loads(row["result"]),
            "result_digest": row["result_digest"],
        }

    def _binding(self, request, binding):
        identifier(request)
        try:
            digest_checked(binding)
        except (TypeError, ValueError) as exc:
            raise ProviderDenied(f"{self.KIND.capitalize()} review binding denied.") from exc

    def inspect(self, request, binding):
        self._binding(request, binding)
        row = self.records.review_row(request)
        if row is None:
            return None
        if row[self.BINDING] != binding:
            raise ProviderDenied(self.CONFLICT)
        value = self._public(row)
        proposal = value["proposal"]
        try:
            canonical = action_proposal(
                proposal["class"], proposal["operation"], proposal["arguments"],
                destination=proposal["destination"], audience=proposal["audience"],
                authority=proposal["authority"])
            valid = (
                canonical == proposal
                and proposal["class"] == self.ACTION_CLASS
                and hashlib.sha256(canonical_bytes(proposal)).hexdigest()
                    == value["proposal_digest"]
                and hashlib.sha256(canonical_bytes(value["result"])).hexdigest()
                    == value["result_digest"]
                and verify_result(
                    value["result"], self.statement,
                    subject=proposal["authority"]["owner"]["subject"],
                    content=proposal, operation="action.propose"))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise ProviderDenied(
                f"{self.KIND.capitalize()} action review evidence unavailable.")
        return value

    def reserve(self, request, binding, proposal, result):
        self._binding(request, binding)
        encoded_proposal = canonical_bytes(proposal).decode("ascii")
        encoded_result = canonical_bytes(result).decode("ascii")
        proposal_digest = hashlib.sha256(encoded_proposal.encode("ascii")).hexdigest()
        result_digest = hashlib.sha256(encoded_result.encode("ascii")).hexdigest()
        expected = (binding, encoded_proposal, proposal_digest,
                    encoded_result, result_digest)
        with self.transaction():
            row = self.records.review_row(request)
            if row is not None:
                actual = tuple(row[name] for name in (
                    self.BINDING, "proposal", "proposal_digest", "result",
                    "result_digest"))
                if actual != expected:
                    raise ProviderDenied(self.CONFLICT)
            else:
                if self.records.review_count() >= self.capacity:
                    raise ProviderDenied(
                        f"{self.KIND.capitalize()} review capacity unavailable.")
                self.records.review_insert((request, *expected))
        return self.inspect(request, binding)
