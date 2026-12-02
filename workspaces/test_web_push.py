"""Web Push encryption and signing (ADR 0097), against RFC 8291 and RFC 8292."""
import json
import struct
from unittest import TestCase

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .firecracker import ProviderDenied
from .web_push import (b64url, encrypt, endpoint_checked, push_request, subscription_checked, unb64url,
                       vapid_headers, vapid_key, vapid_public)

# RFC 8291 Appendix A.
PLAINTEXT = b'When I grow up, I want to be a watermelon'
AUTH = 'BTBZMqHH6r4Tts7J_aSIgg'
UA_PUBLIC = 'BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4'
UA_PRIVATE = 'q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94'
AS_PRIVATE = 'yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw'
SALT = 'DGv6ra1nlYgDCS1FRnbzlw'
MESSAGE = ('DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8'
           'wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN')


def private_key(value):
    return ec.derive_private_key(int.from_bytes(unb64url(value), 'big'), ec.SECP256R1())


def decrypt(body, receiver, auth):
    """The user agent's side of RFC 8291, for round trips."""
    salt, rs, length = body[:16], *struct.unpack('!IB', body[16:21])
    sender_bytes = body[21:21 + length]
    receiver_bytes = receiver.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = receiver.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_bytes))
    hkdf = lambda salt, ikm, info, n: HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)
    ikm = hkdf(unb64url(auth), shared, b'WebPush: info\x00' + receiver_bytes + sender_bytes, 32)
    key = hkdf(salt, ikm, b'Content-Encoding: aes128gcm\x00', 16)
    nonce = hkdf(salt, ikm, b'Content-Encoding: nonce\x00', 12)
    plain = AESGCM(key).decrypt(nonce, body[21 + length:], None)
    assert rs == 4096 and plain.endswith(b'\x02')
    return plain[:-1]


class WebPushTests(TestCase):

    def test_each_message_uses_a_fresh_key_and_salt_and_decrypts_for_the_subscriber(self):
        receiver = ec.generate_private_key(ec.SECP256R1())
        public = b64url(receiver.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        auth = b64url(b'0123456789abcdef')
        first, second = encrypt(b'{"v":1}', public, auth), encrypt(b'{"v":1}', public, auth)
        self.assertNotEqual(first[:16], second[:16])
        self.assertEqual(decrypt(first, receiver, auth), b'{"v":1}')
        with self.assertRaises(ProviderDenied):
            encrypt(b'x' * 4000, public, auth)

    def test_vapid_token_is_signed_for_the_endpoint_origin(self):
        key = vapid_key()
        header = vapid_headers(key, 'https://fcm.googleapis.com/fcm/send/abc', 'mailto:ops@example.com', now=1000)
        token, public = header['Authorization'].removeprefix('vapid t=').split(', k=')
        self.assertEqual(public, vapid_public(key))
        head, claims, signature = token.split('.')
        self.assertEqual(json.loads(unb64url(claims)), {'aud': 'https://fcm.googleapis.com', 'exp': 1000 + 12 * 3600,
                                                        'sub': 'mailto:ops@example.com'})
        self.assertEqual(json.loads(unb64url(head)), {'typ': 'JWT', 'alg': 'ES256'})
        raw = unb64url(signature)
        key.public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], 'big'), int.from_bytes(raw[32:], 'big')),
                                f'{head}.{claims}'.encode(), ec.ECDSA(hashes.SHA256()))

    def test_only_known_push_services_and_valid_keys_are_accepted(self):
        for endpoint in ('https://fcm.googleapis.com/fcm/send/x', 'https://updates.push.services.mozilla.com/wpush/v2/x',
                         'https://web.push.apple.com/x', 'https://wns2-par02p.notify.windows.com/w/?token=x'):
            self.assertEqual(endpoint_checked(endpoint), endpoint)
        for endpoint in ('http://fcm.googleapis.com/x', 'https://fcm.googleapis.com.evil.example/x',
                         'https://evilfcm.googleapis.com.example/x', 'https://127.0.0.1/x', 'https://localhost/x',
                         'https://user@fcm.googleapis.com/x', 'https://fcm.googleapis.com:8443/x', 'https://metadata.google.internal/x',
                         'https://notfcm.googleapis.co/x', None, 'x' * 3000):
            with self.subTest(endpoint=endpoint), self.assertRaises(ProviderDenied):
                endpoint_checked(endpoint)
        receiver = ec.generate_private_key(ec.SECP256R1())
        good = {'endpoint': 'https://fcm.googleapis.com/fcm/send/x', 'keys': {
            'p256dh': b64url(receiver.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
            'auth': b64url(b'0123456789abcdef')}}
        self.assertEqual(subscription_checked(good), good)
        for bad in ({**good, 'expirationTime': None}, {**good, 'keys': {**good['keys'], 'auth': b64url(b'short')}},
                    {**good, 'keys': {**good['keys'], 'p256dh': b64url(b'\x04' + b'\x00' * 64)}},
                    {**good, 'keys': {'p256dh': good['keys']['p256dh']}}, {**good, 'endpoint': 'https://example.com/x'}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                subscription_checked(bad)
        url, headers, body = push_request(vapid_key(), good, {'v': 1, 'event': 'e', 'kind': 'turn-finished'},
                                          subject='mailto:ops@example.com')
        self.assertEqual(url, good['endpoint'])
        self.assertEqual(headers['Content-Encoding'], 'aes128gcm')
        self.assertEqual(headers['TTL'], '3600')
        self.assertEqual(json.loads(decrypt(body, receiver, good['keys']['auth'])), {'v': 1, 'event': 'e', 'kind': 'turn-finished'})
