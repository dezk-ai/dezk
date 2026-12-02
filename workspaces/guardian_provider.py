"""Provider source and health read for a node guardian; no compute or storage receipt.

Each guardian pins its provider root, manifest key, and provider identity
(``workspaces.provider_identity``) and refuses requests after any of them changes.
Optional guardian requests and provider sources may be registered via ``link_actions``;
unregistered requests fail closed. These are application guards, not a security boundary.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import time

from .conversations import identifier
from .admission_owner import owner_checked
from .firecracker import FLEET_REFUSAL, LocalWorkspaceStore, ProviderDenied
from .provider_identity import read


GRANTS = frozenset({'open', 'hold', 'bind_bot_channel', 'node_desktop_renew'})


def health(guardian, request):
    """Operator read of running scope; no grant, drain or retirement effect."""
    if (set(request) != {'action', 'owner', 'generation', 'incarnation'}
            or guardian.fleet is None or not guardian.node_authority or not guardian.node_network
            or request['owner'] != guardian.state['owner']
            or type(request['generation']) is not int
            or request['generation'] != guardian.state['generation']):
        raise ProviderDenied('Current node guardian scope required.')
    current = guardian.fleet.current()
    if current['drain'] is not None or request['incarnation'] != current['incarnation']:
        raise ProviderDenied('Guardian provider health binding conflicts.')
    guardian.current()
    # Read current authority without renewing the guardian's monotonic deadline.
    authority = guardian.authority.authority(guardian.state['owner']['tenant'])
    remaining = guardian._node_generation_deadline - time.monotonic()
    if guardian.deadline is not None:
        remaining = min(remaining, guardian.deadline - time.monotonic())
    expiry = min(int(time.time() + remaining), int(authority['lease_expires_at']))
    value = inventory(guardian, current)
    if guardian.fenced or remaining <= 0 or expiry <= time.time():
        raise ProviderDenied('Current node guardian unavailable.')
    guardian.current()
    if guardian.fleet.current() != current:
        raise ProviderDenied('Guardian provider changed during health read.')
    return {key: value[key] for key in ('identity', 'incarnation', 'owner', 'generation', 'channels')} | {
        'expires_at': expiry}


class GuardianProviderSource:
    """Single-host provider source pinning the provider root, manifest key, and provider identity."""

    def __init__(self, root, binding=None):
        self.root = Path(root).absolute()
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ProviderDenied('Private guardian provider root required.')
        self.root_binding = (info.st_dev, info.st_ino)
        path = self.root / 'manifest.key'
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size != 32):
                raise ProviderDenied('Private guardian provider key required.')
            self.key = source.read(33)
        self.key_binding = (info.st_dev, info.st_ino, info.st_ctime_ns)
        current = self._state()
        actual = {key: current[key] for key in ('identity', 'incarnation')}
        if binding is not None and (type(binding) is not dict or binding != actual):
            raise ProviderDenied('Guardian provider binding conflicts.')
        self.binding = actual

    def current(self):
        root = self.root.lstat()
        key = (self.root / 'manifest.key').lstat()
        if (not stat.S_ISDIR(root.st_mode) or root.st_uid != os.geteuid() or root.st_mode & 0o077
                or (root.st_dev, root.st_ino) != self.root_binding
                or not stat.S_ISREG(key.st_mode) or key.st_uid != os.geteuid()
                or key.st_mode & 0o077 or key.st_nlink != 1
                or (key.st_dev, key.st_ino, key.st_ctime_ns) != self.key_binding
                or (self.root / 'manifest.key').read_bytes() != self.key):
            raise ProviderDenied('Guardian provider state changed.')
        current = self._state()
        if any(current[name] != value for name, value in self.binding.items()):
            raise ProviderDenied('Guardian provider binding changed.')
        return current

    def _state(self):
        current = read(self)
        if current['incarnation'] is not None or current['drain'] is not None:
            raise ProviderDenied(FLEET_REFUSAL)
        return current

    @contextmanager
    def shared(self):
        with LocalWorkspaceStore._locked_path(self, self.root / 'provider.lock',
                deadline=time.monotonic() + 2, shared=True):
            if (self.root / 'provider.lock').lstat().st_mode & 0o077:
                raise ProviderDenied('Private guardian provider lock required.')
            self.current()
            yield


def inventory(guardian, current):
    owner_checked(guardian.state['owner'])
    generation = guardian.state['generation']
    if type(generation) is not int or generation < 1:
        raise ProviderDenied('Invalid guardian generation inventory.')
    if type(guardian.fenced) is not bool:
        raise ProviderDenied('Incomplete guardian runtime inventory.')
    if guardian.mode not in (None, 'user-interactive', 'automated', 'held'):
        raise ProviderDenied('Unknown guardian channel mode.')
    if (not guardian.fenced and guardian.window is None
            and guardian.mode not in (None, 'held')):
        raise ProviderDenied('Guardian channel has no retained window.')
    if (guardian.fenced and (guardian.window is not None or guardian.bot_channel is not None
            or guardian.route is not None)):
        raise ProviderDenied('Fenced guardian retains unresolved channel state.')
    if guardian.node_viewer is not None and guardian.window is None and not guardian.fenced:
        raise ProviderDenied('Guardian viewer has no retained window.')
    channels = []
    if guardian.window is not None or guardian.mode == 'held':
        if guardian.fenced or guardian.mode not in ('user-interactive', 'automated', 'held'):
            raise ProviderDenied('Conflicting guardian window inventory.')
        if guardian.window is not None:
            identifier(guardian.window)
        elif guardian.mode != 'held':
            raise ProviderDenied('Incomplete guardian window inventory.')
        slot = None
        if guardian.node_viewer is not None:
            viewer = guardian.node_viewer
            if (viewer.get('owner') != guardian.state['owner'] or viewer.get('generation') != generation
                    or viewer.get('window') != guardian.window):
                raise ProviderDenied('Conflicting guardian viewer inventory.')
            slot = identifier(viewer.get('slot'))
        kind = {'user-interactive': 'desktop', 'automated': 'bot', 'held': 'held'}[guardian.mode]
        channels.append({'kind': kind, 'slot': slot, 'window': guardian.window})
    if guardian.bot_channel is not None:
        bot = guardian.bot_channel
        if (guardian.fenced or type(bot) is not dict or set(bot) != {'slot', 'generation', 'kind'}
                or bot['kind'] != 'bot' or type(bot['generation']) is not int or bot['generation'] != generation):
            raise ProviderDenied('Conflicting guardian bot inventory.')
        channels.append({'kind': 'bot', 'slot': identifier(bot['slot']), 'window': None})
    return {**current, 'owner': dict(guardian.state['owner']), 'generation': generation, 'channels': channels}


GUARDIAN = 'guardian'


def guardian_requests():
    """Return registered ``link_actions`` entries for the guardian channel, or an empty dict."""
    from . import extensions, plugins
    scope = plugins.process_scope()
    if scope is not None and scope not in extensions.KIND_SCOPES['link_actions']:
        return {}
    return {entry['name']: entry for entry in extensions.registry('link_actions').entries()
            if entry['klass'] == GUARDIAN and entry.get('guardian_read') is True}


def provider_source_for(root, binding=None):
    """Return the guardian provider source from registered guardian requests, or :class:`GuardianProviderSource`."""
    sources = {entry['source'] for entry in guardian_requests().values() if 'source' in entry}
    if len(sources) > 1:
        from .edition import EditionRefused
        raise EditionRefused('The guardian requests name more than one provider source.')
    return GuardianProviderSource(root, binding) if not sources else sources.pop()(root, binding)
