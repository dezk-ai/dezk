"""The release migration review: pending migrations, dropped and added rows, and the command."""
import json
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, migrations, models
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase

from . import release_migration_class as subject


def forward_data(apps, schema_editor):
    pass


def reverse_data(apps, schema_editor):
    pass


def migration(name, *operations, app='fixture'):
    item = migrations.Migration(name, app)
    item.operations = list(operations)
    return item


class CommandTests(TestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command('classify_release_migrations', *args, stdout=out)
        return json.loads(out.getvalue())

    def test_current_database_has_no_pending_migration_and_drops_are_counted(self):
        report = self.run_command()
        self.assertEqual(report['format'], subject.FORMAT)
        self.assertEqual(report['database'], 'default')
        self.assertEqual(report['pending'], [])
        self.assertEqual(report['dropped_rows'], [])
        self.assertEqual(report['added_rows'], [])
        # The routine check reads the records and the graph only.
        out = StringIO()
        call_command('classify_release_migrations', '--check', stdout=out)
        self.assertIn('none pending', out.getvalue())
        # A pending drop reports existing rows; only a reviewed table passes the review.
        from tenancy.models import Organization
        Organization.objects.create(name='Kept', slug='kept')
        executor = MigrationExecutor(connection)
        # A column that the same plan adds and then drops is not in the database to count.
        plan = [(migration('0998_add', migrations.AddField('organization', 'brief', models.TextField(null=True)),
                           app='tenancy'), False),
                (migration('0999_drop', migrations.RemoveField('organization', 'brief'),
                           migrations.RemoveField('organization', 'slug'),
                           migrations.DeleteModel('Organization'), app='tenancy'), False)]
        drops = subject.dropped_rows(executor, plan, connection)
        self.assertEqual([(item['column'], item['rows'], item['reviewed']) for item in drops],
                         [('slug', 1, False), (None, 1, False)])
        with patch.dict(subject.REVIEWED_ROW_DISPOSALS, {'tenancy_organization': 'test'}):
            self.assertTrue(all(item['reviewed'] for item in subject.dropped_rows(executor, plan, connection)))
        # The install upgrade's configuration guard keeps company configuration exact.
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        from upgrade_steps import ConfigurationChanged, ConfigurationGuard, StepRefused, configuration_rule

        def sql(query):
            with connection.cursor() as cursor:
                cursor.execute(query)
                return '\n'.join('|'.join({True: 't', False: 'f'}.get(field, field) if type(field) is bool
                                           else str(field) for field in row) for row in cursor.fetchall())
        guard = ConfigurationGuard(sql)
        before = guard.configuration(configuration_rule(report))
        self.assertEqual(guard.configuration_check(before)['tenancy_organization'], {'before': 1, 'after': 1})
        Organization.objects.filter(slug='kept').update(name='Changed')
        with self.assertRaises(ConfigurationChanged):
            guard.configuration_check(before)
        with self.assertRaises(StepRefused):
            configuration_rule(dict(report, dropped_rows=[{'table': 'tenancy_organization', 'column': None,
                                                           'rows': 1, 'reviewed': False}]))
        # A reviewed row addition names its tables only while its operation keeps its fingerprint.
        name = '0164_membership_role_rows'
        reviewed = executor.loader.get_migration('tenancy', name)
        changed = migration(name, migrations.RunPython(forward_data, reverse_data), app='tenancy')
        self.assertEqual(subject.added_rows([(reviewed, False), (changed, False), (reviewed, True)]), [
            {'app': 'tenancy', 'name': name, 'index': 0, 'tables': ['tenancy_membershiprole'], 'reviewed': value}
            for value in (True, False)])

    def test_pending_plan_is_reported(self):
        plan = [(migration('0002_change', migrations.RemoveField('existing', 'name')), False)]
        with patch('control_plane.release_migration_class.MigrationExecutor') as executor, \
                patch('control_plane.release_migration_class.dropped_rows', return_value=[]):
            executor.return_value.loader.detect_conflicts.return_value = {}
            executor.return_value.migration_plan.return_value = plan
            report = self.run_command()
        self.assertEqual(report['pending'][0]['name'], '0002_change')
        with patch('control_plane.release_migration_class.MigrationExecutor') as executor:
            executor.return_value.loader.detect_conflicts.return_value = {}
            executor.return_value.migration_plan.return_value = plan
            with self.assertRaisesRegex(CommandError, '1 migrations are pending on default: fixture.0002_change'):
                call_command('classify_release_migrations', '--check', stdout=StringIO())
        from types import SimpleNamespace
        from . import migration_upgrade_check as upgrade_check

        graph = SimpleNamespace(
            nodes={('tenancy', '0211_baseline'), ('tenancy', '0259_latest'),
                   ('new_app', '0001_initial'), ('other', '0003_latest')},
            leaf_nodes=lambda: [('tenancy', '0259_latest'), ('new_app', '0001_initial'), ('other', '0003_latest')],
        )
        loader = SimpleNamespace(graph=graph)
        self.assertEqual(
            upgrade_check.baseline_targets(loader, {'tenancy': '0211_baseline', 'new_app': None}),
            [('new_app', None), ('other', '0003_latest'), ('tenancy', '0211_baseline')],
        )
        with self.assertRaisesRegex(upgrade_check.UpgradeCheckFailed, 'tenancy.0212_missing'):
            upgrade_check.baseline_targets(loader, {'tenancy': '0212_missing', 'new_app': None})

    def test_failures_print_an_incompatible_report_and_exit_non_zero(self):
        for failure in ('conflict', 'unknown-database'):
            with self.subTest(failure=failure):
                out = StringIO()
                with self.assertRaisesRegex(CommandError, r'^Release migrations cannot be \w+ \(\w+\)'):
                    if failure == 'conflict':
                        with patch('control_plane.release_migration_class.MigrationExecutor') as executor:
                            executor.return_value.loader.detect_conflicts.return_value = {'fixture': ['a', 'b']}
                            call_command('classify_release_migrations', stdout=out)
                    else:
                        call_command('classify_release_migrations', '--database', 'missing', stdout=out)
                report = json.loads(out.getvalue())
                self.assertIsNone(report['pending'])
        # --check names each failure in one plain line.
        with patch('control_plane.release_migration_class.MigrationExecutor') as executor:
            executor.return_value.loader.detect_conflicts.return_value = {'fixture': ['0002_b', '0002_a']}
            with self.assertRaisesRegex(CommandError, 'conflicting leaf nodes: fixture: 0002_a, 0002_b'):
                call_command('classify_release_migrations', '--check', stdout=StringIO())
        with self.assertRaisesRegex(CommandError, 'database missing is unavailable'):
            call_command('classify_release_migrations', '--check', '--database', 'missing', stdout=StringIO())
        with patch('control_plane.release_migration_class.MigrationExecutor', side_effect=TimeoutError):
            with self.assertRaisesRegex(CommandError, 'did not finish within 4 s'):
                call_command('classify_release_migrations', '--check', stdout=StringIO())
