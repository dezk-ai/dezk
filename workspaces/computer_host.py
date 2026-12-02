"""The computer host interface of the chat host (ADR 0246).

The chat host reaches its member's computer only through a `ComputerHost`.
`LocalComputerHost` is the implementation for a computer of this host: it calls the provider store and backend in
this process. Some methods return local paths (`guard_socket`, `jail`) or local objects (`hostname_egress`).
`LocalComputerHost` reads the chat host's `store` and `backend` at each call.

The open edition runs every computer on its one host.
An extension can give the computer host of a computer on another host (:func:`hosts_part`).
This document does not cover that computer host.
"""
import functools
import time
from typing import Protocol
from uuid import uuid4

from .service_rpc import rpc
from .firecracker import ProviderDenied

TEXT_ONLY = '''from pathlib import Path
path=Path("/run/workspace/hermes/text-only")
path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
path.touch(mode=0o600,exist_ok=True)
'''
HERMES_READY = '''import errno, socket, subprocess, time
for attempt in range(300):
    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((socket.VMADDR_CID_ANY, 5254))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            if subprocess.run(
                    ['systemctl', 'is-active', '--quiet', 'hermes-worker.service']).returncode == 0:
                print(%r, flush=True)
                break
    time.sleep(.1)
else:
    raise RuntimeError('Hermes guest worker did not become ready.')
'''


def guest_console_python(backend, state, code):
    """Run one short Python program on a guest console that this process launched (host code; it lived in a
    test module of `scripts/`, which a process started with `python -I` cannot import)."""
    import base64
    process = backend.processes[backend.jail_id(state)]
    encoded = base64.b64encode(code.encode()).decode()
    # Keep every console input line below the guest terminal's canonical limit.
    process.stdin.write(b': > /tmp/bot-script.b64\n')
    for start in range(0, len(encoded), 1000):
        process.stdin.write(("printf '%s' '" + encoded[start:start + 1000] + "' >> /tmp/bot-script.b64\n").encode())
    process.stdin.write(b'base64 -d /tmp/bot-script.b64 > /tmp/bot-script.py; python3 /tmp/bot-script.py\n')
    process.stdin.flush()


class ComputerHost(Protocol):
    """The operations of one member's computer that the chat host uses."""

    def inspect(self, owner): ...
    def boot(self, *args, **kwargs): ...
    def stop(self, owner, generation): ...
    def fence_unstarted(self, *args, **kwargs): ...
    def delete(self, *args, **kwargs): ...
    def record_joined_run(self, *args, **kwargs): ...
    def retirement_confirmed(self, state, generation): ...
    def running(self, state): ...
    def guard_socket(self, state): ...
    def jail(self, state): ...
    def wait_console(self, *args, **kwargs): ...
    def guest_python(self, state, code): ...
    def prepare_guest(self, state, *, text_only, network_probe=None): ...
    def boot_initial_desktop(self, owner): ...
    def window(self, state, operation, *, slot=None, generation=None, seconds=None): ...
    def guest_channel(self, state, run): ...


