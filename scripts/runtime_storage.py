"""Closed trusted storage input for ADR 0211; no selector runs on import.

The profile paths are configuration, not database authority.
This module does not provision or migrate a store.
"""
from collections.abc import Mapping
from dataclasses import fields
from pathlib import Path

from scripts.storage_selection import StorageSelection


# No SQLite control plane. None lets the launcher select the state root's
# protected PostgreSQL, or else the state root's database on the host's PostgreSQL.
STORAGE_MODES = ('postgresql', 'pilot-postgresql')
STORAGE_PROFILE_FIELDS = ('control_plane_database_profile', 'alert_database_profile', 'observation_database_profile')
STORAGE_FIELDS = ('control_plane_db', *STORAGE_PROFILE_FIELDS)


def fixture_class():
    """The fixture steps class of a launch service (part ``fixture_steps``), or None in an open tree, which has no
    fixture. A tree with extensions without the part, or whose part gives no class with the members that the core
    reads (``MODES`` a mapping, ``STORAGE_MODES`` a tuple of str and a callable ``parsed``), refuses
    (``EditionRefused``). The class is a mixin in front of the open steps class, so it has
    no open base class to check. An application guard."""
    from collections.abc import Mapping
    from workspaces.edition import EditionRefused
    from workspaces.extensions import launch_class
    fixtures = launch_class('fixture_steps')
    if fixtures is not None and (
            not isinstance(getattr(fixtures, 'MODES', None), Mapping)
            or type(getattr(fixtures, 'STORAGE_MODES', None)) is not tuple
            or any(type(mode) is not str for mode in fixtures.STORAGE_MODES)
            or not callable(getattr(fixtures, 'parsed', None))):
        raise EditionRefused('The fixture_steps launch part is malformed.')
    return fixtures


def further_consumers():
    """The further consumers of the start, or None when the open start serves only its content consumer."""
    from workspaces.extensions import launch_class
    from workspaces.edition import EditionRefused
    further = launch_class('further_consumers', methods=('uid', 'readers', 'start'))
    if further is not None and (type(getattr(further, 'DOMAIN_ENTRY', None)) is not str or not further.DOMAIN_ENTRY):
        raise EditionRefused('The further_consumers launch part is malformed.')
    return further


def launch_watch(args):
    """The watch for this start, or None in an open tree. Constructing a watch does not attach a lock."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import launch_class
    methods = ('state_lock', 'attach', 'abort', 'stopping', 'stopped')
    watch = launch_class('launch_watch', methods=methods)
    if watch is None:
        return None
    try:
        instance = watch(args)
    except TypeError as exc:
        raise EditionRefused('The launch_watch launch part is malformed.') from exc
    if not isinstance(instance, watch) or any(not callable(getattr(instance, name, None)) for name in methods):
        raise EditionRefused('The launch_watch launch part is malformed.')
    return instance


def check_launch_classes(args):
    """Note: resolve the class of each class factory part of a start (the member preparation, the
    fixture steps, the further consumers and the launch watch). Check the watch for these options before a start
    takes a lock or creates a database. An open tree has none. An application guard."""
    from scripts.current_database_preparation import service_members
    service_members()
    storage_members()
    fixture_class()
    further_consumers()
    launch_watch(args)


def storage_modes():
    """:data:`STORAGE_MODES` and the storage modes of the fixture steps of a launch service (part ``fixture_steps``,
    docs/editions.md). An open tree has none; a tree with extensions without the part refuses
    (``EditionRefused``)."""
    fixtures = fixture_class()
    return STORAGE_MODES if fixtures is None else (*STORAGE_MODES, *fixtures.STORAGE_MODES)


def storage_members():
    """The storage members of a launch service (the launch part ``storage_members``), or None in an open tree.

    docs/editions.md: a launch service may add database members to the selection. Its part gives ``StorageSelection``
    (a subclass of :class:`StorageSelection` with a profile field for each member), ``MEMBERS`` (the member of the
    named serving profile for each field) and ``check(selection, state_root)``. The open edition has none; a tree
    with extensions without the part refuses (``EditionRefused``)."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import required_launch_part
    part = required_launch_part('storage_members')
    if part is None:
        return None
    try:
        members = part()
    except TypeError as exc:
        raise EditionRefused('The storage_members launch part is malformed.') from exc
    selection = getattr(members, 'StorageSelection', None)
    declared = getattr(members, 'MEMBERS', None)
    if (not isinstance(selection, type) or not issubclass(selection, StorageSelection) or selection is StorageSelection
            or not callable(getattr(members, 'check', None)) or not isinstance(declared, Mapping) or not declared
            or any(type(name) is not str or not name or type(field) is not str for name, field in declared.items())):
        raise EditionRefused('The storage_members launch part is malformed.')
    extra_fields = {field.name for field in fields(selection)} - set(STORAGE_FIELDS)
    if len(declared) != len(extra_fields) or set(declared.values()) != extra_fields:
        raise EditionRefused('The storage_members launch part is malformed.')
    return members


