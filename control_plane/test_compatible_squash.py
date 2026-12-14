"""Real standard-Django history compatibility on owned private databases."""
from contextlib import contextmanager
from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from uuid import uuid4

from django.db import connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test.utils import CaptureQueriesContext
from tenancy.migration_test_helpers import original_migration_graph
from control_plane import dezk_env


APPS = {'tenancy', 'publication', 'workspaces'}
INITIAL = ('tenancy', '0001_initial')
FIRST = ('tenancy', '0115_merge_plan_change_and_mcp_unmarked')
ORIGINAL_ADDITIVE_BASELINE = ('tenancy', '0154_audit_finding_file_live_name')
LATEST = ('tenancy', '0155_web_search')


def executor(database, *, originals=False):
    result = MigrationExecutor(database)
    if originals:
        original_migration_graph(result.loader)
    return result


@contextmanager
def private_database():
    """Only a test database owner; all migration work uses Django's executor."""
    import psycopg
    from psycopg import sql
    original = connections['default']
    ca = dezk_env.get('DEZK_TEST_POSTGRESQL_CA')
    if original.vendor != 'postgresql' or not ca:
        raise unittest.SkipTest('Requires the private verified-TLS PostgreSQL fixture.')
    database = original.copy(alias='default')
    config = original.settings_dict
    options = dict(config['OPTIONS'])
    options.pop('isolation_level', None)
    options.update(sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256',
                   gssencmode='disable', sslcertmode='disable', connect_timeout=5)
    database.settings_dict['OPTIONS'] = options
    database.settings_dict['NAME'] = 'squash_' + uuid4().hex
    name = sql.Identifier(database.settings_dict['NAME'])
    with psycopg.connect(dbname=config['NAME'], user=config['USER'], password=config['PASSWORD'],
                         host=config['HOST'], port=config['PORT'], autocommit=True, **options) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(name))
        connections['default'] = database
        try:
            yield database
        finally:
            database.close()
            connections['default'] = original
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(name))


ROLE_SWITCH = ('tenancy', '0162_remove_legacy_role_model')


def migrate(database, targets=None, *, originals=False):
    current = executor(database, originals=originals)
    targets = targets if targets is not None else current.loader.graph.leaf_nodes()
    if any(migration.app_label == ROLE_SWITCH[0] and migration.name == ROLE_SWITCH[1] and not backwards
           for migration, backwards in current.migration_plan(targets)):
        # Seeded companies complete their reviewed role switch before the legacy mapping goes.
        # Only tenancy and what it needs: a later migration of another app can depend on a later
        # tenancy migration (publication 0026 on tenancy 0204), and would make a backwards plan.
        current.migrate([('tenancy', '0159_cohort_invitation')])
        with database.cursor() as cursor:
            cursor.execute('UPDATE tenancy_organization SET role_model_version = 1')
        current = executor(database, originals=originals)
    current.migrate(targets)
    return current


def historical_release_targets(current, *, tenancy):
    """Select the pre-permission release in either retained Django graph."""
    publication = ('publication', '0023_assistant_summary_changes')
    if publication not in current.loader.graph.nodes:
        publication = ('publication', '0001_squashed_0023_assistant_summary_changes')
    return [tenancy if app == 'tenancy' else publication if app == 'publication' else (app, name)
            for app, name in current.loader.graph.leaf_nodes()]


def catalog(database):
    with database.cursor() as cursor:
        cursor.execute("SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,"
            "pg_get_expr(d.adbin,d.adrelid) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid=c.oid LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum "
            "WHERE n.nspname='public' AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attname")
        columns = cursor.fetchall()
        cursor.execute("SELECT c.relname,k.conname,pg_get_constraintdef(k.oid) FROM pg_constraint k "
            "JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' ORDER BY c.relname,k.conname")
        constraints = cursor.fetchall()
        cursor.execute("SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY tablename,indexname")
        indexes = cursor.fetchall()
        cursor.execute("SELECT c.relname,t.tgname,pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
            "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND NOT t.tgisinternal ORDER BY c.relname,t.tgname")
        triggers = cursor.fetchall()
        cursor.execute("SELECT p.proname,pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
            "WHERE n.nspname='public' ORDER BY p.proname")
        return dict(columns=columns, constraints=constraints, indexes=indexes, triggers=triggers, functions=cursor.fetchall())


