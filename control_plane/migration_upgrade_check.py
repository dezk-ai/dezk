"""Focused migration upgrade check from the baseline release state (ADR 0214 amendment).

The check builds one empty database at the baseline once.
It applies every later migration, unapplies them to the baseline, and applies them again.
It compares the schema after each step and fails on a difference.
It runs on PostgreSQL only, and it also fails when a function that had PUBLIC EXECUTE revoked regains it.
It does not replay the history of a test case, and it does not run tests.
It refuses a database that already has tables.
It is a CI workflow check, not a tenant security boundary.

Usage: python -m control_plane.migration_upgrade_check
"""
import os
import sys
import time

# Last migration of each project app in the oldest release that a kept install of this edition runs.
# The baseline is the Community release 2026.11.29.45 (dezk f9aa00cdd), the release of the Community install
# on 2026-11-29.
# At each release of that install, set each app to its last applied migration in that release.
# Service schemas (schema_authority) are not in this check: the upgrade of that install lists
# and applies their pending migrations.
# A value of None means the app had no applied migration at the baseline (target (app, None),
# Django's unapplied state); an app that is not named here goes to its current leaf in the baseline step.
# A tree with extensions takes the baseline of its own kept installs (its ``upgrade_baseline`` part,
# :func:`upgrade_baseline`).
UPGRADE_BASELINE = {
    'publication': '0027_eligibility_trigger_columns',
    'tenancy': '0249_change_trigger_columns',
    'workspaces': '0005_remove_outbox_and_storage_manifest',
}


def upgrade_baseline():
    """The baseline of this tree: :data:`UPGRADE_BASELINE`, or in a tree with extensions its ``upgrade_baseline``
    part. The tree decides, not the edition setting of the process, so a commercial tree without the part
    refuses."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return UPGRADE_BASELINE
    from workspaces.extensions import provided
    return provided('upgrade_baseline', {'DEZK_EDITION': COMMERCIAL})


POSTGRESQL_SCHEMA = (
    ("SELECT 'column', c.relname || '.' || a.attname, format_type(a.atttypid, a.atttypmod) || "
     "CASE WHEN a.attnotnull THEN ' not null' ELSE '' END || coalesce(' default ' || pg_get_expr(d.adbin, d.adrelid), '') "
     "FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
     "LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum "
     "WHERE n.nspname='public' AND c.relkind IN ('r','p','v') AND a.attnum>0 AND NOT a.attisdropped"),
    ("SELECT 'relation', c.relname, c.relkind::text || ' ' || coalesce(c.relacl::text, '') "
     "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
     "WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S')"),
    ("SELECT 'index', indexname, indexdef FROM pg_indexes WHERE schemaname='public'"),
    ("SELECT 'constraint', c.relname || '.' || o.conname, pg_get_constraintdef(o.oid) "
     "FROM pg_constraint o JOIN pg_class c ON c.oid=o.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
     "WHERE n.nspname='public'"),
    ("SELECT 'trigger', c.relname || '.' || t.tgname, pg_get_triggerdef(t.oid) "
     "FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
     "WHERE n.nspname='public' AND NOT t.tgisinternal"),
    ("SELECT 'function', p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', "
     "md5(pg_get_functiondef(p.oid)) || ' public_execute=' || has_function_privilege('public', p.oid, 'EXECUTE') "
     "FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.prokind='f'"),
)


class UpgradeCheckFailed(Exception):
    pass


def schema(connection):
    """A sorted tuple of (kind, name, definition) rows for the user schema."""
    with connection.cursor() as cursor:
        if connection.vendor != 'postgresql':
            raise UpgradeCheckFailed(f'Unsupported database vendor {connection.vendor}.')
        rows = []
        for query in POSTGRESQL_SCHEMA:
            cursor.execute(query)
            rows.extend(tuple(row) for row in cursor.fetchall())
        return tuple(sorted(rows))


def difference(before, after):
    old, new = set(before), set(after)
    lines = [f'  - {row}' for row in sorted(old - new)] + [f'  + {row}' for row in sorted(new - old)]
    return '\n'.join(lines[:40]) + ('\n  ...' if len(lines) > 40 else '')


def regained_public_execute(before, after):
    """Functions that had PUBLIC EXECUTE revoked at the baseline and have it after the upgrade."""
    revoked = {name for kind, name, text in before if kind == 'function' and text.lower().endswith('public_execute=false')}
    return sorted(name for kind, name, text in after
                  if kind == 'function' and name in revoked and text.lower().endswith('public_execute=true'))


def baseline_targets(loader, baseline):
    graph = loader.graph
    missing = [f'{app}.{name}' for app, name in baseline.items()
               if name is not None and (app, name) not in graph.nodes]
    if missing:
        raise UpgradeCheckFailed(
            'The baseline names migrations that are not in the graph: ' + ', '.join(missing)
            + '. A change that renames or removes a migration that a kept install applied changes history; '
            'label the merge request ci::full, and update the upgrade baseline at the next release of that install.')
    leaves = {}
    for app, name in graph.leaf_nodes():
        leaves.setdefault(app, name)
    return [(app, baseline.get(app, name)) for app, name in sorted(leaves.items())]


def run(baseline=None, out=print):
    from django.db import connections
    from django.db.migrations.executor import MigrationExecutor

    connection = connections['default']
    if connection.introspection.table_names():
        raise UpgradeCheckFailed('The upgrade check needs an empty database; this database has tables.')
    started = time.monotonic()

    def step(message):
        out(f'{time.monotonic() - started:7.2f}s {message}')

    executor = MigrationExecutor(connection)
    if executor.loader.detect_conflicts():
        raise UpgradeCheckFailed('The migration graph has conflicting leaf nodes.')
    targets = baseline_targets(executor.loader, upgrade_baseline() if baseline is None else baseline)
    executor.migrate(targets)
    step('applied the baseline: ' + ', '.join(f'{app}.{"zero" if name is None else name}' for app, name in targets))
    at_baseline = schema(connection)

    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    forward = [f'{m.app_label}.{m.name}' for m, _backwards in executor.migration_plan(leaves)]
    if not forward:
        step('no migration follows the baseline')
        return []
    executor.migrate(leaves)
    upgraded = schema(connection)
    step(f'applied {len(forward)} later migrations: ' + ', '.join(forward))
    regained = regained_public_execute(at_baseline, upgraded)
    if regained:
        raise UpgradeCheckFailed('Functions regained PUBLIC EXECUTE in the upgrade: ' + ', '.join(regained))

    executor = MigrationExecutor(connection)
    try:
        executor.migrate(targets)
    except Exception as error:
        raise UpgradeCheckFailed(f'Unapplying the later migrations failed: {type(error).__name__}: {error}') from None
    rolled_back = schema(connection)
    step('unapplied them to the baseline')
    if rolled_back != at_baseline:
        raise UpgradeCheckFailed('Unapplying did not restore the baseline schema:\n'
                                 + difference(at_baseline, rolled_back))

    executor = MigrationExecutor(connection)
    executor.migrate(leaves)
    again = schema(connection)
    step('applied them again')
    if again != upgraded:
        raise UpgradeCheckFailed('A second upgrade gave a different schema:\n' + difference(upgraded, again))
    return forward


def main():
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    import django
    django.setup()
    try:
        forward = run()
    except UpgradeCheckFailed as error:
        print(f'Migration upgrade check failed: {error}', file=sys.stderr)
        return 1
    print(f'Migration upgrade check passed for {len(forward)} migrations after the baseline.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
