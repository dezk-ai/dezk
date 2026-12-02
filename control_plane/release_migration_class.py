"""The review of a release's pending migrations.

The report names each pending migration, the existing rows that each pending table or column removal drops, and the
reviewed operations that may add rows to existing tables. The upgrade's configuration guard reads it.
An extension may give its own review of the plan (the ``migration_review`` part), which keeps these keys and adds its
own.
This is an application guard and a reviewed operator input, not a proof that
the former release runs on the migrated database.
"""
import hashlib
import inspect
import json

from django.db import connections
from django.db.migrations import operations as ops
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.db.migrations.executor import MigrationExecutor

FORMAT = 'agent-platform.release-migration-class.v1'

# Tables, or exact table.column values, whose existing rows a pending migration may drop on a
# kept install (ADR 0210, 2026-10-28). Value: the reviewed reason that no tenant loses data it reads.
REVIEWED_ROW_DISPOSALS = {
    'tenancy_companyskill': 'ADR 0210 2026-10-26: retired library; curated revisions keep their own copies',
    'tenancy_tenantskillmigration': 'ADR 0210 2026-10-26: retired library migration records',
    'workspaces_outboxentry': '#456: written, never read',
    'workspaces_storagemanifest': '#456: written, never read',
    'tenancy_organization.role_model_version': '#466: the migration refuses unless every value is 1',
    'tenancy_companyrolemodelchange': '#466: cutover receipts; no tenant reads them',
    'tenancy_membership.role': '#466: every membership holds its roles as rows; 0165 refuses otherwise',
    'publication_authorityconsumer': '#618: old-mode issuer consumers; node authority never reads them',
    'publication_desktopconsumerproof': '#618: old-mode consumer receipts; node authority never reads them',
    'publication_desktopconsumerretirement': '#618: old-mode retirement records; node authority never reads them',
    'tenancy_organization.host_turn_bots': '#904: every launch runs the host loop (ADR 0243); nothing reads the list',
    'tenancy_organization.host_turn_loop': '#904: every launch runs the host loop (ADR 0243); nothing reads the flag',
    'tenancy_inboundapp.team': '#919: 0206 first copies each group into an app share row; nothing reads the column',
    'bot_versions.always_load': '#958: #956 removed always-load; the kept release reads and writes no value',
    'delivery_decisions': '#1042: content deliveries keep no policy decision since !5551; nothing reads the rows',
    'tenancy_publishedpage.body': '#1072 (owner, 2026-11-13): shared file copies move to the host share store; '
                                  'existing copies are deleted and their shares stop',
    'tenancy_publishedpage.slides': '#1072 (owner, 2026-11-13): slide PDFs move to the host share store; '
                                    'existing ones are deleted',
    # No code installs a measurement window, so these tables hold no rows that anything reads.
    # The content and controller schemas each drop their own measurement_windows and measurement_subjects.
    'measurement_windows': '#1344: no code installs a measurement window; nothing reads the rows',
    'measurement_subjects': '#1344: cohort rows of measurement windows that nothing installs or reads',
    'measurement_admissions': '#1344: measurement admission counts; nothing reads them since slice 10 (!6378)',
    'measurement_cancellations': '#1344: measurement cancellation counts; nothing reads them since slice 10 (!6378)',
    'measurement_completions': '#1344: measurement completion counts; nothing reads them since slice 10 (!6378)',
    'measurement_feedback': '#1344: measurement feedback copies; nothing reads them since slice 10 (!6378)',
    # Only the open edition wrote it, and docs/editions.md decision 2c took that ledger out of the open edition.
    'usage_rounds': '#1452: open usage ledger rows; no code writes or reads them after ADR 0303 2c changed',
}

# Reviewed RunPython and RunSQL operations that may add rows to existing tables on a kept install.
# Key: (app label, migration name, operation index). Value: (tables, operation_fingerprint(), reviewed reason).
# The configuration guard of a kept install accepts new rows in these tables and still refuses a changed or removed row.
# A changed operation no longer matches and the upgrade review refuses it.
REVIEWED_ROW_ADDITIONS = {
    ('tenancy', '0164_membership_role_rows', 0): (
        ('tenancy_membershiprole',), '0e27d120d478436a572a846098c08f0d90524106634ebe3de142cadd5aca6f04',
        '#466: one role row for each scalar membership role that has no row'),
    ('tenancy', '0202_getting_started_due', 1): (
        ('tenancy_textpreferences',), '45b6a35b1863ab3cd12dca4052433812845014e93eb44ca180c34cdb9bbed535',
        '#915: one not-due preferences row for each existing membership that has no row'),
    ('tenancy', '0206_drop_inboundapp_team', 0): (
        ('tenancy_inboundappshare',), 'f96714676f38b7804662f7ec11741d66fd432664c1017e402224cd5feb476da2',
        '#919: one share row for each app that has a 0204 group and no share row'),
}

def _source(function):
    if function is None:
        return None
    return {'qualname': f'{function.__module__}.{function.__qualname__}',
            'source': inspect.getsource(function)}


def operation_fingerprint(operation):
    """Return the reviewed fingerprint of a RunPython or RunSQL operation."""
    if type(operation) is ops.RunSQL:
        body = {'kind': 'RunSQL', 'sql': repr(operation.sql), 'reverse_sql': repr(operation.reverse_sql)}
    elif type(operation) is ops.RunPython:
        body = {'kind': 'RunPython', 'code': _source(operation.code), 'reverse_code': _source(operation.reverse_code)}
    else:
        raise TypeError('Only RunPython and RunSQL operations have a reviewed fingerprint.')
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _extension_review():
    """The ``migration_review`` part of an extension, or None in an open tree. The tree decides, not the edition
    setting of the process, so a commercial tree without the part refuses."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return None
    from workspaces.extensions import provided
    return provided('migration_review', {'DEZK_EDITION': COMMERCIAL})


def review_plan(plan):
    """The review of a Django migration plan of (migration, backwards) pairs: the report format and each pending
    migration, or the review of an extension's ``migration_review`` part."""
    review = _extension_review()
    if review is not None:
        return review.review_plan(plan)
    return {'format': FORMAT, 'pending': [{'app': migration.app_label, 'name': migration.name}
                                          for migration, _backwards in plan]}


