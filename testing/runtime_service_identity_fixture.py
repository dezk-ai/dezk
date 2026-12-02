"""Private Linux UID/descriptor qualification, without database or provider calls.

Django setup and provider serving are stopped after their real privilege drop.
This is not a full application, workload, guest or deployment qualification.
"""
import asyncio
from dataclasses import asdict
import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from scripts.demo_service_identities import (CONTROL_PLANE_ENVIRONMENT, ServiceIdentities,
    registry_groups, reserve_service_identities, web_process_identity)
from workspaces.unix_peer import peer_uid
from control_plane import dezk_env

ROOT = Path(__file__).resolve().parents[1]
# Match the trusted source entry's bare script staging, not another worktree.
sys.path.insert(0, str(ROOT / 'scripts'))


class EntryQualified(BaseException):
    pass


def _inode_matches(descriptor, signature):
    try:
        info = os.fstat(descriptor)
        return [info.st_dev, info.st_ino] == signature
    except OSError:
        return False


def _entry_probe(value):
    role = value['role']
    identities = ServiceIdentities(**value['identities'])
    expected = (identities.registry if role.endswith('registry') or role in ('authority', 'registry-domain')
                else getattr(identities, role))
    assert os.geteuid() == expected
    groups = set(os.getgroups()) | {os.getegid()}
    assert value['custody_gid'] in groups
    assert (identities.registry in groups) == (expected == identities.registry)
    assert not _inode_matches(value['forbidden_fd'], value['forbidden_signature'])
    for filename in (value['profile_path'], value['forbidden_path']):
        try:
            Path(filename).read_bytes()
        except PermissionError:
            pass
        else:
            raise AssertionError('A service read a private credential by filename.')
    if role == 'connector':
        assert not CONTROL_PLANE_ENVIRONMENT.intersection(os.environ)
        assert not _inode_matches(value['profile_fd'], value['profile_signature'])
        assert 'control_plane.settings' not in sys.modules
    else:
        from control_plane.database_profile import PROFILE_FD_ENV, from_environment
        assert _inode_matches(value['profile_fd'], value['profile_signature'])
        assert dezk_env.get(PROFILE_FD_ENV) == str(value['profile_fd'])
        profile = from_environment(os.environ)
        assert str(profile.database_identity) == value['database_identity']
        try:
            os.write(value['profile_fd'], b'forbidden')
        except OSError as exc:
            assert exc.errno == errno.EBADF
        else:
            raise AssertionError('A service changed its protected profile.')
    # The registry domain prefixes its own output lines; the result goes to the real stdout.
    print(json.dumps(dict(role=role, uid=expected, qualified=True)), file=sys.__stdout__, flush=True)
    raise EntryQualified


def entry_child(value):
    """Run actual entry functions through UID drop and protected selection."""
    role = value['role']
    identities = ServiceIdentities(**value['identities'])
    config = dict(database_profile_fd=value['profile_fd'])
    try:
        if role == 'web':
            _entry_probe(value)
        elif role == 'connector':
            from scripts.connector_demo_fixture import isolated_connector_services
            from workspaces import connector_host
            provider = dict(provider='mcp', socket='/unused/mcp.sock', audit='/unused/audit.sock',
                custody='/unused/custody.sock', authority='/unused/authority.sock',
                quota=dict(database='/unused/quota.db', limits={'mcp': 2000}),
                allowed_uid=value['model_uid'], endpoints=dict(registry='/unused/registry.sock',
                    registry_uid=identities.registry))
            with patch.object(connector_host, 'serve_connector_table', side_effect=lambda *a, **k: _entry_probe(value)):
                isolated_connector_services({'mcp': provider}, identities.connector, value['custody_gid'])
        else:
            import django
            if role == 'publisher':
                from scripts.content_publisher import run
                uid = identities.publisher
            elif role == 'selection-registry':
                from scripts.model_selection_registry import run
                uid = identities.registry
            elif role == 'key-registry':
                from scripts.model_key_registry import run
                uid = identities.registry
            elif role == 'endpoint-registry':
                from scripts.connector_endpoint_registry import run
                uid = identities.registry
            elif role == 'authority':
                from scripts.connector_authority import run
                uid = identities.registry
            elif role == 'registry-domain':
                from scripts.registry_domain import run
                uid = identities.registry
                instance = dict(config, group=value['custody_gid'])
                config = {'connector-authority': instance, 'connector-endpoint-registry': dict(instance)}
            else:
                raise AssertionError('Unknown private entry case.')
            with patch.object(django, 'setup', side_effect=lambda: _entry_probe(value)):
                run(config, uid, value['custody_gid'])
    except EntryQualified:
        return
    raise AssertionError('The actual privilege-drop checkpoint was not reached.')


