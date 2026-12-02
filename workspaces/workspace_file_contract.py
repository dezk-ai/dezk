"""ADR 0184 spike seam. Only a trusted adapter supplies owner and authority."""
from dataclasses import dataclass
from typing import Protocol

from .firecracker import Owner


@dataclass(frozen=True)
class FileTarget:
    owner: Owner
    generation: int
    endpoint: str


# ADR 0185 amendment (product owner, 2026-10-19): a Files start is one admitted wake.
FILES_START_PURPOSE = 'files-start'
# A queued Files start that has not booted by then is refused before any boot.
FILES_START_SECONDS = 120
FILES_START_STATES = frozenset({'queued', 'pending', 'running'})


class WorkspaceFileStart(Protocol):
    def __call__(self, owner: dict, login: dict) -> str:
        """Ask the owner's host for one admitted wake under this exact login.

        ``owner`` comes only from the trusted login reader. ``login`` holds only
        ``session_digest``; the host resolves it again. The result is exactly one
        of ``FILES_START_STATES``. A refusal raises ``ProviderDenied``. A start
        opens no desktop, takes no desktop control slot, and runs no model."""
        ...
