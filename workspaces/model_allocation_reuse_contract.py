"""Closed retained-candidate seam; fresh worker admission remains required."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RetainedModelLaunchCandidate:
    """Current retained binding only; never live database admission."""

    selection_sha256: str
