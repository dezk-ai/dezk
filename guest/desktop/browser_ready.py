"""Serialize browser launches without making desktop availability depend on DNS.

This untrusted guest convenience grants no network authority. One runtime lock
serializes pending and running launches; host fencing controls guest lifetime.
"""

import fcntl
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys
import time


DNS_ADDRESS = ('10.77.0.53', 53)
HTTP_ADDRESS = ('10.77.0.10', 8080)
QUESTION = b'\x07allowed\x04test\x00\x00\x01\x00\x01'
IO_TIMEOUT = 0.5
RETRY_INTERVAL = 1.0
RUNTIME = Path('/run/user/1000')


def _dns_ready():
    transaction = os.urandom(2)
    query = transaction + struct.pack('!5H', 0x0100, 1, 0, 0, 0) + QUESTION
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(IO_TIMEOUT)
        client.connect(DNS_ADDRESS)
        client.send(query)
        response = client.recv(513)
    # The fixed fixture response contains one compressed A answer and no extras.
    # This is deliberately not a general resolver or a public-hostname policy.
    if len(response) != 12 + len(QUESTION) + 16 or response[:2] != transaction:
        return False
    flags, questions, answers, authorities, additional = struct.unpack('!5H', response[2:12])
    if ((flags & 0xFA0F) != 0x8000 or (questions, answers, authorities, additional) != (1, 1, 0, 0)
            or response[12:12 + len(QUESTION)] != QUESTION):
        return False
    name, kind, address_class, ttl, length = struct.unpack('!HHHIH', response[-16:-4])
    return (name == 0xC00C and kind == address_class == 1 and ttl > 0 and length == 4
            and response[-4:] == socket.inet_aton(HTTP_ADDRESS[0]))


def _http_ready():
    with socket.create_connection(HTTP_ADDRESS, timeout=IO_TIMEOUT) as client:
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # Keep this probe distinct from Chrome navigation in fixture evidence.
        client.sendall(b'GET /__browser_ready__ HTTP/1.1\r\nHost: allowed.test:8080\r\nConnection: close\r\n\r\n')
        # A fixed overall deadline and byte bound also cover fragmented replies.
        deadline = time.monotonic() + IO_TIMEOUT
        response = bytearray()
        while b'\r\n' not in response and len(response) < 512:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            client.settimeout(remaining)
            piece = client.recv(512 - len(response))
            if not piece:
                return False
            response.extend(piece)
    if b'\r\n' not in response:
        return False
    status = bytes(response).split(b'\r\n', 1)[0].split(b' ', 2)
    return len(status) >= 2 and status[0] in {b'HTTP/1.0', b'HTTP/1.1'} and status[1] == b'200'


def fixture_ready():
    """Probe only the already governed fixture DNS and HTTP destinations."""
    try:
        return _dns_ready() and _http_ready()
    except (OSError, ValueError, struct.error):
        return False


def run(command, *, runtime=RUNTIME, ready=lambda: True, sleep=time.sleep,
        launch=subprocess.call):
    if not command:
        return 64
    descriptor = os.open(Path(runtime) / 'browser-launch.lock',
                         os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o077):
            return 70
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        # Explicit fixture callers may wait for their site. Normal desktop
        # launches open immediately, including while the network is unavailable.
        while not ready():
            sleep(RETRY_INTERVAL)
        # Retain the lock in this small parent: Chrome may close inherited FDs.
        return launch(list(command), close_fds=True)
    finally:
        os.close(descriptor)


if __name__ == '__main__':
    raise SystemExit(run(sys.argv[1:]))
