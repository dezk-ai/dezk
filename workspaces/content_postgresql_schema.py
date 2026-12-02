"""Model-generated current content schema; no live backend selection."""
from .runtime_postgresql_schema import generated_service_policy
from .model_ledger_postgresql import SCHEMA_QUERIES as _METADATA
from . import content_service_schema_generated as generated

REFUSAL = 'Content storage unavailable or conflicting.'
COLUMNS = generated.COLUMNS
TABLE_PRIVILEGES = generated.TABLE_PRIVILEGES
UPDATES = generated.UPDATES
SCHEMA_QUERIES = {key: query.replace("'model_ledger'", "'content_service'") for key, query in _METADATA.items()}
SCHEMA_POLICY = generated_service_policy('content_service', refusal=REFUSAL)
