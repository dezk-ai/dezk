#!/usr/bin/env python3
"""Model-key registry for the chat service (ADR 0070).

One process running as the registry UID answers one question over
one socket: which model-provider key is current for a tenant. The key
authority asks before admitting a resolve and the model broker asks before
each round, so a key registered from the Settings page serves on the next
round and a retired one stops. The answer is a handle and a binding, never a
secret. The socket admits one caller by kernel peer credentials.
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
    from scripts.demo_service_identities import registry_groups
    os.setgroups(list(registry_groups(config, uid, gid)))
    os.setgid(gid)
    os.setuid(uid)
    os.umask(0o077)
    os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
    from control_plane.database_profile import configure_service_database
    configure_service_database(config, 'model-key-registry')
    import django
    django.setup()
    from workspaces.service_rpc import serve
    from workspaces.model_key_registry import ModelKeyRegistry, django_current_model_key, django_current_model_key_for
    core = ModelKeyRegistry(django_current_model_key(), allowed_uid=config['caller_uid'],
                            current_for=django_current_model_key_for())
    with serve(config['socket'], core, config['group']) as server:
        server.serve_forever(poll_interval=0.1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.uid, args.gid)
