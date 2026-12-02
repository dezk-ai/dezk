"""Generated current service schema contract. Do not edit by hand."""
from .runtime_catalog_queries import catalog_queries
SCHEMA_VERSION = 2
COLUMNS = {'account': (('store', 'uuid', True),
             ('identity', 'text', True),
             ('initial_budget', 'bigint', True),
             ('available', 'bigint', True),
             ('capacity', 'bigint', True),
             ('performance_enabled', 'boolean', True),
             ('cleanup_acknowledged', 'boolean', True),
             ('cleanup_page', 'bigint', True),
             ('cleanup_result', 'text', False),
             ('closed_at', 'double precision', False),
             ('lifecycle_binding', 'text', False),
             ('retired_at', 'double precision', False),
             ('execution_provenance', 'text', False)),
 'configuration': (('singleton', 'boolean', True),
                   ('database_identity', 'uuid', True),
                   ('service_store', 'uuid', True),
                   ('epoch', 'bigint', True),
                   ('schema_version', 'smallint', True),
                   ('runtime_role', 'text', True)),
 'reviews': (('store', 'uuid', True),
             ('nonce', 'text', True),
             ('digest', 'text', True),
             ('state', 'text', True),
             ('reserved', 'bigint', True),
             ('charged', 'bigint', True),
             ('result', 'text', False),
             ('usage', 'text', False),
             ('terminal', 'bigint', True),
             ('performance', 'text', False),
             ('performance_bound', 'bigint', True),
             ('audit_acknowledgement', 'text', False))}
TABLE_PRIVILEGES = {table: frozenset(rights) for table, rights in {'account': ['SELECT'],
 'configuration': ['SELECT'],
 'reviews': ['DELETE', 'INSERT', 'SELECT']}.items()}
UPDATES = {table: frozenset(rights) for table, rights in {'account': ['available',
             'cleanup_acknowledged',
             'cleanup_page',
             'cleanup_result',
             'closed_at',
             'retired_at'],
 'configuration': [],
 'reviews': ['charged', 'result', 'state', 'terminal', 'usage']}.items()}
SCHEMA_NAME = 'reviewer_execution'
CATALOG_QUERIES = catalog_queries(SCHEMA_NAME)
CATALOG_FINGERPRINT = '3d16f02699e718ecb54a371ac6f5e8f16b70f8a8bbd2f13bd06ff7198a3a9e8b'
TRIGGERS = (('account', 'O', 'preserve_account_binding', False),
 ('account', 'O', 'preserve_execution_provenance', False),
 ('account', 'O', 'preserve_namespace_lifecycle', False),
 ('configuration', 'O', 'preserve_service_binding', False),
 ('reviews', 'O', 'preserve_audit_acknowledgement', False),
 ('reviews', 'O', 'require_delete_phase', False))
EXECUTABLE_FUNCTIONS = ()
