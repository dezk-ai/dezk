"""Current node PostgreSQL fixtures only; never selected by runtime factories."""
from pathlib import Path
from uuid import uuid4

from workspaces.firecracker import ProviderDenied


def node_world_probe(capability, root, sockets, binding, placements, profile, node_uid, model_uid, operator_uid,
                     document, other_document, channel, ready):
    """Actual selected NodeWorldRuntime under a reserved UID and protected FD."""
    import os
    import sys
    from dataclasses import asdict
    from unittest.mock import patch
    from workspaces.node_authority import NodeAuthorityBinding,NodeAuthorityDocument
    from workspaces.node_authority_runtime import DurableNodeAuthority
    from workspaces.node_world_runtime import NodeWorldRuntime
    from workspaces.node_process_database import configured_node_factory
    os.setgroups([node_uid]);os.setgid(node_uid);os.setuid(node_uid)
    if not ready.wait(30):raise RuntimeError('Parent capability context did not finish')
    runtime=factory=None
    try:
        with patch('sqlite3.connect',side_effect=AssertionError('Selected node runtime opened SQLite')):
            alias=Path(root)/'alias';alias.mkdir(mode=0o700)
            try:
                NodeWorldRuntime(alias,Path(sockets).parent/'alias-sockets',NodeAuthorityBinding(**binding),group=node_uid,
                    readers=frozenset({model_uid}),placements=placements,node_database=capability,activity_profile=profile)
            except ProviderDenied:pass
            else:raise AssertionError('Unchanged node capability admitted another root')
            # Model a restore that acquires/releases the global lock after
            # startup's first intent check but before its delayed DB preflight.
            from workspaces.node_process_database import NodeConnectionFactory
            from workspaces.node_process_records import RESTORE_INTENT
            original_open=NodeConnectionFactory.open_backend
            late_intent=Path(root)/RESTORE_INTENT
            def after_first_check(selected):
                records=original_open(selected)
                late_intent.write_text('unconfirmed concurrent restore fixture')
                late_intent.chmod(0o600)
                return records
            with patch.object(NodeConnectionFactory,'open_backend',after_first_check):
                try:
                    late=NodeWorldRuntime(root,Path(sockets).parent/'late-sockets',NodeAuthorityBinding(**binding),
                        group=node_uid,readers=frozenset({model_uid}),placements=placements,
                        node_database=capability,activity_profile=profile)
                except ProviderDenied:pass
                else:
                    late.close()
                    raise AssertionError('Startup ignored a restore intent placed after its first check')
            late_intent.unlink()
            verify=configured_node_factory(capability,expected_uid=node_uid)
            try:
                untouched=verify.open_backend()
                try:
                    with untouched.transaction(readonly=True):
                        try:untouched.authority(binding['tenant'])
                        except ProviderDenied:pass
                        else:raise AssertionError('Refused startup enrolled authority before its locked intent check')
                finally:untouched.close()
            finally:verify.close()
            runtime=NodeWorldRuntime(root,sockets,NodeAuthorityBinding(**binding),group=node_uid,
                readers=frozenset({model_uid}),placements=placements,node_database=capability,activity_profile=profile)
            class Enforcer:
                def apply(self, candidate):
                    assert all(store._records._connection is None for store in runtime.registry.stores())
                    return True
            runtime.node.install(document.encode('ascii'),Enforcer())
            other=NodeAuthorityDocument.decode(other_document.encode('ascii'))
            store=runtime.add_tenant(other.binding);store.install(other.encode(),Enforcer())
            try:
                runtime.add_tenant(NodeAuthorityBinding(other.binding.node,other.binding.tenant,str(uuid4())))
            except ProviderDenied:pass
            else:raise AssertionError('Node registry rebound a company epoch')
            factory=configured_node_factory(capability,expected_uid=node_uid)
            duplicate=factory.open_backend()
            try:
                try:DurableNodeAuthority(root,NodeAuthorityBinding(**binding),records=duplicate)
                except ProviderDenied:pass
                else:raise AssertionError('Concurrent node acquired the existing global lock')
            finally:duplicate.close()
            node_document=NodeAuthorityDocument.decode(document.encode('ascii'))
            session=node_document.sessions[0]
            claim=dict(owner=dict(tenant=binding['tenant'],subject=session.subject,workspace=session.workspace),generation=1,
                slot=str(uuid4()),kind='bot',context=dict(conversation=str(uuid4()),message=str(uuid4()),bot_version=str(uuid4()),
                statement_version=1,session_digest=session.session_digest,permission_revision=session.permission_revision))
            import time
            deadline=time.time()+20
            grant=runtime.client.call(dict(action='admit',claim=claim,run_deadline=deadline))
            assert runtime.client.call(dict(action='admit',claim=claim,run_deadline=deadline))==grant
            channel.send(dict(config=runtime.dispatch_config,grant=grant,claim=claim,deadline=deadline))
            # An admit keeps its run's dispatch view, so the run's first check needs no connection.
            # This probe proves that a check that reads the database obeys the connection budget, so it keeps no view.
            from workspaces import node_process_postgresql
            node_process_postgresql.VIEW_SECONDS=0
            held=[factory(),factory()]
            try:
                try:factory()
                except ProviderDenied:pass
                else:raise AssertionError('Node domain admitted a third connection')
                channel.send('held')
                assert channel.recv()=='release'
            finally:
                for connection in held:connection.close()
            channel.send('released')
            assert channel.recv()=='stop'
            assert not any(name.startswith('schema_authority.') and name.endswith('.models') for name in sys.modules)
    finally:
        if runtime is not None:runtime.close()
        if factory is not None:factory.close()
        channel.close()


