#!/usr/bin/env python3
"""Connector-endpoint registry for the chat service (ADR 0075).

One process running as the control plane's own uid answers one question over
one socket: where a tenant's connector reaches its provider, as registered
from the Company drawer's Connectors tab, or none, and (ADR 0077) which
policy teams a subject belongs to now. The connector service asks before
each call, so a registration saved on the page applies to the next call, a
disabled one refuses it, and a team-assigned one refuses outsiders. The
answer names an origin, a trust store choice, pinned addresses, operations,
team ids and flags only; never a secret or a path.
ADR 0120: the registry also takes one workflow write, a bot's egress access
request, which is an application guard and never changes a policy.
The socket admits the connector service and the launcher by kernel peer
credentials.
"""
import argparse
import json
import os
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def core(config):
    """The registry core over the control plane's records; Django is set up."""
    from workspaces.connector_endpoint_registry import (ConnectorEndpointRegistry, django_catalog_skill,
                                                        django_company_plugins,
                                                        django_company_skills, django_computer_size,
                                                        django_connector_catalog, django_current_connector_endpoint,
                                                        django_egress_requests,
                                                        django_inbound_apps, django_shared_files,
                                                        django_team_memberships, django_web_search, django_web_search_test)
    skills, skill = django_company_skills()
    plugins, plugin = django_company_plugins()
    egress_propose, egress_list = django_egress_requests()
    app_propose, app_list, app_run = django_inbound_apps()
    return ConnectorEndpointRegistry(django_current_connector_endpoint(), allowed_uids=config['caller_uids'],
                                     memberships=django_team_memberships(), catalog=django_connector_catalog(),
                                     company_skills=skills, company_skill=skill,
                                     catalog_skill=django_catalog_skill(),
                                     company_plugins=plugins, company_plugin=plugin,
                                     egress_propose=egress_propose, egress_list=egress_list,
                                     app_propose=app_propose, app_list=app_list, app_run=app_run,
                                     computer_size=django_computer_size(),
                                     web_search=django_web_search(), web_search_test=django_web_search_test(),
                                     shares=django_shared_files())


def run(config, uid, gid):
    from scripts.demo_service_identities import drop_to_registry
    drop_to_registry(config, uid, gid)
    os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
    from control_plane.database_profile import configure_service_database
    configure_service_database(config, 'connector-registry')
    import django
    django.setup()
    from workspaces.service_rpc import serve
    with serve(config['socket'], core(config), config['group']) as server:
        server.serve_forever(poll_interval=0.1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--uid', type=int, required=True)
    parser.add_argument('--gid', type=int, required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()), args.uid, args.gid)
