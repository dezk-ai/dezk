#!/usr/bin/env python3
"""One registry-uid process for the connector authority and the connector-endpoint registry.

ADR 0068 amendment 2026-11-01, Before, each was its own process with the same
uid, the same groups and the same control-plane database capability. This process drops to
that identity once, sets Django up once, and serves each instance on its own socket with its
own core, peer-credential checks and serving thread. The instances are fixed at the start: the
launcher never stops one without the other, and Django reads its settings once.

A serving thread that ends stops the whole process with exit status 1. This is a shared
availability failure, not isolation between the instances. The uid is the operating-system
boundary; the per-socket peer-credential checks are application guards.

The model-selection registry is served by the broker domain process.

ADR 0068 amendment 2026-11-02: with an ``alert-notifier`` entry, this process also serves
the alert notifier of ADR 0097 under the registry account, with its own socket, store, database
capability and peer checks. Its serving thread is watched as the others are.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import threading
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

INSTANCES = ('connector-authority', 'connector-endpoint-registry')
OPTIONAL = ('alert-notifier',)


def _instances(config):
    from workspaces.errors import ProviderDenied
    if type(config) is not dict or not set(INSTANCES) <= set(config) <= set(INSTANCES + OPTIONAL):
        raise ProviderDenied('Registry domain configuration refused.')
    authority, registry = (config[name] for name in INSTANCES)
    if (type(authority) is not dict or type(registry) is not dict
            or authority.get('database_profile_fd') != registry.get('database_profile_fd')
            or authority['group'] != registry['group']):
        raise ProviderDenied('Registry domain configuration refused.')
    return authority, registry


def run(config, uid, gid):
    authority, registry = _instances(config)
    from scripts.demo_service_identities import drop_to_registry, registry_groups
    if registry_groups(authority, uid, gid) != registry_groups(registry, uid, gid):
        from workspaces.errors import ProviderDenied
        raise ProviderDenied('Registry domain configuration refused.')
    drop_to_registry(registry, uid, gid)
    from workspaces.service_domain import prefix_instance_lines
    prefix_instance_lines('registry-domain')
    os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
    from control_plane.database_profile import configure_service_database
    configure_service_database(registry, 'connector-registry')
    from scripts import connector_authority, connector_endpoint_registry
    # The launcher gives this process the registry's environment; the authority adds its own.
    connector_authority.select_environment(authority)
    import django
    django.setup()
    from workspaces.service_rpc import serve, split_endpoint
    servers, threads, stop_cleanup = connector_authority.start(authority)
    try:
        server = serve(registry['socket'], connector_endpoint_registry.core(registry), registry['group'])
        servers.append(server)
        threads.append(threading.Thread(
            target=server.serve_forever, kwargs={'poll_interval': .1}, daemon=True,
            name='connector-endpoint-registry:' + (split_endpoint(registry['socket'])[1] or Path(registry['socket']).name)))
        threads[-1].start()
        alert = config.get('alert-notifier')
        if alert is not None:
            from workspaces.alert_notifier import service_process as alert_notifier
            threads.append(threading.Thread(
                target=alert_notifier, args=(alert,), daemon=True,
                name='alert-notifier:' + (split_endpoint(alert['socket'])[1] or Path(alert['socket']).name)))
            threads[-1].start()
        while all(thread.is_alive() for thread in threads):
            time.sleep(.1)
        stopped = next(thread.name for thread in threads if not thread.is_alive())
        print(f'registry domain stopped: instance {stopped} ended', file=sys.stderr, flush=True)
    finally:
        stop_cleanup()
        for server in servers:
            server.shutdown()
    sys.exit(1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.uid, args.gid)
