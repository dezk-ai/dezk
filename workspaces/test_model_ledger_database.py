"""Model-only profiles, shared admission and service-UID CA delivery checks."""
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from unittest import skipUnless, TestCase
from unittest.mock import patch
from uuid import uuid4

import psycopg
from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .model_ledger_database import (ModelLedgerConnectionFactory,read_model_ledger_profile,
    model_ledger_descriptor_for_service,require_service_ca_access,service_ca_identity,REFUSAL)
from .test_alert_database import AlertProfileFixture


class ModelProfileFixture(AlertProfileFixture):
    def setUp(self):
        super().setUp()
        self.document.update(service='model-ledger',database='model_ledger',user='model_runtime')
        self.document['schema_version']=2
        self.write_document()


class ModelLedgerDatabaseTests(ModelProfileFixture,SimpleTestCase):
    def test_closed_model_profile_and_explicit_uid(self):
        profile=read_model_ledger_profile(self.descriptor(),expected_uid=self.uid)
        self.assertNotIn(self.document['password'],repr(profile))
        for change in ({'schema_version':1},{'schema_version':True},{'schema_version':3},{'service':'alert-notifier'},{'runtime_uid':self.uid},{'epoch':True},
                       {'database_identity':str(uuid4())},{'host':'localhost'},{'password':'short'}):
            self.write_document(self.document|change)
            with self.subTest(change=change),self.assertRaises(ProviderDenied):
                read_model_ledger_profile(self.descriptor(),expected_uid=self.uid)
        legacy = self.document.copy(); legacy.pop('schema_version')
        for document in (legacy, self.document | {'schema_version': 1}):
            self.write_document(document)
            with patch('workspaces.runtime_postgresql_primitives._BudgetedConnection.connect') as connect:
                with self.assertRaises(ProviderDenied):
                    ModelLedgerConnectionFactory(self.descriptor(), expected_uid=self.uid)
                connect.assert_not_called()
        self.write_document()
        with self.assertRaises(ProviderDenied):read_model_ledger_profile(self.descriptor(os.O_RDWR),expected_uid=self.uid)
        with self.assertRaises(ProviderDenied):read_model_ledger_profile(self.descriptor(),expected_uid=0)
        self.profile_path.write_text('{"schema":1,"schema":1}')
        with self.assertRaises(ProviderDenied):read_model_ledger_profile(self.descriptor(),expected_uid=self.uid)

    def test_factories_share_two_slots_and_failed_connections_release_admission(self):
        one=ModelLedgerConnectionFactory(self.descriptor(),expected_uid=self.uid);self.addCleanup(one.close)
        two=ModelLedgerConnectionFactory(self.descriptor(),expected_uid=self.uid);self.addCleanup(two.close)
        slots=[one.budget.acquire(),one.budget.acquire()]
        try:
            with self.assertRaises(ProviderDenied):two.budget.acquire()
        finally:
            for fd in slots:os.close(fd)
        with patch('workspaces.runtime_postgresql_primitives._BudgetedConnection.connect',side_effect=psycopg.OperationalError(self.document['password'])) as connect:
            with self.assertRaisesMessage(ProviderDenied,REFUSAL) as error:two()
            self.assertNotIn(self.document['password'],str(error.exception))
            self.assertEqual((connect.call_args.kwargs['sslmode'],connect.call_args.kwargs['require_auth']),('verify-full','scram-sha-256'))
        slots=[two.budget.acquire(),one.budget.acquire()]
        for fd in slots:os.close(fd)
        with patch.dict(os.environ,{'PGHOST':'unexpected'}),self.assertRaises(ProviderDenied):one()
        for namespace in (self.store_id,'not-a-uuid',None):
            with self.subTest(namespace=namespace),self.assertRaises(ProviderDenied):one.open_backend(namespace)

    def test_ca_probe_exec_has_only_public_metadata_and_no_capabilities(self):
        with patch('os.geteuid',return_value=0),patch('workspaces.model_ledger_database.subprocess.run',return_value=SimpleNamespace(returncode=0)) as run:
            require_service_ca_access(str(self.ca),expected_uid=self.uid)
        args=run.call_args.args[0];kw=run.call_args.kwargs
        self.assertEqual(args[:3],['/usr/bin/python3','-I','-S'])
        self.assertEqual((kw['user'],kw['group'],kw['extra_groups']),(self.uid,self.uid,()))
        self.assertEqual(kw['pass_fds'],());self.assertTrue(kw['close_fds'])
        self.assertEqual(kw['env'],{'PATH':'/usr/bin:/bin','HOME':'/nonexistent'})
        self.assertNotIn(self.document['password'],str(run.call_args))
        with patch('os.geteuid',return_value=0),patch('workspaces.model_ledger_database.subprocess.run',return_value=SimpleNamespace(returncode=1)),self.assertRaises(ProviderDenied):
            require_service_ca_access(str(self.ca),expected_uid=self.uid)

    def test_delivery_refuses_ca_failure_and_closes_capability_in_unrelated_fork(self):
        with patch('os.geteuid',return_value=0),patch('workspaces.model_ledger_database.require_service_ca_access',side_effect=ProviderDenied('unreadable CA')),self.assertRaises(ProviderDenied):
            model_ledger_descriptor_for_service(self.profile_path,expected_uid=self.uid)
        with patch('os.geteuid',return_value=0),patch('workspaces.model_ledger_database.require_service_ca_access'):
            fd=model_ledger_descriptor_for_service(self.profile_path,expected_uid=self.uid)
        self.addCleanup(os.close,fd);identity=os.fstat(fd)
        parent,child=multiprocessing.get_context('fork').Pipe();self.addCleanup(parent.close)
        def inspect():
            parent.close()
            try:
                now=os.fstat(fd);inherited=(now.st_dev,now.st_ino)==(identity.st_dev,identity.st_ino)
            except OSError:inherited=False
            child.send(inherited);child.close()
        process=multiprocessing.get_context('fork').Process(target=inspect);process.start();child.close()
        try:
            self.assertTrue(parent.poll(5));self.assertFalse(parent.recv());process.join(5)
            self.assertEqual(process.exitcode,0)
        finally:
            if process.is_alive():process.kill();process.join()

    def test_exact_admitted_groups_and_gid_reach_only_the_public_probe(self):
        with patch('os.geteuid',return_value=0),patch('workspaces.model_ledger_database.subprocess.run',
                return_value=SimpleNamespace(returncode=0)) as run:
            require_service_ca_access(str(self.ca),expected_uid=self.uid,expected_gid=202,
                                      supplementary_groups=(303,202,303))
        self.assertEqual((run.call_args.kwargs['user'],run.call_args.kwargs['group'],
                          run.call_args.kwargs['extra_groups']),(self.uid,202,(303,202,303)))
        self.assertEqual(run.call_args.kwargs['pass_fds'],())
        self.assertEqual(run.call_args.kwargs['env'],{'PATH':'/usr/bin:/bin','HOME':'/nonexistent'})
        self.assertNotIn(self.document['password'],str(run.call_args))

    def test_malformed_identity_refuses_both_deliveries_before_profile_or_child(self):
        from .host_model_gate_database import host_gate_descriptor_for_service
        for changes in ({'expected_uid':True},{'expected_gid':0},{'expected_gid':False},
                        {'supplementary_groups':(202,)},
                        {'expected_gid':202,'supplementary_groups':[303]},
                        {'expected_gid':202,'supplementary_groups':(None,)}):
            values={'expected_uid':self.uid}|changes
            for deliver in (model_ledger_descriptor_for_service,host_gate_descriptor_for_service):
                with (self.subTest(changes=changes, deliver=deliver.__name__),
                      patch(f'{deliver.__module__}.os', wraps=os) as delivery_os,
                      patch(f'{deliver.__module__}.require_service_ca_access') as probe):
                    delivery_os.geteuid.return_value = 0
                    delivery_os.open.side_effect = AssertionError('Invalid identity opened a profile.')
                    with self.assertRaises(ProviderDenied):
                        deliver(self.profile_path, **values)
                    delivery_os.open.assert_not_called()
                    probe.assert_not_called()

    def test_both_profile_deliveries_forward_the_checked_probe_identity(self):
        from .host_model_gate_database import host_gate_descriptor_for_service
        expected=dict(expected_uid=self.uid,expected_gid=202,supplementary_groups=(303,))
        for deliver in (model_ledger_descriptor_for_service,host_gate_descriptor_for_service):
            with self.subTest(deliver=deliver.__name__),patch('os.geteuid',return_value=0),\
                    patch('workspaces.host_model_gate_database.read_host_gate_profile',
                          return_value=SimpleNamespace(sslrootcert=str(self.ca))),\
                    patch(deliver.__module__+'.require_service_ca_access') as probe:
                descriptor=deliver(self.profile_path,**expected)
                try:probe.assert_called_once_with(str(self.ca),**expected)
                finally:os.close(descriptor)