def historical_apps(current, targets):
    return current.loader.project_state(targets).apps


def seed_initial(apps):
    user = apps.get_model('tenancy', 'User').objects.create(username='retained', password='!')
    company = apps.get_model('tenancy', 'Organization').objects.create(name='Retained', slug='retained')
    member = apps.get_model('tenancy', 'Membership').objects.create(
        user_id=user.pk, organization_id=company.pk, role='security_admin')
    return user.pk, company.pk, member.pk



# Moved from the retired tenancy.test_retired_skill_migration: both histories end without the retired
# company-skill tables (ADR 0125, tenancy 0156).
RETIRED_SKILL_TABLES = {'tenancy_companyskill', 'tenancy_tenantskillmigration'}


def assert_retired_skill_schema_absent(case, database):
    from django.apps import apps
    from control_plane.database_grants import table_rules

    case.assertFalse(RETIRED_SKILL_TABLES.intersection(database.introspection.table_names()))
    case.assertFalse(RETIRED_SKILL_TABLES.intersection(table_rules()))
    for name in ('CompanySkill', 'TenantSkillMigration'):
        with case.subTest(model=name), case.assertRaises(LookupError):
            apps.get_model('tenancy', name)

class SquashMetadataTests(unittest.TestCase):
    def test_state_and_all_original_callbacks_are_preserved(self):
        original = original_migration_graph(MigrationLoader(None))
        selected = MigrationLoader(None)
        self.assertEqual(original.project_state().models, selected.project_state().models)
        nodes = {key for key in selected.graph.nodes if key[0] in APPS}
        self.assertIn(INITIAL, nodes)
        replacements = [m for key, m in selected.disk_migrations.items() if key[0] in APPS and m.replaces]
        self.assertEqual(sorted(len(m.replaces) for m in replacements), [4, 23, 40, 116])
        for replacement in replacements:
            self.assertIn((replacement.app_label, replacement.name), nodes)
            self.assertFalse(nodes.intersection(replacement.replaces))
        self.assertIn(LATEST, nodes)
        from django.db.migrations import RunPython, RunSQL
        for replacement in replacements:
            originals = [op for key in replacement.replaces for op in original.disk_migrations[key].operations
                         if isinstance(op, (RunPython, RunSQL))]
            retained = [op for op in replacement.operations if isinstance(op, (RunPython, RunSQL))]
            self.assertEqual(len(originals), len(retained))
            for before, after in zip(originals, retained, strict=True):
                self.assertIs(type(before), type(after))
                self.assertEqual(before.elidable, after.elidable)
                if isinstance(before, RunPython):
                    self.assertIs(before.code, after.code)
                    self.assertIs(before.reverse_code, after.reverse_code)


