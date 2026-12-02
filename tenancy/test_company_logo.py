"""Backlog row 16a: a company logo, checked, per company, and served safely."""
import struct
import zlib

from django.test import TestCase


from .company_logo import LogoDenied, checked
from .test_company_drawer import CompanyDrawerTests


def png(width=64, height=32):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(b'\x00' * (width * 3 + 1) * height)) + chunk(b'IEND', b''))


def jpeg(width=40, height=20):
    app0 = b'\xff\xe0' + struct.pack('>H', 16) + b'JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'
    sof0 = b'\xff\xc0' + struct.pack('>HBHHB', 11, 8, height, width, 1) + b'\x01\x11\x00'
    return b'\xff\xd8' + app0 + sof0 + b'\xff\xd9'


class CheckedTests(TestCase):

    def test_other_formats_sizes_and_truncations_are_refused(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        for bad in (svg, b'GIF89a' + b'\x00' * 40, b'', png()[:20], jpeg()[:6], png(2000, 20), png(8, 8),
                    png() + b'\x00' * (256 * 1024)):
            with self.subTest(size=len(bad)), self.assertRaises(LogoDenied):
                checked(bad)
