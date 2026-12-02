#!/usr/bin/env python3
"""Controlled content publisher. Reads identity sources, never conversation data."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # The reader dezk_env, source first
from control_plane import dezk_env  # noqa: E402
import argparse
import json
import os
from pathlib import Path
import resource
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def database_call(operation, *args):
    """One daemon DB boundary; propagate failure and never replay an effect.

    Django request middleware is absent in this daemon and its RPC thread.
    Recycle expired or unusable thread-local connections at both boundaries.
    """
    from django.db import close_old_connections
    close_old_connections()
    try:
        return operation(*args)
    finally:
        close_old_connections()


class DatabaseService:
    """Preserve the closed node RPC and peer identity while recycling connections."""
    def __init__(self, core):
        self.core = core

    def handle(self, request, uid):
        return database_call(self.core.handle, request, uid)


def run(config, uid=None, gid=None):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if uid is not None:
        os.setgroups([gid])
        os.setgid(gid)
        os.setuid(uid)
    os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
    if 'database_profile' in config:
        raise ValueError('A configured publisher requires its inherited database profile descriptor.')
    if 'source_database' in config or 'database_group' in config:
        raise ValueError('No SQLite publisher source remains.')
    if 'database_profile_fd' in config:
        if (dezk_env.contains('DEZK_DB_PROFILE')
                or dezk_env.get('DEZK_DB_PROFILE_FD') not in (None, str(config['database_profile_fd']))):
            raise ValueError('Publisher database descriptor conflicts.')
        dezk_env.put(os.environ, 'DEZK_DB_PROFILE_FD', str(config['database_profile_fd']))
        dezk_env.put(os.environ, 'DEZK_DB_CLIENT', 'publisher')
    elif (dezk_env.contains('DEZK_DB_PROFILE') or dezk_env.contains('DEZK_DB_PROFILE_FD')
            or dezk_env.get('DEZK_DB_ENGINE') != 'postgresql'):
        # Without a profile only the inherited PostgreSQL fixture database remains.
        raise ValueError('Publisher database profile is missing from its configuration.')
    from control_plane.database_profile import configure_service_mail
    configure_service_mail('publisher')
    import django
    django.setup()
    from publication.content_publisher import ContentPublisher
    publisher = ContentPublisher(config)
    if config.get('node_network') is not None:
        import threading
        from publication.node_authority import NodePublicationService
        from workspaces.node_authority import NodeAuthorityBinding
        from workspaces.service_rpc import serve
        node = config['node_network']
        core = NodePublicationService(NodeAuthorityBinding(**node['binding']), node_uids=frozenset({0}),
                                      world=config.get('world'), cache=publisher.node_poll_cache)
        server = serve(node['socket'], DatabaseService(core))
        threading.Thread(target=server.serve_forever, name='node-publication', daemon=True).start()
    publication_loop(publisher, config)


def publication_loop(publisher, config, *, clock=time.monotonic):
    """Run the ADR 0162 driver; it owns wake-ups and maintenance cadence."""
    try:
        while True:
            started = clock()
            try:
                database_call(publisher.step)
                if config.get('ready'):
                    Path(config['ready']).touch(mode=0o600)
                elapsed = clock() - started
                if elapsed >= 5:
                    # Sessions live thirty seconds from their last refresh; a cycle this
                    # long is how they go stale under consumers. Stage names only.
                    slowest = ' '.join(f'{stage}={seconds:.1f}s' for stage, seconds in publisher.slowest())
                    print(f'{time.strftime("%H:%M:%S")} Content publication slow: {elapsed:.1f}s; {slowest}', flush=True)
            except Exception as exc:
                reasons = {'Content restriction barrier remains pending.': 'restriction-barrier',
                    'Current audited login eligibility required.': 'login-eligibility',
                    'Insufficient content authority lifetime.': 'authority-lifetime',
                    'Consumer has not acknowledged current barrier-free authority.': 'consumer-ack',
                    'Unpublished authority cannot enter a snapshot.': 'unpublished-authority',
                    'Unacknowledged expired snapshot requires recovery reconciliation.': 'expired-snapshot'}
                print(time.strftime('%H:%M:%S') + ' Content publication unavailable: ' + type(exc).__name__ + ':' +
                      getattr(exc.__cause__, 'sqlite_errorname', 'unspecified') + ':' +
                      reasons.get(str(exc), 'denied') + ':' + publisher.stage, flush=True)
            publisher.wait()
    finally:
        publisher.close()


if __name__ == '__main__':
    dezk_env.migrate()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int)
    parser.add_argument('--gid', type=int)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.uid, args.gid)
