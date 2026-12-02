"""Private single-host supervisor placement record; no guest or model authority.

A node desktop boot records its supervisor placement here.
An internal issue removed the prepared supervisor helpers, their mode file and their policy broker;
An internal issue had already left them without a caller in a supported profile.
"""
from uuid import uuid4

from .desktop_authority import decode_envelope
from .firecracker import durable_json


def read(path):
    from .desktop_provider import private_regular
    raw = private_regular(path)
    return None if raw is None else decode_envelope(raw)


def placement_path(backend, owner):
    return backend.root / ('supervisor-placement-' + owner['workspace'] + '.json')


def record_placement(backend, state, config):
    value = {'owner': state['owner'], 'generation': state['generation'], 'topology_revision': str(uuid4()),
             'consumer_id': config['consumer_id'], 'incarnation': config['incarnation']}
    durable_json(placement_path(backend, state['owner']), value)
    return value
