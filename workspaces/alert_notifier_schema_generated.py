"""Generated current service schema contract. Do not edit by hand."""
from .runtime_catalog_queries import catalog_queries
SCHEMA_VERSION = 2
COLUMNS = {'configuration': (('store', 'uuid', True),
                   ('database_identity', 'uuid', True),
                   ('schema_version', 'smallint', True),
                   ('epoch', 'bigint', True),
                   ('runtime_role', 'text', True),
                   ('next_position', 'bigint', True),
                   ('singleton', 'boolean', True)),
 'cursors': (('source', 'text', True), ('position', 'bigint', True)),
 'deliveries': (('event', 'text', True),
                ('tenant', 'text', True),
                ('subject', 'text', True),
                ('device', 'text', True),
                ('attempts', 'integer', True),
                ('next_at', 'double precision', True),
                ('state', 'text', True)),
 'events': (('id', 'text', True),
            ('source', 'text', True),
            ('source_row', 'bigint', True),
            ('tenant', 'text', True),
            ('subject', 'text', True),
            ('kind', 'text', True),
            ('conversation', 'text', False),
            ('created', 'double precision', True),
            ('text', 'text', False),
            ('markdown', 'text', False),
            ('severity', 'text', False),
            ('read_at', 'double precision', False),
            ('resolved_at', 'double precision', False),
            ('routine', 'text', False),
            ('grant_handle', 'text', False),
            ('position', 'bigint', True)),
 'subscriptions': (('tenant', 'text', True),
                   ('subject', 'text', True),
                   ('device', 'text', True),
                   ('endpoint', 'text', True),
                   ('p256dh', 'text', True),
                   ('auth', 'text', True),
                   ('session', 'text', True),
                   ('created', 'double precision', True),
                   ('expires', 'double precision', True))}
TABLE_PRIVILEGES = {table: frozenset(rights) for table, rights in {'configuration': ['SELECT'],
 'cursors': ['DELETE', 'INSERT', 'SELECT'],
 'deliveries': ['DELETE', 'INSERT', 'SELECT'],
 'events': ['DELETE', 'INSERT', 'SELECT'],
 'subscriptions': ['DELETE', 'INSERT', 'SELECT']}.items()}
UPDATES = {table: frozenset(rights) for table, rights in {'configuration': ['next_position'],
 'cursors': ['position'],
 'deliveries': ['attempts', 'next_at', 'state'],
 'events': ['read_at', 'resolved_at'],
 'subscriptions': ['auth', 'endpoint', 'expires', 'p256dh', 'session']}.items()}
SCHEMA_NAME = 'alert_notifier'
CATALOG_QUERIES = catalog_queries(SCHEMA_NAME)
CATALOG_FINGERPRINT = '0ffb3488e9be9f27c5689fe6cfced60eee262705fdf72ca35d6a9a1af3826248'
TRIGGERS = (('configuration', 'O', 'preserve_binding', False),
 ('cursors', 'O', 'preserve_cursor', False))
EXECUTABLE_FUNCTIONS = ()
