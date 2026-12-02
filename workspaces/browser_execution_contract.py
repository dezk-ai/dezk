"""Closed browser evidence seam; trusted host adapters create every scope.

These checks are application guards. They grant no website-effect authority or
operating-system isolation. Transaction loss never authorizes relay replay.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class BrowserNamespace:
    owner: dict
    run: str
    generation: int
    statement: dict
    review_capacity: int = 4096
    policy_capacity: int = 128