def node_reader_probe(config, run, claim, deadline, node_uid, model_uid, channel, *, held):
    import os
    from workspaces.node_dispatch import NodeDispatchClient
    from workspaces.node_authority import NodeAuthorityBinding
    os.setgroups([node_uid,model_uid]);os.setgid(model_uid);os.setuid(model_uid)
    client=NodeDispatchClient(config['socket'],binding=NodeAuthorityBinding(**config['binding']),server_uid=config['server_uid'])
    if held:
        try:client.check(run)
        except ProviderDenied:channel.send(dict(uid=model_uid,denied=True))
        else:raise AssertionError('Node read ignored the shared exhausted budget')
    else:
        grant=client.check(run)
        try:client.call(dict(action='admit',claim=claim,run_deadline=deadline))
        except ProviderDenied:pass
        else:raise AssertionError('Reader UID became the dispatch controller')
        channel.send(dict(uid=model_uid,grant=grant))
    channel.close()


def verify_protected_node_world(fixture, document, other_document):
    import json,subprocess,sys,os
    # docs/editions.md: the node process store holds the dispatch group only, in each edition. An extension gives
    # the node world the groups of its further services in their own member (the dezk.test_support plugin).
    from testing.edition_test_support import commercial_support
    support=commercial_support()
    groups=[group for group in fixture.binding['groups'] if group['role']=='dispatch']
    fixture.operator.execute("DELETE FROM node_process.service_groups WHERE role<>'dispatch'")
    value=dict(activity=None if support is None else support.node_activity_database(fixture),database=fixture.database,user=fixture.role,password=fixture.password,
        port=int(fixture.params['port']),database_identity=fixture.binding['database_identity'],store=fixture.binding['store'],
        groups=groups,node=fixture.node,launch_binding=fixture.company,
        certificate=Path(fixture.params['sslrootcert']).read_text(),document=document,other_document=other_document)
    program=r'''
import hashlib,json,multiprocessing,os,sys,tempfile
from pathlib import Path
from workspaces.operator_records import canonical,digest
from workspaces.fixture_identities import IdentityReservations,fixture_root_lock
from workspaces.runtime_postgresql_profile import service_profile_binding
from workspaces.node_process_database import NodeConnectionFactory
from testing.node_process_test_support import node_world_probe,node_reader_probe
from scripts.node_process_launcher import configured_node_process_launcher
from workspaces.firecracker import ProviderDenied
v=json.load(sys.stdin);assert os.geteuid()==0
identities=IdentityReservations();uids=identities.reserve(range(570000,580000),3,tag='node-process-profile-fixture')
node_uid,model_uid,operator_uid=uids
child=None
try:
 with tempfile.TemporaryDirectory(prefix='node-process-spawn-',dir='/tmp') as temporary:
  base=Path(temporary);base.chmod(0o755);lock=fixture_root_lock(base)
  try:
   root=base/'node';root.mkdir(mode=0o700);os.chown(root,node_uid,node_uid)
   node_lock=root/'node.lock';node_lock.touch(mode=0o600);os.chown(node_lock,node_uid,node_uid);info=node_lock.stat()
   for directory in (root/'dispatch',root/'activities',root/'activities/model',root/'activities/dispatcher'):
    directory.mkdir(mode=0o700);os.chown(directory,node_uid,node_uid)
   legacy=[root/'authority.sqlite3',root/'dispatch/dispatch.sqlite3',root/'activities/model/activity.sqlite3',root/'activities/dispatcher/activity.sqlite3']
   for path in legacy:path.write_bytes(b'original stale node journal');path.chmod(0o600);os.chown(path,node_uid,node_uid)
   run=base/'run';run.mkdir(mode=0o755);os.chown(run,node_uid,node_uid)
   ca=base/'ca.crt';ca.write_text(v['certificate']);ca.chmod(0o644)
   budget=base/(v['database_identity']+'-'+v['store']+'-1');budget.mkdir(mode=0o700);os.chown(budget,node_uid,node_uid)
   for index in range(2):
    path=budget/str(index);path.touch(mode=0o600);os.chown(path,node_uid,node_uid)
   profile=dict(schema=1,service='node-process',schema_version=2,epoch=1,database=v['database'],user=v['user'],password=v['password'],
    host='127.0.0.1',port=v['port'],sslrootcert=str(ca),database_identity=v['database_identity'],store=v['store'],
    budget_directory=str(budget),node=v['node'],launch_binding=v['launch_binding'],groups=v['groups'],
    process_lock=dict(path=str(node_lock),device=info.st_dev,inode=info.st_ino))
   path=base/'profile.json';path.write_text(json.dumps(profile));path.chmod(0o600)
   fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
   try:
    factory=NodeConnectionFactory(fd,expected_uid=node_uid)
    try:binding=service_profile_binding(factory);record_binding=factory.binding()
    finally:factory.close()
   finally:os.close(fd)
   state=base/'state';state.mkdir(mode=0o700);(state/'pins').mkdir(mode=0o700)
   pin=dict(schema=1,service='node-process',runtime_profile=str(path),profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            binding=binding,operator='operator:fixture')
   pin_path=state/'pins/node-process-database.json';pin_path.write_bytes(canonical(pin));pin_path.chmod(0o600)
   required=state/'node-process.postgresql-required.json';required.write_bytes(canonical(dict(schema=1,service='node-process',launch_sha256=digest(pin))));required.chmod(0o600)
   launcher=configured_node_process_launcher(state,service_uid=node_uid)
   # ADR 0303 (#1412): an extension checks its own node reader of a durable restart through the dezk.test_support
   # plugin; without the plugin there is no further check.
   from testing.edition_test_support import commercial_support
   support=commercial_support()
   if support is not None:support.check_node_restart(state,root,service_uid=node_uid,binding=record_binding)
   context=multiprocessing.get_context('spawn');parent,remote=context.Pipe();ready=context.Event()
   placements={role:dict(id='node-'+role,incarnation=str(__import__('uuid').uuid4())) for role in ('dispatcher','broker','content','custody')}
   from contextlib import nullcontext
   activity_member=(nullcontext(None) if v['activity'] is None else support.node_world_activity(v['activity'],base=base,
    root=root,ca=ca,port=v['port'],node=v['node'],node_uid=node_uid,operator_uid=operator_uid,model_uid=model_uid))
   with activity_member as activity,launcher.turn() as capability:
    child=context.Process(target=node_world_probe,args=(capability,root,run/'node',v['launch_binding'],placements,activity,
     node_uid,model_uid,operator_uid,v['document'],v['other_document'],remote,ready));child.start()
   remote.close();ready.set()
   assert parent.poll(30),'Node world did not answer'
   try:response=parent.recv()
   except EOFError:
    child.join(5)
    raise
   assert parent.poll(10) and parent.recv()=='held'
   def read(held):
    receive,send=context.Pipe(duplex=False)
    process=context.Process(target=node_reader_probe,args=(response['config'],response['grant']['run'],response['claim'],response['deadline'],node_uid,model_uid,send),kwargs=dict(held=held))
    process.start();send.close();assert receive.poll(20),'Node reader did not answer';result=receive.recv();receive.close();process.join(10);assert process.exitcode==0,result;return result
   assert read(True)==dict(uid=model_uid,denied=True)
   parent.send('release');assert parent.poll(10) and parent.recv()=='released'
   assert read(False)==dict(uid=model_uid,grant=response['grant'])
   parent.send('stop');parent.close();child.join(15);assert child.exitcode==0
   if v['activity'] is not None:support.node_world_activity_bound(v['activity'])
   for path in legacy:assert path.read_bytes()==b'original stale node journal'
   required.unlink()
   try:configured_node_process_launcher(state,service_uid=node_uid)
   except ProviderDenied:pass
   else:raise AssertionError('Partial current selection fell back to SQLite')
   required.write_bytes(canonical(dict(schema=True,service='node-process',launch_sha256=digest(pin))));required.chmod(0o600)
   try:configured_node_process_launcher(state,service_uid=node_uid)
   except ProviderDenied:pass
   else:raise AssertionError('Boolean current marker version accepted')
   print('Protected node world and reader checked:',node_uid,model_uid,flush=True)
  finally:os.close(lock)
finally:
 if child is not None and child.is_alive():child.terminate();child.join(5)
 identities.release(uids)
'''
    environment=dict(PATH=os.defpath,LANG='C.UTF-8',LC_ALL='C.UTF-8')
    command=(['sudo','-n','--'] if os.geteuid()!=0 else [])+['/usr/bin/env','-i',*(key+'='+value for key,value in environment.items()),sys.executable,'-B','-c',program]
    result=subprocess.run(command,input=json.dumps(value),env=environment,capture_output=True,text=True,timeout=90)
    if result.returncode:raise AssertionError(result.stdout+result.stderr)
    print(result.stdout.strip())