@skipUnless(os.geteuid()==0 and Path(__file__).resolve().parents[1].stat().st_uid>0,'Separate root-only native credential qualification.')
class NativeModelLedgerDeliveryTests(TestCase):
    def test_real_service_uid_reads_only_public_ca_and_inherited_profile(self):
        uid=Path(__file__).resolve().parents[1].stat().st_uid
        with tempfile.TemporaryDirectory(prefix='model-ledger-native-profile-') as temporary:
            root=Path(temporary);root.chmod(0o755)
            private=root/'operator';private.mkdir(mode=0o700)
            public=root/'public';public.mkdir(mode=0o755)
            ca=public/'ca.pem';ca.write_text('Synthetic public CA access fixture\n');ca.chmod(0o644)
            hidden=private/'ca.pem';hidden.write_bytes(ca.read_bytes());hidden.chmod(0o644)
            identity,anchor=str(uuid4()),str(uuid4())
            budget=root/f'{identity}-{anchor}-1';budget.mkdir(mode=0o700);os.chown(budget,uid,uid)
            for name in ('0','1'):
                path=budget/name;path.touch(mode=0o600);os.chown(path,uid,uid)
            profile=private/'model.json'
            document=dict(schema=1,schema_version=2,service='model-ledger',database='fixture',user='fixture_runtime',password=uuid4().hex+uuid4().hex,
                host='127.0.0.1',port=5432,sslrootcert=str(hidden),database_identity=identity,store=anchor,epoch=1,budget_directory=str(budget))
            profile.write_text(json.dumps(document));profile.chmod(0o600)
            with self.assertRaises(ProviderDenied):model_ledger_descriptor_for_service(profile,expected_uid=uid)
            document['sslrootcert']=str(ca);profile.write_text(json.dumps(document));profile.chmod(0o600)
            fd=model_ledger_descriptor_for_service(profile,expected_uid=uid)
            try:
                code='''import sys,os
from pathlib import Path
from workspaces.model_ledger_database import read_model_ledger_profile
try:Path(sys.argv[1]).read_bytes()
except PermissionError:pass
else:raise AssertionError('Private profile path was readable')
p=read_model_ledger_profile(int(sys.argv[2]),expected_uid=os.geteuid())
assert p.database=='fixture'
'''
                result=subprocess.run([str(Path(__file__).resolve().parents[1]/'.venv/bin/python'),'-B','-c',code,str(profile),str(fd)],
                    user=uid,group=uid,extra_groups=(),pass_fds=(fd,),cwd=Path(__file__).resolve().parents[1],
                    env={'PATH':'/usr/bin:/bin','PYTHONDONTWRITEBYTECODE':'1'},capture_output=True,text=True,timeout=15)
                self.assertEqual(result.returncode,0,result.stderr)
            finally:os.close(fd)
