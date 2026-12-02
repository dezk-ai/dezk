"""Fixture DNS wire behavior; not kernel egress qualification."""
import socket
import struct
from unittest import TestCase

from scripts.browser_fixture_site import dns_response


class BrowserFixtureDNSTests(TestCase):
    @staticmethod
    def query(name, kind=1):
        labels = b''.join(bytes([len(label)]) + label.encode('ascii')
                          for label in name.split('.')) + b'\0'
        return struct.pack('!6H', 1234, 0x100, 1, 0, 0, 0) + labels + struct.pack('!HH', kind, 1)

    def test_case_varied_fixture_names_resolve_and_preserve_question_bytes(self):
        for name, address in (('allowed.test', '10.77.0.10'),
                              ('AlLoWeD.TeSt', '10.77.0.10'),
                              ('DENIED.TEST', '10.77.0.11')):
            with self.subTest(name=name):
                query = self.query(name)
                response = dns_response(query)
                self.assertEqual(struct.unpack('!6H', response[:12]), (1234, 0x8180, 1, 1, 0, 0))
                self.assertEqual(response[12:len(query)], query[12:])
                self.assertEqual(response[len(query):-4],
                                 b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x01\x00\x04')
                self.assertEqual(socket.inet_ntoa(response[-4:]), address)
