"""Web Push message encryption and signing for the notifier (ADR 0097).

RFC 8291 encrypts a payload for one subscription with ``aes128gcm`` (RFC 8188),
and RFC 8292 signs the push request with a VAPID key. Only the ``cryptography``
package is used. This module sends nothing; the notifier owns delivery.

The endpoint allowlist is an application guard on the notifier's egress: a
subscription names a URL, and only known push services are accepted.
"""
import base64
import json
import os
import struct
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .errors import ProviderDenied

# Known push services and their subdomains (ADR 0097).
PUSH_SERVICES = ('fcm.googleapis.com', 'push.services.mozilla.com', 'push.apple.com', 'notify.windows.com')
RECORD_SIZE = 4096
MAX_PAYLOAD = 3052  # One record, well under the 4096-byte limit push services accept.
VAPID_LIFETIME = 12 * 3600


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def unb64url(text: str) -> bytes:
    if not isinstance(text, str) or len(text) > 1024:
        raise ValueError('Invalid base64url value.')
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def endpoint_checked(endpoint):
    """An https endpoint on a known push service, or ProviderDenied."""
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        raise ProviderDenied('Push endpoint refused.')
    parts = urlsplit(endpoint)
    host = (parts.hostname or '').lower()
    if (parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443)
            or not any(host == name or host.endswith('.' + name) for name in PUSH_SERVICES)):
        raise ProviderDenied('Push endpoint refused.')
    return endpoint


def subscription_checked(value):
    """A closed browser subscription: an allowlisted endpoint and valid keys."""
    if (type(value) is not dict or set(value) != {'endpoint', 'keys'} or type(value['keys']) is not dict
            or set(value['keys']) != {'p256dh', 'auth'}):
        raise ProviderDenied('Push subscription refused.')
    endpoint = endpoint_checked(value['endpoint'])
    try:
        public = unb64url(value['keys']['p256dh'])
        secret = unb64url(value['keys']['auth'])
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
    except (ValueError, TypeError):
        raise ProviderDenied('Push subscription refused.') from None
    if len(public) != 65 or len(secret) != 16:
        raise ProviderDenied('Push subscription refused.')
    return {'endpoint': endpoint, 'keys': {'p256dh': value['keys']['p256dh'], 'auth': value['keys']['auth']}}


def _hkdf(salt, ikm, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(payload: bytes, p256dh: str, auth: str, *, sender_key=None, salt=None) -> bytes:
    """RFC 8291 ``aes128gcm`` body for one subscription.

    ``sender_key`` and ``salt`` exist for the RFC's test vector; production
    calls leave them out so every message uses a fresh key and salt.
    """
    if not isinstance(payload, bytes) or len(payload) > MAX_PAYLOAD:
        raise ProviderDenied('Push payload too large.')
    receiver_bytes = unb64url(p256dh)
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver_bytes)
    secret = unb64url(auth)
    sender = sender_key or ec.generate_private_key(ec.SECP256R1())
    sender_bytes = sender.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    salt = salt or os.urandom(16)
    shared = sender.exchange(ec.ECDH(), receiver)
    ikm = _hkdf(secret, shared, b'WebPush: info\x00' + receiver_bytes + sender_bytes, 32)
    key = _hkdf(salt, ikm, b'Content-Encoding: aes128gcm\x00', 16)
    nonce = _hkdf(salt, ikm, b'Content-Encoding: nonce\x00', 12)
    # One record: the payload, the last-record delimiter 0x02, no padding.
    ciphertext = AESGCM(key).encrypt(nonce, payload + b'\x02', None)
    header = salt + struct.pack('!IB', RECORD_SIZE, len(sender_bytes)) + sender_bytes
    return header + ciphertext


def vapid_key():
    return ec.generate_private_key(ec.SECP256R1())


def vapid_public(key) -> str:
    """The application server key a browser subscribes with."""
    return b64url(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


def vapid_headers(key, endpoint: str, subject: str, *, now=None) -> dict:
    """RFC 8292 ``Authorization`` for one request to the endpoint's origin."""
    parts = urlsplit(endpoint_checked(endpoint))
    claims = {'aud': f'{parts.scheme}://{parts.hostname}', 'exp': int((now or time.time()) + VAPID_LIFETIME),
              'sub': subject}
    signing = b64url(json.dumps({'typ': 'JWT', 'alg': 'ES256'}, separators=(',', ':')).encode()) + '.' + \
        b64url(json.dumps(claims, separators=(',', ':')).encode())
    r, s = decode_dss_signature(key.sign(signing.encode('ascii'), ec.ECDSA(hashes.SHA256())))
    token = signing + '.' + b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))
    return {'Authorization': f'vapid t={token}, k={vapid_public(key)}'}


def push_request(key, subscription, payload: dict, *, subject: str, ttl=3600, urgency='normal'):
    """The URL, headers and body of one push; the caller sends it. A push service holds a ``normal`` push for a
    sleeping phone; ``high`` wakes it (RFC 8030 section 5.3)."""
    checked = subscription_checked(subscription)
    body = encrypt(json.dumps(payload, separators=(',', ':')).encode(), checked['keys']['p256dh'], checked['keys']['auth'])
    headers = {**vapid_headers(key, checked['endpoint'], subject), 'Content-Encoding': 'aes128gcm',
               'Content-Type': 'application/octet-stream', 'TTL': str(int(ttl)), 'Urgency': urgency}
    return checked['endpoint'], headers, body
