"""A disk's identity survives the kernel renumbering its filesystem."""
from unittest import TestCase

from .firecracker import same_disk


class DiskIdentityDeviceTests(TestCase):
    recorded = {"device": 66306, "inode": 26616289, "bytes": 1 << 30, "key_handle": "9406d4d1"}

    def test_same_inode_size_and_key_on_a_renumbered_device_is_the_same_disk(self):
        self.assertTrue(same_disk({**self.recorded, "device": 66307}, self.recorded))
        self.assertTrue(same_disk(self.recorded, self.recorded))
        # A journal written before the device left the identity still compares.
        self.assertTrue(same_disk({k: v for k, v in self.recorded.items() if k != "device"}, self.recorded))
        for changed in ({"inode": 1}, {"bytes": 64 << 20}, {"key_handle": "other"}):
            self.assertFalse(same_disk({**self.recorded, **changed}, self.recorded), changed)
        self.assertFalse(same_disk(None, self.recorded))
        self.assertFalse(same_disk(self.recorded, {**self.recorded, "extra": 1}))
