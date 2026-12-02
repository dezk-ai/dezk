"""ADR 0247: the closed shapes of the one skills hub.

The hub is static files, so an install holds no credential to read them. The index is one
signed envelope that names a key, and each entry holds the digest of its bundle, so the
signature covers each bundle too. The signature is an application guard: it shows that a
holder of the key published the index, not that a skill is safe.
"""
import base64
import binascii
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .firecracker import ProviderDenied
from .skill_store import MAX_BUNDLE_BYTES, NAME, TEXT_FIELDS, bundle_digest
from .skill_store import checked_bundle as stored_bundle

SCHEMA = 1
# Raise this when a skill can depend on new code. An install hides a skill above its level.
HUB_COMPATIBILITY = 1
# The public hub location. Empty keeps the hub off. Each edition reads this one hub (owner, 2026-11-28), and the
# open edition takes only a skill that names the open edition (tenancy.skill_hub_pull).
HUB_ORIGIN = 'https://dezk.ai'
# Key identifier to base64 Ed25519 public key. Empty keeps the hub off (fail closed).
HUB_KEYS = {'hub1': 'XILiAkiWXe84AnHbXABl7QqHrsws+2OwuQjCvKX4I6o='}
MAX_INDEX_BYTES = 1024 * 1024
MAX_BUNDLE_FILE = 2 * MAX_BUNDLE_BYTES + 4096
MAX_DESCRIPTION = 1024
_ENVELOPE = {'key', 'payload', 'signature'}
_ENTRY = {'name', 'description', 'revision', 'digest', 'compatibility'}
_BUNDLE = _ENTRY | {'scan_verdict', 'files'}


class HubRefused(ValueError):
    """The hub file failed a check. Nothing from it is used."""


def _b64(value):
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, TypeError, ValueError):
        raise HubRefused('Bad encoding.') from None


def opened(data, keys, limit):
    """The payload of the index file, or HubRefused."""
    if type(data) is not bytes or len(data) > limit:
        raise HubRefused('Oversized file.')
    try:
        value = json.loads(data)
    except ValueError:
        raise HubRefused('Bad file.') from None
    if type(value) is not dict or set(value) != _ENVELOPE or value['key'] not in keys:
        raise HubRefused('Unknown key.')
    payload = _b64(value['payload'])
    try:
        Ed25519PublicKey.from_public_bytes(_b64(keys[value['key']])).verify(_b64(value['signature']), payload)
        return json.loads(payload)
    except (InvalidSignature, ValueError):
        raise HubRefused('Bad signature.') from None


def _entry(value, fields):
    if (type(value) is not dict or set(value) != fields or type(value['name']) is not str
            or not NAME.fullmatch(value['name']) or type(value['description']) is not str
            or len(value['description']) > MAX_DESCRIPTION or type(value['revision']) is not int
            or value['revision'] < 1 or type(value['compatibility']) is not int or value['compatibility'] < 1
            or type(value['digest']) is not str or len(value['digest']) != 64):
        raise HubRefused('Bad entry.')
    return value


def index_entries(payload, compatibility=HUB_COMPATIBILITY):
    """The entries that this release can use, one for each name."""
    if type(payload) is not dict or set(payload) != {'schema', 'skills'} or payload['schema'] != SCHEMA \
            or type(payload['skills']) is not list:
        raise HubRefused('Bad index.')
    entries = [_entry(item, _ENTRY) for item in payload['skills']]
    if len({item['name'] for item in entries}) != len(entries):
        raise HubRefused('Bad index.')
    return [item for item in entries if item['compatibility'] <= compatibility]


def hub_bundle(payload, entry):
    """One bundle that matches its index entry, with safe verdict and digest."""
    value = _entry(payload, _BUNDLE)
    if any(value[key] != entry[key] for key in _ENTRY) or value['scan_verdict'] != 'safe':
        raise HubRefused('Bundle does not match the index.')
    try:
        stored_bundle({'name': value['name'], **{field: 'platform' for field in TEXT_FIELDS}, 'files': value['files']})
    except ProviderDenied:
        raise HubRefused('Bad files.') from None
    if bundle_digest(value['files']) != value['digest']:
        raise HubRefused('Digest does not match.')
    return value


def bundle_key(entry):
    return f"skills/{entry['name']}/{entry['revision']}.json"
