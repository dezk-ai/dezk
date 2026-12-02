"""Frozen source list for migration 0020. Do not change after release."""
from .authority_triggers import TriggerSource
SOURCES = (TriggerSource('google_permission_policy', 'tenancy.GooglePermissionPolicy'),)
