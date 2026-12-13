"""Domain-process instance runners for host RPC services.

These entry points run inside ``workspaces.service_domain`` after privileges are
dropped and are also invoked by the standalone CLI wrappers under ``scripts/``.
Keeping them in ``workspaces`` eliminates upward ``workspaces -> scripts`` imports.
"""
from contextlib import ExitStack
import os

from .errors import ProviderDenied
from .service_rpc import rpc, serve


def admin_round_core(config):
    """Build the administrative round RPC service from its launcher config."""
    from .admin_model_round import AdministrativeRoundService

    custody, audit = config['custody'], config['audit']
    return AdministrativeRoundService(
        allowed_uid=config['caller_uid'],
        custody=lambda request: rpc(custody['socket'], request, expected_uid=custody['uid']),
        audit=lambda request: rpc(audit['socket'], request, expected_uid=audit['uid']),
    )


def serve_admin_round_instance(stop, config, uid, gid):
    """Run the administrative round service inside the broker domain process."""
    if os.getuid() != uid or os.geteuid() != uid or os.getegid() != gid:
        raise ProviderDenied('Domain instance identity conflicts with its process.')
    core = admin_round_core(config)
    stop.run(lambda: serve(config['socket'], core, config['group'], threads=4), poll_interval=0.1)


def model_selection_core(config, uid):
    """Build the model-selection registry RPC service from its launcher config."""
    from .model_selection_registry import ModelSelectionRegistry, custody_credential

    custody = config.get('custody')
    probe_only = bool(config.get('probe_only'))
    reader = None
    if not probe_only:
        from tenancy.registry_adapters import django_current_model_selection
        reader = django_current_model_selection()

    def current(tenant, subject=None, bot=None):
        if reader is None:
            raise ProviderDenied('Runtime model settings require the node reader.')
        return reader(tenant, subject, bot) if bot is not None else reader(tenant, subject)

    return ModelSelectionRegistry(
        current,
        allowed_uid=config['caller_uid'],
        tester_uid=config.get('test_caller_uid', uid),
        credential=(custody_credential(custody['socket'], custody['uid']) if custody is not None else None),
    )


def serve_model_selection_instance(stop, config, uid, gid):
    """Run the probe-only model-selection registry inside the broker domain process."""
    if (os.getuid() != uid or os.geteuid() != uid or os.getegid() != gid
            or config.get('probe_only') is not True or 'database_profile_fd' in config):
        raise ProviderDenied('Domain instance identity conflicts with its process.')
    core = model_selection_core(config, uid)
    stop.run(lambda: serve(config['socket'], core, config['group'], threads=4), poll_interval=0.1)


def serve_network_observation_instance(stop, store_path, socket_path, readers, group=None, profile_fd=None):
    """Run the network observation report service inside the node domain process."""
    from .network_observation import NetworkObservationService
    from .network_observation_selection import open_observation_store

    # The store closes also when a failure ends the startup.
    with ExitStack() as closing:
        store = open_observation_store(store_path, profile_fd)
        closing.callback(store.close)
        core = NetworkObservationService(store, reader_uids=frozenset(readers))
        core.maintain()
        stop.run(lambda: serve(socket_path, core, group), poll_interval=0.5)
