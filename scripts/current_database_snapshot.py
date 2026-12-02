"""The schema authority and the runtime profile of a current database member, never serving SQL."""
import json
import os
import subprocess
import sys

from schema_authority.registry import CURRENT
from workspaces.firecracker import ProviderDenied

REFUSAL = 'Current database recovery source is unavailable or conflicting.'


def authority(service, *, instance=None, include_migrations=False):
    """Read the actual common models in a separate offline Django process."""
    if type(include_migrations) is not bool or service != 'control-plane' and service not in CURRENT:
        raise ProviderDenied(REFUSAL)
    if service == 'control-plane':
        if instance not in (None, 'control-plane'):
            raise ProviderDenied(REFUSAL)
    else:
        from schema_authority.instances import resolve_instance
        try:
            resolve_instance(CURRENT[service], instance)
        except (ValueError, TypeError, KeyError) as error:
            raise ProviderDenied(REFUSAL) from error
    code = '''
import json,os,sys
service=sys.argv[1]
if service=='control-plane':
 os.environ['DJANGO_SETTINGS_MODULE']='control_plane.settings'
else:
 from schema_authority.registry import CURRENT
 spec=CURRENT[service]
 os.environ.update(DJANGO_SETTINGS_MODULE='schema_authority.settings',SCHEMA_SERVICE=service,SCHEMA_VERSION=str(spec.version))
 if sys.argv[2]:os.environ['SCHEMA_INSTANCE']=sys.argv[2]
import django;django.setup()
from django.conf import settings
from django.apps import apps
from django.db.migrations.recorder import MigrationRecorder
from django.db.migrations.loader import MigrationLoader
models=(apps.get_models(include_auto_created=True) if service=='control-plane' else apps.get_app_config(spec.label).get_models())
tables={m._meta.db_table:[f.column for f in m._meta.local_fields if f.column is not None] for m in models if m._meta.managed and not m._meta.proxy}
tables['django_migrations']=['id','app','name','applied']
loader=MigrationLoader(None)
leaves=loader.graph.leaf_nodes() if service=='control-plane' else loader.graph.leaf_nodes(spec.label)
metadata=dict(schema='public' if service=='control-plane' else settings.SCHEMA_NAMESPACE,tables=tables,leaves=leaves)
if len(sys.argv)>3:
 metadata['migrations']=sorted({key for leaf in leaves for key in loader.graph.forwards_plan(leaf)})
print(json.dumps(metadata,sort_keys=True))
'''
    arguments = [sys.executable, '-c', code, service, instance or '']
    if include_migrations:
        arguments.append('migrations')
    result = subprocess.run(arguments, check=True,
        capture_output=True, timeout=30, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
        cwd=__import__('pathlib').Path(__file__).resolve().parents[1])
    return json.loads(result.stdout)


def read_runtime_profile(service, path, uid):
    """Reuse the operator bootstrap's exact existing family profile readers."""
    from control_plane.database_profile import PrivateDatabaseProfileSource
    if service == 'control-plane':
        if uid != 0:
            raise ProviderDenied(REFUSAL)
        return PrivateDatabaseProfileSource().read(path)
    from schema_authority.bootstrap import PROFILES
    _kind, reader, scoped = PROFILES[service]
    if not scoped and uid != 0:
        raise ProviderDenied(REFUSAL)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        profile = reader(fd, expected_uid=uid) if scoped else reader(fd)
        if profile.schema_version != CURRENT[service].version:
            raise ProviderDenied(REFUSAL)
        return profile
    finally:
        os.close(fd)
