"""Image compilation refuses corrupt inputs before creating build state."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from scripts.build_desktop_bytecode_image import build, KERNEL

class BytecodeInputTests(TestCase):
    def test_wrong_image_or_kernel_is_refused_before_unpack(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            base = root / 'base'
            base.mkdir()
            (base / 'desktop.squashfs').write_bytes(b'pinned image')
            (base / KERNEL).write_bytes(b'pinned kernel')
            image = hashlib.sha256(b'pinned image').hexdigest()
            kernel = hashlib.sha256(b'pinned kernel').hexdigest()
            (base / 'manifest.json').write_text(json.dumps(dict(root_sha256=image,kernel_sha256=kernel)))
            for requested, changed_kernel in (('0'*64, False), (image, True)):
                if changed_kernel: (base / KERNEL).write_bytes(b'corrupt')
                with self.assertRaises(ValueError): build(base, requested, root/'work', root/'output')
                self.assertFalse((root/'work').exists())
                self.assertFalse((root/'output').exists())
