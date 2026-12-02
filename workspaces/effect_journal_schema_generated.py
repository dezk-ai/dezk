"""Generated current service schema contract. Do not edit by hand."""
from .runtime_catalog_queries import catalog_queries
SCHEMA_VERSION = 2
COLUMNS = {'attempts': (('attempt', 'uuid', True),
              ('body', 'text', True),
              ('phase', 'text', True),
              ('exclusion', 'text', False),
              ('terminal', 'text', False),
              ('recorded_at', 'double precision', True),
              ('journal', 'uuid', True)),
 'configuration': (('store', 'uuid', True),
                   ('database_identity', 'uuid', True),
                   ('schema_version', 'integer', True),
                   ('epoch', 'bigint', True),
                   ('runtime_role', 'text', True),
                   ('service', 'text', True)),
 'journals': (('journal', 'uuid', True),
              ('source_sha256', 'text', True),
              ('executor_identity', 'uuid', True),
              ('capacity', 'bigint', True),
              ('store', 'uuid', True)),
 'reconciliations': (('reconciliation', 'uuid', True),
                     ('attempt', 'uuid', True),
                     ('body', 'text', True),
                     ('journal', 'uuid', True))}
TABLE_PRIVILEGES = {table: frozenset(rights) for table, rights in {'attempts': ['DELETE', 'INSERT', 'SELECT'],
 'configuration': ['SELECT'],
 'journals': ['SELECT'],
 'reconciliations': ['DELETE', 'INSERT', 'SELECT']}.items()}
UPDATES = {table: frozenset(rights) for table, rights in {'attempts': ['exclusion', 'phase', 'terminal'],
 'configuration': [],
 'journals': ['capacity'],
 'reconciliations': []}.items()}
SCHEMA_NAME = 'effect_journal'
CATALOG_QUERIES = catalog_queries(SCHEMA_NAME)
CATALOG_FINGERPRINT = 'a2e488c416dbe4ec5704a3fde61a517c46dc9949059a7c339161885218709dd7'
TRIGGERS = (('attempts', 'O', 'preserve_journal', False),
 ('configuration', 'O', 'preserve_journal', False),
 ('journals', 'O', 'preserve_journal', False),
 ('reconciliations', 'O', 'preserve_journal', False))
EXECUTABLE_FUNCTIONS = ()
