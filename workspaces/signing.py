"""Shared Ed25519 canonical JSON serialization, signing, and verification."""

import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def canonical_json(payload, *, ensure_ascii=False, limit=None):
    """Return compact sorted JSON bytes, rejecting non-finite numbers and oversized payloads."""
    encoding = 'ascii' if ensure_ascii else 'utf-8'
    raw = json.dumps(
        payload,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=ensure_ascii,
        allow_nan=False,
    ).encode(encoding)
    if limit is not None and len(raw) > limit:
        raise ValueError('Canonical JSON exceeds size limit.')
    return raw


def sign_bytes(private_key, message):
    """Sign ``message`` with an ``Ed25519PrivateKey`` or 32 raw key bytes."""
    if isinstance(private_key, bytes):
        private_key = Ed25519PrivateKey.from_private_bytes(private_key)
    return private_key.sign(message)


def verify_bytes(public_key, signature, message):
    """Verify an Ed25519 ``signature`` over ``message`` with an ``Ed25519PublicKey`` or 32 raw bytes."""
    if isinstance(public_key, bytes):
        public_key = Ed25519PublicKey.from_public_bytes(public_key)
    public_key.verify(signature, message)