def gateway_child(value):
    import struct
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(3)
        try:
            channel.connect(value['socket'])
        except PermissionError:
            outcome = 'filesystem-denied'
        else:
            assert peer_uid(channel) == 0
            channel.sendall(json.dumps(value['request']).encode() + b'\n')
            with channel.makefile('rb') as incoming:
                line = incoming.readline(65538)
            assert len(line) <= 65537 and line.endswith(b'\n')
            result = json.loads(line)
            assert type(result) is dict and type(result['ok']) is bool
            outcome = 'allowed' if result['ok'] else 'operation-denied'
    print(json.dumps(dict(uid=os.geteuid(), outcome=outcome)), flush=True)


def _child(value, *, profile_fd=None, identity=None, environment=None):
    arguments = [sys.executable, '-B', '-m', 'testing.runtime_service_identity_fixture', '--child']
    try:
        child = subprocess.Popen(arguments, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, close_fds=True,
            pass_fds=() if profile_fd is None else (profile_fd,),
            env=environment or {'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'},
            **(identity or {}))
    finally:
        if profile_fd is not None:
            # The child cannot read its payload until the parent's descriptor is closed.
            os.close(profile_fd)
    try:
        output, error = child.communicate(json.dumps(value), timeout=20)
    except BaseException:
        child.kill()
        child.communicate(timeout=5)
        raise
    if child.returncode:
        raise AssertionError(error)
    return json.loads(output)


async def _gateway_checks(directory, identities, custody_gid):
    from workspaces.desktop_gateway import LoopAction, attach_loop_actions, publication_server
    published = []
    # docs/editions.md: two attached calls of the endpoint; the second peer (the registry identity) may make only the
    # first one.
    gateway = SimpleNamespace()
    attach_loop_actions(gateway, {
        'device.presence': LoopAction(frozenset(('action', 'devices')), lambda request: {'present': True},
                                      second_peer=True),
        'device_file.publish': LoopAction(
            frozenset(('action', 'record')),
            lambda request: {'confirmed': True, **(published.append(request['record']) or {'revision': 1})}),
    })
    path = directory / 'presence.sock'
    server = await publication_server(path, gateway, identities.web, registry_uid=identities.registry)
    try:
        info = path.lstat()
        assert (info.st_uid, info.st_gid, info.st_mode & 0o777) == (identities.web, identities.registry, 0o660)
        calls = [
            ('web', {'action': 'device.presence', 'devices': []}, 'allowed'),
            ('web', {'action': 'device_file.publish', 'record': {}}, 'allowed'),
            ('registry', {'action': 'device.presence', 'devices': []}, 'allowed'),
            ('registry', {'action': 'device_file.publish', 'record': {}}, 'operation-denied'),
            ('registry', {'action': 'device.presence', 'devices': [], 'uid': identities.web}, 'operation-denied'),
            ('publisher', {'action': 'device.presence', 'devices': []}, 'filesystem-denied'),
            ('connector', {'action': 'device.presence', 'devices': []}, 'filesystem-denied'),
        ]
        for role, request, expected in calls:
            uid = getattr(identities, role)
            identity = (web_process_identity(identities, custody_gid=custody_gid) if role == 'web' else
                dict(user=uid, group=custody_gid, extra_groups=registry_groups({}, uid, custody_gid)
                     if role == 'registry' else (custody_gid,)))
            value = dict(mode='gateway', socket=str(path), request=request)
            result = await asyncio.to_thread(_child, value, identity=identity)
            assert result == dict(uid=uid, outcome=expected), (role, result)
        assert published == [{}]
    finally:
        server.close()
        await server.wait_closed()


