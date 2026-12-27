#!/usr/bin/python3
"""Untrusted inbound app relay (ADR 0138). The host edge owns all authority.

The edge connects on vsock port 5300 through the current generation's socket and
sends one JSON line naming a guest port, the member's approved start command, and
its folder. The relay connects to that port on the guest's loopback address. If
nothing listens there, it starts the command once as the workspace user and waits
for the port. It answers one line and then carries the stream's bytes. It decides
nothing: the edge validates its reply and enforces every limit.

A stop line names only a port. The relay ends the program that it started for
that port, and any other program of the workspace user that listens on it: a polite
signal first, and a kill after STOP_SECONDS. It runs as the workspace user, so the
kernel lets it signal only that user's processes.
"""
import json
import os
import selectors
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

PORT = 5300
LINE_LIMIT = 4096
PORT_MIN, PORT_MAX = 1024, 65535
ARGV_LIMIT, ARGUMENT_LIMIT = 64, 1024
START_SECONDS = 20
STOP_SECONDS = 3
HOME = Path(os.environ.get('HOME', '/run/workspace/home'))
LOG_DIRECTORY = '.app-logs'
LOG_TAIL_BYTES = 1024
# The workspace user's login environment (the bot's PATH, /opt/hermes-venv first, and
# package settings) comes from /etc/profile; the approved arguments pass through as
# positional parameters, so no shell ever interprets them.
LOGIN = ('/bin/sh', '-lc', 'exec "$@"', 'app')


def durable_packages(version=sys.version_info):
    """ADR 0231: the bot's package folders for this Python, as a PYTHONPATH. Compiled packages built for
    one Python do not load on another, so each version has its own folder; Python 3.12
    keeps the original folder name, and a folder for another version is not imported."""
    major, minor = version[:2]
    folder = 'site-packages' if (major, minor) == (3, 12) else f'site-packages-{major}.{minor}'
    # The bot's own pip installs under a prefix; that folder comes first, as in its terminal.
    prefix = f'/run/workspace/hermes/packages-{major}.{minor}/lib/python{major}.{minor}/site-packages'
    return prefix + ':/run/workspace/hermes/' + folder


BOT_PACKAGES = durable_packages()

_started = {}
_lock = threading.Lock()


def _reply(peer, value):
    peer.sendall(json.dumps(value, separators=(',', ':')).encode() + b'\n')


def _read_line(peer, timeout=5.0):
    peer.settimeout(timeout)
    data = b''
    while not data.endswith(b'\n'):
        chunk = peer.recv(LINE_LIMIT + 1 - len(data))
        if not chunk or len(data) + len(chunk) > LINE_LIMIT:
            raise ValueError('request line')
        data += chunk
    return json.loads(data)


def checked(value):
    if (type(value) is not dict or set(value) != {'schema', 'port', 'command', 'cwd'} or value['schema'] != 1
            or type(value['port']) is not int or not PORT_MIN <= value['port'] <= PORT_MAX
            or type(value['command']) is not list or not 1 <= len(value['command']) <= ARGV_LIMIT
            or any(type(item) is not str or not item or len(item) > ARGUMENT_LIMIT or not item.isprintable()
                   for item in value['command'])
            or type(value['cwd']) is not str or not value['cwd'].isprintable()
            or any(part in ('', '.', '..') for part in (value['cwd'].split('/') if value['cwd'] else []))):
        raise ValueError('request')
    return value


def checked_stop(value):
    if (type(value) is not dict or set(value) != {'schema', 'stop'} or value['schema'] != 1
            or type(value['stop']) is not int or not PORT_MIN <= value['stop'] <= PORT_MAX):
        raise ValueError('request')
    return value['stop']