def selection_class():
    """The selection class of this launch: :class:`StorageSelection`, or the class of the storage members."""
    members = storage_members()
    return StorageSelection if members is None else members.StorageSelection


def storage_fields():
    """The names of the selection fields of this launch (:data:`STORAGE_FIELDS` and the fields of the members)."""
    return tuple(item.name for item in fields(selection_class()))


def storage_profile_fields():
    """The profile fields of this launch: every selection field but ``control_plane_db``."""
    return tuple(name for name in storage_fields() if name != 'control_plane_db')


def requested_storage(values):
    """The requested selection of this launch from the launcher attributes ``values`` (a mapping)."""
    return selection_class()(**{name: values[name] for name in storage_fields()})


def member_arguments():
    """The launcher attribute of each storage member, by member name; empty in the open edition."""
    members = storage_members()
    return {} if members is None else dict(members.MEMBERS)


def check_storage(selection: StorageSelection, *, state_root: Path, durable_backup: bool,
                  alerts: bool, hostname_egress_mode: str | None) -> StorageSelection:
    """Resolve existing protected launch selections before the fixture lock.

    Service selectors retain authority and their original failure behavior.
    This application guard neither starts a service nor changes a selection.
    """
    from dataclasses import replace
    from control_plane.database_launch import require_no_database_maintenance
    from workspaces.firecracker import ProviderDenied

    require_no_database_maintenance(state_root)
    checked = selection
    if durable_backup:
        from control_plane.database_launch import check_control_plane_launch
        profile = check_control_plane_launch(state_root, selection.control_plane_database_profile)
        if profile is not None:
            if selection.control_plane_db not in (None, 'pilot-postgresql'):
                raise ProviderDenied('The protected control-plane selection conflicts with the launch mode.')
            checked = replace(checked, control_plane_db='pilot-postgresql', control_plane_database_profile=profile)
        elif selection.control_plane_db == 'pilot-postgresql':
            raise ProviderDenied('The configured PostgreSQL requires its protected launch selection.')
    from workspaces.alert_selection import check_alert_launch
    profile = check_alert_launch(state_root, selection.alert_database_profile)
    if profile is not None and not alerts:
        raise ProviderDenied('Selected alert storage requires the alert service.')
    if profile is None and alerts:
        # ADR 0198: member notifications have no SQLite file to fall back to.
        raise ProviderDenied('Member notifications need their PostgreSQL profile; the alert service does not start without it.')
    checked = replace(checked, alert_database_profile=profile)
    # docs/editions.md: the storage members of a launch service check their profiles here. The open edition has none,
    # and it leaves the state of an earlier release that had one in place, unread.
    members = storage_members()
    if members is not None:
        from workspaces.edition import EditionRefused
        result = members.check(checked, state_root)
        if (not isinstance(result, members.StorageSelection)
                or any(getattr(result, name) != getattr(checked, name) for name in STORAGE_FIELDS)
                or any(getattr(checked, name) is not None and getattr(result, name) != getattr(checked, name)
                       for name in members.MEMBERS.values())
                or any(value is not None and not isinstance(value, Path)
                       for value in (getattr(result, name) for name in members.MEMBERS.values()))):
            raise EditionRefused('The storage_members launch part returned a malformed selection.')
        checked = result
    from workspaces.network_observation_launch import check_observation_launch
    profile = check_observation_launch(state_root, selection.observation_database_profile)
    if profile is not None and hostname_egress_mode is None:
        raise ProviderDenied('Observation PostgreSQL requires the hostname egress world.')
    if profile is None and hostname_egress_mode is not None:
        # Network observations have no SQLite file to fall back to.
        raise ProviderDenied('The hostname egress world needs its observation PostgreSQL profile.')
    return replace(checked, observation_database_profile=profile)
