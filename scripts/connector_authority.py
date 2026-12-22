#!/usr/bin/env python3
"""Connector grant authority for the chat service (ADR 0035).

One process running as the control plane's own uid answers its sockets: the
delegated-token secret store asks whether a grant operation is authorized, the connector service
asks whether a dispatch is active, and the launcher asks which grant a new dispatch
binds. The web search key and sign-in factor secret stores can ask on their own
sockets. Dispatch rows come from the launcher, which holds the admission store as
root and serves one question about it. Each socket admits one caller by kernel peer
credentials.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import threading
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# The sockets of the configuration that the open authority serves; an extension serves the others.
OPEN_SOCKETS = frozenset({'custody', 'connector', 'lookup', 'search-custody', 'sign-in-custody'})


def _extension():
    """The services that an extension adds to this authority (the providers part ``authority_services``), or
    None: then a configuration that names another socket refuses (``NotOffered``)."""
    from workspaces.extensions import provided
    return provided('authority_services')


def select_environment(config):
    """The settings that an extension adds to the authority, before Django reads them. The open authority adds
    none. A commercial tree refuses (``EditionRefused``) when the extension is missing, before Django starts."""
    extension = _extension()
    if extension is not None:
        extension.environment(config)
        return
    from workspaces.edition import EditionRefused, open_tree
    if not open_tree():
        raise EditionRefused('The connector authority services part is missing.')


def start(config, name='connector-authority'):
    """Bind the authority's sockets and start one thread for each; Django is set up.

    Returns the servers, their serving threads, and the stop of an extension's cleanup.
    """
    from workspaces.connector_grant_authority import (GrantCustodyAuthority, GrantLookup, RemoteDispatches,
                                                      authority_additions, dispatch_callbacks, proxy_callback)
    from workspaces.connector_host import ConnectorAuthority
    from workspaces.service_rpc import serve, split_endpoint

    dispatches = RemoteDispatches(config['admission'])
    # The secret store and the connector service both carry the custody group; the launcher
    # is root and gets a socket nobody else can open.
    # docs/editions.md (R3-W4): an extension gives the custody core of its own grant classes; the open core takes no
    # root diagnostic socket.
    extension = _extension()
    if extension is not None:
        custody = extension.custody_authority(config, dispatches)
    elif config.get('diagnostics') is not None:
        from workspaces.extensions import NotOffered
        raise NotOffered()
    else:
        custody = GrantCustodyAuthority(dispatches, config['custody_uid'],
                                        mcp_keys_only=config.get('mcp_keys_only') is True)
    cores = (
        (config['sockets']['custody'], custody, config['group']),
        (config['sockets']['connector'], ConnectorAuthority(*dispatch_callbacks(dispatches),
                                                            allowed_uid=config['connector_uid'],
                                                            proxy_authority=proxy_callback(dispatches),
                                                            **authority_additions(dispatches)),
         config['group']),
        (config['sockets']['lookup'],
         GrantLookup(allowed_uid=0, actions=None if extension is None else extension.lookup_actions(config)), None),
    )
    if config['sockets'].get('search-custody'):
        # ADR 0080: the secret store of the company web search key asks here.
        from workspaces.web_search_authority import SearchKeyAuthority
        cores += ((config['sockets']['search-custody'],
                   SearchKeyAuthority(dispatches, config['search_custody_uid']), config['group']),)
    if config['sockets'].get('sign-in-custody'):
        # ADR 0245, an internal change: the open edition's `site-login` store asks here, for sign-in factor seeds only.
        from workspaces.sign_in_seed_authority import SiteLoginCustodyAuthority
        from tenancy.sign_in_factor import factor_secret_authorized
        cores += ((config['sockets']['sign-in-custody'],
                   SiteLoginCustodyAuthority(config['sign_in_custody_uid'],
                                             authorized=factor_secret_authorized),
                   config['group']),)
    if extension is not None:
        cores += extension.cores(config, dispatches)
    elif set(config['sockets']) - OPEN_SOCKETS:
        from workspaces.extensions import NotOffered
        raise NotOffered()
    servers = [serve(path, core, group) for path, core, group in cores]
    threads = [threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .1}, daemon=True,
                                name=f'{name}:{split_endpoint(path)[1] or Path(path).name}')
               for server, (path, _, _) in zip(servers, cores, strict=True)]
    for thread in threads:
        thread.start()
    # An extension may run a cleanup of its own beside the sockets; this gives its stop.
    stop = (lambda: None) if extension is None else extension.cleanup(config, name)
    return servers, threads, stop


def run(config, uid, gid):
    from scripts.demo_service_identities import drop_to_registry
    drop_to_registry(config, uid, gid)
    os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
    from control_plane.database_profile import configure_service_database
    configure_service_database(config, 'connector-authority')
    select_environment(config)
    import django
    django.setup()
    servers, threads, stop_cleanup = start(config)
    try:
        for thread in threads:
            thread.join()
    finally:
        stop_cleanup()
        for server in servers:
            server.shutdown()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.uid, args.gid)