def _listeners(port, proc=Path('/proc')):
    """The processes that hold a listening TCP socket on `port`; only the workspace user's
    processes have readable descriptors, and the relay never names itself."""
    sockets = set()
    for name in ('tcp', 'tcp6'):
        try:
            lines = (proc / 'net' / name).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            # State 0A is LISTEN; field 9 is the socket inode.
            if len(fields) > 9 and fields[3] == '0A' and int(fields[1].rsplit(':', 1)[1], 16) == port:
                sockets.add(f'socket:[{fields[9]}]')
    found = set()
    if not sockets:
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if any(os.readlink(descriptor) in sockets for descriptor in (entry / 'fd').iterdir()):
                found.add(int(entry.name))
        except OSError:
            continue
    return found


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop(port, *, seconds=STOP_SECONDS, listeners=_listeners, clock=time.monotonic):
    """End the program on `port`; return `stopped`, or `idle` when nothing ran there."""
    with _lock:
        process = _started.pop(port, None)
    if process is not None and process.poll() is not None:
        process = None
    others = listeners(port) - ({process.pid} if process is not None else set())
    if process is None and not others:
        return 'idle'

    def send(number):
        if process is not None and process.poll() is None:
            # The relay started it in its own session, so its group is exactly the app.
            try:
                os.killpg(process.pid, number)
            except OSError:
                pass
        for pid in others:
            try:
                os.kill(pid, number)
            except OSError:
                pass

    send(signal.SIGTERM)
    deadline = clock() + seconds
    while clock() < deadline:
        if (process is None or process.poll() is not None) and not any(_alive(pid) for pid in others):
            break
        time.sleep(0.05)
    else:
        send(signal.SIGKILL)
        if process is not None:
            try:
                process.wait(1)
            except subprocess.TimeoutExpired:
                pass
    return 'stopped'


def _connect(port, timeout=1.0):
    connection = socket.create_connection(('127.0.0.1', port), timeout=timeout)
    try:
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    return connection


def _folder(home, cwd):
    folder = (home / cwd).resolve()
    if folder != home.resolve() and home.resolve() not in folder.parents:
        raise ValueError('folder')
    if not folder.is_dir():
        raise ValueError('folder')
    return folder


def _start(home, port, command, cwd):
    """Start the approved command once per port; a running start is reused, not repeated."""
    with _lock:
        current = _started.get(port)
        if current is not None and current.poll() is None:
            return current
        folder = _folder(home, cwd)
        logs = home / LOG_DIRECTORY
        logs.mkdir(mode=0o700, exist_ok=True)
        with open(logs / f'{port}.log', 'ab') as log:
            environment = {'HOME': str(home), 'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8',
                           'PORT': str(port), 'USER': os.environ.get('USER', 'ubuntu'),
                           # Packages the bot installs (its PIP_PREFIX and Hermes's target) live here, as in its terminal.
                           'PYTHONPATH': BOT_PACKAGES}
            process = subprocess.Popen([*LOGIN, *command], cwd=folder, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, env=environment, start_new_session=True)
        _started[port] = process
        return process


class AppStartError(LookupError):
    """Refusal with optional exit code and sanitized startup log tail."""

    def __init__(self, reason, *, exit_code=None, detail=''):
        super().__init__(reason)
        self.reason = reason
        self.exit_code = exit_code
        self.detail = detail


