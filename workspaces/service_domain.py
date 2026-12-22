"""One host process for each service privilege domain (ADR 0068 amendment 2026-11-01).

Each domain serves the instances of a launcher under one uid: the broker domain under the connector account.
The node domain serves the launcher's own root services under the launcher's identity, such as the network
observation report service. It drops no privilege, because each of them already ran as root.
A launch service can add further domains and entries to them and to the node domain (``domain_entries``).
Each instance keeps its own Unix socket, state path, database capability, peer-credential
checks and configuration; one thread serves each instance.
The launcher adds and removes instances over a private socket pair that only it holds.
The request shape is closed: an add names a fixed entry and its existing arguments, and a
remove names a live instance.
The domain process never sends the launcher anything that the launcher unpickles: replies
are fixed JSON objects.

A failure of one instance stops the whole domain process.
This is a shared availability failure, not isolation between instances: the instances of a
domain share one uid, one address space and one failure.
The uid separation between the domains and the launcher is the operating-system boundary;
the closed request shape and the per-instance checks are application guards.
"""
import json
import os
import select
import signal
import socket
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

from .service_rpc import ServiceStop, split_endpoint
from .errors import ProviderDenied

REFUSAL = 'Service domain request refused.'
STOPPED = 'Service domain stopped.'
MESSAGE_LIMIT = 65536
REPLY_LIMIT = 4096
MAX_DESCRIPTORS = 8
REPLY_SECONDS = 30
# The entries of the core in each domain of the core. A launch service adds further domains and entries
# (``_extension_entry``).
ENTRIES = {'node': ('network-observation',),
           # The model and effect broker, under the connector account.
           'broker': ('model-authority', 'admin-round', 'model-selection', 'connector-services')}
BROKER_ENTRIES = ENTRIES['broker']
# The named part of a launch service that gives further entries: a mapping of an entry name to its ``domain``, its
# closed keyword ``options``, the ``identity(args, domain_identity)`` and the ``socket(args)`` that its arguments name,
# its instance function ``target(args)``, optionally ``restartable`` (an instance that ends reports its end and the
# domain continues) and ``ready()``, which runs in the launcher before the domain sees a start. The domain of an
# added entry is the node domain or a further domain; the broker domain takes no added entry.
# An authority consumer's entry also names its consumer_role. Each further consumer has one such entry.
EXTENSION_ENTRIES = 'domain_entries'
# The closed keyword options of each entry that takes them.
ENTRY_OPTIONS = {'network-observation': frozenset(),
                'model-authority': frozenset(), 'admin-round': frozenset(), 'model-selection': frozenset(),
                'connector-services': frozenset({'selections', 'records_database', 'provider_databases'})}
# Loaded before the domain drops privileges: a later instance must not need source-tree access as the service uid.
# These are the modules of the entries of :data:`ENTRIES`. A launch service names the modules of its own domains,
# entries and parts first (its part ``domain_preload``), see ``preload``.
PRELOAD = {
    # The node domain keeps the launcher's identity, so it loads each module when it adds an instance.
    'node': (),
    'broker': ('workspaces.model_provider_key_runtime', 'workspaces.node_model_registry',
               'workspaces.model_key_registry', 'scripts.admin_model_round', 'scripts.model_selection_registry',
               'workspaces.admin_model_round', 'workspaces.anthropic_model', 'workspaces.model_endpoint',
               'workspaces.model_endpoint_transport', 'workspaces.model_prices', 'workspaces.model_selection_registry',
               'workspaces.openai_model', 'workspaces.extensions', 'workspaces.model_class', 'workspaces.connector_host',
               'workspaces.connector_proxy_service', 'workspaces.connector_call_database',
               'workspaces.web_search_cap_selection'),
}
CAPABILITY = '$capability'
DESCRIPTOR = '$descriptor'


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _constant(_name):
    raise ValueError


def _loads(data):
    return json.loads(data.decode('utf-8'), object_pairs_hook=_pairs, parse_constant=_constant)


def _uid(value):
    return type(value) is int and 0 < value < 2**31


# The argument count of each node entry that names no identity of its own.
NODE_ARGUMENTS = {'network-observation': 5}


