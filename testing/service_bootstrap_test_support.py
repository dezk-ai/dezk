"""Test support: bootstrap a service schema in a private PostgreSQL root, shared by the service database tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
from schema_authority.registry import CURRENT
ROOT = Path(__file__).resolve().parents[1]


def run_schema(service, *arguments, environment=None, open_tree=False):
    """Run ``python -m`` with the arguments for one service schema. With ``open_tree``, the child reads its tree as
    the open edition (``workspaces.edition.open_tree``): the tree decides the edition, not DEZK_EDITION."""
    env = os.environ | {'SCHEMA_SERVICE': service, 'SCHEMA_VERSION': str(CURRENT[service].version),
                        'DJANGO_SETTINGS_MODULE': 'schema_authority.settings'} | (environment or {})
    start = ['-c', 'import runpy, sys\nfrom workspaces import edition\nedition.open_tree = lambda: True\n'
             'sys.argv = sys.argv[1:]\nrunpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)'] \
        if open_tree else ['-m']
    result = subprocess.run([sys.executable, *start, *arguments], env=env,
                            cwd=ROOT, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)


def bootstrap_without_root(service, environment, document, *, expect_failure=False):
    """Exercise real PostgreSQL writes with only the two host-root guards faked.

    Protected-file readers and real host ownership remain separately qualified.
    """
    program = r"""
import json,os,sys,tempfile
from dataclasses import fields,replace
from pathlib import Path
from unittest.mock import patch
value=json.load(sys.stdin)
os.environ.update(value['environment'])
os.environ.update(SCHEMA_SERVICE=value['service'],SCHEMA_VERSION=str(value['document']['schema_version']),
                  DJANGO_SETTINGS_MODULE='schema_authority.settings')
