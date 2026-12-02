"""Preparation source contracts and explicit doubles, not native qualification."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID, uuid4
import os

from scripts.current_database_preparation import _Preparation, _genuine_creation
from scripts.demo_service_identities import ServiceIdentities
from workspaces.firecracker import ProviderDenied
from testing.edition_test_support import open_edition
from scripts.test_current_database_creation import FakeFreshDatabasePreparation
from workspaces.test_demo_runtime import demo_runtime


def experiment():
    args = SimpleNamespace(root=Path('/private/run'), state_root=Path('/private/state'),
        model=True, web=True, node_authority=True, alerts=True, browser_tools=True, web_search=True,
        hostname_egress_mode='none', control_plane_db='pilot-postgresql', desktop_resource_profile='small')
    # docs/editions.md: the open edition's registry has only its own member schemas, so its run prepares its own set.
    args.edition = 'open' if open_edition() else 'commercial'
    return SimpleNamespace(args=args, root=args.root, state=args.state_root,
        service_identities=ServiceIdentities(510006,510003,510007,510008),
        publisher_uid=510003, consumer_uids=(510004,510005,510009,510010),
        launch_tenants=(str(uuid4()),), network_node=str(uuid4()),
        kms_uid=300000, custody_uid=300001, audit_uid=300002, audit_sink_uid=510012,
        alerts_uid=510011, reserved_uids=list(range(510003,510013))+[300000,300001,300002])


class PreparationSourceTests(TestCase):


    def test_cp_grants_use_operator_rules_without_loading_parent_django_models(self):
        p = _Preparation.__new__(_Preparation)
        p.params = {}
        p.members = {'control-plane': SimpleNamespace(service='control-plane', namespace='public')}
        p.control_rules = {'tenancy_controlplanedatabaseidentity': ['SELECT'],
                           'tenancy_organization': ['SELECT', 'INSERT', 'UPDATE', 'DELETE']}
        connection = Mock()
        connection.execute.return_value.fetchall.return_value = []
        with patch('scripts.current_database_preparation.psycopg.connect') as connect, \
                patch('django.apps.apps.get_models', side_effect=AssertionError('Cold parent loaded models')):
            connect.return_value.__enter__.return_value = connection
            p.grant('control-plane', 'selected_runtime')
        statements = [call.args[0] if isinstance(call.args[0], str) else call.args[0].as_string()
                      for call in connection.execute.call_args_list]
        self.assertTrue(any('GRANT SELECT ON "public"."tenancy_controlplanedatabaseidentity"' in sql for sql in statements))
        self.assertTrue(any('GRANT DELETE,INSERT,SELECT,UPDATE ON "public"."tenancy_organization"' in sql for sql in statements))

    def test_creation_shape_cannot_start_sql_or_prepare_a_runtime(self):
        for fake in (None,True,FakeFreshDatabasePreparation(),SimpleNamespace(),{'complete':True}):
            e=experiment();e._fresh_current_creation=fake
            with patch('scripts.current_database_preparation.psycopg.connect') as connect, \
                 patch('scripts.current_database_preparation.subprocess.run') as child, self.assertRaises(ProviderDenied):
                _Preparation(e)
            connect.assert_not_called();child.assert_not_called()


    def test_host_gate_profile_uses_actual_file_identity_and_never_requests_idle(self):
        e=experiment();p=_Preparation.__new__(_Preparation);p.experiment=e
        with patch('scripts.current_database_preparation.model_gate_identity',return_value=(1000,1001,33,44)):
            self.assertEqual(p.extras('host-model-gate','host-model-gate',1000),
                dict(service_uid=1000,lock_device=33,lock_inode=44))
            with self.assertRaises(ProviderDenied):p.extras('host-model-gate','host-model-gate',e.publisher_uid)

    def test_normal_node_enrollment_uses_its_runtime_root_and_dispatch_only(self):
        with TemporaryDirectory() as directory:
            p=_Preparation.__new__(_Preparation)
            p.state=Path(directory)
            p.experiment=experiment()
            p.organization_epochs={p.experiment.launch_tenants[0]:str(uuid4())}
            from workspaces.test_network_observation_database import synthetic_root_metadata
            with synthetic_root_metadata(p.state), \
                    patch('scripts.current_database_preparation.os.chown'), \
                    patch('scripts.current_database_preparation.os.fchown'):
                value=p.extras('node-process','node-process',0)
            path=Path(value['process_lock']['path'])
            self.assertEqual(path,p.state/'network-node/node.lock')
            info=path.stat()
            self.assertEqual((value['process_lock']['device'],value['process_lock']['inode']),
                             (info.st_dev,info.st_ino))
            self.assertEqual([(row['role'],row['service']) for row in value['groups']],
                             [('dispatch','node-dispatch')])
            self.assertEqual(value['launch_binding'],dict(node=p.experiment.network_node,
                tenant=p.experiment.launch_tenants[0],
                tenant_epoch=p.organization_epochs[p.experiment.launch_tenants[0]]))

    def test_fresh_provider_keeps_selected_size_after_identity_initialization(self):
        from workspaces.desktop_provider import desktop_resource_profile
        # docs/editions.md: the open preparation in both editions.
        from testing.edition_test_support import as_open_edition
        with TemporaryDirectory() as directory, as_open_edition():
            p=_Preparation.__new__(_Preparation)
            p.state=Path(directory)
            p.args=experiment().args
            def directory_for_user(path,*args,**kwargs):
                path.mkdir(mode=0o700)
                return path
            # This proves metadata order, not root file custody or a VM boot.
            with patch('scripts.current_database_preparation._directory',side_effect=directory_for_user), \
                    patch('scripts.current_database_preparation.os.fchown'):
                identity=p.provider_identity()
            self.assertTrue((p.state/'provider/manifest.key').is_file())
            # The open root has no catalog of registered restore domains, and a root that holds one refuses. The open
            # claims have no call for registered roots or for the provider claims: each refuses.
            from workspaces.disk_relocation import RelocationRefused
            from workspaces.firecracker import root_claims
            catalog=p.state/'provider/restore-services'
            self.assertFalse(catalog.exists())
            store=SimpleNamespace(root=p.state/'provider',key=(p.state/'provider/manifest.key').read_bytes())
            self.assertEqual(root_claims().relocation_claims(store.root,store.key),frozenset())
            for call in ('registered_restore_roots','require_empty_provider_claims'):
                with self.subTest(call=call),self.assertRaisesRegex(ProviderDenied,'This admission is not offered'):
                    getattr(root_claims(),call)(store)
            catalog.write_bytes(b'{}')
            with self.assertRaisesRegex(RelocationRefused,'unreadable'):
                root_claims().relocation_claims(store.root,store.key)
            catalog.unlink()
            with patch('workspaces.desktop_provider._profile_fstat',
                    side_effect=lambda fd:SimpleNamespace(st_uid=0,st_mode=os.fstat(fd).st_mode)):
                self.assertEqual(desktop_resource_profile(p.state/'provider','small'),'small')
            self.assertEqual(str(UUID(identity)),identity)

    def test_bootstrap_failure_preserves_member_attempt_and_stops_before_grants(self):
        # A normal operator failure is terminal for this call, never a SQL fallback.
        e=experiment();p=_Preparation.__new__(_Preparation);p.experiment=e;p.attempt=Path('/private/attempt')
        p.check=Mock()
        failure=SimpleNamespace(returncode=1,stdout='',stderr='exact private failure')
        with patch('scripts.current_database_preparation.subprocess.run',return_value=failure) as run, \
             patch('scripts.current_database_preparation._file') as record, self.assertRaises(ProviderDenied):
            p.command(['-m','schema_authority.bootstrap'],{'SCHEMA_SERVICE':'model-ledger'})
        self.assertEqual(run.call_count,1)
        self.assertEqual(record.call_args.args[1],b'exact private failure')
        self.assertEqual(p.check.call_count,1)
