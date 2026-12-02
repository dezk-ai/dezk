"""World construction and generation-bound process control for the generation-scoped ADR 0026 egress stack.

`GenerationEgressServices` starts, checks and fences the closed service stack of one generation.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

from . import browser_network
from .address_egress import AddressEgressAuditStore
from .firecracker import ProviderDenied
from .hostname_dns import PublicDNSResolver, PublicDNSResolverError
from .hostname_egress_generation_policy import GenerationHostnamePolicyStore, GenerationPolicyLifecycle
from .hostname_egress_namespace import NamespacePacketBoundary
from .hostname_egress_runtime import (
    HostnameEgressLifecycle,
    HostnameEgressSupervisor,
    checked_context,
    component_receipt,
    launch_mode,
)
from .hostname_policy_binding import HostnamePolicyBindingStore
from .network_observation_selection import observation_configuration
from .network_observation import STORE_FILE as OBSERVATION_STORE_FILE
from .unix_peer import peer_credentials


MAX_RECORD_BYTES = 8192


def process_identity(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        if fields[0] == "Z":
            return None
        return {
            "pid": pid,
            "start": fields[19],
            "network_namespace": os.stat(f"/proc/{pid}/ns/net").st_ino,
        }
    except (FileNotFoundError, ProcessLookupError, ValueError, IndexError):
        return None


def service_process_exists(script, config):
    """Find a closed-service process even when its durable pid record is gone."""
    expected = (os.fsencode(script), os.fsencode(config))
    try:
        processes = list(Path('/proc').iterdir())
    except OSError as exc:
        raise ProviderDenied('Hostname egress service absence is unconfirmed.') from exc
    for process in processes:
        if not process.name.isdecimal():
            continue
        try:
            arguments = (process / 'cmdline').read_bytes().split(b'\0')
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as exc:
            raise ProviderDenied('Hostname egress service absence is unconfirmed.') from exc
        if len(arguments) >= 4 and tuple(arguments[-3:-1]) == expected:
            return True
    return False


def terminate_process(current):
    descriptor = os.pidfd_open(current["pid"])
    try:
        if process_identity(current["pid"]) != current:
            raise ProviderDenied("Hostname egress service identity changed.")
        signal.pidfd_send_signal(descriptor, signal.SIGKILL)
    finally:
        os.close(descriptor)


# The kernel's sockaddr_un holds at most 107 path bytes and a terminating zero.
MAX_UNIX_PATH_BYTES = 107


@contextmanager
def unix_address(path):
    """Yield an AF_UNIX address for ``path`` that fits the kernel limit.

    The health socket is under the world's state root, and a long root name made the path
    longer than 107 bytes, so the service could not bind it. A path that fits is used as it is,
    so a world with a short root keeps its exact addresses. A longer path goes through a
    descriptor of its directory, ``/proc/self/fd/<n>/<name>``; the socket file stays at ``path``.
    """
    path = Path(path)
    if len(os.fsencode(path)) <= MAX_UNIX_PATH_BYTES:
        yield str(path)
        return
    directory = os.open(path.parent, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        address = f"/proc/self/fd/{directory}/{path.name}"
        if len(os.fsencode(address)) > MAX_UNIX_PATH_BYTES:
            raise ProviderDenied("Hostname egress health socket name is too long.")
        yield address
    finally:
        os.close(directory)


def health_receipt(context, current, path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection, unix_address(path) as address:
        connection.settimeout(0.1)
        connection.connect(address)
        peer = peer_credentials(connection)
        if peer[0] != current["pid"] or peer[1] != os.geteuid():
            raise ProviderDenied("Hostname egress readiness peer conflicts.")
        nonce = uuid4().hex
        connection.sendall(nonce.encode("ascii"))
        value = json.loads(connection.recv(4096))
    return value, nonce


def remove_stale_health(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise ProviderDenied("Private hostname egress health socket required.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe, unix_address(path) as address:
        probe.settimeout(0.1)
        if probe.connect_ex(address) == 0:
            raise ProviderDenied("Hostname egress health listener remains active.")
    path.unlink()


def _private(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise ProviderDenied("Private hostname egress service record required.")


def write_record(path, value, *, sync=True):
    """Replace a private JSON record; the temporary is removed on any failure,
    so a failed write never leaves an O_EXCL name that refuses every later one."""
    temporary = path.with_name(path.name + ".new")
    descriptor = os.open(
        temporary,
        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        with os.fdopen(descriptor, "w") as output:
            # The file object owns the descriptor now and closes it; closing
            # the number again could close another thread's reused one.
            descriptor = None
            json.dump(value, output, sort_keys=True, separators=(",", ":"))
            output.flush()
            if sync:
                os.fsync(output.fileno())
        os.replace(temporary, path)
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise
    _private(path)


_write = write_record


def _read(path):
    _private(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        raw = os.read(descriptor, MAX_RECORD_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(raw) > MAX_RECORD_BYTES:
        raise ProviderDenied("Hostname egress service record exceeds its bound.")
    try:
        return json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise ProviderDenied("Hostname egress service record is invalid.") from exc


def _context(value):
    checked_context(value, "Invalid hostname egress service context.")
    return value


# The closed service sets PR_SET_PDEATHSIG, which follows the thread that forks it, not the process.
# A computer booted on a turn's own thread (ADR 0300) lost its DNS when that turn ended, as a
# deferred boot did before. Every start forks on this one thread, which lives with the process.
_SPAWNER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='egress-spawn')


class GenerationEgressServices:
    """Own one closed DNS and gateway process for an exact generation."""

    def __init__(self, root, *, script=None, clock=time.monotonic,
                 identity=process_identity, popen=subprocess.Popen,
                 terminate=terminate_process, health=health_receipt,
                 clear_health=remove_stale_health, dns_configuration=None,
                 address_configuration=None, process_exists=service_process_exists, observation_profile_fd=None, records_parent=None,
                 connector_proxy=None):
        self._select(records_parent)
        self.root = Path(root)
        info = self.root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ProviderDenied("Private hostname egress service root required.")
        self.script = Path(script or (
            Path(__file__).resolve().parents[1] / "scripts/hostname_egress_closed_service.py"
        ))
        if (not callable(clock) or not callable(identity) or not callable(popen)
                or not callable(terminate) or not callable(health)
                or not callable(clear_health)
                or not callable(process_exists)
                or (dns_configuration is not None
                    and not callable(dns_configuration))
                or (address_configuration is not None
                    and not callable(address_configuration))):
            raise ProviderDenied("Hostname egress service dependency unavailable.")
        self.clock = clock
        self.identity = identity
        self.popen = popen
        self.terminate = terminate
        self.health = health
        self.clear_health = clear_health
        self.process_exists = process_exists
        self.dns_configuration = dns_configuration
        self.address_configuration = address_configuration
        # ADR 0230: the connector service's route proxy socket every generation's gateway binds to.
        if connector_proxy is not None:
            from .connector_proxy_stream import gateway_configuration
            gateway_configuration({"socket": connector_proxy})
        self.connector_proxy = connector_proxy
        self.observation_profile_fd = observation_profile_fd
        if observation_profile_fd is not None:
            from .network_observation_database import read_observation_profile
            read_observation_profile(observation_profile_fd)
        self.processes = {}
        # Cold current-PostgreSQL startup checks several protected stores before
        # it opens the health socket. This is one finite budget per child.
        self.startup_deadlines = {}

    def _select(self, records_parent):
        """Each child reads this host's selected PostgreSQL hostname state (issue 461); a subclass can give its
        children another source of their state."""
        if records_parent is None:
            raise ProviderDenied("Selected current hostname capability required.")
        self.hostname_records = records_parent

    def _state_source(self, context):
        """The configuration key that names a child's hostname state."""
        return {'hostname_database': self.hostname_records.child_selection(context)}

    def _child_channel(self, context, environment):
        """The protected hostname channel of a child in its environment, and the descriptors that it passes."""
        from .hostname_state import ENVIRONMENT
        channel = self.hostname_records.launch_channel(context)
        environment[ENVIRONMENT] = json.dumps(channel, sort_keys=True, separators=(',', ':'))
        # The selected groups only; the open edition's channel names the state group alone.
        return tuple(profile['profile_fd'] for profile in channel['profiles'].values())

    def _paths(self, context):
        prefix = self.root / context["context_digest"][:32]
        return (
            prefix.with_suffix(".config"),
            prefix.with_suffix(".pid"),
            prefix.with_suffix(".sock"),
        )

    def dns_counts(self, context):
        """Return the generation's recorded DNS question counts, or None before any.

        The service writes them beside its pid record before and after each
        question; they outlive the process so an unmapped hostname can be told
        from a guest that never asked."""
        context = _context(context)
        _config, record, _health = self._paths(context)
        path = record.with_suffix(".dns")
        if not path.exists():
            return None
        value = _read(path)
        if (not isinstance(value, dict) or set(value) != {"context_digest", "dns", "pending"}
                or value["context_digest"] != context["context_digest"]
                or not isinstance(value["dns"], dict) or type(value["pending"]) is not bool):
            raise ProviderDenied("Hostname egress DNS counts are invalid.")
        return value

    def _configuration(self, context):
        config, _record, health = self._paths(context)
        value = {
            "schema": 1,
            "context": context,
            "namespace": browser_network.namespace({
                "owner": context["owner"], "generation": context["generation"]}),
            "health_socket": str(health),
            "parent": self.identity(os.getpid()),
        }
        value.update(self._state_source(context))
        if self.dns_configuration is not None:
            value["dns"] = self.dns_configuration(context)
        if self.address_configuration is not None:
            value["address"] = self.address_configuration(context)
        if self.connector_proxy is not None:
            value["connector_proxy"] = {"socket": self.connector_proxy}
        return config, value

    def _current(self, context):
        config, record, _health = self._paths(context)
        if not record.exists():
            return None
        value = _read(record)
        if (not isinstance(value, dict) or set(value) != {"context_digest", "process"}
                or value["context_digest"] != context["context_digest"]):
            raise ProviderDenied("Hostname egress service identity conflicts.")
        current = self.identity(value["process"].get("pid"))
        if current is None or current["start"] != value["process"].get("start"):
            return None
        if current != value["process"]:
            raise ProviderDenied("Hostname egress service moved namespaces.")
        if not config.exists():
            raise ProviderDenied("Live hostname egress service lost its configuration.")
        return current

    def start(self, context):
        context = _context(context)
        current = self._current(context)
        if current is not None:
            raise ProviderDenied("Hostname egress service is already running.")
        config, configuration = self._configuration(context)
        if config.exists():
            if _read(config) != configuration:
                raise ProviderDenied("Hostname egress service configuration conflicts.")
        else:
            _write(config, configuration)
        name = configuration["namespace"]
        try:
            # The service's own log, private beside its configuration: refused
            # streams and relay failures were invisible (2026-10-03).
            log = os.open(config.with_suffix(".log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                environment = dict(os.environ)
                descriptors = (() if self.observation_profile_fd is None else (self.observation_profile_fd,))
                descriptors += self._child_channel(context, environment)
                self.startup_deadlines[context['context_digest']] = self.clock() + 15
                process = _SPAWNER.submit(
                    self.popen,
                    [sys.executable, str(self.script), str(config)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                    start_new_session=True,
                    pass_fds=descriptors,
                    env=environment,
                ).result()
            finally:
                os.close(log)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderDenied("Hostname egress service startup failed.") from exc
        self.processes[context["context_digest"]] = process
        return component_receipt(context, "services-started")

    def ready(self, context, *, deadline=None):
        context = _context(context)
        _config, _record, health = self._paths(context)
        own_deadline = self.startup_deadlines.get(context['context_digest'], self.clock() + 2)
        deadline = min(own_deadline, deadline) if deadline is not None else own_deadline
        while True:
            if self.clock() >= deadline:
                raise ProviderDenied("Hostname egress service readiness deadline expired.")
            try:
                current = self._current(context)
                if current is None:
                    raise ProviderDenied("Hostname egress service process is absent.")
                value, nonce = self.health(context, current, health)
                expected = {**component_receipt(context, "services-ready"), "nonce": nonce}
                if value != expected:
                    raise ProviderDenied("Hostname egress readiness receipt conflicts.")
                self.startup_deadlines.pop(context['context_digest'], None)
                return component_receipt(context, "services-ready")
            except (OSError, ValueError, ProviderDenied) as exc:
                if self.clock() >= deadline:
                    raise ProviderDenied("Hostname egress service readiness failed.") from exc
                time.sleep(0.02)

    def stop(self, context):
        context = _context(context)
        config, record, health = self._paths(context)
        current = self._current(context)
        if current is not None:
            try:
                self.terminate(current)
            except (OSError, ProviderDenied) as exc:
                raise ProviderDenied("Hostname egress service termination failed.") from exc
        deadline = self.clock() + 2
        while self._current(context) is not None:
            if self.clock() >= deadline:
                raise ProviderDenied("Hostname egress service termination is unconfirmed.")
            time.sleep(0.02)
        process = self.processes.pop(context["context_digest"], None)
        if process is not None:
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired as exc:
                raise ProviderDenied("Hostname egress child reap is unconfirmed.") from exc
        address = self._stopped_address(context, config, record, health)
        if address is not None:
            audit = AddressEgressAuditStore(
                Path(address["state_root"]) / "address-connections.sqlite3",
                records=self.hostname_records.generation_records(
                    self.hostname_records.current_enrollment(context), context, 'address-audit'))
            try:
                audit.fence_pending()
            finally:
                audit.close()
        self.clear_health(health)
        self.startup_deadlines.pop(context['context_digest'], None)
        return component_receipt(context, "services-stopped")

    def _stopped_address(self, context, config, record, health):
        """The address configuration whose pending attempts a stop fences, or None, once the child is gone."""
        if config.exists():
            return _read(config).get("address")
        # A prepared generation can be fenced before start() has written
        # any service record.  Missing records alone prove nothing: the
        # supervisor withdraws packets first, and this check also refuses
        # a remaining pid record, health socket, or matching process.
        if record.exists() or health.exists() or self.process_exists(self.script, config):
            raise ProviderDenied('Hostname egress service absence is unconfirmed.')
        # A never-enrolled generation has no address-audit namespace.
        # Only the retained retirement floor plus physical service absence
        # permits this branch; a missing namespace alone still refuses.
        unenrolled = self.hostname_records.retired_unenrolled_generation(context)
        # An enrollment that committed but was never acknowledged gave no child its
        # capability (child_selection needs a completed receipt), so no service wrote to its
        # address audit. It stays pending for explicit reconciliation; the fence goes on.
        return (self.address_configuration(context)
                if self.address_configuration is not None and not unenrolled
                and not self.hostname_records.pending_enrollment(context) else None)

    def absent(self, context):
        context = _context(context)
        config, _record, health = self._paths(context)
        if (self._current(context) is not None or health.exists()
                or self.process_exists(self.script, config)):
            raise ProviderDenied("Hostname egress service absence is unconfirmed.")
        return component_receipt(context, "services-absent")


def _directory(path):
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ProviderDenied("Private hostname egress world directory required.")
    return path


def world_layout(root, *, policy_source=None, resolver_endpoints=None, mapping_capacity=4096,
                 observation_profile_fd=None):
    """The checked directories and the child configurations of one egress world under `root`."""
    if resolver_endpoints is not None:
        if policy_source is None:
            raise ProviderDenied("Public hostname DNS requires a policy source.")
        try:
            PublicDNSResolver(resolver_endpoints)
            if type(mapping_capacity) is not int or not 1 <= mapping_capacity <= 65536:
                raise PublicDNSResolverError("Invalid mapping capacity.")
        except PublicDNSResolverError as exc:
            raise ProviderDenied("Public hostname DNS configuration is invalid.") from exc
    root = _directory(Path(root))
    if policy_source is None and observation_profile_fd is not None:
        raise ProviderDenied('Observation credentials require the observation writer lifecycle.')
    observation = (observation_configuration(root / OBSERVATION_STORE_FILE, observation_profile_fd)
                   if policy_source is not None else {})
    layout = SimpleNamespace(root=root, supervisor_root=_directory(root / "supervisor"),
                             service_root=_directory(root / "services"), policy_path=None, binding_path=None,
                             audit_path=None, dns_configuration=None, address_configuration=None)
    if policy_source is None:
        return layout
    policy_root = _directory(root / "policies")
    binding_root = _directory(root / "bindings")
    policy_path = layout.policy_path = policy_root / "generation-policies.sqlite3"
    binding_path = layout.binding_path = binding_root / "window-bindings.sqlite3"
    # The file names stay as logical store names; no file at these paths is opened.
    audit_root = _directory(root / "window-audit")
    audit_path = layout.audit_path = audit_root / "reservations.sqlite3"
    transport_root = _directory(root / "transport")

    # ADR 0120 observe mode: the node store every generation reports to.
    # It sits in the world root, outside the generation roots a fence prunes.
    def address_configuration(context):
        state_root = _directory(
            transport_root / context["context_digest"][:32])
        return {
            "schema": 1,
            "context": context,
            "generation_policy_store": str(policy_path.resolve()),
            "binding_store": str(binding_path.resolve()),
            "window_audit_store": str(audit_path.resolve()),
            "state_root": str(state_root.resolve()),
            **observation,
        }
    layout.address_configuration = address_configuration

    if resolver_endpoints is not None:
        def dns_configuration(context):
            state_root = _directory(
                transport_root / context["context_digest"][:32])
            return {
                "schema": 1,
                "context": context,
                "generation_policy_store": str(policy_path.resolve()),
                "binding_store": str(binding_path.resolve()),
                "window_audit_store": str(audit_path.resolve()),
                "state_root": str(state_root.resolve()),
                "resolver_endpoints": resolver_endpoints,
                "mapping_capacity": mapping_capacity,
                **observation,
            }
        layout.dns_configuration = dns_configuration
    return layout


def build_hostname_egress(root, *, mode, policy_source=None,
                          resolver_endpoints=None, mapping_capacity=4096, observation_profile_fd=None, records_parent=None,
                          enroll=False, connector_proxy=None):
    """Build one host-owned lifecycle shared by generations in this world."""
    mode = launch_mode(mode)
    if records_parent is None:
        # Issue 461: the world runs only on the selected PostgreSQL hostname state.
        raise ProviderDenied("Selected current hostname capability required.")
    records_parent.require_world(root)
    layout = world_layout(root, policy_source=policy_source, resolver_endpoints=resolver_endpoints,
                          mapping_capacity=mapping_capacity, observation_profile_fd=observation_profile_fd)
    store = bindings = window_audit = None
    if policy_source is not None:
        store = GenerationHostnamePolicyStore(layout.policy_path, records=records_parent.world_records('policy'))
        bindings = HostnamePolicyBindingStore(layout.binding_path, records=records_parent.world_records('bindings'))
        window_audit = records_parent.open_window_store(layout.audit_path)
    packets = NamespacePacketBoundary()
    services = GenerationEgressServices(
        layout.service_root,
        dns_configuration=layout.dns_configuration,
        address_configuration=layout.address_configuration,
        observation_profile_fd=observation_profile_fd,
        records_parent=records_parent,
        connector_proxy=connector_proxy,
    )
    prepare=None
    if enroll:
        # ADR 0228 rule 7: the trusted parent enrolls each generation it starts; it writes no audit record.
        def prepare(context):
            records_parent.prepare_generation(context,capacity=mapping_capacity)
    supervisor = HostnameEgressSupervisor(
        layout.supervisor_root, packets=packets, services=services, records_parent=records_parent,
        prepare_generation=prepare)
    runtime = HostnameEgressLifecycle(supervisor, mode=mode)
    if policy_source is None:
        return runtime
    return GenerationPolicyLifecycle(
        runtime, store, policy_source, binding_store=bindings,
        window_audit_store=window_audit,
        world_root=layout.root, records_parent=records_parent)
