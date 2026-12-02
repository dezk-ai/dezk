"""Private filesystem concurrency checks; no microVM isolation qualification."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import multiprocessing
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import patch

from workspaces.firecracker import JailerBackend, ProviderDenied
import workspaces.firecracker as module


class ImageStagingTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(prefix='ap-image-stage-test-')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.payload = b'pinned image bytes' * 4096
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.artifacts = self.root/'artifacts'
        self.artifacts.mkdir()
        (self.artifacts/'image').write_bytes(self.payload)
        self.backend = object.__new__(JailerBackend)
        self.backend.root = self.root/'provider'
        self.backend.root.mkdir()
        self.backend.artifacts = self.artifacts
        self.cache = self.backend.root/'images'
        # Redirect only the fixed host-cache probe. Never touch a shared cache,
        # including when the suite runs as root.
        def private_path(value):
            if value == '/var/lib/agent-platform/images':
                return self.root/'absent-host-cache-parent/images'
            return Path(value)
        self.redirect = patch.object(module, 'Path', new=private_path)
        self.redirect.start()
        self.addCleanup(self.redirect.stop)

    def assert_published(self, path):
        self.assertEqual(path, self.cache/self.digest)
        self.assertEqual(path.read_bytes(), self.payload)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o444)


    def test_unsafe_lock_paths_are_refused_without_changing_the_target(self):
        self.cache.mkdir()
        lock = self.cache/f'.{self.digest}.lock'
        victim = self.root/'victim'
        victim.write_bytes(b'untouched')
        victim.chmod(0o600)
        for kind in ('symlink', 'hardlink', 'public-file', 'fifo'):
            with self.subTest(kind=kind):
                if kind == 'symlink': lock.symlink_to(victim)
                elif kind == 'hardlink': os.link(victim, lock)
                elif kind == 'fifo': os.mkfifo(lock, 0o600)
                else: lock.write_bytes(b''); lock.chmod(0o666)
                try:
                    with self.assertRaises(ProviderDenied): self.backend.staged_artifact('image', self.digest)
                    self.assertEqual(victim.read_bytes(), b'untouched')
                    self.assertFalse((self.cache/self.digest).exists())
                finally: lock.unlink()


    def test_lock_timeout_leaves_writer_and_lock_inode_untouched(self):
        self.cache.mkdir()
        path = self.cache/f'.{self.digest}.lock'
        fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            inode = path.stat().st_ino
            with patch.object(self.backend, 'IMAGE_STAGE_LOCK_SECONDS', .05), \
                    patch.object(module.shutil, 'copyfile') as copy:
                with self.assertRaisesRegex(ProviderDenied, 'deadline expired'):
                    self.backend.staged_artifact('image', self.digest)
                copy.assert_not_called()
            self.assertEqual(path.stat().st_ino, inode)
            contender = os.open(path, os.O_WRONLY)
            try:
                with self.assertRaises(BlockingIOError): fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally: os.close(contender)
        finally: os.close(fd)
        self.assert_published(self.backend.staged_artifact('image', self.digest))