def _extension_entry(entry, *, entries=None):
    """The entry ``entry`` that a launch service adds, or None when no service adds it. An entry of
    :data:`ENTRIES` is never replaced, and a malformed entry refuses."""
    if type(entry) is not str or any(entry in names for names in ENTRIES.values()):
        return None
    value = (_extension_entries() if entries is None else entries).get(entry)
    if value is None:
        return None
    if (type(value.get('domain')) is not str or value['domain'] == 'broker'
            or type(value.get('options')) is not frozenset
            or not all(callable(value.get(name)) for name in ('identity', 'socket', 'target'))):
        raise ProviderDenied(REFUSAL)
    return value


def _extension_entries():
    # Note: a tree with extensions without the part refuses (``EditionRefused``).
    from workspaces.extensions import required_launch_part
    part = required_launch_part(EXTENSION_ENTRIES)
    return {} if part is None else part()


def domain_names():
    """The domains of this tree: those of :data:`ENTRIES` and each further domain that an added entry names."""
    return frozenset((*ENTRIES, *(value['domain'] for value in _extension_entries().values()
                                  if type(value) is dict and type(value.get('domain')) is str)))


def _known(domain):
    # A domain of the core asks no registry: the node domain keeps the launcher's identity.
    return domain in ENTRIES or domain in domain_names()


def admitted(domain, entry):
    """Whether ``domain`` admits ``entry``: one of its own entries, or an entry that a launch service adds to it."""
    if type(entry) is str and entry in ENTRIES.get(domain, ()):
        return True
    if domain == 'broker':
        return False
    extension = _extension_entry(entry)
    return extension is not None and extension['domain'] == domain


def consumer_entry(role):
    """The one registered domain service for this authority consumer."""
    from workspaces.edition import EditionRefused
    refusal = 'The service domain has no valid entry for the requested consumer role.'
    try:
        entries = _extension_entries()
        if isinstance(entries, Mapping):
            names = [name for name, value in entries.items() if isinstance(value, Mapping)
                     and type(value.get('consumer_role')) is str and value['consumer_role'] == role]
            if len(names) == 1 and names[0]:
                entry = _extension_entry(names[0], entries=entries)
                if entry is not None and entry['domain'] == role:
                    return names[0]
    except EditionRefused:
        raise
    except (TypeError, ValueError, AttributeError, ProviderDenied) as exc:
        raise EditionRefused(refusal) from exc
    raise EditionRefused(refusal)


def entry_identity(entry, args, domain_identity=None):
    """The (uid, gid) an entry's existing arguments name.

    A node entry other than the authority names no identity: it runs as the launcher, so it
    takes the node domain identity."""
    extension = _extension_entry(entry)
    if extension is not None:
        return extension['identity'](args, domain_identity)
    if entry in BROKER_ENTRIES:
        if len(args) != 3 or type(args[0]) is not dict:
            raise ProviderDenied(REFUSAL)
        return args[1], args[2]
    if entry in NODE_ARGUMENTS and len(args) == NODE_ARGUMENTS[entry] and domain_identity is not None:
        return domain_identity
    raise ProviderDenied(REFUSAL)


def entry_socket(entry, args):
    if entry == 'connector-services':
        # The instance takes the name of its first provider socket.
        args = (args[0][sorted(args[0])[0]] if args[0] else {},)
    extension = _extension_entry(entry)
    socket_path = (extension['socket'](args) if extension is not None
                   else args[0]['socket'] if entry in BROKER_ENTRIES or entry == 'connector-services'
                   else args[1])
    if not isinstance(socket_path, (str, Path)) or not str(socket_path).startswith('/') or len(str(socket_path)) > 512:
        raise ProviderDenied(REFUSAL)
    return str(socket_path)


# Root side.

def _encode(value, descriptors):
    from .runtime_postgresql_profile import SpawnServiceProfile
    if isinstance(value, SpawnServiceProfile):
        if len(descriptors) >= MAX_DESCRIPTORS:
            raise ProviderDenied(REFUSAL)
        descriptors.append(value.fd)
        return {CAPABILITY: len(descriptors) - 1, 'profile_sha256': value.hash}
    if isinstance(value, Descriptor):
        if len(descriptors) >= MAX_DESCRIPTORS:
            raise ProviderDenied(REFUSAL)
        descriptors.append(value.fd)
        return {DESCRIPTOR: len(descriptors) - 1}
    if value is None or type(value) in (bool, int, float, str):
        return value
    if isinstance(value, Path):
        return str(value)
    if type(value) in (list, tuple):
        return [_encode(item, descriptors) for item in value]
    if type(value) is dict and all(type(key) is str and key != CAPABILITY for key in value):
        return {key: _encode(item, descriptors) for key, item in value.items()}
    raise ProviderDenied(REFUSAL)


