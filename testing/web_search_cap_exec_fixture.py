"""Actual root host entry and positive UID; external search peers are doubles."""
import json
import os
from pathlib import Path
import subprocess
import sys


def verify_search_cap_exec(case):
    value = dict(params=case.params, certificate=Path(case.params['sslrootcert']).read_text(),
        database=case.database, user=case.role, password=case.password,
        database_identity=case.identity, store=case.store)
    program = r'''
import hashlib,json,os,subprocess,sys,tempfile
from pathlib import Path
from workspaces.fixture_identities import IdentityReservations,fixture_root_lock
import psycopg
from uuid import uuid4
v=json.load(sys.stdin);assert os.geteuid()==0
reservations=IdentityReservations();uids=reservations.reserve(range(580000,590000),2,tag='search-cap-exec')
uid,worker=uids;child=None
try:
 with tempfile.TemporaryDirectory(prefix='search-cap-exec-') as directory:
  base=Path(directory);base.chmod(0o755);lock=fixture_root_lock(base)
  try:
   state=base/'state';state.mkdir(mode=0o700)
   runtime=base/'runtime';runtime.mkdir(mode=0o700);os.chown(runtime,uid,uid)
   ca=base/'ca.crt';ca.write_text(v['certificate']);ca.chmod(0o644)
   budget=base/(v['database_identity']+'-'+v['store']+'-1');budget.mkdir(mode=0o700);os.chown(budget,uid,uid)
   for index in range(2):
    slot=budget/str(index);slot.touch(mode=0o600);os.chown(slot,uid,uid)
   profile={key:v[key] for key in ('database','user','password','database_identity','store')}
   profile.update(schema=1,service='connector-call-log',schema_version=2,epoch=1,
    host='127.0.0.1',port=int(v['params']['port']),sslrootcert=str(ca),budget_directory=str(budget))
   path=state/'profile.json';path.write_text(json.dumps(profile));path.chmod(0o600)
   stale=[]
   for name in ('quota.db','calls.db'):
    old=runtime/name;old.write_bytes(b'unchanged historical search bytes');old.chmod(0o600);os.chown(old,uid,uid);stale.append(str(old))
   child_program="""
import base64,json,os,sys
from unittest.mock import patch
from uuid import uuid4
v=json.load(sys.stdin)
from workspaces import connector_host as host
from workspaces.firecracker import ProviderDenied
from testing.web_search_test_support import FakeSearchTransport
config=dict(provider='web-search',socket='/unused/search.sock',audit='/unused/audit.sock',
 custody='/unused/custody.sock',authority='/unused/authority.sock',quota=dict(database=v['stale'][0]),
 call_log=v['stale'][1],allowed_uid=v['worker'],test_uid=v['uid'],endpoints=dict(registry='/unused/registry.sock',registry_uid=v['uid']))
owner=v['owner']
transport=FakeSearchTransport([dict(url='https://example.org/',title='Synthetic',description='Fixture')])
if v.get('omit_profile') or v.get('refuse_marker'):
 with patch('sqlite3.connect',side_effect=AssertionError('Restart opened a historical counter')):
  try:host.connector_services_process({'web-search':config},v['uid'],v['uid'],initialize=None,
       web_search_database=None if v.get('omit_profile') else v['cap'])
  except ProviderDenied:assert os.geteuid()==0
  else:raise AssertionError('Restart without a profile bypassed required selection')
 print('Missing-profile or conflicting-marker restart refused before UID drop')
 sys.exit(0)
def run(providers,group,*,initialize,records_factory,web_search_factory):
 assert os.geteuid()==v['uid'] and os.getuid()==v['uid'] and v['uid']>0
 host.provider_table(providers)
 try:open(v['profile'],'rb')
 except PermissionError:pass
 else:raise AssertionError('Service read root-only profile by path')
 def build(config,**options):return host.build_service(config,transport={'brave':transport},**options)
 with patch('sqlite3.connect',side_effect=AssertionError('Selected service opened SQLite')):
  with host.provider_core(config,initialize=False,build=build,bookkeeping_factory=web_search_factory) as core:
   assert not hasattr(core.cap,'db') and not hasattr(core.call_log,'db')
   held=[web_search_factory(),web_search_factory()]
   try:
    try:core.cap.reserve(owner['tenant'],2)
    except ProviderDenied:pass
    else:raise AssertionError('Cap exceeded the shared two-slot budget')
   finally:
    for connection in held:connection.close()
   events=[]
   event=str(uuid4())
   def audit(request):events.append(request);return event if request['action']=='reserve' else True
   entry=dict(provider='brave',handle=str(uuid4()),key_version=1,key_id=str(uuid4()),daily_cap=2)
   core.audit=audit;core.test_entry=lambda request:entry
   core.custody=lambda request:base64.b64encode(b'synthetic-search-key').decode()
   # The key test spends one unit of the cap (ADR 0230 slice 6d retired the host web.search call).
   reply=core.handle(dict(action='test',request=str(uuid4()),mode='saved',daily_cap=None,read_page=False,
    owner=dict(tenant=owner['tenant'],subject=owner['subject']),member=owner['subject'],
    **{name:entry[name] for name in ('provider','handle','key_id','key_version')}),v['uid'])
   assert reply['outcome']=='read' and core.cap.used(owner['tenant'])==v['expected']
   assert len(core.call_log.calls(owner['tenant']))==0 and len(transport.calls)==1
   assert events[0]['action']=='reserve' and events[-1]==dict(action='finish',event=event,outcome='read')
   marker=__import__('pathlib').Path(v['stale'][0]).with_name('web-search.postgresql-required.json')
   moved=marker.with_name('temporarily-moved-selection')
   marker.rename(moved)
   try:
    try:core.cap.used(owner['tenant'])
    except ProviderDenied:pass
    else:raise AssertionError('Current cap ignored a missing marker')
   finally:moved.rename(marker)
 assert not any(name.startswith('schema_authority.') and name.endswith('.models') for name in sys.modules)
 print('Actual search host entry consumed protected capability after parent close as UID',os.geteuid())
with patch.object(host,'serve_connector_table',run):
 host.connector_services_process({'web-search':config},v['uid'],v['uid'],initialize=False,web_search_database=v['cap'])
"""
   owner={key:str(uuid4()) for key in ('tenant','subject','workspace')}
   def invoke(omit=False,expected=1,refuse_marker=False):
    global child
    fd=None if omit else os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
     payload=dict(uid=uid,worker=worker,profile=str(path),stale=stale,omit_profile=omit,owner=owner,expected=expected,
      refuse_marker=refuse_marker,
      cap=None if omit else dict(profile_fd=fd,profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
     child=subprocess.Popen([sys.executable,'-B','-c',child_program],pass_fds=() if omit else (fd,),
      stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=dict(PATH=os.defpath,LANG='C.UTF-8'))
    finally:
     if fd is not None:os.close(fd)
    out,error=child.communicate(json.dumps(payload),timeout=30)
    assert child.returncode==0,out+error
    print(out.strip())
   invoke()
   assert all(Path(item).read_bytes()==b'unchanged historical search bytes' for item in stale)
   marker=runtime/'web-search.postgresql-required.json'
   assert marker.stat().st_uid==0 and marker.stat().st_mode&0o777==0o600
   for item in stale:Path(item).unlink()
   invoke(expected=2)
   with psycopg.connect(**v['params'],dbname=v['database'],autocommit=True) as admin:
    before=admin.execute('SELECT day,tenant,units FROM connector_calls_web_search.web_search_usage ORDER BY day,tenant').fetchall()
    assert sum(row[2] for row in before)==2
    invoke(omit=True)
    assert admin.execute('SELECT day,tenant,units FROM connector_calls_web_search.web_search_usage ORDER BY day,tenant').fetchall()==before
    original=marker.read_bytes();record=json.loads(original);record['profile_sha256']='0'*64
    marker.write_bytes(json.dumps(record,sort_keys=True,separators=(',',':')).encode())
    try:invoke(refuse_marker=True)
    finally:marker.write_bytes(original)
    assert admin.execute('SELECT day,tenant,units FROM connector_calls_web_search.web_search_usage ORDER BY day,tenant').fetchall()==before
   assert all(not Path(item).exists() for item in stale)
  finally:os.close(lock)
finally:
 if child is not None and child.poll() is None:child.terminate();child.wait(5)
 reservations.release(uids)
'''
    command = (['sudo', '-n', '--'] if os.geteuid() else []) + [sys.executable, '-B', '-c', program]
    result = subprocess.run(command, input=json.dumps(value), capture_output=True, text=True, timeout=60)
    case.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    print(result.stdout.strip())
