"""Faster TransactionTestCase flush on PostgreSQL for tests; no production database use.

Django truncates every table after each TransactionTestCase test and then emits
post_migrate, which deletes and recreates the content types and permissions.
On PostgreSQL that costs about 130 ms per test, although a test usually writes
to a few of the 164 tables and never changes the post_migrate rows.

This flush clears only the tables that hold rows. It keeps the rows that the
last full flush left when their digest is unchanged, and any other state falls
back to Django's flush. A TRUNCATE also locks and truncates every table that
references a written table, so a superuser deletes the rows with
session_replication_role=replica instead. Like TRUNCATE, that fires no row
trigger and no foreign key check. Without superuser it truncates with the same
cascade that Django uses for available_apps. The result is the state that
Django's flush gives, except that kept rows keep their primary keys.
TEST_FAST_FLUSH=0 turns it off.
"""
from django.core.management import call_command
from django.core.management.color import no_style
from django.db import connections, transaction
from django.test import TransactionTestCase

_ORIGINAL = TransactionTestCase._fixture_teardown
# alias -> {table: digest} of the rows that a full flush and post_migrate left,
# or DISABLED when only Django's flush is correct for that database.
_SEEDED = {}
DISABLED = object()
# alias -> True when replica-mode DELETE has the effect of TRUNCATE.
_REPLICA_DELETE = {}


def _tables(connection):
    return sorted(connection.introspection.django_table_names(only_existing=True, include_views=False))


def _contents(connection, tables, seeded):
    """Return {table: digest or True} for each table that holds rows, in one query."""
    qn = connection.ops.quote_name
    parts = []
    for table in tables:
        if table in seeded:
            value = f"(SELECT md5(string_agg(t::text, ',' ORDER BY t::text)) FROM {qn(table)} t)"
        else:
            value = f"(SELECT 'rows' WHERE EXISTS (SELECT 1 FROM {qn(table)}))"
        parts.append(f'SELECT %s, {value}')
    with connection.cursor() as cursor:
        cursor.execute(' UNION ALL '.join(parts), tables)
        return {table: True if value == 'rows' else value for table, value in cursor.fetchall() if value is not None}


def _references_outside(connection, seeded):
    """Return True when a kept table has a foreign key to a table that a flush may truncate."""
    with connection.cursor() as cursor:
        for table in seeded:
            for _column, (_target_column, target) in connection.introspection.get_relations(cursor, table).items():
                if target not in seeded:
                    return True
    return False


def record_seed(connection):
    if _SEEDED.get(connection.alias) is DISABLED:
        return
    contents = _contents(connection, _tables(connection), {})
    seeded = set(contents)
    if _references_outside(connection, seeded):
        # A cascade could empty a kept table, so keep Django's flush.
        _SEEDED[connection.alias] = DISABLED
        return
    _SEEDED[connection.alias] = _contents(connection, sorted(seeded), seeded)
    with connection.cursor() as cursor:
        # A trigger enabled ALWAYS or REPLICA, or a rule, would act on a replica-mode DELETE.
        cursor.execute("SELECT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
                       " AND NOT EXISTS (SELECT 1 FROM pg_trigger WHERE NOT tgisinternal AND tgenabled IN ('A', 'R'))"
                       " AND NOT EXISTS (SELECT 1 FROM pg_rules WHERE schemaname = current_schema())")
        _REPLICA_DELETE[connection.alias] = cursor.fetchone()[0]


def clear_written_tables(connection):
    """Clear tables that hold rows; return False when only a full flush is correct."""
    seeded = _SEEDED.get(connection.alias, DISABLED)
    if seeded is DISABLED:
        return False
    contents = _contents(connection, _tables(connection), seeded)
    if any(contents.get(table) != digest for table, digest in seeded.items()):
        return False
    written = sorted(table for table in contents if table not in seeded)
    if written and _REPLICA_DELETE.get(connection.alias):
        qn = connection.ops.quote_name
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute('SET LOCAL session_replication_role = replica')
            cursor.execute('; '.join(f'DELETE FROM {qn(table)}' for table in written))
    elif written:
        connection.ops.execute_sql_flush(
            connection.ops.sql_flush(no_style(), written, reset_sequences=False, allow_cascade=True))
    return True


def fast_fixture_teardown(self):
    aliases = list(self._databases_names(include_mirrors=False))
    if (self.available_apps is not None or self.serialized_rollback
            or any(connections[alias].vendor != 'postgresql' for alias in aliases)):
        return _ORIGINAL(self)
    for alias in aliases:
        connection = connections[alias]
        if not clear_written_tables(connection):
            call_command('flush', verbosity=0, interactive=False, database=alias,
                         reset_sequences=False, allow_cascade=False, inhibit_post_migrate=False)
            record_seed(connection)


def install():
    TransactionTestCase._fixture_teardown = fast_fixture_teardown


def uninstall():
    TransactionTestCase._fixture_teardown = _ORIGINAL
    _SEEDED.clear()
    _REPLICA_DELETE.clear()
