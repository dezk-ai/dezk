"""The members of the named current serving profile, compiled from the serving options of a start.

The protected manifest supplies only checked metadata. No public CLI, live activation or bootstrap authority is
added. This module does not replay the service identities of an earlier run.
"""
from workspaces.firecracker import ProviderDenied
from workspaces.edition import EditionRefused, launch_edition_of

# These are logical service instances, not tables or tenant-supplied names. The members of an edition that only it
# prepares come from its launch part ``baseline_members`` (docs/editions.md).
_FIXED_COMPONENTS = {
    'model-ledger': ('model-ledger', 'model-ledger-database.json'),
    'host-model-gate': ('host-model-gate', 'host-model-gate-database.json'),
    'reviewer-execution': ('reviewer-execution', 'reviewer-execution-database.json'),
    'node-process': ('node-process', 'node-process-database.json'),
    'content-service': ('content-service', 'content-service-database.json'),
}
_DIRECT_COMPONENTS = {
    'control-plane': ('control-plane', 'control_plane_database_profile'),
    'controller-admission': ('controller-admission', 'controller_database_profile'),
}
_REFUSAL = 'Complete named current serving profile required.'


def _named_options(args):
    from collections.abc import Mapping
    from pathlib import Path
    try:
        flags = {name: getattr(args, name) for name in (
            'model', 'web', 'node_authority', 'alerts', 'browser_tools', 'web_search')}
        # docs/editions.md: a launch service gives the serving options of its own features and checks their rule;
        # each one is an explicit selection, as before. A selection that this profile does not serve refuses there
        # (ValueError). Without the service a start has no such options.
        from workspaces.extensions import required_launch_part
        serving = required_launch_part('serving_options')
        if serving is not None:
            fields = getattr(serving, 'fields', None)
            if (type(fields) is not frozenset or not fields or any(type(name) is not str or not name for name in fields)
                    or not fields.isdisjoint(flags) or 'hostname' in fields):
                raise EditionRefused('The serving_options launch part declares invalid fields.')
            added = serving(args)
            if (not isinstance(added, Mapping) or added.keys() != fields
                    or any(type(name) is not str or type(value) is not bool for name, value in added.items())):
                raise EditionRefused('The serving_options launch part returned invalid flags.')
            flags.update(added)
        if (any(type(value) is not bool for value in flags.values())
                or not all(flags[name] for name in ('model', 'web', 'node_authority'))
                or args.control_plane_db != 'pilot-postgresql'
                or not isinstance(args.state_root, Path) or not isinstance(args.root, Path)
                or not args.state_root.is_absolute() or not args.root.is_absolute()
                or args.state_root.resolve() != args.state_root or args.root.resolve() != args.root
                or args.root.is_relative_to(args.state_root) or args.state_root.is_relative_to(args.root)):
            raise ValueError
        hostname = args.hostname_egress_mode
        if ((hostname is not None and (type(hostname) is not str or not hostname))
                or (hostname is None and getattr(args, 'observation_database_profile', None) is not None)
                or (not flags['alerts'] and getattr(args, 'alert_database_profile', None) is not None)):
            raise ValueError
        flags.update(hostname=hostname is not None)
        return flags
    except EditionRefused:
        raise
    except (AttributeError, OSError, TypeError, ValueError):
        raise ProviderDenied(_REFUSAL) from None


def _open_members(args, options):
    """{member: (service, pin file)} of the open members that the serving options select, in a fixed order."""
    entries = dict(_FIXED_COMPONENTS)
    for name, (service, _) in _DIRECT_COMPONENTS.items():
        entries[name] = service, name + ('-baseline.json' if name == 'control-plane' else '-launch.json')
    entries['connector-mcp'] = 'connector-call-log', 'connector-mcp-launch.json'
    if options['web_search']:
        entries['connector-web-search'] = 'connector-call-log', 'connector-web-search-launch.json'
    if options['alerts']:
        entries['alert-notifier'] = 'alert-notifier', 'alert-database.json'
    if options['browser_tools']:
        entries['browser-execution'] = 'browser-execution', 'browser-execution-database.json'
    if options['hostname']:
        entries['hostname-component'] = 'hostname-state-component', 'hostname-state-component.json'
        entries['network-observation'] = 'network-observation', 'network-observation-launch.json'
    return entries


def named_component_requirements(args):
    """Compile the actual supported serving options before reading a manifest. docs/editions.md: the member table of
    a launch service (the launch part ``baseline_members``) replaces the open table; without the service a start has
    only the open members."""
    from workspaces.current_database_baseline import BaselineComponentRequirement
    from workspaces.extensions import required_launch_part
    options = _named_options(args)
    members = required_launch_part('baseline_members')
    # docs/editions.md decisions 1, 4 and 4a: an open-edition world has only the open members, also where a launch service
    # gives its own table. Its connectors keep their call log; secrets use the secret store.
    open_world = members is None or launch_edition_of(args) == 'open'
    entries = (_open_members if open_world else members())(args, options)
    return {name: BaselineComponentRequirement(service, str(args.state_root / 'pins' / path))
            for name, (service, path) in entries.items()}
