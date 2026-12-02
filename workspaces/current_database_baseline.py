"""Closed root baseline seams; no SQL, process admission or live activation.

The compiled member requirement of a serving profile. This module does not check the root path of a record or
replay the service identities of an earlier run.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class BaselineComponentRequirement:
    """Compiled enabled-profile target; the manifest cannot redirect its path."""
    service: str
    path: str
