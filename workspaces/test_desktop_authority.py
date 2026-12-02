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
