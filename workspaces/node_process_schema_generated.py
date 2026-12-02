"""Generated current service schema contract. Do not edit by hand."""
from .runtime_catalog_queries import catalog_queries
SCHEMA_VERSION = 2
COLUMNS = {'authorities': (('tenant', 'uuid', True),
                 ('binding', 'text', True),
                 ('required_revision', 'bigint', True),
                 ('candidate', 'bytea', False),
                 ('store', 'uuid', True)),
 'configuration': (('store', 'uuid', True),
                   ('database_identity', 'uuid', True),
                   ('schema_version', 'integer', True),
                   ('epoch', 'bigint', True),
                   ('runtime_role', 'text', True),
                   ('node', 'uuid', True),
                   ('launch_binding', 'text', True)),
 'generation_seals': (('owner', 'text', True),
                      ('generation', 'bigint', True),
                      ('command', 'uuid', True),
                      ('incarnation', 'uuid', True),
                      ('group_role', 'text', True)),
 'runs': (('run', 'uuid', True),
          ('owner', 'text', False),
          ('generation', 'bigint', False),
          ('claim', 'text', True),
          ('grant', 'text', True),
          ('retired', 'boolean', True),
          ('retired_at', 'double precision', False)),
 'service_groups': (('role', 'text', True),
                    ('identity', 'uuid', True),
                    ('service', 'text', True),
                    ('incarnation', 'uuid', False),
                    ('drain', 'uuid', False),
                    ('store', 'uuid', True))}
TABLE_PRIVILEGES = {table: frozenset(rights) for table, rights in {'authorities': ['INSERT', 'SELECT'],
 'configuration': ['SELECT'],
 'generation_seals': ['SELECT'],
 'runs': ['DELETE', 'INSERT', 'SELECT'],
 'service_groups': ['SELECT']}.items()}
UPDATES = {table: frozenset(rights) for table, rights in {'authorities': ['candidate', 'required_revision'],
 'configuration': ['launch_binding'],
 'generation_seals': [],
 'runs': ['claim', 'generation', 'grant', 'owner', 'retired', 'retired_at'],
 'service_groups': []}.items()}
SCHEMA_NAME = 'node_process'
CATALOG_QUERIES = catalog_queries(SCHEMA_NAME)
CATALOG_FINGERPRINT = 'b78649c40b867f76c419fa22bc8d7ba3c341e0db0130f4960522544119057039'
TRIGGERS = (('activities', 'O', 'preserve_node', False),
 ('authorities', 'O', 'preserve_node', False),
 ('configuration', 'O', 'preserve_node', False),
 ('generation_seals', 'O', 'preserve_node', False),
 ('runs', 'O', 'preserve_node', False),
 ('runs', 'O', 'preserve_run_tombstone', False),
 ('service_groups', 'O', 'preserve_node', False))
EXECUTABLE_FUNCTIONS = ()
