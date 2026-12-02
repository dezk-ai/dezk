"""Bounded block writes and the erasure of a retired disk file (docs/editions.md: open).

The retirement step of a host computer (:data:`RETIRED_DISK_WIPE`, set by the open start) and a
retirement step of an extension remove the ciphertext of a retired computer disk with ``wipe_ciphertext``.
This module does not read or mount a guest filesystem.
Sparse source-file extents are host filesystem metadata.
These are application guards, not a provider erasure attestation.
"""

import errno
import logging
import os
import stat

from .firecracker import ProviderDenied


CHUNK = 1024 * 1024


def extents(descriptor, size):
    offset = 0
    while offset < size:
        try:
            start = os.lseek(descriptor, offset, os.SEEK_DATA)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                return
            raise ProviderDenied('Sparse extent discovery unavailable.') from exc
        end = min(size, os.lseek(descriptor, start, os.SEEK_HOLE))
        if not offset <= start < end <= size:
            raise ProviderDenied('Invalid ciphertext extent.')
        yield start, end
        offset = end


def write_all(descriptor, data, offset):
    view = memoryview(data)
    while view:
        written = os.pwrite(descriptor, view, offset)
        if written <= 0:
            raise ProviderDenied('Block write did not complete.')
        offset += written
        view = view[written:]


def wipe_ciphertext(path, expected):
    """Overwrite allocated bytes, verify them, then unlink the exact inode.

    The caller holds lifecycle admission and has already closed every mapping.
    An absent file is an idempotent completion, not evidence of provider erasure.
    """
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    try:
        info = os.fstat(descriptor)
        # Stored device numbers can change across boots. The current path and
        # descriptor must still name the same device and inode before unlink.
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1
                or info.st_ino != expected['inode'] or info.st_size != expected['bytes']):
            raise ProviderDenied('Retired ciphertext identity mismatch.')
        zeros = bytes(CHUNK)
        ranges = list(extents(descriptor, info.st_size))
        for start, end in ranges:
            offset = start
            while offset < end:
                count = min(CHUNK, end - offset)
                write_all(descriptor, zeros[:count], offset)
                offset += count
        os.fsync(descriptor)
        for start, end in ranges:
            offset = start
            while offset < end:
                count = min(CHUNK, end - offset)
                if os.pread(descriptor, count, offset) != zeros[:count]:
                    raise ProviderDenied('Retired ciphertext cleanup not verified.')
                offset += count
        current = os.lstat(path)
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise ProviderDenied('Retired ciphertext path changed.')
        os.unlink(path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        os.close(descriptor)


class RetiredDiskWipe:
    """Owner decision of 2026-11-29: the disk retirement step of a host computer of the open start.

    ``EncryptedJailerBackend.retire_disk`` calls ``after`` only when no disk mapping of the computer is open and
    after the key retirement. ``after`` then wipes the retired generation's ciphertext.
    A failed wipe is logged and raised: the computer stays in its retirement journal (``resetting`` or ``deleting``),
    and the same command retries the retirement. The key retirement and the wipe are both idempotent.
    An application step, not a boundary.
    """

    @staticmethod
    def before(backend, state):
        pass

    @staticmethod
    def after(backend, state):
        try:
            wipe_ciphertext(backend.disk(state), state['disk_identity'])
        except (OSError, ProviderDenied) as exc:
            logging.getLogger('workspaces.encrypted_disks').warning(
                'Retired disk wipe failed; the retirement retries: %s', type(exc).__name__)
            raise


RETIRED_DISK_WIPE = RetiredDiskWipe()
