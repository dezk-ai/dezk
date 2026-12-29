"""Shared runtime entry points and cleanup without guests or privileged effects."""
import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import demo_runtime
from desktop_runtime import prepare_runtime
from workspaces.firecracker import ProviderDenied


from django.test import TestCase as DjangoTestCase
from testing.launcher_test_support import launch_parts


class SavedNodeHostnamePolicyTests(DjangoTestCase):
    def test_reopen_keeps_each_company_policy_and_only_new_companies_use_the_default(self):
        from tenancy.hostname_policy import create_hostname_policy
        from tenancy.models import HostnamePolicyDocument, Membership, Organization, User
        for index, mode in enumerate(('allow-all', 'team-only')):
            company = Organization.objects.create(name=mode, slug=f'node-policy-{index}')
            user = User.objects.create_user(username=f'node-policy-{index}')
            administrator = Membership.objects.create(organization=company, user=user,
                                                       role=Membership.Role.NETWORK_ADMIN)
            saved = create_hostname_policy(administrator, mode=mode, company_defaults=[],
                company_restrictions=[], company_locks=[], team_grants={})
            result = demo_runtime.saved_hostname_policy(company, 'defaults-plus-team', node_authority=True)
            self.assertEqual((result.pk, result.mode, result.revision), (saved.pk, mode, 1))
            with self.assertRaises(ProviderDenied):
                demo_runtime.saved_hostname_policy(company, 'defaults-plus-team', node_authority=False)
        fresh = Organization.objects.create(name='Fresh', slug='node-policy-fresh')
        self.assertIsNone(demo_runtime.saved_hostname_policy(fresh, 'defaults-plus-team', node_authority=True))
        self.assertEqual(HostnamePolicyDocument.objects.count(), 2)

        # Restart with a saved policy leaves existing administrator roles untouched.
        from tenancy.hostname_policy import create_hostname_policy
        from tenancy.models import Membership, MembershipRole, Organization, User
        company = Organization.objects.create(name='Saved', slug='saved-policy-roles')
        first_user = User.objects.create_user(username='first-member')
        first = Membership.objects.create(organization=company, user=first_user, role=Membership.Role.MEMBER)
        admin_user = User.objects.create_user(username='second-admin')
        admin = Membership.objects.create(organization=company, user=admin_user, role=Membership.Role.NETWORK_ADMIN)
        saved = create_hostname_policy(admin, mode='defaults-plus-team', company_defaults=[],
            company_restrictions=[], company_locks=[], team_grants={})
        world = demo_runtime.LocalWorld(SimpleNamespace())
        self.assertIsNone(world.policy_administrator(
            company, saved, members=[(first_user, first, None)], membership_model=Membership))
        self.assertEqual(list(MembershipRole.objects.filter(membership=first).values_list('role', flat=True)),
                         [Membership.Role.MEMBER])
        MembershipRole.objects.create(membership=first, role=Membership.Role.BILLING_ADMIN)
        self.assertIsNone(world.policy_administrator(
            company, saved, members=[(first_user, first, None)], membership_model=Membership))
        self.assertEqual(set(MembershipRole.objects.filter(membership=first).values_list('role', flat=True)),
                         {Membership.Role.MEMBER, Membership.Role.BILLING_ADMIN})
        # When no policy is saved yet, a single-role first member is still promoted.
        MembershipRole.objects.filter(membership=first, role=Membership.Role.BILLING_ADMIN).delete()
        first = Membership.objects.get(pk=first.pk)
        promoted = world.policy_administrator(
            company, None, members=[(first_user, first, None)], membership_model=Membership)
        self.assertEqual(promoted.pk, first.pk)
        self.assertEqual(list(MembershipRole.objects.filter(membership=first).values_list('role', flat=True)),
                         [Membership.Role.NETWORK_ADMIN])


