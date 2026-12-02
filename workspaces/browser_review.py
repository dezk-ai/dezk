"""Durable review evidence for brokered browser input operations.

The runtime keeps these rows in PostgreSQL (``BrowserReviewRecords``).

This application guard does not authorize or observe semantic website effects.
"""

import json

from .desktop_authority import canonical_bytes
from .firecracker import ProviderDenied
from .review_store import ReviewStore


TERMINAL = frozenset({"created", "denied", "unknown"})


class BrowserReviewStore(ReviewStore):
    """Retain exact review and one browser-command attempt edge."""

    KIND = "browser"
    ACTION_CLASS = "computer-use"
    BINDING = "binding_digest"
    CONFLICT = "Conflicting browser command replay."
    EXTRA_COLUMNS = {"state": "reviewed", "response": None}

    def _public(self, row):
        value = super()._public(row)
        value["state"] = row["state"]
        value["response"] = (json.loads(row["response"])
                             if row["response"] is not None else None)
        return value

    def attempt(self, request, binding_digest):
        with self.transaction():
            row = self.records.review_row(request)
            if row is None or row["binding_digest"] != binding_digest:
                raise ProviderDenied("Browser action review evidence unavailable.")
            if row["state"] == "reviewed":
                self.records.review_attempt(request, binding_digest)
        return self.inspect(request, binding_digest)

    def finish(self, request, binding_digest, state, response):
        if state not in TERMINAL or state != "created" and response is not None:
            raise ProviderDenied("Invalid browser command outcome.")
        encoded = canonical_bytes(response).decode("ascii")
        with self.transaction():
            row = self.records.review_row(request)
            if row is None or row["binding_digest"] != binding_digest:
                raise ProviderDenied("Browser action review evidence unavailable.")
            if row["state"] in TERMINAL:
                if (row["state"], row["response"]) != (state, encoded):
                    raise ProviderDenied("Conflicting browser command outcome.")
            else:
                self.records.review_finish(request, binding_digest, state, encoded)
        return self.inspect(request, binding_digest)
