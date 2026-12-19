"""Shared Ed25519 key loading, canonical JSON serialization, signing, and verification."""

import json

from cryptography.exceptions import InvalidSignature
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


def generate_private_key():
    """Return a newly generated Ed25519 private key."""
    return Ed25519PrivateKey.generate()


def private_key_from_raw(raw_key, *, error_cls=ValueError, error_msg='Invalid Ed25519 private key.'):
    """Construct an ``Ed25519PrivateKey`` from 32 raw bytes."""
    if type(raw_key) is not bytes or len(raw_key) != 32:
        raise error_cls(error_msg)
    try:
        return Ed25519PrivateKey.from_private_bytes(raw_key)
    except ValueError as exc:
        raise error_cls(error_msg) from exc


def sign_bytes(private_key, message):
    """Sign ``message`` with an ``Ed25519PrivateKey`` or 32 raw key bytes."""
    if isinstance(private_key, bytes):
        private_key = Ed25519PrivateKey.from_private_bytes(private_key)
    return private_key.sign(message)


def _coerce_public_key(public_key):
    if isinstance(public_key, Ed25519PublicKey):
        return public_key
    return Ed25519PublicKey.from_public_bytes(public_key)


def verify_bytes(public_key, signature, message, *, error_cls=InvalidSignature, error_msg=None):
    """Verify an Ed25519 ``signature`` over ``message``, raising ``error_cls`` on failure."""
    try:
        _coerce_public_key(public_key).verify(signature, message)
    except (InvalidSignature, ValueError, TypeError) as exc:
        if error_cls is InvalidSignature and error_msg is None:
            raise InvalidSignature from None
        raise error_cls(error_msg or 'Signature verification failed.') from exc
