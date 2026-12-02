"""Frozen source list for migration 0023 (shared-schema tables). Do not change after release."""
from .authority_triggers import TriggerSource
SOURCES = (TriggerSource('audit_policy', 'tenancy.AuditPolicy'),
           TriggerSource('audit_policy_version', 'tenancy.AuditPolicyVersion'),
           TriggerSource('member_attribute', 'tenancy.MemberAttribute'))
