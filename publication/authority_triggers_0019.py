"""Frozen source list for migration 0019. Do not change after release."""
from .authority_triggers import TriggerSource
SOURCES = (TriggerSource('member_tailscale_connection', 'tenancy.MemberTailscaleConnection'),)
