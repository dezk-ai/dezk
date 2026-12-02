"""Frozen source list for migration 0026. Do not change after release."""
from .authority_triggers import TriggerSource

_MEMBER = 'SELECT "organization_id" AS tenant FROM "tenancy_membership" WHERE "id" = {row}."membership_id"'
SOURCES = (TriggerSource('app_wake_authority', 'publication.AppWakeAuthority', _MEMBER),)
