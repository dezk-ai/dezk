"""Behavioral checks for the shared signed envelope helpers."""
import copy
import unittest
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .desktop_authority import decode_envelope, sign_envelope, verified_payload
from .firecracker import ProviderDenied


class DesktopAuthorityTests(unittest.TestCase):
    def test_signature_and_strict_decoding_fail_closed(self):
        key = Ed25519PrivateKey.generate()
        payload = {'kind': 'snapshot', 'schema': 1, 'tenant': str(uuid4()), 'issued_at': 1000.0}
        valid = sign_envelope(key, payload)
        self.assertEqual(verified_payload(key.public_key(), valid), payload)
        tampered = copy.deepcopy(valid)
        tampered['payload']['tenant'] = str(uuid4())
        for envelope, public_key in ((tampered, key.public_key()), (valid, Ed25519PrivateKey.generate().public_key()),
                                     ({**valid, 'extra': True}, key.public_key())):
            with self.subTest(envelope=envelope), self.assertRaises(ProviderDenied):
                verified_payload(public_key, envelope)
        with self.assertRaises(ProviderDenied):
            decode_envelope('{"payload":{},"payload":{},"signature":"x"}')

        from cryptography.exceptions import InvalidSignature
        from .signing import canonical_json, generate_private_key, private_key_from_raw, sign_bytes, verify_bytes

        self.assertEqual(canonical_json({'b': 'é', 'a': 1}), '{"a":1,"b":"é"}'.encode('utf-8'))
        self.assertEqual(canonical_json({'b': 'é', 'a': 1}, ensure_ascii=True), b'{"a":1,"b":"\\u00e9"}')
        with self.assertRaises(ValueError):
            canonical_json({'k': 'v'}, limit=4)
        raw_priv = key.private_bytes_raw()
        raw_pub = key.public_key().public_bytes_raw()
        sig = sign_bytes(raw_priv, b'msg')
        verify_bytes(raw_pub, sig, b'msg')
        verify_bytes(key.public_key(), sig, b'msg')
        with self.assertRaises(InvalidSignature):
            verify_bytes(raw_pub, sig, b'other')
        with self.assertRaises(ProviderDenied):
            verify_bytes(raw_pub, sig, b'other', error_cls=ProviderDenied, error_msg='bad signature')
        generated = generate_private_key()
        self.assertEqual(private_key_from_raw(generated.private_bytes_raw()).private_bytes_raw(), generated.private_bytes_raw())
        with self.assertRaises(ValueError):
            private_key_from_raw(b'short')
        with self.assertRaises(ProviderDenied):
            private_key_from_raw(b'short', error_cls=ProviderDenied, error_msg='invalid raw key')