class LocalComputerHost:
    """Host 0: the provider store and backend of this process."""

    def __init__(self, host):
        self._host = host

    @property
    def store(self):
        return self._host.store

    @property
    def backend(self):
        return self._host.backend

    def inspect(self, owner):
        return self.store.inspect(owner)

    def boot(self, *args, **kwargs):
        return self.store.boot(*args, **kwargs)

    def stop(self, owner, generation):
        return self.store.stop(owner, generation)

    def fence_unstarted(self, *args, **kwargs):
        return self.store.fence_unstarted(*args, **kwargs)

    def delete(self, *args, **kwargs):
        return self.store.delete(*args, **kwargs)

    def record_joined_run(self, owner, generation, run):
        """Retain an agent run's use of a running generation beside its desktop before its admission commits: an
        extension wraps this (``computer.joining``); an open tree keeps nothing, so the use is retained.
        A tree with extensions refuses without that hook."""
        from .extensions import required_around
        return required_around('computer.joining', _nothing_kept)(self.store, owner, generation, run)

    @property
    def check_startup_capacity(self):
        """The store's advisory capacity check, or None when the store has none."""
        return getattr(getattr(self._host, 'store', None), 'check_startup_capacity', None)

    def retirement_confirmed(self, state, generation):
        return self.backend.retirement_confirmed(state, generation)

    def running(self, state):
        return self.backend.running(state)

    def guard_socket(self, state):
        return self.backend.guard_socket(state)

    def jail(self, state):
        return self.backend.jail(state)

    def wait_console(self, *args, **kwargs):
        return self.backend.wait_console(*args, **kwargs)

    @property
    def image_revision(self):
        return self.backend.image_revision

    @property
    def ROOT_SHA(self):  # noqa: N802 - the backend's own name
        return self.backend.ROOT_SHA

    # Optional backend features: None when this backend has none, as the chat host checked before.
    @property
    def hostname_egress(self):
        return getattr(self.backend, 'hostname_egress', None)

    @property
    def oom_kills(self):
        return getattr(self.backend, 'oom_kills', None)

    def guest_python(self, state, code):
        """Run one Python program on the computer's console (host 0 only: the launching process)."""
        return guest_console_python(self.backend, state, code)

    def prepare_guest(self, state, *, text_only, network_probe=None):
        """Ready the guest for a turn: the network qualification probe when one is given (a live
        qualification, host 0 only), the text-only marker, then Hermes's guest worker. Raises when the
        guest does not become ready."""
        if network_probe is not None:
            self.guest_python(state, network_probe)
            self.wait_console(state, 'PUBLISHED_MODEL_ROUTES_DENIED', timeout=15)
        if text_only:
            self.guest_python(state, TEXT_ONLY)
        marker = 'CHAT_HERMES_READY_' + uuid4().hex
        self.guest_python(state, HERMES_READY % marker)
        self.wait_console(state, marker, timeout=35)

    def boot_initial_desktop(self, owner):
        from demo_boot import boot_initial_desktop
        return boot_initial_desktop(self.store, owner)

    def window(self, state, operation, *, slot=None, generation=None, seconds=None):
        """One guardian window call of the chat host; `seconds` is relative.
        Raises as the guardian RPC does."""
        call = getattr(self._host, 'guardian_rpc', None) or rpc
        return call(self.guard_socket(state), window_request(operation, slot=slot, generation=generation, seconds=seconds))

    def guest_channel(self, state, run):
        """The turn's guest channel, connected to the guest worker (port 5254) through the jail's vsock."""
        from pathlib import Path
        from .unix_peer import connect_jail_socket
        channel = connect_jail_socket(Path(self.jail(state)) / 'browser.vsock', timeout=5)  # An internal issue
        try:
            channel.sendall(b'CONNECT 5254\n')
            ack = b''
            while not ack.endswith(b'\n') and len(ack) < 64:
                part = channel.recv(1)
                if not part:
                    raise ProviderDenied('Guest handshake ended.')
                ack += part
            if not ack.startswith(b'OK '):
                raise ProviderDenied('Guest channel unavailable.')
        except BaseException:
            channel.close()
            raise
        return channel


def _nothing_kept(store, owner, generation, run):
    """The open answer of :meth:`LocalComputerHost.record_joined_run`: nothing to keep, so retained."""
    return True


def window_request(operation, *, slot=None, generation=None, seconds=None, window=None):
    """The guardian RPC of one window operation."""
    if operation == 'status':
        return {'action': 'status'} if window is None else {'action': 'status', 'window': window, 'generation': generation}
    if operation == 'ping':
        return {'action': 'ping'}
    if operation in ('hold', 'open'):
        if not isinstance(seconds, (int, float)) or seconds < 0:
            raise ProviderDenied('A window deadline is relative seconds.')
        return {'action': operation, 'mode': 'automated', 'dispatch': 'fixture-dispatch',
                'deadline': time.monotonic() + seconds}
    if operation in ('bind', 'close'):
        return {'action': f'{operation}_bot_channel', 'slot': slot, 'generation': generation, 'kind': 'bot'}
    raise ProviderDenied('Unknown window operation.')


def hosts_part():
    """The module of the computers on other hosts that an extension gives (``workspaces.extensions.provider``), or
    None. The open edition registers none, so it runs each computer on its one host, and a caller keeps that answer
    or refuses. This document does not cover the members of that module. This is packaging, not a security
    boundary."""
    from .extensions import provider
    hosts = provider('hosts')
    return None if hosts is None else hosts.remote()


def host_class(base, role):
    """The class of a host of the role ``role`` (``chat_host``, ``desktop_adapter``): ``base`` with the mixin of that
    role that each extension module gives (:func:`hosts_part`, ``workspaces.firecracker.lifecycle_part``), or
    ``base`` without one. The open edition gives none, so ``base`` is the class. This is packaging, not a security
    boundary."""
    from .firecracker import lifecycle_part
    mixins = []
    for source in (hosts_part(), lifecycle_part()):
        mixin = getattr(source, role, None) if source is not None else None
        if mixin is not None and not any(issubclass(each, mixin) for each in mixins):
            mixins.append(mixin)
    return _composed(base, tuple(mixins)) if mixins else base


@functools.cache
def _composed(base, mixins):
    # One class for each base and mixin tuple, so that each host of a role has the same class.
    return type(base.__name__, (*mixins, base), {'__module__': base.__module__, '__qualname__': base.__qualname__})
