"""Signed envelope and identifier helpers shared by the node authority path.

An internal change retired the durable per-consumer authority of the old ADR 0020 mode.
These are application guards. They do not implement an issuer, distributed
consensus, production key distribution, or rollback-resistant host storage.
"""

import base64
import json
import math
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .firecracker import ProviderDenied
from .identifiers import strict_loads

MAX_ENVELOPE = 65536
CLOCK_MARGIN = .5


def uuid_checked(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Invalid authority identifier.')


def digest_checked(value):
    if not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ValueError('Invalid session digest.')


def integer_checked(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError('Invalid authority revision.')


def identity_checked(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or any(not (c.isascii() and (c.isalnum() or c in '-_:')) for c in value):
        raise ValueError('Invalid consumer identity.')


def canonical_bytes(value, *, limit=MAX_ENVELOPE):
    """Canonical ASCII JSON, refused above `limit` bytes; `limit=None` is unbounded."""
    try:
        raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
                         allow_nan=False).encode('ascii')
        if limit is not None and len(raw) > limit:
            raise ValueError
        return raw
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProviderDenied('Invalid bounded authority encoding.') from exc


def sign_envelope(private_key, payload):
    """Sign only canonical JSON; the caller remains responsible for issuance."""
    if isinstance(private_key, bytes):
        private_key = Ed25519PrivateKey.from_private_bytes(private_key)
    raw = canonical_bytes(payload)
    return {'payload': json.loads(raw), 'signature': base64.b64encode(private_key.sign(raw)).decode('ascii')}


def decode_envelope(raw):
    """Reject duplicate JSON keys before constructing an authority dictionary."""
    try:
        if not isinstance(raw, (bytes, str)) or len(raw) > MAX_ENVELOPE:
            raise ValueError
        return strict_loads(raw)
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        raise ProviderDenied('Invalid authority envelope.') from exc


def verified_payload(public_key, envelope):
    try:
        if isinstance(envelope, (bytes, str)):
            envelope = decode_envelope(envelope)
        if not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
            raise ValueError
        if not isinstance(envelope['payload'], dict) or not isinstance(envelope['signature'], str):
            raise ValueError
        raw = canonical_bytes(envelope['payload'])
        if len(canonical_bytes(envelope)) > MAX_ENVELOPE:
            raise ValueError
        signature = base64.b64decode(envelope['signature'], validate=True)
        if len(signature) != 64:
            raise ValueError
        if isinstance(public_key, bytes):
            public_key = Ed25519PublicKey.from_public_bytes(public_key)
        public_key.verify(signature, raw)
        return json.loads(raw)
    except (InvalidSignature, ValueError, TypeError, KeyError) as exc:
        raise ProviderDenied('Untrusted authority envelope.') from exc


def clock_drifted(anchor, wall, monotonic, boottime, tolerance=.5):
    """Whether wall or boot time moved apart from monotonic time since `anchor`.

    Callers keep the original anchor rather than a rolling sample, so many small
    clock changes cannot accumulate into an undetected authority gain. A missing
    anchor has nothing to compare; a non-finite sample has drifted.
    """
    if not all(math.isfinite(value) for value in (wall, monotonic, boottime)):
        return True
    if not anchor:
        return False
    old_wall, old_mono, old_boot = anchor
    elapsed = monotonic - old_mono
    return abs((wall - old_wall) - elapsed) > tolerance or abs((boottime - old_boot) - elapsed) > tolerance
