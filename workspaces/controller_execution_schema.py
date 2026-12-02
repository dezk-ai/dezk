"""Controller schema contract under the existing fixed catalog verifier."""
from .runtime_postgresql_schema import generated_service_policy
from . import controller_execution_schema_generated as _schema_manifest
from . import controller_execution_schema_generated as generated

REFUSAL = 'Controller admission storage unavailable or conflicting.'
FINGERPRINT = _schema_manifest.CATALOG_FINGERPRINT
SCHEMA_POLICY = generated_service_policy('controller_execution', refusal=REFUSAL)
