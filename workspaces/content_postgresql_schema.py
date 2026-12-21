"""Model-generated current content schema; no live backend selection."""
from .runtime_postgresql_schema import generated_service_policy

REFUSAL = 'Content storage unavailable or conflicting.'
SCHEMA_POLICY = generated_service_policy('content_service', refusal=REFUSAL)
