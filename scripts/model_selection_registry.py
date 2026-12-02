#!/usr/bin/env python3
"""Model-selection registry for the chat service (ADR 0074, ADR 0076).

One process running as the registry UID answers one question over
one socket: which model a tenant has selected from the Company drawer's
Models tab (a registered endpoint), or none (ADR 0200).
The model fixture asks before each turn, so a selection saved on the page
applies to the next turn. The
answer carries the endpoint's fields and a key reference, never a secret.
The socket admits the launcher for `current` and the web UID
for `test` (the page's Test button, which runs the endpoint probe here), both
by kernel peer credentials. The probe may take its bounded ten seconds, so a
small pool answers callers so that turns are not held behind a test.
"""
import argparse
import json
import os
from pathlib import Path
import resource
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run(config, uid, gid):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    from scripts.demo_service_identities import registry_groups, strip_control_plane_environment
    os.setgroups(list(registry_groups(config, uid, gid)))
    os.setgid(gid)
    os.setuid(uid)
    os.umask(0o077)
    if config.get('probe_only'):
        strip_control_plane_environment(os.environ)
    else:
        os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
        from control_plane.database_profile import configure_service_database
        configure_service_database(config, 'model-selection-registry')
        import django
        django.setup()
    from workspaces.service_rpc import serve
    with serve(config['socket'], _core(config, uid), config['group'], threads=4) as server:
        server.serve_forever(poll_interval=0.1)


def serve_instance(stop, config, uid, gid):
    """The probe-only registry as an instance of the broker domain process (ADR 0068 amendment
    2026-11-02), under the identity that the domain process already holds. The domain
    process removed the control-plane environment before it dropped privileges."""
    from workspaces.service_rpc import serve
    from workspaces.firecracker import ProviderDenied
    if (os.getuid() != uid or os.geteuid() != uid or os.getegid() != gid
            or config.get('probe_only') is not True or 'database_profile_fd' in config):
        raise ProviderDenied('Domain instance identity conflicts with its process.')
    core = _core(config, uid)
    stop.run(lambda: serve(config['socket'], core, config['group'], threads=4), poll_interval=0.1)


def _core(config, uid):
    from workspaces.model_selection_registry import (ModelSelectionRegistry, custody_credential,
                                                     django_current_model_selection)
    # ADR 0076: with the model key store named, a Test of an Anthropic
    # endpoint resolves its registered key here (the dedicated registry tester
    # identity, or the historical shared registrar) and verifies the model id with it; the key is a
    # request header in this process and nothing else.
    custody = config.get('custody')
    def unavailable(tenant, subject):
        from workspaces.firecracker import ProviderDenied
        raise ProviderDenied('Runtime model settings require the node reader.')
    return ModelSelectionRegistry(unavailable if config.get('probe_only') else django_current_model_selection(),
                                  allowed_uid=config['caller_uid'],
                                  tester_uid=config.get('test_caller_uid', uid),
                                  credential=(custody_credential(custody['socket'], custody['uid'])
                                              if custody is not None else None))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.uid, args.gid)