def qualify():
    if os.geteuid() != 0:
        raise AssertionError('An isolated root fixture is required.')
    from workspaces.fixture_identities import IdentityReservations
    from control_plane.database_profile import descriptor_for_service
    reservations = IdentityReservations()
    held = []
    class Source:
        def reserve(self, candidates, count, *, tag):
            values = reservations.reserve(candidates, count, tag=tag + ':identity-qualification')
            held.extend(values)
            return values
    source = Source()
    try:
        publisher, custody, model = source.reserve(range(510000, 520000), 3, tag='identity-parent')
        identities = reserve_service_identities(source, publisher, excluded=(0, custody, model))
        # The application test runner's memory root is intentionally mode 0700.
        # Use our own root for actual separately owned subprocess traversal.
        with TemporaryDirectory(prefix='runtime-identities-', dir='/tmp') as temporary:
            directory = Path(temporary)
            directory.chmod(0o711)
            private = directory / 'private'; private.mkdir(mode=0o700)
            profile_path = private / 'control-plane.json'
            profile = dict(schema=1, database='identity_fixture', user='identity_runtime', password=uuid4().hex,
                host='127.0.0.1', port=1, sslrootcert='/etc/ssl/certs/ca-certificates.crt',
                database_identity=str(uuid4()))
            profile_path.write_text(json.dumps(profile)); profile_path.chmod(0o600)
            forbidden = private / 'other-service.json'
            forbidden.write_text('synthetic-other-domain'); forbidden.chmod(0o600)
            forbidden_fd = os.open(forbidden, os.O_RDONLY | os.O_CLOEXEC)
            try:
                info = os.fstat(forbidden_fd)
                for role in ('web', 'publisher', 'selection-registry', 'key-registry', 'endpoint-registry', 'authority', 'registry-domain', 'connector'):
                    descriptor, environment = descriptor_for_service(profile_path)
                    selected = os.fstat(descriptor)
                    value = dict(mode='entry', role=role, identities=asdict(identities), custody_gid=custody,
                        model_uid=model, profile_path=str(profile_path), profile_fd=descriptor,
                        profile_signature=[selected.st_dev, selected.st_ino], database_identity=profile['database_identity'],
                        forbidden_path=str(forbidden), forbidden_fd=forbidden_fd,
                        forbidden_signature=[info.st_dev, info.st_ino])
                    environment.update(PATH='/usr/bin:/bin', PYTHONDONTWRITEBYTECODE='1')
                    identity = web_process_identity(identities, custody_gid=custody) if role == 'web' else None
                    if role == 'connector':
                        os.close(descriptor)
                        environment.update(DEZK_DB_PASSWORD='synthetic-must-be-removed',
                            DJANGO_SECRET_KEY='synthetic-must-be-removed')
                        descriptor = None
                    result = _child(value, profile_fd=descriptor, identity=identity, environment=environment)
                    assert result['qualified']
                asyncio.run(_gateway_checks(directory, identities, custody))
            finally:
                os.close(forbidden_fd)
        return dict(qualified=True, entry_points=8, gateway_cases=7, distinct_uids=4)
    finally:
        reservations.release(held)


if __name__ == '__main__':
    dezk_env.migrate()
    if sys.argv[1:] == ['--child']:
        value = json.load(sys.stdin)
        gateway_child(value) if value['mode'] == 'gateway' else entry_child(value)
    else:
        print(json.dumps(qualify()))