import django
django.setup()
from django.apps import apps
from django.conf import settings
from django.core.management.base import CommandError
from django.db import transaction
from schema_authority import bootstrap
kind=bootstrap.PROFILES[value['service']][0]
with tempfile.TemporaryDirectory(prefix='bootstrap-ci-') as directory:
 root=Path(directory)
 document=value['document']|dict(sslrootcert=value['environment']['SCHEMA_DATABASE_CA'],budget_directory=directory)
 profile=kind(**{field.name:document[field.name] for field in fields(kind)})
 attempt=root/'attempt';attempt.mkdir(mode=0o700)
 with patch.object(bootstrap,'root_directory',side_effect=Path),patch.object(bootstrap.os,'geteuid',return_value=0):
  if value['expect_failure']:
   try:bootstrap.seed_service(profile,operator_identity='operator:ci',attempt=attempt)
   except CommandError as error:assert str(error)=='Fresh bootstrap requires all current migrations.',str(error)
   else:raise AssertionError('Unmigrated bootstrap accepted')
   assert not list(attempt.iterdir())
  else:
   models=list(apps.get_app_config(settings.SCHEMA_SPEC.label).get_models())
   def snapshot():return [list(model.objects.values_list()) for model in models]
   before=snapshot()
   for candidate in (replace(profile,database='wrong_target'),replace(profile,schema_version=profile.schema_version+1),
                     replace(profile,user=settings.SCHEMA_OWNER),
                     replace(profile,password=value['environment']['SCHEMA_DATABASE_PASSWORD'])):
    try:bootstrap.seed_service(candidate,operator_identity='operator:ci',attempt=attempt)
    except CommandError:pass
    else:raise AssertionError('Conflicting profile accepted on an empty store')
    assert snapshot()==before and not list(attempt.iterdir())
   if value['service']=='model-ledger':
    import psycopg
    from django.db.migrations import executor as migration_module
    from django.db import connection
    target=connection.settings_dict
    with psycopg.connect(dbname=target['NAME'],user=target['USER'],password=target['PASSWORD'],
         host=target['HOST'],port=target['PORT'],sslmode='verify-full',sslrootcert=target['OPTIONS']['sslrootcert'],
         options=target['OPTIONS']['options'],autocommit=True) as other:
     row=other.execute('SELECT * FROM django_migrations ORDER BY id DESC LIMIT 1').fetchone()
     real_executor=migration_module.MigrationExecutor
     seen=[]
     def concurrent_change(*args,**kwargs):
      result=real_executor(*args,**kwargs)
      if not seen:
       other.execute('DELETE FROM django_migrations WHERE id=%s',(row[0],))
      seen.append(True)
      return result
     try:
      with patch.object(migration_module,'MigrationExecutor',side_effect=concurrent_change):
       try:bootstrap.seed_service(profile,operator_identity='operator:ci',attempt=attempt)
       except CommandError as error:assert 'all current migrations' in str(error)
       else:raise AssertionError('Bootstrap accepted changed migration state after its first check')
      assert len(seen)==2 and snapshot()==before and not list(attempt.iterdir())
     finally:
      if seen:other.execute('INSERT INTO django_migrations VALUES(%s,%s,%s,%s)',row)
     other.execute('BEGIN')
     try:
      other.execute('DELETE FROM django_migrations WHERE id=%s',(row[0],))
      try:bootstrap.seed_service(profile,operator_identity='operator:ci',attempt=attempt)
      except CommandError as error:assert 'cannot lock the current schema' in str(error)
      else:raise AssertionError('Bootstrap accepted an uncommitted migration-record write')
      assert snapshot()==before and not list(attempt.iterdir())
     finally:other.execute('ROLLBACK')
   with transaction.atomic():
    try:bootstrap.seed_service(profile,operator_identity='operator:ci',attempt=attempt)
    except CommandError as error:assert 'independent operator transaction' in str(error)
    else:raise AssertionError('Caller transaction accepted')
   assert snapshot()==before and not list(attempt.iterdir())
   publish=bootstrap.publish_record
   def failed_reservation(path,record):
    if path.name=='reserved-outcome.json':raise OSError('Synthetic evidence failure')
    publish(path,record)
   with patch.object(bootstrap,'publish_record',side_effect=failed_reservation):
    try:bootstrap.seed_service(profile,operator_identity='operator:ci',attempt=attempt)
    except OSError:pass
    else:raise AssertionError('Binding accepted without outcome reservation')
   assert snapshot()==before and not (attempt/'outcome.json').exists()
   attempt=root/'success';attempt.mkdir(mode=0o700)
   def checked_publication(path,record):
    if path.name in ('request.json','reserved-outcome.json'):assert snapshot()==before
    if path.name=='outcome.json':assert not transaction.get_connection().in_atomic_block
    publish(path,record)
   with patch.object(bootstrap,'publish_record',side_effect=checked_publication):
    bootstrap.seed_service(profile,operator_identity='operator:ci',attempt=attempt)
   after=snapshot();assert after!=before
   request=json.loads((attempt/'request.json').read_text())
   assert 'password' not in request['binding']
   assert document['password'] not in (attempt/'request.json').read_text()
   assert json.loads((attempt/'reserved-outcome.json').read_text())['state']=='unknown'
   assert json.loads((attempt/'outcome.json').read_text())['state']=='complete'
   retry=root/'retry';retry.mkdir(mode=0o700)
   try:bootstrap.seed_service(profile,operator_identity='operator:ci',attempt=retry)
   except CommandError as error:assert 'empty application store' in str(error)
   else:raise AssertionError('Committed binding reset')
   assert snapshot()==after and not list(retry.iterdir())
print('CI service bootstrap checked:',value['service'])
"""
    result = subprocess.run([sys.executable, '-B', '-c', program],
        input=json.dumps(dict(service=service, environment=environment, document=document,
                             expect_failure=expect_failure)), cwd=ROOT,
        capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise AssertionError(result.stderr)
    print(result.stdout.strip())
