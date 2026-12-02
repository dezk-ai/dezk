#!/usr/bin/env python3
"""Administrative round service (ADR 0015 administrative round section, ADR 0155).

One process under its own service uid answers one request over one socket:
send one model request for a company administrator's built-in assistant.
The socket admits only the control plane's uid by kernel peer credentials.
The process resolves the company's key with reason `admin.respond` under its own uid,
which the key service admits for that reason only, and reserves the round with its audit sink.
A round may take a minute, so a small pool answers callers.
"""
import argparse
import json
import os
from pathlib import Path
import resource
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


PRELOAD = ('workspaces.admin_model_round', 'workspaces.anthropic_model', 'workspaces.model_endpoint',
           'workspaces.model_endpoint_transport', 'workspaces.model_key_registry', 'workspaces.model_prices',
           'workspaces.model_selection_registry', 'workspaces.openai_model', 'workspaces.extensions',
           'workspaces.model_class')


def run(config, uid, gid):
    import importlib
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Every module a round imports loads before the service uid may lose
    # access to the operator's source checkout.
    for module in PRELOAD:
        importlib.import_module(module)
    # docs/editions.md: the modules that a launch service names for the broker domain, and the registries that a
    # round reads, load here too (as in workspaces.service_domain.domain_process).
    from workspaces.extensions import launch_part, registry
    further = launch_part('domain_preload')
    for module in () if further is None else further('broker'):
        importlib.import_module(module)
    registry('providers'), registry('hooks')
    from workspaces.service_rpc import serve
    # The service holds only its primary group, which reaches
    # the key and round reservation sockets; a configured list cannot
    # add another group, such as the model gate owner's primary group.
    os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)
    os.umask(0o077)
    with serve(config['socket'], _core(config), config['group'], threads=4) as server:
        server.serve_forever(poll_interval=0.1)


def serve_instance(stop, config, uid, gid):
    """The service as an instance of the broker domain process (ADR 0068 amendment 2026-11-02,
    An internal issue), under the identity that the domain process already holds."""
    from workspaces.service_rpc import serve
    from workspaces.firecracker import ProviderDenied
    if os.getuid() != uid or os.geteuid() != uid or os.getegid() != gid:
        raise ProviderDenied('Domain instance identity conflicts with its process.')
    core = _core(config)
    stop.run(lambda: serve(config['socket'], core, config['group'], threads=4), poll_interval=0.1)


def _core(config):
    from workspaces.admin_model_round import AdministrativeRoundService
    from workspaces.service_rpc import rpc
    custody, audit = config['custody'], config['audit']
    return AdministrativeRoundService(
        allowed_uid=config['caller_uid'],
        custody=lambda request: rpc(custody['socket'], request, expected_uid=custody['uid']),
        audit=lambda request: rpc(audit['socket'], request, expected_uid=audit['uid']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.uid, args.gid)
