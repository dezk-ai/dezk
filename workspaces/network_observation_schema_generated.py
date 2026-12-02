"""Generated current service schema contract. Do not edit by hand."""
from .runtime_catalog_queries import catalog_queries
SCHEMA_VERSION = 2
COLUMNS = {'configuration': (('store', 'uuid', True),
                   ('database_identity', 'uuid', True),
                   ('schema_version', 'integer', True),
                   ('capacity', 'bigint', True),
                   ('runtime_role', 'text', True)),
 'observations': (('store', 'uuid', True),
                  ('tenant', 'text', True),
                  ('subject', 'text', True),
                  ('policy_revision', 'bigint', True),
                  ('policy_digest', 'text', True),
                  ('kind', 'text', True),
                  ('destination', 'text', True),
                  ('reason', 'text', True),
                  ('count', 'bigint', True),
                  ('first_seen', 'bigint', True),
                  ('last_seen', 'bigint', True)),
 'tenant_locks': (('store', 'uuid', True), ('tenant', 'text', True))}
TABLE_PRIVILEGES = {table: frozenset(rights) for table, rights in {'configuration': ['SELECT'],
 'observations': ['DELETE', 'INSERT', 'SELECT'],
 'tenant_locks': ['INSERT', 'SELECT', 'UPDATE']}.items()}
UPDATES = {table: frozenset(rights) for table, rights in {'configuration': [],
 'observations': ['count', 'last_seen'],
 'tenant_locks': []}.items()}
SCHEMA_NAME = 'network_observation'
CATALOG_QUERIES = catalog_queries(SCHEMA_NAME)
CATALOG_FINGERPRINT = 'cc9156af410a5deeb3e0c7f51f0d7e248c1f83c0d07566257fc6c3dea5c841a4'
TRIGGERS = ()
EXECUTABLE_FUNCTIONS = ()
