"""Frozen source list for migration 0021. Do not change after release."""
from .authority_triggers import TriggerSource
SOURCES = (TriggerSource('model_endpoint_trust', 'tenancy.ModelEndpointTrust'),
           TriggerSource('confidential_check_policy', 'tenancy.ConfidentialCheckPolicy'))
