"""Trusted identity propagation through root launch seams with explicit doubles.

These tests do not qualify a root boundary, database or live recovery.
Native identity and verified-TLS evidence run separately.
"""
from contextlib import redirect_stderr,redirect_stdout
import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from scripts import host_model_gate_launcher as gate
from scripts import model_ledger_allocate as allocation
from scripts import model_ledger_launcher as ledger


class ModelCAIdentityWiringTests(TestCase):
    def test_ledger_turn_preserves_identity_in_helper_and_profile_delivery(self):
        identity=dict(service_uid=101,service_gid=202,supplementary_groups=(303,202,303))
        launcher=ledger.ModelLedgerLauncher(runtime='/synthetic/runtime',python='/synthetic/python',
            runtime_profile='/synthetic/runtime-profile',operator_profile='/synthetic/operator-profile',
            allocation_root='/synthetic/allocations',source_release='b'*40,**identity)
        binding={'run':str(uuid4()),'owner':{k:str(uuid4()) for k in ('tenant','subject','workspace')}}
        with patch.object(ledger.os,'geteuid',return_value=0),patch.object(ledger.os,'close'),\
                patch.object(ledger.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=b'a'*64+b'\n')) as run,\
                patch.object(ledger,'model_ledger_descriptor_for_service',return_value=73) as deliver:
            for _ in range(2):
                with launcher.turn(root=Path('/synthetic/worker'),binding=binding):pass
        command=run.call_args.args[0]
        self.assertEqual(command[command.index('--service-gid')+1],'202')
        self.assertEqual([command[i+1] for i,value in enumerate(command) if value=='--service-group'],['303','202','303'])
        self.assertEqual(run.call_args.kwargs['pass_fds'],())
        for call in deliver.call_args_list:
            self.assertEqual(call.kwargs,dict(expected_uid=101,expected_gid=202,supplementary_groups=(303,202,303)))

    def test_gate_turn_and_quiescence_keep_the_same_admitted_groups(self):
        data=b'synthetic profile';binding={'synthetic':True}
        launcher=gate.HostGateLauncher(runtime_profile='/synthetic/profile',profile_sha256=hashlib.sha256(data).hexdigest(),
            binding=binding,service_uid=101,service_gid=202,supplementary_groups=(303,))
        records=SimpleNamespace(close=lambda:None)
        factory=SimpleNamespace(profile=object(),open_backend=lambda:records,close=lambda:None)
        with patch.object(gate.os,'geteuid',return_value=0),patch.object(gate.os,'pread',return_value=data),\
                patch.object(gate.os,'close'),patch.object(gate,'HostGateConnectionFactory',return_value=factory),\
                patch.object(gate,'profile_binding',return_value=binding),patch.object(gate,'model_quiescent',return_value=True),\
                patch.object(gate,'host_gate_descriptor_for_service',return_value=73) as deliver:
            with launcher.turn():pass
            self.assertTrue(launcher.quiescent('/synthetic/worker','/synthetic/gate'))
        self.assertEqual(deliver.call_count,2)
        for call in deliver.call_args_list:
            self.assertEqual(call.kwargs,dict(expected_uid=101,expected_gid=202,supplementary_groups=(303,)))

    def test_namespace_cli_passes_the_identity_to_both_profiles_before_allocation(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);worker=root/'worker';worker.mkdir(mode=0o700)
            uid=os.getuid() or Path(__file__).resolve().parents[1].stat().st_uid
            if os.getuid()==0:os.chown(worker,uid,-1)
            args=['--runtime-profile',str(root/'runtime'),'--operator-profile',str(root/'operator'),
                '--allocation-root',str(root/'allocation'),'--worker-root',str(worker),'--service-uid',str(uid),
                '--service-gid','202','--service-group','303','--service-group','404',
                '--run',str(uuid4()),'--source-release','a'*40,'--operator','operator:fixture']
            for field in ('tenant','subject','workspace'):args+=['--'+field,str(uuid4())]
            common=dict(database='fixture',host='127.0.0.1',port=5432,sslrootcert='/synthetic/ca',
                        database_identity=str(uuid4()),store=str(uuid4()),epoch=1,budget_directory='/synthetic/budget',schema_version=2)
            runtime=SimpleNamespace(user='runtime',**common);operator=SimpleNamespace(user='operator',**common)
            with patch.object(allocation.os,'geteuid',return_value=0),patch.object(allocation.os,'close'),\
                    patch.object(allocation,'profile',side_effect=[runtime,operator]) as profiles,\
                    patch.object(allocation,'model_ledger_descriptor_for_service',return_value=73) as deliver,\
                    patch.object(allocation,'ModelLedgerConnectionFactory') as factory,patch.object(allocation,'connect'),\
                    patch.object(allocation,'prepare_run_namespace',return_value='a'*64) as prepare,redirect_stdout(io.StringIO()):
                self.assertEqual(allocation.main(args),0)
            self.assertEqual([call.args[1:] for call in profiles.call_args_list],[(uid,202,(303,404))]*2)
            self.assertEqual(deliver.call_args.kwargs,dict(expected_uid=uid,expected_gid=202,supplementary_groups=(303,404)))
            prepare.assert_called_once();factory.return_value.close.assert_called_once()
            partial=args.copy();start=partial.index('--service-gid');del partial[start:start+2]
            with patch.object(allocation.os,'geteuid',return_value=0),patch.object(allocation,'private') as source,\
                    patch.object(allocation,'profile') as profiles,redirect_stderr(io.StringIO()):
                self.assertEqual(allocation.main(partial),1)
            source.assert_not_called();profiles.assert_not_called()
