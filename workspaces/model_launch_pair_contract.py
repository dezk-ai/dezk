"""Trusted record-reader port for the closed model launch pair.

The callback retains its caller's existing protected-file policy.
This Protocol grants no authentication or runtime admission.
"""
from pathlib import Path
from typing import Literal, Protocol

# An extension's launcher may name a service of its own, with its pin fields.
ModelLaunchService = Literal['model-ledger', 'host-model-gate', 'reviewer-execution']


class LaunchRecordReader(Protocol):
    def __call__(self, path: Path) -> dict:
        """Read one protected exact record, or preserve its original refusal."""
        ...