class CompatibleSquashCases:
    def test_initial_only_seed_preserves_users_roles_and_entitlements(self):
        with private_database() as database:
            current = migrate(database, [INITIAL], originals=True)
            user, company, member = seed_initial(historical_apps(current, [INITIAL]))
            migrate(database)
            from tenancy.models import User, OrganizationEntitlement, MembershipRole, ControlPlaneDatabaseIdentity
            self.assertEqual(User.objects.get(pk=user).password, '!')
            self.assertEqual(OrganizationEntitlement.objects.get(organization_id=company).tier, 'enterprise')
            self.assertTrue(MembershipRole.objects.filter(membership_id=member, role='security_admin').exists())
            self.assertEqual(ControlPlaneDatabaseIdentity.objects.count(), 1)

    def test_partial_history_repairs_installed_triggers_and_preserves_named_keys(self):
        with private_database() as database:
            targets = [('tenancy', '0135_interface_mode'), ('publication', '0021_endpoint_trust_changes')]
            current = migrate(database, targets, originals=True)
            apps = historical_apps(current, targets)
            user, company, member = seed_initial(apps)
            keys = apps.get_model('tenancy', 'ModelProviderKey')
            handle = uuid4()
            key = keys.objects.create(organization_id=company, registered_by_id=member,
                provider='anthropic', handle=handle, provider_workspace='synthetic-workspace',
                key_id='opaque-retained-custody-reference', key_version=7)
            migrate(database)
            from tenancy.models import ModelProviderKey, Organization
            from publication.models import AuthorityChange
            retained = ModelProviderKey.objects.get(pk=key.pk)
            self.assertEqual((retained.handle, retained.key_version, retained.key_id),
                             (handle, 7, 'opaque-retained-custody-reference'))
            self.assertEqual((retained.named_key.provider, retained.named_key.name, retained.named_key.default),
                             ('anthropic', 'Anthropic', True))
            before = AuthorityChange.objects.count()
            Organization.objects.filter(pk=company).update(name='Changed with retained trigger')
            self.assertGreater(AuthorityChange.objects.count(), before)

    def test_nonempty_removed_routine_refuses_without_losing_registration(self):
        with private_database() as database:
            targets = [('tenancy', '0151_assistant_bots')]
            current = migrate(database, targets, originals=True)
            apps = historical_apps(current, targets)
            user, company, member = seed_initial(apps)
            routines = apps.get_model('tenancy', 'AssistantBotRoutine')
            record = routines.objects.create(organization_id=company, membership_id=member,
                kind='admin_assistant', routine=uuid4(), bot=uuid4(), name='Retained', schedule_digest='a' * 64)
            with self.assertRaisesRegex(RuntimeError, 'holds 1 row'):
                migrate(database)
            self.assertTrue(routines.objects.filter(pk=record.pk).exists())
            self.assertNotIn(('tenancy', '0152_delete_assistantbotroutine'),
                             MigrationRecorder(database).applied_migrations())

    def test_recorded_0114_date_is_used_after_partial_prefix_upgrade(self):
        with private_database() as database:
            target = [('tenancy', '0113_adminconnectordiscovery')]
            current = migrate(database, target, originals=True)
            apps = historical_apps(current, target)
            user, company, member = seed_initial(apps)
            created = datetime(2020, 1, 1, tzinfo=timezone.utc)
            connector = apps.get_model('tenancy', 'Connector').objects.create(
                organization_id=company, created_by_id=member, label='retained', kind='mcp', revision=1,
                operations=['read_tool'], tools=[{'name': 'read_tool'}], effects={'read_tool': 'read'})
            type(connector).objects.filter(pk=connector.pk).update(created_at=created)
            first = [('tenancy', '0114_mcp_unmarked_tools_write')]
            applied = datetime(2021, 2, 3, tzinfo=timezone.utc)
            # A scoped fixture clock supplies Django's own record default.
            # Every applied row still follows real migration execution.
            field = MigrationRecorder.Migration._meta.get_field('applied')
            with patch.object(field, 'get_default', return_value=applied):
                migrate(database, first, originals=True)
            migrate(database)
            from tenancy.models import Connector
            retained = Connector.objects.get(pk=connector.pk)
            self.assertEqual(retained.effects, {'read_tool': 'write'})
            self.assertEqual(retained.changed_to_write, {'read_tool': '2021-02-03'})
            self.assertEqual(MigrationRecorder(database).migration_qs.get(app='tenancy', name=first[0][1]).applied, applied)



    def test_historical_helper_restores_the_graph_and_audit_rollback_guard_keeps_rows(self):
        # One replay of the current graph serves both checks.
        with private_database() as database:
            migrate(database)
            before = catalog(database)
            from tenancy.migration_test_helpers import migration_database
            with migration_database([('tenancy', '0019_model_endpoints')]) as apps:
                self.assertIsNotNone(apps.get_model('tenancy', 'ConnectorEndpoint'))
            current = executor(database)
            self.assertEqual(current.migration_plan(current.loader.graph.leaf_nodes()), [])
            self.assertEqual(catalog(database), before)
            from tenancy.models import ControlPlaneDatabaseIdentity, OperatorAction
            action = 'network.attachment.recipe.promoted'
            OperatorAction.objects.bulk_create([OperatorAction(action=action,
                operator='operator:fixture', reason='Retained rollback refusal')])
            identity = ControlPlaneDatabaseIdentity.objects.get().identity
            # Match the existing historical helper: remove cross-app triggers
            # before reversing the columns those triggers observe.
            migrate(database, [('publication', '0016_desktop_eligibility_publication_pending_index')], originals=True)
            with self.assertRaisesRegex(RuntimeError, 'rollback would lose audit data'):
                migrate(database, [('tenancy', '0116_mcp_changed_to_write')], originals=True)
            self.assertEqual(OperatorAction.objects.get().action, action)
            self.assertEqual(ControlPlaneDatabaseIdentity.objects.get().identity, identity)

    def test_original_history_does_not_replay_and_matches_the_fresh_catalog(self):
        # One replay of the original graph serves both checks.
        with private_database() as database:
            migrate(database, originals=True)
            from tenancy.models import ControlPlaneDatabaseIdentity, Organization
            identity = ControlPlaneDatabaseIdentity.objects.get().identity
            Organization.objects.create(name='Retained', slug='retained')
            before = catalog(database)
            current = executor(database)
            self.assertEqual(current.migration_plan(current.loader.graph.leaf_nodes()), [])
            with CaptureQueriesContext(database) as queries:
                current.migrate(current.loader.graph.leaf_nodes())
            writes = [row['sql'] for row in queries if row['sql'].lstrip().upper().startswith(
                ('INSERT ', 'UPDATE ', 'DELETE ', 'CREATE ', 'ALTER ', 'DROP '))]
            self.assertTrue(all('django_migrations' in statement for statement in writes), writes)
            self.assertEqual(catalog(database), before)
            self.assertEqual(ControlPlaneDatabaseIdentity.objects.get().identity, identity)
            self.assertTrue(Organization.objects.filter(slug='retained').exists())
        # The test runner already migrated the default fixture from an empty database.
        # Read its catalog without giving this case a way to change the shared fixture.
        fresh = connections['default']
        with transaction.atomic(using=fresh.alias):
            with fresh.cursor() as cursor:
                cursor.execute('SET TRANSACTION READ ONLY')
            self.assertEqual(catalog(fresh), before)
            current = executor(fresh)
            self.assertEqual(current.migration_plan(current.loader.graph.leaf_nodes()), [])
            assert_retired_skill_schema_absent(self, fresh)


