"""Deliver existing per-provider profiles through checked spawn descriptors."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re

from workspaces.connector_database_delivery import ConnectorDatabaseInput
from workspaces.connector_call_database import (ConnectorCallConnectionFactory,connector_member,
    require_distinct_connector_profiles)
from workspaces.firecracker import ProviderDenied
from workspaces.runtime_postgresql_profile import checked_spawn_profile

REFUSAL = 'Exact current connector database delivery required.'
# The connector services of every edition, by provider id, with the root selection marker of each.
SELECTION_MARKERS = {'mcp': '.mcp.postgresql-required', 'web-search': 'web-search.postgresql-required.json'}


def selection_markers():
    """{provider: root selection marker} of the connector services that this tree's edition delivers: the services
    of every edition and those that a launch service adds (part ``delivery_providers``). The tree, not the
    environment, selects the edition, so a tree without the part delivers only the services above."""
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import launch_part
    further = None if open_tree() else launch_part('delivery_providers', {'DEZK_EDITION': COMMERCIAL})
    return {**SELECTION_MARKERS, **({} if further is None else further())}


class ConnectorProfileDelivery:
    def __init__(self, value, *, owner):
        try:
            owner = Path(owner)
            if (os.geteuid() != 0 or type(value) is not ConnectorDatabaseInput
                    or not owner.is_absolute() or owner.resolve() != owner
                    or value.owner != str(owner) or type(value.providers) is not dict
                    or not value.providers or set(value.providers) - set(selection_markers())):
                raise ValueError
            profiles = {}
            identities, stores, credentials, instances, budgets = set(), set(), set(), set(), set()
            for provider, entry in value.providers.items():
                if (type(entry) is not dict or set(entry) != {'profile', 'profile_sha256', 'binding'}
                        or type(entry['profile']) is not str or not 1 <= len(entry['profile']) <= 4096
                        or type(entry['profile_sha256']) is not str
                        or re.fullmatch('[a-f0-9]{64}', entry['profile_sha256']) is None
                        or type(entry['binding']) is not dict):
                    raise ValueError
                path = Path(entry['profile'])
                if not path.is_absolute() or path.resolve(strict=True) != path or path.is_relative_to(owner):
                    raise ValueError
                from copy import deepcopy
                binding = deepcopy(entry['binding'])
                for seen, key in ((identities, binding['database_identity']), (stores, binding['store']),
                        (credentials, (binding['host'], binding['port'], binding['user'])),
                        (instances, connector_member(provider)),
                        (budgets, binding['budget_directory'])):
                    if key in seen:
                        raise ValueError
                    seen.add(key)
                profiles[provider] = dict(profile=str(path), profile_sha256=entry['profile_sha256'], binding=binding)
            self.owner, self.profiles = owner, profiles
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ProviderDenied(REFUSAL) from None

    @contextmanager
    def turn(self, providers, *, service_uid):
        if (os.geteuid() != 0 or type(providers) is not dict or set(providers) != set(self.profiles)
                or type(service_uid) is not int or not 0 < service_uid < 2**32 - 1):
            raise ProviderDenied(REFUSAL)
        from workspaces.connector_host import provider_table
        from workspaces.web_search_cap_selection import provider_state_paths
        providers = provider_table(providers)
        for config in providers.values():
            if any(path is not None and not Path(path).is_relative_to(self.owner)
                   for path in provider_state_paths(config).values()):
                raise ProviderDenied(REFUSAL)
        with ExitStack() as resources:
            result = {}
            checked_profiles=[]
            for provider in sorted(self.profiles):
                entry = self.profiles[provider]
                member=connector_member(provider)
                def check_profile(profile,member=member):
                    checked_profiles.append((member,profile))
                    require_distinct_connector_profiles(checked_profiles)
                    return True
                result[provider] = resources.enter_context(checked_spawn_profile(
                    entry['profile'], entry['profile_sha256'], entry['binding'],
                    lambda fd,member=member: ConnectorCallConnectionFactory(fd, expected_uid=service_uid,member=member),
                    REFUSAL,profile_check=check_profile))
            yield result


def configured_connector_delivery(value, *, owner, require_current=False):
    if type(require_current) is not bool:
        raise ProviderDenied(REFUSAL)
    if value is None:
        if require_current:
            raise ProviderDenied(REFUSAL)
        return None
    return ConnectorProfileDelivery(value, owner=owner)


def own_connector_state(state, uid):
    """Keep root selection pins intact across the existing service handoff.

    Wrongly owned markers stay wrong and fail their normal checked open.
    No supported path reclaims a service-written marker as root authority.
    """
    reserved = frozenset(selection_markers().values())
    os.chown(state, uid, uid)
    for child in state.rglob('*'):
        if child.name not in reserved and not child.is_symlink():
            os.chown(child, uid, uid)
