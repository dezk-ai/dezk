"""Common model launch facts; protected readers and admission stay local."""
import os

from .alert_selection import actor
from .operator_records import canonical, digest
from .model_launch_pair_contract import LaunchRecordReader, ModelLaunchService
from .network_observation_selection import absolute_syntax

_BASE = frozenset({'schema', 'service', 'runtime_profile', 'binding', 'operator'})
_FIELDS = {
    'model-ledger': {1: _BASE | {'operator_profile', 'allocation_root'}},
    'host-model-gate': {1: _BASE | {'profile_sha256'}},
    'reviewer-execution': {1: _BASE | {'operator_profile', 'profile_sha256'}},
}


def read_model_launch_pair(state, service: ModelLaunchService, *, read_record: LaunchRecordReader, fields=None, check=None):
    """Read a fixed pair through the caller's original protected-file policy.

    No factory, profile, allocation, database probe or runtime admission occurs.
    The caller retains its refusal translation and service-specific checks.
    An extension's launcher names a service of its own with ``fields``, its closed pin fields by schema, and
    ``check``, its own check of the pin before the marker is read.
    """
    known = _FIELDS if fields is None else {} if service in _FIELDS else {service: fields}
    if (os.geteuid() != 0 or type(service) is not str or service not in known
            or type(known[service]) is not dict or not known[service]
            or any(type(schema) is not int or not _BASE <= names for schema, names in known[service].items())):
        raise ValueError('Root caller and a fixed model launch service required.')
    state = absolute_syntax(str(state))
    pin = state / 'pins' / (service + '-database.json')
    required = state / (service + '.postgresql-required.json')
    present = os.path.lexists(pin), os.path.lexists(required)
    if present == (False, False):
        return None
    if present != (True, True):
        raise ValueError('Complete model launch pair required.')
    value = read_record(pin)
    if (type(value) is not dict or type(value.get('schema')) is not int
            or value['schema'] not in known[service]
            or set(value) != known[service][value['schema']] or value['service'] != service):
        raise ValueError('Model launch pin shape differs.')
    actor(value['operator'])
    if check is not None:
        check(value)
    wanted = dict(schema=value['schema'], service=service, launch_sha256=digest(value))
    if canonical(read_record(required)) != canonical(wanted):
        raise ValueError('Model launch required marker differs.')
    return value
