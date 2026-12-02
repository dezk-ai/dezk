"""Host support for the single-host launcher: ports, readiness waits, private files, service logs, service
identities and launcher journals (docs/editions.md: open)."""
from contextlib import contextmanager
import hmac
import json
import os
from pathlib import Path
import socket
import threading
import time
from workspaces.firecracker import ProviderDenied


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ReadinessFailed(ProviderDenied):
    """A waited-for service cannot become ready, for example because its process exited."""


def wait_for(operation, timeout=60):
    # Readiness of our own services; under a many-world start storm a minute
    # is ordinary, and giving up ends the world for nothing.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return operation()
        except ReadinessFailed:
            raise  # Waiting longer cannot help; fail at once.
        except (ProviderDenied, OSError):
            time.sleep(0.1)
    raise RuntimeError("Host service readiness timed out; inspect its private log.")


def private_file(path, contents, uid=0):
    with open(path, "wb", opener=lambda p, f: os.open(p, f, 0o600)) as out:
        out.write(contents)
        out.flush()
        os.fsync(out.fileno())
    os.chown(path, uid, uid)


def service_log(path):
    """A service log in the run root is root-owned 0600, so one service
    identity cannot read another's log. A log kept from an earlier start is
    narrowed too. An application guard over file modes, not a boundary."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    os.fchmod(descriptor, 0o600)
    return os.fdopen(descriptor, "ab")


def replace_private_file(path, contents, uid=0):
    """Write a private file atomically, so a reader never sees half a map."""
    temporary = Path(str(path) + ".new")
    private_file(temporary, contents, uid)
    os.replace(temporary, path)


@contextmanager
def service_uid(uid):
    """Open and operate one private store as its stopped service identity."""
    if os.geteuid() != 0 or threading.active_count() != 1 or type(uid) is not int or uid <= 0:
        raise ProviderDenied('Install maintenance requires a single trusted root process.')
    os.seteuid(uid)
    try:
        yield
    finally:
        os.seteuid(0)


def journal(root, workspace):
    provider = root/'provider'
    record = json.loads((provider/(workspace+'.json')).read_text())
    encoded = json.dumps(record['state'],sort_keys=True,separators=(',',':')).encode()
    if not hmac.compare_digest(record['mac'],hmac.digest((provider/'manifest.key').read_bytes(),encoded,'sha256').hex()):
        raise RuntimeError('Private provider journal authentication failed.')
    return record['state']