class Descriptor:
    """A checked descriptor that an entry receives as a plain file descriptor, such as the
    network observation profile. The domain receives a copy and closes it when the instance ends."""

    def __init__(self, fd):
        if type(fd) is not int or fd < 3:
            raise ProviderDenied(REFUSAL)
        self.fd = fd


class DomainInstance:
    """The launcher's handle for one instance, with the calls the launcher makes on a child."""

    def __init__(self, host, instance):
        self.host, self.instance, self.stopped, self.ended = host, instance, False, False
        self.process = host.process

    @property
    def pid(self):
        return self.process.pid

    @property
    def exitcode(self):
        if self.is_alive():
            return None
        if self.ended:
            return 1
        return 0 if self.stopped else self.process.exitcode

    def is_alive(self):
        if self.stopped or self.process is not self.host.process:
            return False
        # A restartable instance reports its end; read the reports that are waiting.
        self.host.poll()
        return not self.stopped and self.process.is_alive()

    def terminate(self):
        self.host.remove(self)

    def join(self, timeout=None):
        self.host.join_instance(self, timeout)

    def kill(self):
        # A stop that did not finish ends every instance of the domain.
        if self.process is self.host.process:
            self.host.kill()


class DomainHost:
    """One domain process of one launcher. It runs in the launcher (root) only."""

    def __init__(self, domain, uid, gid):
        # The node domain keeps the launcher's identity: root in a real launch.
        if (not _known(domain) or not (_uid(uid) or domain == 'node' and uid == 0)
                or not _uid(gid) or domain == 'node' and uid != os.geteuid()):
            raise ProviderDenied(REFUSAL)
        self.domain, self.uid, self.gid = domain, uid, gid
        self.process = self.control = None
        self.live, self.removing = {}, {}

    @property
    def pid(self):
        return None if self.process is None else self.process.pid

    @property
    def exitcode(self):
        return None if self.process is None else self.process.exitcode

    def alive(self):
        return self.process is not None and self.process.is_alive()

    def _spawn(self):
        import multiprocessing
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            process = multiprocessing.get_context('spawn').Process(
                target=domain_process, args=(self.domain, self.uid, self.gid, child),
                name=f'{self.domain}-domain')
            process.start()
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()
        self.process, self.control = process, parent

    def _retire(self):
        """Forget a stopped process; refuse while one of its instances was not removed."""
        if self.process is None:
            return
        if self.process.is_alive():
            raise ProviderDenied(STOPPED)
        self.process.join(5)
        self.control.close()
        self.process = self.control = None
        if self.live or self.removing:
            for handle in (*self.live.values(), *self.removing.values()):
                handle.stopped = True
            self.live.clear()
            self.removing.clear()
            raise ProviderDenied(STOPPED)

    def start(self, entry, args, kwargs):
        if not admitted(self.domain, entry) or type(kwargs) is not dict:
            raise ProviderDenied(REFUSAL)
        extension = _extension_entry(entry)
        if extension is not None and 'ready' in extension:
            # An added entry loads its part here, so an entry whose part is absent refuses before the domain sees the
            # request.
            extension['ready']()
        if entry_identity(entry, args, (self.uid, self.gid)) != (self.uid, self.gid):
            raise ProviderDenied(REFUSAL)
        if not set(kwargs) <= entry_options(entry):
            raise ProviderDenied(REFUSAL)
        instance = entry_socket(entry, args)
        for handle in list(self.removing.values()):
            self.join_instance(handle, REPLY_SECONDS)
            if handle.instance in self.removing:
                self.kill()
                raise ProviderDenied(STOPPED)
        if self.process is not None and not self.process.is_alive():
            self._retire()
        if instance in self.live:
            raise ProviderDenied(REFUSAL)
        descriptors = []
        message = json.dumps({'op': 'add', 'instance': instance, 'entry': entry,
                              'args': _encode(list(args), descriptors),
                              'kwargs': _encode(dict(kwargs), descriptors)},
                             sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        if len(message) > MESSAGE_LIMIT:
            raise ProviderDenied(REFUSAL)
        if self.process is None:
            self._spawn()
        try:
            socket.send_fds(self.control, [message], descriptors)
        except OSError:
            raise ProviderDenied(STOPPED) from None
        reply = self._await(lambda value: value == {'op': 'add', 'instance': instance, 'ok': True}, REPLY_SECONDS)
        if reply is None:
            self.kill()
            raise ProviderDenied(STOPPED)
        handle = DomainInstance(self, instance)
        self.live[instance] = handle
        return handle

    def _reply(self, timeout):
        """Read one fixed JSON reply; never unpickle from the less privileged domain."""
        if not select.select([self.control], [], [], timeout)[0]:
            return None
        try:
            data = self.control.recv(REPLY_LIMIT + 1)
        except OSError:
            return False
        if not data:
            return False
        try:
            if len(data) > REPLY_LIMIT:
                raise ValueError
            value = _loads(data)
            if type(value) is not dict or value.get('ok') is not True or type(value.get('instance')) is not str:
                raise ValueError
            if value.get('op') == 'add' and set(value) == {'op', 'instance', 'ok'}:
                return value
            if (value.get('op') == 'ended' and set(value) == {'op', 'instance', 'ok', 'empty'}
                    and type(value['empty']) is bool
                    and (value['instance'] in self.live or value['instance'] in self.removing)):
                # A restartable instance ended; the domain and its other instances continue.
                # It can end while its remove is on the way: the domain then ignores the remove.
                handle = self.live.pop(value['instance'], None) or self.removing.pop(value['instance'])
                handle.stopped = handle.ended = True
                if value['empty'] and not self.live and not self.removing:
                    self.process.join(5)
                    if self.process.is_alive():
                        self.kill()
                    self._retire()
                return value
            if (value.get('op') == 'remove' and set(value) == {'op', 'instance', 'ok', 'empty'}
                    and type(value['empty']) is bool and value['instance'] in self.removing):
                handle = self.removing.pop(value['instance'])
                handle.stopped = True
                if value['empty'] and not self.live and not self.removing:
                    # The domain ends with its last instance.
                    self.process.join(5)
                    if self.process.is_alive():
                        self.kill()
                    self._retire()
                return value
            raise ValueError
        except (ValueError, UnicodeDecodeError):
            self.kill()
            raise ProviderDenied(STOPPED) from None

    def _await(self, accept, timeout):
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.control is not None:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return None
            value = self._reply(0.1 if remaining is None else min(0.1, remaining))
            if value is False:
                return None
            if value is None:
                if not self.process.is_alive():
                    return None
                continue
            if accept(value):
                return value
        return None

    def poll(self):
        """Read the reports that are waiting, with no wait."""
        while self.control is not None and self.process.is_alive():
            if not self._reply(0):
                return

    def remove(self, handle):
        if self.live.get(handle.instance) is not handle or not self.alive():
            return
        del self.live[handle.instance]
        self.removing[handle.instance] = handle
        message = json.dumps({'op': 'remove', 'instance': handle.instance}, sort_keys=True).encode()
        try:
            self.control.send(message)
        except OSError:
            pass

    def join_instance(self, handle, timeout=None):
        if self.removing.get(handle.instance) is not handle:
            return
        self._await(lambda value: value.get('op') == 'remove' and value['instance'] == handle.instance, timeout)

    def kill(self):
        if self.process is None:
            return
        if self.process.is_alive():
            self.process.kill()
        self.process.join(5)
        for handle in (*self.live.values(), *self.removing.values()):
            handle.stopped = True
        self.live.clear()
        self.removing.clear()
        self._retire()


class ServiceDomains:
    """The domain processes of one launcher: one for each domain that it names, with its (uid, gid)."""

    def __init__(self, **identities):
        uids = [identity[0] for identity in identities.values()]
        if len(set(uids)) != len(uids):
            raise ProviderDenied(REFUSAL)
        self.hosts = {name: DomainHost(name, *identity) for name, identity in identities.items()}

    def add(self, name, identity):
        """Add a domain whose identity the launcher knows only after its reservations."""
        if name in self.hosts or identity[0] in {host.uid for host in self.hosts.values()}:
            raise ProviderDenied(REFUSAL)
        self.hosts[name] = DomainHost(name, *identity)

    def has(self, domain):
        return domain in self.hosts

    def start(self, domain, entry, args, kwargs=None):
        if domain not in self.hosts:
            raise ProviderDenied(REFUSAL)
        return self.hosts[domain].start(entry, args, {} if kwargs is None else kwargs)


def launcher_domains(experiment):
    """The domain processes of a launcher: the node domain under the launcher's identity, and each further domain
    that a launch service names for it (its part ``further_domains``, ``{domain: (uid, gid)}``). A tree with extensions
    without the part refuses (``EditionRefused``)."""
    from workspaces.extensions import required_launch_part
    further = required_launch_part('further_domains')
    return ServiceDomains(node=(os.geteuid(), experiment.custody_uid),
                          **({} if further is None else further(experiment)))


class InstanceLines:
    """One shared log for the instances of one domain process.

    Each line starts with the instance name of the thread that wrote it: the thread name up to
    its first colon, or ``default`` for the main thread. Serial servers answer on their serving
    thread, so their lines carry their instance name.
    """

    def __init__(self, stream, default):
        self.stream, self.default = stream, default
        self._local, self._lock = threading.local(), threading.Lock()

    def write(self, text):
        thread = threading.current_thread()
        name = self.default if thread is threading.main_thread() else thread.name.split(':', 1)[0]
        start, parts = getattr(self._local, 'start', True), []
        for line in text.splitlines(True):
            if start:
                parts.append(name + ': ')
            parts.append(line)
            start = line.endswith('\n')
        self._local.start = start
        with self._lock:
            self.stream.write(''.join(parts))
            self.stream.flush()
        return len(text)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def prefix_instance_lines(default):
    sys.stdout, sys.stderr = InstanceLines(sys.stdout, default), InstanceLines(sys.stderr, default)


def broker_domain(experiment):
    """The launcher's model and effect broker domain, or None."""
    domains = selected_domains(experiment)
    return domains if domains is not None and domains.has('broker') else None


def selected_domains(experiment):
    value = getattr(experiment, 'service_domains', None)
    return value if isinstance(value, ServiceDomains) else None


# Domain side.

class InstanceStop(ServiceStop):
    """The per-instance stop of a domain thread. It installs no signal handler: the domain
    process holds the one ``ServiceStop`` on its main thread, and the domain loop calls
    ``request`` for a remove or a domain stop. ``run`` and the socket unlink are the
    ``ServiceStop`` ones."""

    def __init__(self):
        self.requested, self.requested_at = False, None
        self._lock, self._server = threading.Lock(), None

    def release(self):
        pass

    def request(self):
        with self._lock:
            if self.requested:
                return
            self.requested_at, self.requested = time.monotonic(), True
            server = self._server
        if server is not None:
            # ``shutdown`` waits for ``serve_forever``; the domain loop does not.
            threading.Thread(target=server.shutdown, name='instance-stop', daemon=True).start()

    def serve(self, server, poll_interval=0.1):
        with self._lock:
            if self.requested:
                return
            self._server = server
        try:
            server.serve_forever(poll_interval=poll_interval)
        finally:
            with self._lock:
                self._server = None


def entry_options(entry):
    extension = _extension_entry(entry)
    if extension is not None:
        return extension['options']
    if entry not in ENTRY_OPTIONS:
        # No entry of the core takes options that it does not name; an unknown entry refuses.
        raise ProviderDenied(REFUSAL)
    return ENTRY_OPTIONS[entry]


def _decode(value, descriptors, used):
    if type(value) is list:
        return [_decode(item, descriptors, used) for item in value]
    if type(value) is dict:
        if DESCRIPTOR in value:
            index = value[DESCRIPTOR]
            if (set(value) != {DESCRIPTOR} or type(index) is not int
                    or not 0 <= index < len(descriptors) or index in used):
                raise ProviderDenied(REFUSAL)
            used.add(index)
            return descriptors[index]
        if CAPABILITY in value:
            index = value[CAPABILITY]
            if (set(value) != {CAPABILITY, 'profile_sha256'} or type(index) is not int
                    or not 0 <= index < len(descriptors) or index in used):
                raise ProviderDenied(REFUSAL)
            used.add(index)
            from .runtime_postgresql_profile import protect_service_profile
            configuration = dict(profile_fd=descriptors[index], profile_sha256=value['profile_sha256'])
            protect_service_profile(configuration)
            return configuration
        return {key: _decode(item, descriptors, used) for key, item in value.items()}
    return value


class _Instance:
    def __init__(self, name, descriptors):
        self.name, self.descriptors = name, descriptors
        self.stop, self.thread, self.error, self.removing = InstanceStop(), None, None, False


class DomainServer:
    def __init__(self, domain, uid, gid, control, stop):
        self.domain, self.uid, self.gid, self.control, self.stop = domain, uid, gid, control, stop
        self.instances = {}
        self.ended = set()
        self.emptied = False

    def run(self):
        failed = False
        try:
            while not self.stop.requested and not failed and not self.emptied:
                if select.select([self.control], [], [], 0.1)[0] and not self._receive():
                    break  # The launcher closed its end.
                failed = self._reap()
        except Exception as error:
            failed = True
            print(f'{time.strftime("%H:%M:%S")} {self.domain} domain stopped: {type(error).__name__}',
                  file=sys.stderr, flush=True)
        finally:
            for instance in self.instances.values():
                instance.stop.request()
            for instance in self.instances.values():
                if instance.thread is not None:
                    instance.thread.join()
                failed = failed or instance.error is not None
                self._close(instance)
        return 1 if failed else 0

    @staticmethod
    def _close(instance):
        for descriptor in instance.descriptors:
            try:
                os.close(descriptor)
            except OSError:
                pass
        instance.descriptors = ()

    def _send(self, value):
        self.control.send(json.dumps(value, sort_keys=True, separators=(',', ':')).encode())

    def _receive(self):
        data, descriptors, flags, _ = socket.recv_fds(self.control, MESSAGE_LIMIT + 1, MAX_DESCRIPTORS)
        if not data and not descriptors:
            return False
        try:
            if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(data) > MESSAGE_LIMIT:
                raise ProviderDenied(REFUSAL)
            request = _loads(data)
            if type(request) is not dict or type(request.get('instance')) is not str:
                raise ProviderDenied(REFUSAL)
            if request.get('op') == 'remove' and set(request) == {'op', 'instance'} and not descriptors:
                instance = self.instances.get(request['instance'])
                if instance is None and request['instance'] in self.ended:
                    # It ended and reported it before this remove came.
                    self.ended.discard(request['instance'])
                    return True
                if instance is None or instance.removing:
                    raise ProviderDenied(REFUSAL)
                instance.removing = True
                instance.stop.request()
                return True
            if request.get('op') != 'add' or set(request) != {'op', 'instance', 'entry', 'args', 'kwargs'}:
                raise ProviderDenied(REFUSAL)
            name = self._add(request, descriptors)
            descriptors = ()  # The instance owns them now.
            self._send({'op': 'add', 'instance': name, 'ok': True})
            return True
        finally:
            for descriptor in descriptors:
                os.close(descriptor)

    def _add(self, request, descriptors):
        entry, name = request['entry'], request['instance']
        if not admitted(self.domain, entry) or name in self.instances:
            raise ProviderDenied(REFUSAL)
        used = set()
        args = _decode(request['args'], descriptors, used)
        kwargs = _decode(request['kwargs'], descriptors, used)
        if (used != set(range(len(descriptors))) or type(args) is not list or type(kwargs) is not dict
                or entry_identity(entry, args, (self.uid, self.gid)) != (self.uid, self.gid)
                or entry_socket(entry, args) != name or not set(kwargs) <= entry_options(entry)):
            raise ProviderDenied(REFUSAL)
        target = _target(entry, args)
        instance = _Instance(name, descriptors)
        instance.restartable = (_extension_entry(entry) or {}).get('restartable') is True
        self.ended.discard(name)

        def serve():
            try:
                target(instance.stop, *args, **kwargs)
            except BaseException as error:
                instance.error = error
                import traceback
                traceback.print_exc(file=sys.stderr)
                sys.stderr.flush()
        sock_path, route = split_endpoint(name)
        label = route or Path(sock_path).parent.name
        instance.thread = threading.Thread(target=serve, name=f'{entry}:{label}', daemon=True)
        instance.thread.start()
        self.instances[name] = instance
        return name

    def _reap(self):
        for name, instance in list(self.instances.items()):
            if instance.thread.is_alive():
                continue
            if instance.restartable and not instance.removing:
                # The launcher restarts it with backoff; the other instances continue.
                print(f'{time.strftime("%H:%M:%S")} {self.domain} domain: instance '
                      f'{Path(name).parent.name}/{Path(name).name} ended', file=sys.stderr, flush=True)
                self._close(instance)
                del self.instances[name]
                self.ended.add(name)
                self.emptied = not self.instances
                self._send({'op': 'ended', 'instance': name, 'ok': True, 'empty': self.emptied})
                continue
            if instance.error is not None or not instance.removing:
                # A serving thread that ended without a remove request stops the whole domain.
                print(f'{time.strftime("%H:%M:%S")} {self.domain} domain stopped: instance '
                      f'{Path(name).parent.name}/{Path(name).name} ended', file=sys.stderr, flush=True)
                return True
            self._close(instance)
            del self.instances[name]
            self.emptied = not self.instances
            self._send({'op': 'remove', 'instance': name, 'ok': True, 'empty': self.emptied})
        return False


def _target(entry, args):
    """The instance function of an entry; each takes its stop first, then the entry's arguments."""
    extension = _extension_entry(entry)
    if extension is not None:
        # An added entry checks its arguments and gives its instance function. A further domain process read the
        # launch registry before it dropped privileges (``preload``).
        target = extension['target'](args)
    elif entry == 'model-authority':
        from .model_provider_key_runtime import authority_instance as target
    elif entry == 'admin-round':
        from .service_instances import serve_admin_round_instance as target
    elif entry == 'model-selection':
        from .service_instances import serve_model_selection_instance as target
    elif entry == 'connector-services':
        from .connector_host import connector_services_instance as target
    elif entry == 'network-observation':
        if (type(args[2]) is not list or not args[2] or not all(_uid(uid) for uid in args[2])
                or type(args[4]) is not int):
            raise ProviderDenied(REFUSAL)
        from .service_instances import serve_network_observation_instance as target
        args[0] = Path(args[0])
    else:
        raise ProviderDenied(REFUSAL)
    return target


def preload(domain):
    """The modules that the ``domain`` process loads before it drops privileges: the modules that a launch service
    names (its part ``domain_preload``), then the open ``PRELOAD`` modules. The node domain keeps the launcher's
    identity and asks no registry; for the other domains the call also reads the registry that ``_target`` uses after
    the drop."""
    if domain == 'node':
        return PRELOAD[domain]
    from workspaces.extensions import launch_part
    preload = launch_part('domain_preload')
    return (*(() if preload is None else tuple(preload(domain))), *PRELOAD.get(domain, ()))


def domain_process(domain, uid, gid, control):
    """Spawn target: drop to the domain identity once, then serve the instances the launcher adds.

    The node domain keeps the launcher's uid and drops no privilege."""
    import importlib
    import resource
    if not _known(domain) or not (_uid(uid) or domain == 'node' and uid == 0) or not _uid(gid):
        raise ProviderDenied(REFUSAL)
    if domain == 'node' and (os.getuid() != uid or os.geteuid() != uid):
        raise ProviderDenied(REFUSAL)
    for module in preload(domain):
        try:
            importlib.import_module(module)
        except ImportError as error:
            print(f'{domain} domain preload skipped {module}: {type(error).__name__}', file=sys.stderr, flush=True)
    if domain == 'broker':
        # The model registry and the Admin assistant round read named parts of the providers registry, and the model
        # registry reads its node document entries through the hooks registry, so both registries load before the
        # drop too. A launch service names the modules of its parts (``domain_preload``).
        from .extensions import registry
        registry('providers'), registry('hooks')
    # The foreground controller owns Ctrl-C and stops services after fencing.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    if domain == 'broker':
        # The connector services and the probe-only model registry removed it before; the
        # broker holds no control-plane database capability or secret.
        from .env import strip_control_plane_environment
        strip_control_plane_environment(os.environ)
    # The node domain takes the group of the launcher's services, and keeps root.
    os.setgroups([gid])
    os.setgid(gid)
    if domain != 'node':
        os.setuid(uid)
    with ServiceStop() as stop:
        code = DomainServer(domain, uid, gid, control, stop).run()
    control.close()
    if code:
        sys.exit(code)
