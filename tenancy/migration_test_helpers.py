"""Real migration upgrades on a private PostgreSQL database, with no shared rollback.

The caller must be synchronous and use the default database.
Each upgrade runs in a new database on the test server, and the helper drops it at exit.
The shared test database does not change, so its flush and rollback stay ordinary.
"""
from contextlib import contextmanager
from uuid import uuid4

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.migrations.executor import MigrationExecutor


def original_migration_graph(loader):
    """Select only retained original nodes for an explicit historical fixture."""
    loader.replace_migrations = False
    loader.build_graph()
    for key, migration in tuple(loader.replacements.items()):
        loader.graph.remove_replacement_node(key, migration.replaces)
    # This graph models a release that does not contain replacements.
    # Let Django record only the actual original migrations it executes.
    loader.replacements = {}
    return loader


@contextmanager
def migration_database(before):
    import psycopg
    from psycopg import sql
    original = connections[DEFAULT_DB_ALIAS]
    if original.vendor != 'postgresql':
        raise RuntimeError('Migration history fixtures require PostgreSQL.')
    config = original.settings_dict
    options = {key: value for key, value in config['OPTIONS'].items() if key != 'isolation_level'}
    database = original.copy(alias=DEFAULT_DB_ALIAS)
    database.settings_dict['NAME'] = 'migration_' + uuid4().hex
    name = sql.Identifier(database.settings_dict['NAME'])
    with psycopg.connect(dbname=config['NAME'], user=config['USER'], password=config['PASSWORD'],
                         host=config['HOST'], port=config['PORT'], autocommit=True, **options) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(name))
        connections[DEFAULT_DB_ALIAS] = database
        try:
            executor = MigrationExecutor(database)
            original_migration_graph(executor.loader)
            executor.migrate(before)
            yield executor.loader.project_state(before).apps
        finally:
            try:
                database.close()
            finally:
                connections[DEFAULT_DB_ALIAS] = original
                admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(name))
