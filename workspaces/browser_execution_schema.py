"""Generated browser schema metadata under the common catalog verifier."""
from .runtime_postgresql_schema import generated_service_policy
from . import browser_execution_schema_generated as generated
from .model_ledger_postgresql import SCHEMA_QUERIES as _QUERIES

REFUSAL = 'Browser evidence storage unavailable or conflicting.'
SCHEMA_QUERIES = {key: query.replace("'model_ledger'", "'browser_execution'") for key,query in _QUERIES.items()}
SCHEMA_POLICY = generated_service_policy('browser_execution', refusal=REFUSAL)
