"""Frozen trigger additions for migration 0018; do not edit after release."""
from .authority_triggers import TriggerSource

SOURCES = (TriggerSource('world_assignment', 'tenancy.WorldAssignment'),)
