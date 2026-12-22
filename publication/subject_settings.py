"""The closed, per-pass model/review source interface (ADR 0182).

Implementations must not retain source answers across candidate audit.
"""
from typing import Protocol


class SubjectSettings(Protocol):
    def models(self, subject: str) -> tuple[dict | None, dict]:
        """Return model and bot selections, or deny an unavailable subject."""
        ...

    def jobs(self, subject: str) -> dict:
        """Return each bot's selection for its background jobs (ADR 0316), after ``models`` answered."""
        ...

    def review(self, subject: str) -> dict[str, str]:
        """Return current review modes; unresolved settings require review."""
        ...
