"""Generated current service schema contract. Do not edit by hand."""
from .runtime_catalog_queries import catalog_queries
SCHEMA_VERSION = 2
COLUMNS = {'gate': (('singleton', 'boolean', True),
          ('database_identity', 'uuid', True),
          ('store', 'uuid', True),
          ('epoch', 'bigint', True),
          ('schema_version', 'smallint', True),
          ('runtime_role', 'text', True),
          ('service_uid', 'bigint', True),
          ('lock_device', 'bigint', True),
          ('lock_inode', 'bigint', True),
          ('busy', 'bigint', True))}
TABLE_PRIVILEGES = {table: frozenset(rights) for table, rights in {'gate': ['SELECT']}.items()}
UPDATES = {table: frozenset(rights) for table, rights in {'gate': ['busy']}.items()}
SCHEMA_NAME = 'host_model_gate'
CATALOG_QUERIES = catalog_queries(SCHEMA_NAME)
CATALOG_FINGERPRINT = 'b2b01792c201103d6ef7d0cb450c2a5395e64bb6c14cb56b4c5a36c183700430'
TRIGGERS = (('gate', 'O', 'preserve_gate_binding', False),)
EXECUTABLE_FUNCTIONS = ()