def classify_database(alias='default'):
    """Review the pending forward plan from the migration files against one database."""
    executor = MigrationExecutor(connections[alias])
    # Conflicting leaf nodes make the plan ambiguous.
    if executor.loader.detect_conflicts():
        raise ValueError('The migration graph has conflicting leaf nodes.')
    executor.loader.check_consistent_history(connections[alias])
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    report = review_plan(plan)
    report['database'] = alias
    report['dropped_rows'] = dropped_rows(executor, plan, connections[alias])
    report['added_rows'] = added_rows(plan)
    return report


def check_database(alias='default'):
    """The routine migration-state check: pending migration names and the applied count.

    It reads the applied-migration records and the migration graph only.
    A conflicting graph or an inconsistent history raises ValueError with a plain message.
    """
    executor = MigrationExecutor(connections[alias])
    conflicts = executor.loader.detect_conflicts()
    if conflicts:
        raise ValueError('The migration graph has conflicting leaf nodes: ' + '; '.join(
            f"{app}: {', '.join(sorted(names))}" for app, names in sorted(conflicts.items()))
            + '. Add a merge migration.')
    try:
        executor.loader.check_consistent_history(connections[alias])
    except InconsistentMigrationHistory as error:
        raise ValueError(f'The applied migration history is inconsistent: {error}') from None
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    pending = [f'{migration.app_label}.{migration.name}' for migration, _backwards in plan]
    return pending, len(executor.loader.applied_migrations)


def dropped_rows(executor, plan, connection):
    """Count the existing rows or values that each pending DeleteModel or RemoveField drops.

    Only top-level operations are counted; other operations stay incompatible by class.
    """
    state = executor._create_project_state(with_applied_migrations=True)
    created, added, drops = set(), set(), []
    with connection.cursor() as cursor:
        for migration, backwards in plan:
            app = migration.app_label
            for index, operation in enumerate([] if backwards else migration.operations):
                kind = type(operation)
                if kind is ops.CreateModel:
                    created.add((app, operation.name_lower))
                elif kind is ops.AddField:
                    added.add((app, operation.model_name_lower, operation.name_lower))
                elif kind is ops.RemoveField and (app, operation.model_name_lower, operation.name_lower) in added:
                    # A column that this plan adds holds no existing value, and it is not in the
                    # database yet, so there is nothing to count (for example tenancy 0204 adds, 0206 drops).
                    pass
                elif kind in (ops.DeleteModel, ops.RemoveField):
                    model = state.models[app, getattr(operation, 'model_name_lower', operation.name_lower)]
                    if (app, model.name_lower) not in created and model.options.get('managed', True):
                        table = model.options.get('db_table') or f'{app}_{model.name_lower}'
                        column = rows = None
                        if kind is ops.RemoveField:
                            field = model.fields[operation.name].clone()
                            field.set_attributes_from_name(operation.name)
                            column = field.column
                        # A many-to-many field has no column; its count stays unknown and unreviewed.
                        if kind is ops.DeleteModel or column is not None:
                            sql = 'SELECT count(*) FROM ' + connection.ops.quote_name(table)
                            if column is not None:
                                sql += ' WHERE ' + connection.ops.quote_name(column) + ' IS NOT NULL'
                            cursor.execute(sql)
                            rows = cursor.fetchone()[0]
                        drops.append({'app': app, 'name': migration.name, 'index': index, 'table': table,
                                      'column': column, 'rows': rows,
                                      'reviewed': rows == 0 or (rows is not None and (
                                          table in REVIEWED_ROW_DISPOSALS
                                          or column is not None and f'{table}.{column}' in REVIEWED_ROW_DISPOSALS))})
                operation.state_forwards(app, state)
    return drops


def added_rows(plan):
    """List each pending operation that REVIEWED_ROW_ADDITIONS names, with the tables that may gain rows.

    An entry is reviewed only when the operation still has its reviewed fingerprint.
    """
    additions = []
    for migration, backwards in plan:
        for index, operation in enumerate([] if backwards else migration.operations):
            entry = REVIEWED_ROW_ADDITIONS.get((migration.app_label, migration.name, index))
            if entry is None:
                continue
            tables, expected, _reason = entry
            try:
                reviewed = operation_fingerprint(operation) == expected
            except (OSError, TypeError):
                reviewed = False
            additions.append({'app': migration.app_label, 'name': migration.name, 'index': index,
                              'tables': list(tables), 'reviewed': reviewed})
    return additions


# The refusal text of a plan that cannot be reviewed; an extension's review may give its own (``REFUSAL_TEXT``).
REFUSAL_TEXT = 'Release migrations cannot be reviewed ({error}).'


def refusal(alias, error):
    """Return the fail-closed report and its refusal text for a plan that cannot be reviewed."""
    review = _extension_review()
    if review is not None:
        return review.refusal(alias, error), review.REFUSAL_TEXT.format(error=error)
    return ({'format': FORMAT, 'database': alias, 'pending': None, 'dropped_rows': None, 'added_rows': None,
             'error': error}, REFUSAL_TEXT.format(error=error))