def read_log_tail(home, port, *, max_bytes=LOG_TAIL_BYTES):
    """Read and sanitize up to the last `max_bytes` of `~/.app-logs/<port>.log`.

    Opens the logs directory via `O_DIRECTORY | O_NOFOLLOW` and then the log file
    with `dir_fd`, `O_NOFOLLOW | O_NONBLOCK`, and verifies it is a single-link
    regular file owned by the current effective UID so workspace users cannot
    race directory swaps, follow symlinks/hard links, or hang on FIFOs.
    """
    logs_dir = Path(home) / LOG_DIRECTORY
    try:
        dir_fd = os.open(str(logs_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return ''
    try:
        try:
            fd = os.open(f'{port}.log', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        except OSError:
            return ''
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
                return ''
            if info.st_size > max_bytes:
                os.lseek(fd, info.st_size - max_bytes, os.SEEK_SET)
            chunks = []
            remaining = max_bytes
            while remaining > 0:
                block = os.read(fd, remaining)
                if not block:
                    break
                chunks.append(block)
                remaining -= len(block)
            raw = b''.join(chunks)
        except OSError:
            return ''
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            pass
    text = raw.decode('utf-8', errors='replace')
    cleaned = ''.join(ch if (ch.isprintable() or ch in '\n\t') else ' ' for ch in text).rstrip()
    encoded = cleaned.encode('utf-8')
    if len(encoded) > max_bytes:
        cleaned = encoded[-max_bytes:].decode('utf-8', errors='ignore').rstrip()
    return cleaned


def open_app(home, request, *, start_seconds=START_SECONDS, clock=time.monotonic):
    """Return (state, upstream) for a checked request; raise LookupError(reason) when refused."""
    port = request['port']
    try:
        return 'connected', _connect(port)
    except OSError:
        pass
    try:
        process = _start(home, port, request['command'], request['cwd'])
    except (OSError, ValueError):
        raise AppStartError('start') from None
    deadline = clock() + start_seconds
    while clock() < deadline:
        try:
            return 'started', _connect(port, timeout=0.5)
        except OSError:
            if process.poll() is not None:
                raise AppStartError('start', exit_code=process.returncode,
                                    detail=read_log_tail(home, port)) from None
            time.sleep(0.1)
    raise AppStartError('timeout', detail=read_log_tail(home, port))


def bridge(first, second):
    """Carry bytes both ways; an end-of-stream on one side half-closes the other."""
    open_sides = 2
    with selectors.DefaultSelector() as selector:
        selector.register(first, selectors.EVENT_READ, second)
        selector.register(second, selectors.EVENT_READ, first)
        while open_sides:
            for key, _ in selector.select(1):
                try:
                    block = key.fileobj.recv(65536)
                except OSError:
                    return
                if block:
                    try:
                        key.data.sendall(block)
                    except OSError:
                        return
                    continue
                selector.unregister(key.fileobj)
                open_sides -= 1
                try:
                    key.data.shutdown(socket.SHUT_WR)
                except OSError:
                    return


def serve(peer, home=HOME):
    with peer:
        try:
            request = _read_line(peer)
            if type(request) is dict and 'stop' in request:
                state = stop(checked_stop(request))
                _reply(peer, {'schema': 1, 'state': state})
                return
            request = checked(request)
        except (OSError, ValueError, UnicodeDecodeError):
            return
        try:
            state, upstream = open_app(home, request)
        except LookupError as exc:
            reply = {'schema': 1, 'state': 'refused', 'reason': str(exc.args[0])}
            if isinstance(exc, AppStartError):
                if type(exc.exit_code) is int and -255 <= exc.exit_code <= 255:
                    reply['exit_code'] = exc.exit_code
                if exc.detail:
                    reply['detail'] = exc.detail
                    while len(json.dumps(reply, separators=(',', ':')).encode('utf-8')) + 1 > LINE_LIMIT:
                        trimmed = reply['detail'][64:].lstrip()
                        if not trimmed:
                            reply.pop('detail', None)
                            break
                        reply['detail'] = trimmed
            try:
                _reply(peer, reply)
            except OSError:
                pass
            return
        with upstream:
            try:
                _reply(peer, {'schema': 1, 'state': state})
                peer.settimeout(None)
                upstream.settimeout(None)
                bridge(peer, upstream)
            except OSError:
                pass


def main():
    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as listener:
        listener.bind((socket.VMADDR_CID_ANY, PORT))
        listener.listen(32)
        print('APP_RELAY_READY', flush=True)
        while True:
            peer, _ = listener.accept()
            threading.Thread(target=serve, args=(peer,), daemon=True).start()


if __name__ == '__main__':
    main()