@unittest.skipUnless(connections['default'].vendor == 'postgresql', 'Requires private PostgreSQL.')
class CompatibleSquashHistoricalTests(unittest.TestCase):
    databases = {'default'}
    test_historical_helper_restores_the_graph_and_audit_rollback_guard_keeps_rows = (
        CompatibleSquashCases.test_historical_helper_restores_the_graph_and_audit_rollback_guard_keeps_rows
    )


@unittest.skipUnless(connections['default'].vendor == 'postgresql', 'Requires private PostgreSQL.')
class CompatibleSquashUpgradeTests(unittest.TestCase):
    databases = {'default'}
    test_partial_history_repairs_installed_triggers_and_preserves_named_keys = (
        CompatibleSquashCases.test_partial_history_repairs_installed_triggers_and_preserves_named_keys
    )
    test_recorded_0114_date_is_used_after_partial_prefix_upgrade = (
        CompatibleSquashCases.test_recorded_0114_date_is_used_after_partial_prefix_upgrade
    )
    test_nonempty_removed_routine_refuses_without_losing_registration = (
        CompatibleSquashCases.test_nonempty_removed_routine_refuses_without_losing_registration
    )


@unittest.skipUnless(connections['default'].vendor == 'postgresql', 'Requires private PostgreSQL.')
class CompatibleSquashFreshTests(unittest.TestCase):
    databases = {'default'}
    test_original_history_does_not_replay_and_matches_the_fresh_catalog = (
        CompatibleSquashCases.test_original_history_does_not_replay_and_matches_the_fresh_catalog
    )
    test_initial_only_seed_preserves_users_roles_and_entitlements = (
        CompatibleSquashCases.test_initial_only_seed_preserves_users_roles_and_entitlements
    )
