"""Explicit root selection for the fixed hostname metadata domains.

Each edition selects its own hostname groups; the open edition selects only the state domain.

A profile or this selection record is not a database capture or live activation.
No function finds a current credential by following a historical SQLite path.
"""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import os

from workspaces.alert_selection import actor, sha
from workspaces.hostname_state import digest, group_parts
from workspaces.firecracker import ProviderDenied
from workspaces.network_observation_selection import absolute_syntax
from workspaces.runtime_postgresql_profile import read_root_record, service_profile_binding
from workspaces.boot_identity import same_binding

REFUSAL='Complete root-selected hostname component required.'


def order():
    """The hostname groups of this process's edition, in group order (``workspaces.hostname_state.group_parts``)."""
    return tuple(group_parts())


def selected_groups(selection):
    """The groups of a checked selection, in group order; selected_hostname_parent binds them to the edition."""
    return tuple(group for group in order() if group in selection['profiles'])


def checked_selection(value):
    if (type(value) is not dict or set(value)!={'schema','service','world_root','profiles','operator'}
            or type(value['schema']) is not int or value['schema']!=1 or value['service']!='hostname-state-component'
            or type(value['profiles']) is not dict
            or set(value['profiles']) not in ({'state'},set(order()))):
        raise ProviderDenied(REFUSAL)
    actor(value['operator'])
    absolute_syntax(value['world_root'])
    for profile in value['profiles'].values():
        if type(profile) is not dict or set(profile)!={'runtime_profile','profile_sha256','binding'}:
            raise ProviderDenied(REFUSAL)
        absolute_syntax(profile['runtime_profile']);sha(profile['profile_sha256'])
        if type(profile['binding']) is not dict:raise ProviderDenied(REFUSAL)
    return deepcopy(value)


class HostnameLauncher:
    def __init__(self,path):
        try:
            if os.geteuid()!=0:raise ValueError
            self.path=absolute_syntax(str(path))
            self.selection=checked_selection(read_root_record(self.path))
            self.digest=digest(self.selection)
        except (OSError,ValueError,TypeError,KeyError,ProviderDenied):
            raise ProviderDenied(REFUSAL) from None

    @contextmanager
    def serving(self):
        with self._selected() as parent:yield parent

    @contextmanager
    def _selected(self,*,enrollment_enabled=True,lease=None):
        """The parent of this selection; ``lease`` is the lease type of its groups (``HostnameLease`` when None)."""
        from workspaces.hostname_state import HostnameLease, selected_hostname_parent
        with ExitStack() as resources:
            try:
                if os.geteuid()!=0 or digest(checked_selection(read_root_record(self.path)))!=self.digest:
                    raise ValueError
                profiles={}
                for group in selected_groups(self.selection):
                    selected=self.selection['profiles'][group]
                    descriptor=os.open(selected['runtime_profile'],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
                    resources.callback(os.close,descriptor)
                    profiles[group]=dict(profile_fd=descriptor,profile_sha256=selected['profile_sha256'])
            except (OSError,ValueError,TypeError,KeyError,ProviderDenied):
                raise ProviderDenied(REFUSAL) from None
            with selected_hostname_parent(profiles,world_root=self.selection['world_root'],
                                          enrollment_enabled=enrollment_enabled,
                                          lease=HostnameLease if lease is None else lease) as parent:
                try:
                    for group in selected_groups(self.selection):
                        if not same_binding(service_profile_binding(parent.factories[group]),self.selection['profiles'][group]['binding']):
                            raise ValueError
                except (ValueError,TypeError,KeyError,ProviderDenied):
                    raise ProviderDenied(REFUSAL) from None
                yield parent


def configured_hostname_launcher(selection,*,world_root):
    """Explicit history or complete current selection; partial markers refuse."""
    root=absolute_syntax(str(world_root))
    marker=root/'hostname-state.postgresql-required.json'
    if selection is None:
        if os.path.lexists(marker):raise ProviderDenied(REFUSAL)
        return None
    present=os.path.lexists(selection),os.path.lexists(marker)
    if present==(False,False):return None
    if present!=(True,True):raise ProviderDenied(REFUSAL)
    launcher=HostnameLauncher(selection)
    try:
        required=read_root_record(marker)
        if (launcher.selection['world_root']!=str(root) or required!=dict(schema=1,service='hostname-state-component',selection_sha256=launcher.digest)):
            raise ValueError
    except (OSError,ValueError,TypeError,KeyError):
        raise ProviderDenied(REFUSAL) from None
    return launcher
