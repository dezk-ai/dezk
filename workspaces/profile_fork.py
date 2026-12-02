"""Close checked profile descriptors in Python fork children.

Callers retain profile validation, descriptor ownership and delivery policy.
Only descriptor and inode facts are retained in this process.
"""
import os
import threading


_lock = threading.Lock()
_protected = {}


def _identity(descriptor):
    info = os.fstat(descriptor)
    return info.st_dev, info.st_ino


def _before_fork():
    _lock.acquire()


def _after_parent():
    _lock.release()


def _after_child():
    global _lock
    try:
        for descriptor, expected in _protected.items():
            try:
                if _identity(descriptor) == expected:
                    os.close(descriptor)
            except OSError:
                # An earlier family hook can already have closed this entry.
                continue
    finally:
        _protected.clear()
        # Never acquire an inherited mutex, including one held before fork.
        _lock = threading.Lock()


os.register_at_fork(before=_before_fork, after_in_parent=_after_parent,
                    after_in_child=_after_child)


def protect_profile_descriptor(descriptor: int, expected_identity: os.stat_result) -> None:
    """Protect an already validated, caller-owned descriptor with its exact inode."""
    expected = expected_identity.st_dev, expected_identity.st_ino
    with _lock:
        if _identity(descriptor) != expected:
            raise ValueError('Protected profile descriptor identity changed.')
        os.set_inheritable(descriptor, False)
        for previous, identity in tuple(_protected.items()):
            try:
                current = _identity(previous)
            except OSError:
                current = None
            if current != identity:
                del _protected[previous]
        _protected[descriptor] = expected
