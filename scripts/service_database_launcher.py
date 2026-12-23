"""Shared root-owned service PostgreSQL pin and marker verification."""
import os
from pathlib import Path

from workspaces.alert_selection import actor, sha
from workspaces.errors import ProviderDenied
from workspaces.network_observation_selection import absolute_syntax
from workspaces.operator_records import canonical, digest
from workspaces.runtime_postgresql_profile import read_root_record


def read_launch_selection(
    state,
    *,
    refusal,
    service,
    pin_name=None,
    pin_path=None,
    marker_name=None,
    marker_path=None,
    missing_error=None,
    allow_missing=False,
    check_root_first=True,
    require_binding=True,
    require_runtime_profile=True,
    service_uid=None,
    require_pin_uid=False,
    extra_fields=(),
    extra_marker=None,
    pin_check=None,
    normalize_state=True,
    read_record=read_root_record,
    geteuid=None,
):
    """Validate and return a service's root launch pin and required PostgreSQL marker."""
    try:
        caller_euid = os.geteuid if geteuid is None else geteuid
        if check_root_first and caller_euid() != 0:
            raise ValueError
        state_path = absolute_syntax(str(state)) if normalize_state else Path(state)
        pin = pin_path if pin_path is not None else state_path / 'pins' / f'{pin_name or service}-database.json'
        required = (marker_path if marker_path is not None
                    else state_path / f'{marker_name or service}.postgresql-required.json')
        present = (os.path.lexists(pin), os.path.lexists(required))
        if present == (False, False):
            if missing_error is not None:
                raise ProviderDenied(missing_error)
            if allow_missing:
                return None
            raise ValueError
        if not check_root_first and caller_euid() != 0:
            raise ValueError
        if present != (True, True):
            raise ValueError
        value = read_record(pin)
        marker = read_record(required)
        fields = {'schema', 'service', 'runtime_profile', 'profile_sha256', 'binding', 'operator', *extra_fields}
        if require_pin_uid:
            fields.add('service_uid')
        if (type(value) is not dict or set(value) != fields or type(value['schema']) is not int
                or value['schema'] != 1 or value['service'] != service
                or (require_pin_uid and (type(value['service_uid']) is not int
                                         or value['service_uid'] != service_uid))
                or (require_binding and type(value['binding']) is not dict)):
            raise ValueError
        actor(value['operator'])
        sha(value['profile_sha256'])
        if require_runtime_profile:
            absolute_syntax(value['runtime_profile'])
        if pin_check is not None:
            pin_check(value)
        expected_marker = {'schema': 1, 'service': service, **(extra_marker or {}), 'launch_sha256': digest(value)}
        if type(marker) is not dict or canonical(marker) != canonical(expected_marker):
            raise ValueError
        return value
    except ProviderDenied as error:
        if missing_error is not None and error.args == (missing_error,):
            raise
        raise ProviderDenied(refusal) from None
    except (OSError, ValueError, TypeError, KeyError):
        raise ProviderDenied(refusal) from None