class SharedRuntimeTests(TestCase):
    def setUp(self):
        from testing.launcher_test_support import without_client_environment
        without_client_environment(self)

    def test_web_profile_removes_legacy_fixture_admission_and_preserves_descriptor(self):
        from chat_runtime import configure_web_database
        for selector,value,descriptors in (('DEZK_DB_PROFILE','/private/profile.json',()),
                ('DEZK_DB_PROFILE_FD','17',(17,))):
            environment={selector:value,'DEZK_DB_PATH':'/retired/source.db',
                'DEZK_DISPOSABLE_DATABASE':'1'}
            with self.subTest(selector=selector),patch(
                    'control_plane.database_profile.inherited_descriptors',return_value=descriptors),patch(
                    'control_plane.database_profile.from_environment') as source:
                self.assertEqual(configure_web_database(environment),descriptors)
                source.return_value.django.assert_called_once_with(client='web')
            self.assertEqual(environment,{selector:value,'DEZK_DB_CLIENT':'web'})

    def test_unconfigured_persistent_or_legacy_postgresql_is_not_a_fixture(self):
        from chat_runtime import configure_web_database
        for selector in ({'DEZK_DB_PATH':'/persistent/source.db'},
                {'DEZK_DB_PATH':'/ignored/source.db','DEZK_DB_ENGINE':'postgresql'},
                {'DEZK_DB_ENGINE':'postgresql','DEZK_DB_HOST':'database.example',
                 'DEZK_DB_NAME':'fixture_app'}):
            environment={**selector,'DEZK_DISPOSABLE_DATABASE':'1'}
            with self.subTest(selector=selector),self.assertRaises(ProviderDenied):
                configure_web_database(environment)
            self.assertNotIn('DEZK_DISPOSABLE_DATABASE',environment)


    def test_runtime_copies_the_selected_immutable_python_environment(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            selected = root / 'prepared'
            (selected / 'bin').mkdir(parents=True)
            (selected / 'bin/python').write_bytes(b'selected interpreter')
            content = root / 'content'
            (content / 'bin').mkdir(parents=True)
            (content / 'bin/python').write_bytes(b'free-threaded interpreter')
            with patch('control_plane.web_templates.publish_templates'):
                prepare_runtime(SimpleNamespace(root=root), source_venv=str(selected), content_venv=str(content))
            self.assertEqual((root / 'runtime/.venv/bin/python').read_bytes(), b'selected interpreter')
            # ADR 0279: the content service's own environment travels beside the shared one.
            self.assertEqual((root / 'runtime/.venv-content/bin/python').read_bytes(), b'free-threaded interpreter')
            # docs/editions.md: the content environment installs no application wheel, so it has no dezk.* entry point.
            # An interpreter without site packages stands for it: from the runtime copy it selects the edition of the
            # tree and finds the same provided parts as this process, from the tree's own pyproject.toml.
            from workspaces.edition import selected_edition
            from workspaces.extensions import registry
            runtime = root / 'runtime'
            found = subprocess.run([sys.executable, '-I', '-S', '-c', (
                'import json, sys; sys.path.insert(0, sys.argv[1]); from importlib.metadata import entry_points; '
                'from workspaces.edition import selected_edition; from workspaces.extensions import registry; '
                'print(json.dumps([selected_edition({}), [e.name for e in entry_points(group="dezk.providers")], '
                'sorted(registry("providers", {}).keys())]))'), str(runtime)], cwd=runtime, capture_output=True,
                text=True, env={key: value for key, value in os.environ.items() if key != 'DEZK_EDITION'}, timeout=20)
            self.assertEqual(found.returncode, 0, found.stderr)
            self.assertEqual(json.loads(found.stdout),
                             [selected_edition({}), [], sorted(registry('providers', {}).keys())], found.stderr)
            for venvs in ({'source_venv': 'relative/.venv'},
                          {'source_venv': str(selected), 'content_venv': 'relative/.venv'},
                          {'source_venv': str(selected), 'content_venv': str(root / 'missing')}):
                with self.assertRaises(ProviderDenied):
                    prepare_runtime(SimpleNamespace(root=root / 'invalid'), **venvs)
            self.assertFalse((root / 'invalid').exists())

    def test_staged_runtime_imports_model_registry_from_its_own_tree(self):
        with TemporaryDirectory() as directory:
            runtime = Path(directory) / 'runtime'
            with patch('control_plane.web_templates.publish_templates'):
                prepare_runtime(SimpleNamespace(root=Path(directory)))
            # ADR 0224: the staged page compiler travels with the runtime, read-only but for tsc.
            from workspaces.page_packages import PageCompiler
            staged = runtime / '.artifacts/page-compiler'
            self.assertTrue(PageCompiler(staged)._ready())
            self.assertEqual(((staged / 'tsc/tsc').stat().st_mode & 0o777, (staged / 'manifest.json').stat().st_mode & 0o777),
                             (0o755, 0o644))
            result = subprocess.run([str(runtime / '.venv/bin/python'), '-c',
                                     'from workspaces.model_selection_registry import ModelSelectionRegistry'],
                                    cwd=runtime, env={**os.environ, 'PYTHONPATH': str(runtime)},
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_start_help_imports_no_qualification_modules(self):
        result = subprocess.run([sys.executable, '-c', '''
import importlib.abc, runpy, sys
sys.path.insert(0, 'scripts')
class NoQualification(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {'test_published_bot_handoff', 'desktop_workspace_experiment',
                        'published_chat_qualification'}:
            raise AssertionError('Qualification loaded: ' + fullname)
sys.meta_path.insert(0, NoQualification())
sys.argv = ['scripts/chat_demo.py', 'start', '--help']
runpy.run_path('scripts/chat_demo.py', run_name='__main__')
'''], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--state-root', result.stdout)


    def test_root_lock_is_released_after_runtime_failure(self):
        # The storage selection fields of this launch, each unset (runtime_storage.storage_fields).
        from runtime_storage import storage_fields
        args = SimpleNamespace(root=Path('/unused'), web=False, interactive_seconds=0, composition=None,
                               alerts=False, **dict.fromkeys(storage_fields()))
        with patch.object(demo_runtime, 'parse_args', return_value=args), \
                patch.object(demo_runtime.os, 'geteuid', return_value=0), \
                patch.object(demo_runtime, 'fixture_root_lock', return_value=17), \
                patch.object(demo_runtime, 'run', side_effect=RuntimeError('failed')), \
                patch.object(demo_runtime.os, 'close') as close:
            with self.assertRaisesRegex(RuntimeError, 'failed'):
                demo_runtime.main([], demo_mode='start')
            close.assert_called_once_with(17)


class WorkspaceCleanupTests(TestCase):
    def setUp(self):
        from uuid import uuid4
        from workspaces.firecracker import LocalWorkspaceStore, Owner
        from workspaces.test_firecracker import SimulatedHost
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.backend = SimulatedHost()
        self.store = LocalWorkspaceStore(self.directory.name, self.backend)
        self.owners = [Owner(uuid4(), uuid4(), uuid4()) for _ in range(2)]
        for owner in self.owners:
            self.store.provision(owner, uuid4())
            self.store.boot(owner, uuid4(), 0)
        self.experiment = SimpleNamespace(audit_config={'socket':'/unused-audit'}, audit_uid=os.getuid())
        self.errors = []

    def cleanup(self):
        # The cleanup of the further steps of a launch service is tested with those steps.
        demo_runtime.HostSteps().stop_computers(self.store, self.owners, held=None, experiment=self.experiment,
                                                errors=self.errors)

    def test_an_unmanaged_stop_flushes_guests_together_within_its_deadline(self):
        # With no managed worker, every computer stops at once through the provider's guest flush.
        import threading, time
        from uuid import uuid4
        together, flushed = threading.Barrier(2, timeout=2), []
        def flush(state):
            together.wait()
            flushed.append(state['owner']['workspace'])
        self.backend.prepare_stop = flush
        self.cleanup()
        self.assertEqual((sorted(flushed), self.backend.live, self.errors),
                         (sorted(str(owner.workspace) for owner in self.owners), set(), []))
        # A guest that never answers holds the stop no longer than the deadline; the others still stop.
        for owner in self.owners:
            self.store.boot(owner, uuid4(), self.store.inspect(owner)['generation'])
        stuck = threading.Event()
        self.addCleanup(stuck.set)
        self.backend.prepare_stop = lambda state: state['owner']['workspace'] == str(self.owners[0].workspace) and stuck.wait()
        started = time.monotonic()
        demo_runtime.stop_workspaces(self.store, self.owners, self.errors, deadline=0.5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual((self.errors, len(self.backend.live)), (['WorkspaceStopDeadline'], 1))
        stuck.set()
        while self.backend.live and time.monotonic() - started < 5:
            time.sleep(0.01)
        self.assertEqual(self.backend.live, set())

    def test_nonmanaged_cleanup_still_stops_all_owners(self):
        self.cleanup()
        self.assertEqual(self.backend.live, set())
        self.assertEqual([self.store.inspect(owner)['state'] for owner in self.owners], ['stopped', 'stopped'])
        self.assertEqual(self.errors, [])



class NodeWorldSelectionTests(TestCase):
    def setUp(self):
        from testing.launcher_test_support import without_client_environment
        without_client_environment(self)

    def test_inexact_node_flags_are_refused_before_runtime_setup(self):
        for option in ('--node', '--node-', '--node-auth', '--no-node', '--node-network'):
            with self.subTest(option=option), contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(demo_runtime, 'run') as run, \
                    patch.object(demo_runtime, 'fixture_root_lock') as lock:
                with self.assertRaises(SystemExit) as refused:
                    demo_runtime.main([
                        '--root', '/var/ambiguous-node-world', '--profile', 'minimal',
                        '--hostname-egress-mode', 'none', option,
                    ], demo_mode='start')
                self.assertEqual(refused.exception.code, 2)
                lock.assert_not_called()
                run.assert_not_called()

    def test_network_only_node_profile_is_rejected_instead_of_selecting_legacy_dispatch(self):
        for extra in ([], ['--no-node-authority'], ['--node-authority']):
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as refused:
                    demo_runtime.parse_args([
                        '--root', '/var/retired-network-world', '--profile', 'minimal',
                        '--node-network', '--hostname-egress-mode', 'none', *extra,
                    ], demo_mode='start')
                self.assertEqual(refused.exception.code, 2)
                self.assertIn('--node-network', error.getvalue())


    def test_retired_nonweb_handoff_selections_are_refused_before_setup(self):
        from testing.edition_test_support import as_open_edition
        base = ['--root', '/private/retired-handoff', '--profile', 'minimal',
                '--node-authority', '--hostname-egress-mode', 'none']
        # An open start without its own state root refuses before setup; the fixture modes of a launch
        # service have their own case.
        for extra in ([], ['--model'], ['--local-tools'], ['--model', '--guest-tools'],
                      ['--local-mcp']):
            with self.subTest(extra=extra), as_open_edition(), contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(demo_runtime, 'run') as run, patch.object(demo_runtime, 'fixture_root_lock') as lock, \
                    patch.object(demo_runtime.os, 'geteuid', return_value=0):
                with self.assertRaises(SystemExit) as refused:
                    demo_runtime.main(base + extra, demo_mode='qualify-start')
                self.assertEqual(refused.exception.code, 2)
                lock.assert_not_called()
                run.assert_not_called()
        # An open tree refuses DEZK_EDITION=commercial in the parse, with open start options and with an
        # option that only a commercial launch service would add.
        from testing.edition_test_support import as_open_edition
        start = ['--root', '/private/open-root', '--state-root', '/private/open-state', '--hostname-egress-mode', 'none']
        for extra in ([], ['--service-only-option']):
            with self.subTest(open_tree_commercial=extra), as_open_edition(), \
                    patch.dict(os.environ, {'DEZK_EDITION': 'commercial'}), \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as refused:
                    demo_runtime.parse_args(start + extra, demo_mode='start')
                self.assertEqual(refused.exception.code, 2)
                self.assertIn('An open tree runs only the open edition', error.getvalue())


class NodeWorldCompositionTests(TestCase):
    def setUp(self):
        from workspaces.node_authority import NodeAuthorityBinding
        self.runtime = SimpleNamespace(
            node=SimpleNamespace(binding=NodeAuthorityBinding(
                '11111111-1111-4111-8111-111111111111',
                '22222222-2222-4222-8222-222222222222',
                '33333333-3333-4333-8333-333333333333')),
            wake=object(), wake_config={'socket': '/private/wake.sock', 'uid': 7})
        self.targets = {role: {'id': role} for role in ('content', 'custody', 'dispatcher', 'broker')}

    def test_legacy_composition_keeps_publication_and_plain_networking(self):
        config = {'targets': self.targets, 'issuer_incarnation': 'retained'}
        operations = Mock(side_effect=AssertionError('Legacy operation selection'))
        config.update(demo_runtime.node_publisher_configuration(None,
            targets=self.targets, socket='/unused', audit_uid=9, operations=operations))
        operations.assert_not_called()
        self.assertEqual(config, {'targets': self.targets, 'issuer_incarnation': 'retained'})
        lifecycle = object()
        with patch('workspaces.node_authority_source.LocalNodeAuthoritySource') as source, \
                patch('workspaces.node_network_world.NodeNetworkWorld') as network:
            self.assertIs(demo_runtime.network_owner_for_world(None, lifecycle,
                socket='/unused', publisher_uid=7), lifecycle)
        source.assert_not_called()
        network.assert_not_called()
        # ADR 0282: an edition without the launch part keeps dispatch check results; the part decides in the others.
        with patch('workspaces.edition.open_tree', return_value=True):
            self.assertEqual(demo_runtime.node_runtime_options(None), {'dispatch_copies': True})
        with launch_parts(node_runtime_options=lambda args: {'dispatch_copies': args}), \
                patch('workspaces.edition.open_tree', return_value=False):
            self.assertEqual(demo_runtime.node_runtime_options(False), {'dispatch_copies': False})

    def test_node_publisher_uses_the_runtime_binding_and_exact_operation_set(self):
        from dataclasses import asdict
        from workspaces.node_world_runtime import WORLD_OPERATIONS
        config = demo_runtime.node_publisher_configuration(self.runtime,
            targets=self.targets, socket=Path('/private/node.sock'), audit_uid=9,
            operations=lambda: ('browser:automate', 'bot:dispatch'))
        self.assertEqual(config, {
            'node_authority': True, 'node_wake': self.runtime.wake_config,
            'targets': {'content': self.targets['content']},
            'node_network': {'binding': asdict(self.runtime.node.binding),
                'socket': '/private/node.sock', 'audit_uid': 9,
                'operations': sorted({*WORLD_OPERATIONS, 'browser:automate', 'bot:dispatch'})}})
        # The publisher reaches a further consumer only when a launch service started it.
        self.assertEqual(demo_runtime.node_publisher_configuration(self.runtime, targets=self.targets,
            socket='/private/node.sock', audit_uid=9, operations=tuple, roles=('content', 'broker'))['targets'],
            {'content': self.targets['content'], 'broker': self.targets['broker']})
        # docs/editions.md: the publisher adds the operations that the launch parts give. The suite of an extension
        # checks the diagnostic ceiling of its launch service (part ``diagnostic_ceiling``); an edition without the
        # part publishes no diagnostic operation.
        args = SimpleNamespace(web=True, browser_tools=False)
        with launch_parts(diagnostic_ceiling=None), patch.dict(os.environ, {}, clear=True):
            published = demo_runtime.node_publisher_configuration(self.runtime,
                targets=self.targets, socket='/private/node.sock', audit_uid=9,
                operations=lambda: (*demo_runtime.dispatch_operations(args),
                                    *demo_runtime.diagnostic_operations(args)))
            self.assertEqual(set(published['node_network']['operations']),
                             {*WORLD_OPERATIONS, *demo_runtime.dispatch_operations(args)})

    def test_network_owner_uses_the_same_runtime_node_wake_and_source(self):
        lifecycle = object()
        with patch('workspaces.node_authority_source.LocalNodeAuthoritySource') as source, \
                patch('workspaces.node_network_world.NodeNetworkWorld') as network:
            result = demo_runtime.network_owner_for_world(self.runtime, lifecycle,
                socket=Path('/private/node.sock'), publisher_uid=7)
        source.assert_called_once_with('/private/node.sock', self.runtime.node.binding, publisher_uid=7)
        network.assert_called_once_with(self.runtime.node, lifecycle, source.return_value,
                                        wake=self.runtime.wake)
        self.assertIs(result, network.return_value)
        # The node world's egress reads no control-plane model, so a computer host holds no
        # control-plane login; only a launch without a node runtime takes the ORM source.
        with patch.dict(sys.modules, {'tenancy.hostname_policy_source': None}):
            policy = demo_runtime.hostname_policy_source(self.runtime, 'team-only')
        with self.assertRaises(ProviderDenied):
            policy({'owner': {}})
        self.assertEqual(type(demo_runtime.hostname_policy_source(None, 'team-only')).__name__,
                         'CurrentHostnamePolicySource')

    def test_failed_node_source_never_falls_back_to_plain_networking(self):
        with patch('workspaces.node_authority_source.LocalNodeAuthoritySource',
                   side_effect=ProviderDenied('Node source unavailable.')), \
                patch('workspaces.node_network_world.NodeNetworkWorld') as network:
            with self.assertRaises(ProviderDenied):
                demo_runtime.network_owner_for_world(self.runtime, object(),
                    socket='/private/node.sock', publisher_uid=7)
        network.assert_not_called()


from django.test import TestCase as _DjangoTestCase


class KnownMembersAtStartTests(_DjangoTestCase):
    """A reopened root's members are owners from the start (2026-09-20), not
    runtime newcomers who wait for admission on every restart."""

    def test_active_members_with_a_live_workspace_join_the_fixture_owners(self):
        from tenancy.models import Membership, Organization, User
        from workspaces.firecracker import Owner
        from workspaces.models import Workspace
        company = Organization.objects.create(name='Reopened', slug='reopened')
        other = Organization.objects.create(name='Other', slug='other-reopened')
        def member(name, organization=company, status=Membership.Status.ACTIVE, state=Workspace.State.STOPPED):
            user = User.objects.create_user(username=name, password='x')
            row = Membership.objects.create(user=user, organization=organization, status=status)
            return row, Workspace.objects.create(subject=row, desired_state=state)
        synthetic, synthetic_workspace = member('synthetic')
        fixture_owner = Owner(company.pk, synthetic.pk, synthetic_workspace.pk)
        alice, alice_workspace = member('alice')
        member('suspended-bob', status=Membership.Status.SUSPENDED)
        member('deleted-carol', state=Workspace.State.DELETED)
        member('elsewhere', organization=other)
        found = demo_runtime.known_members([company], [fixture_owner], workspace_model=Workspace, membership_model=Membership)
        self.assertEqual([(str(owner.workspace), name) for owner, name in found], [(str(alice_workspace.pk), 'alice')])
        self.assertEqual(found[0][0].subject, alice.pk)
        # One person in two served companies keeps unique trusted names.
        alice_user = alice.user
        second = Membership.objects.create(user=alice_user, organization=other)
        second_workspace = Workspace.objects.create(subject=second, desired_state=Workspace.State.STOPPED)
        both = demo_runtime.known_members([company, other], [fixture_owner], workspace_model=Workspace,
                                          membership_model=Membership, taken=['synthetic'])
        names = [name for _, name in both]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn('alice', names)
        self.assertIn(f'alice~{str(second_workspace.pk)[:8]}', names)
        clash = demo_runtime.known_members([company], [], workspace_model=Workspace,
                                           membership_model=Membership, taken=['synthetic'])
        self.assertIn(f'synthetic~{str(synthetic_workspace.pk)[:8]}', [name for _, name in clash])


class FixtureLoginSessionTests(_DjangoTestCase):
    def test_normal_login_stamps_allow_enrollment_and_expire_normally(self):
        from datetime import timedelta
        from django.conf import settings
        from django.contrib.sessions.models import Session
        from django.utils import timezone
        from publication.desktop import enroll_desktop, source_is_current
        from tenancy.models import Membership, Organization, User
        from tenancy.sign_in import AUTH_METHOD, AUTH_SEEN
        from workspaces.models import Workspace
        user = User.objects.create_user(username='fixture-stamps', password='synthetic')
        company = Organization.objects.create(name='Fixture stamps', slug='fixture-stamps')
        member = Membership.objects.create(user=user, organization=company)
        workspace = Workspace.objects.create(subject=member)
        request = demo_runtime.fixture_login_request(user)
        self.assertEqual(request.session[AUTH_METHOD], 'password')
        enrollment = enroll_desktop(request, member, workspace, 'synthetic-csrf')
        now = timezone.now()
        self.assertTrue(source_is_current(enrollment, now))
        self.assertFalse(source_is_current(enrollment, now + timedelta(seconds=settings.SIGN_IN_IDLE_SECONDS + 1)))
        del request.session[AUTH_SEEN]
        request.session.save()
        self.assertFalse(source_is_current(enrollment, now))
        self.assertIsNotNone(Session.objects.get(session_key=request.session.session_key))


class ConsumerConfigTests(TestCase):
    def test_chat_refuses_missing_or_conflicting_identity_before_admission(self):
        from scripts.demo_service_identities import ServiceIdentities
        import chat_runtime
        arguments = dict.fromkeys(('experiment', 'owner', 'backend', 'store', 'adapter', 'model',
            'source', 'targets', 'key', 'admission_path', 'generations', 'database', 'password'))
        arguments.update(publisher_uid=7, report={})
        for identities in (None, {'web': 8, 'publisher': 7, 'registry': 9, 'connector': 10},
                           ServiceIdentities(web=8, publisher=6, registry=9, connector=10)):
            with self.subTest(identities=identities), patch.object(chat_runtime, 'WorkspaceAdmission') as admit:
                with self.assertRaises(ProviderDenied):
                    chat_runtime.exercise_chat(**arguments, service_identities=identities)
                admit.assert_not_called()

    """Both tenants' bot consumers are configured by one builder."""

    class Model:
        account = SimpleNamespace(pw_uid=4242)

        def effects(self, role, directory, identities):
            return {'content_root': str(directory)} if role == 'content' else None

    def launch(self, root, durable=True):
        return demo_runtime.ConsumerLaunch(
            experiment=SimpleNamespace(root=root), python='python', runtime=root, public_key='00',
            publisher_uid=7, model=self.Model(), durable=durable, connector_chain=True, alerts_uid=9)

    def test_the_second_tenant_content_consumer_gets_skills_alerts_and_its_durable_root(self):
        root = Path('/run-root')
        config = demo_runtime.consumer_config(
            self.launch(root), 'content', 'consumer', 'incarnation', {'custody': 'c'},
            root / 'foreign-bot-content', 'socket', Path('/state/foreign-content'))
        effects = config['effects']
        self.assertEqual(effects['content_root'], '/state/foreign-content')
        self.assertEqual(effects['company_skills'], {
            'registry': '/run-root/run/connector/endpoint-registry/registry.sock', 'registry_uid': 7})
        self.assertEqual(effects['egress_requests'], effects['company_skills'])
        self.assertEqual(effects['alerts_uid'], 9)
        self.assertEqual((config['reader_uid'], config['database']), (4242, '/run-root/foreign-bot-content/authority.db'))

    def test_web_registry_effects_follow_the_web_option_and_the_connector_chain(self):
        from dataclasses import replace
        root = Path('/run-root')
        launch = replace(self.launch(root), registry_uid=11)
        launch.experiment.args = SimpleNamespace(web=True)
        config = demo_runtime.consumer_config(launch, 'content', 'consumer', 'incarnation', {},
            root / 'bot-content', 'socket', Path('/state/content'))
        self.assertEqual(config['effects']['company_skills'], {
            'registry': '/run-root/run/connector/endpoint-registry/registry.sock', 'registry_uid': 11})
        self.assertEqual(config['effects']['egress_requests'], config['effects']['company_skills'])
        no_chain = demo_runtime.consumer_config(replace(launch, connector_chain=False),
            'content', 'consumer', 'incarnation', {}, root / 'bot-content', 'socket', Path('/state/content'))
        self.assertNotIn('company_skills', no_chain['effects'])
        self.assertNotIn('egress_requests', no_chain['effects'])

    def test_a_run_without_a_state_root_keeps_effects_in_the_consumer_directory(self):
        root = Path('/run-root')
        config = demo_runtime.consumer_config(
            self.launch(root, durable=False), 'content', 'consumer', 'incarnation', {},
            root / 'bot-content', 'socket', Path('/state/content'))
        self.assertEqual(config['effects']['content_root'], '/run-root/bot-content')
        custody = demo_runtime.consumer_config(
            self.launch(root), 'custody', 'consumer', 'incarnation', {}, root / 'bot-custody', 'socket', None)
        self.assertIsNone(custody['effects'])

    def test_real_model_launch_declares_guest_executors_separately_from_node_operations(self):
        from published_bot_model_fixture import LiveModelFixture
        from workspaces.skill_catalog_snapshot import SkillCatalogSnapshot
        from workspaces.skill_catalog_contract import PublishedSkillRevision
        from workspaces.skill_store import bundle_digest
        from workspaces.tool_catalog import RunOwner
        from uuid import uuid4
        import time

        root = Path('/run-root')
        model = object.__new__(LiveModelFixture)
        model.account = SimpleNamespace(pw_uid=4242)
        model.experiment = SimpleNamespace(audit_config={'capacity': 100}, root=root)
        model.keys, model.local_key_root = {}, Path('/state/local-keys')
        model.bot_version, model.profile = str(uuid4()), None
        model.local_tools = model.connector_tools = False
        owner = RunOwner(str(uuid4()), str(uuid4()), str(uuid4()))
        bot, catalog_id = str(uuid4()), str(uuid4())
        files = {'SKILL.md': '# Stock procedure', 'news_links.py': '# Helper'}
        record = PublishedSkillRevision('platform', catalog_id, 3, 'stock-quotes-news',
            'Quote and news.', bundle_digest(files), files, (), 'published',
            ('browser:automate', 'tool:terminal', 'tool:file'), ('desktop-v1',))
        for enabled in (True, False):
            model.guest_tools = enabled
            launch = replace(self.launch(root), model=model, skill_runtime_profile='desktop-v1')
            config = demo_runtime.consumer_config(launch, 'content', 'consumer', 'incarnation',
                {'custody': 'c'}, root / 'bot-content', 'socket', Path('/state/content'))
            tools = config['effects']['skill_runtime_tools']
            self.assertEqual(tools, ['tool:terminal', 'tool:file'] if enabled else [])
            operations = demo_runtime.dispatch_operations(SimpleNamespace(browser_tools=True))
            self.assertNotIn('tool:terminal', operations)
            self.assertNotIn('tool:file', operations)
            catalog = SkillCatalogSnapshot(tenant=owner.tenant, subject=owner.subject,
                active_teams=(), capabilities=operations, runtime_tools=tools,
                revisions=[record], selections=[], expires_at=time.time()+100)
            if enabled:
                self.assertEqual(catalog.available_revision(owner, bot, None, 'desktop-v1',
                    'platform', catalog_id, 3), record)
            else:
                with self.assertRaises(ProviderDenied):
                    catalog.available_revision(owner, bot, None, 'desktop-v1', 'platform', catalog_id, 3)

    def test_opt_in_skill_profile_wires_local_authoring_lookup(self):
        root = Path('/run-root')
        launch = replace(self.launch(root), skill_runtime_profile='desktop-v1')
        config = demo_runtime.consumer_config(
            launch, 'content', 'consumer', 'incarnation', {}, root / 'bot-content',
            'socket', Path('/state/content'))
        self.assertEqual(config['effects']['skill_runtime_profile'], 'desktop-v1')
        self.assertEqual(config['effects']['catalog_authoring'], {
            'registry': '/run-root/run/connector/endpoint-registry/registry.sock',
            'registry_uid': 7})
        mux_launch = replace(launch, connector_chain=True, registry_socket='/run-root/run/registry/domain.sock#endpoint-registry')
        mux_config = demo_runtime.consumer_config(
            mux_launch, 'content', 'consumer', 'incarnation', {}, root / 'bot-content', 'socket', Path('/state/content'))
        self.assertEqual(mux_config['effects']['catalog_authoring']['registry'], '/run-root/run/registry/domain.sock#endpoint-registry')
        self.assertEqual(mux_config['effects']['company_skills']['registry'], '/run-root/run/registry/domain.sock#endpoint-registry')
        self.assertEqual(mux_config['effects']['egress_requests']['registry'], '/run-root/run/registry/domain.sock#endpoint-registry')
        with patch('workspaces.service_domain.selected_domains', return_value=SimpleNamespace(has=lambda d: d == 'custody')), \
                patch('scripts.connector_demo_fixture.selected_domains', return_value=SimpleNamespace(has=lambda d: d == 'custody')):
            custody_exp = SimpleNamespace(root=root)
            self.assertEqual(demo_runtime._bot_custody_mux_socket(custody_exp, '', ('custody', 'bot-custody')),
                             '/run-root/run/custody/domain.sock#bot-custody')
            self.assertEqual(demo_runtime._bot_custody_mux_socket(custody_exp, 'foreign-', ('custody', 'bot-custody')),
                             '/run-root/run/custody/domain.sock#foreign-bot-custody')
            from scripts.connector_demo_fixture import ConnectorChain, uses_registry_mux
            self.assertTrue(uses_registry_mux(custody_exp, ConnectorChain))
            class CustomChain(ConnectorChain):
                def start_registry_domain(self, authority, database_descriptors):
                    pass
            self.assertFalse(uses_registry_mux(custody_exp, CustomChain))


class AlertNotifierStartTests(TestCase):
    """ADR 0097 amendment 2026-10-12: the notifier's configuration names its companies."""

    def start(self, root, tenants):
        experiment = SimpleNamespace(state=root / 'state', root=root / 'run-root', custody_uid=os.getgid(),
                                     processes={}, own=lambda path, uid: None)
        experiment.state.mkdir()
        (experiment.root / 'run').mkdir(parents=True)
        with patch.object(demo_runtime.subprocess, 'Popen') as popen, patch.object(demo_runtime, 'wait_for'), \
                patch('os.chown'), patch('workspaces.alert_selection.check_alert_launch', return_value=None):
            environment = demo_runtime.start_alerts(
                experiment, 4242, runtime=root, python='python', web_uid=7,
                content={'socket': '/content.sock', 'uid': 8}, tenants=tenants)
        self.assertEqual(popen.call_args.kwargs['user'], 4242)
        self.assertEqual(environment['ALERT_NOTIFIER_UID'], '4242')
        return json.loads((experiment.root / 'alert-notifier.json').read_text())

    def test_node_mode_names_every_served_company_and_the_set_file(self):
        from uuid import uuid4
        launch, ready = str(uuid4()), str(uuid4())
        with TemporaryDirectory() as directory:
            root = Path(directory)
            companies = demo_runtime.AlertCompanies(root / 'alert-companies.json', 4242, [launch, ready])
            config = self.start(root, companies)
            self.assertEqual(config['tenants'], [launch, ready])
            self.assertEqual(config['companies'], str(root / 'alert-companies.json'))
            self.assertEqual(json.loads(Path(config['companies']).read_text()), {'tenants': [launch, ready]})

    def test_a_plain_list_keeps_the_launch_company_only(self):
        from uuid import uuid4
        launch = str(uuid4())
        with TemporaryDirectory() as directory:
            config = self.start(Path(directory), [launch])
        self.assertEqual(config['tenants'], [launch])
        self.assertNotIn('companies', config)


class OwnerWorkspacePreparationTests(TestCase):
    def owner(self):
        from uuid import uuid4
        from workspaces.firecracker import Owner
        return Owner(uuid4(), uuid4(), uuid4())

    def run_prepare(self, failing, deferrable):
        fixture, member, other = self.owner(), self.owner(), self.owner()
        owners, names = [fixture, member, other], ['synthetic', 'alice', 'bob']
        pinned = Mock()
        pinned.recover_workspace.side_effect = lambda store, backend, each: (
            (_ for _ in ()).throw(ProviderDenied('fence failed')) if each in failing(fixture, member) else None)
        pinned.workspace_absent.return_value = False
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            demo_runtime.prepare_owner_workspaces(pinned, Mock(), Mock(), owners, names,
                                                  {str(each.workspace) for each in deferrable(member, other)})
        return fixture, member, other, owners, names, stderr.getvalue()

    def test_a_found_members_failure_defers_only_that_member_without_detail(self):
        fixture, member, other, owners, names, log = self.run_prepare(
            lambda fixture, member: {member}, lambda member, other: {member, other})
        self.assertEqual(owners, [fixture, other])
        self.assertEqual(names, ['synthetic', 'bob'])
        self.assertIn(f'workspace={str(member.workspace)[:8]}', log)
        self.assertIn('error=ProviderDenied', log)
        self.assertNotIn('fence failed', log)
        self.assertNotIn(str(member.subject), log)

    def test_a_fixture_owner_or_undeferrable_failure_still_stops_the_start(self):
        with self.assertRaises(ProviderDenied):
            self.run_prepare(lambda fixture, member: {fixture}, lambda member, other: {member, other})
        with self.assertRaises(ProviderDenied):
            self.run_prepare(lambda fixture, member: {member}, lambda member, other: set())
