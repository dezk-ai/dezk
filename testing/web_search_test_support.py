"""The web search provider test double.

An internal issue moved it from workspaces/web_search_contract.py, so the contract module holds no test code.
"""
from workspaces.web_search_contract import FAILURES, KEYED_PROVIDERS, PROVIDERS, SearchFailed, SearchOutcomeUnknown


class FakeSearchTransport:
    """Application test double for a provider; not a boundary and not a provider qualification."""

    def __init__(self, entries=(), *, provider='brave', fail=None, unknown=False):
        if provider not in PROVIDERS:
            raise ValueError('Unknown web search provider.')
        if fail is not None and fail not in FAILURES:
            raise ValueError('Unknown web search failure label.')
        self.provider = provider
        self.entries = list(entries)
        self.fail = fail
        self.unknown = unknown
        self.calls = []

    def search(self, query, limit, key):
        # A keyless provider takes no key; a keyed one takes its key bytes.
        if (key is not None if self.provider not in KEYED_PROVIDERS else type(key) is not bytes or not key):
            raise SearchFailed('credential-expired')
        self.calls.append((query, limit))
        if self.fail is not None:
            raise SearchFailed(self.fail)
        if self.unknown:
            raise SearchOutcomeUnknown()
        return [dict(entry) for entry in self.entries]

    def extract(self, urls, key):
        if type(key) is not bytes or not key:
            raise SearchFailed('credential-expired')
        self.calls.append((tuple(urls),))
        if self.fail is not None:
            raise SearchFailed(self.fail)
        return [dict(entry) for entry in self.entries]
