"""Frozen source list for migration 0022. Do not change after release."""
from .authority_triggers import TriggerSource
SOURCES = (TriggerSource('model_key', 'tenancy.ModelKey'),)
