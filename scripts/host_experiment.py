#!/usr/bin/env python3
"""docs/editions.md: the single-host launcher's host harness.

``HostExperiment`` checks the run and state roots, reserves the service identities, makes the service
directories, puts the launcher in its no-swap process group, issues the run's TLS certificates and stops and
cleans up the services. Its ``setup`` is a template: this edition starts no key service, and a consumer that names
the audit socket reaches NullAudit, which keeps no record.

The ``experiment_class`` part of a launch service selects the class of a start: a subclass adds its own services
through the hooks of this class. This file does not cover those services.
The identity reservations and the process group are application guards, not security boundaries.
"""
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import resource
import signal
import stat
import subprocess
import sys
import time
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from workspaces.service_identities import IdentityReservations, UID_EXCLUSION_ENV, format_uid_exclusions
from workspaces.firecracker import JailerBackend, ProviderDenied
from workspaces.edition import launch_edition_of

_UNSET = object()

try:
    from host_support import private_file
except ImportError:
    from scripts.host_support import private_file


def pki(root, roles, days=1):
    """Issue the run's CA and one certificate for each ``(role, directory, uid)`` of ``roles`` under ``root``.

    ``root`` may be a state root (ADR 0043): a durable state root keeps its CA and certificates for its lifetime.
    The web listener of both editions serves the ``server`` certificate (``kms/tls.pem``); a harness of an extension
    adds the client certificates of its own services (``HostExperiment.pki_roles``).
    """
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Dezk install CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=days))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))
    private_file(root / "ca.pem", ca.public_bytes(serialization.Encoding.PEM))
    (root / "ca.pem").chmod(0o644)
    for role, directory, uid in roles:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, role)]))
                .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=days))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH if role == "server"
                                                     else ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False))
        if role == "server":
            cert = cert.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        cert = cert.sign(ca_key, hashes.SHA256())
        private_file(root / directory / "tls.pem", cert.public_bytes(serialization.Encoding.PEM), uid)
        private_file(root / directory / "tls.key", key.private_bytes(serialization.Encoding.PEM,
                     serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), uid)
    # CA signing key is not persisted in this diagnostic profile.


class RecordedAllocations:
    """The service uids that an open state root records, per reservation tag (``service-uids.json``).

    A start reserves exactly the recorded uids of a tag, even if a lower uid is free, and refuses if one of them is
    held or is not a candidate. A tag that the state root does not record takes the first free candidates, as each
    earlier release did, so an upgrade and a rollback select the same uids. The record is written only after the
    services of a start have their identities (``complete``), so a start that fails before then records nothing.
    The choice of a uid is an application guard, not a security boundary.
    """

    NAME = 'service-uids.json'

    def __init__(self, state, identities, *, tag_suffix):
        self.path, self.identities, self.tag_suffix = Path(state) / self.NAME, identities, tag_suffix
        self.recorded, self.chosen = self._read(), {}

    def _read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, 'rb') as source:
            info = os.fstat(source.fileno())
            if info.st_uid != os.geteuid() or info.st_mode & 0o077 or not stat.S_ISREG(info.st_mode):
                raise RuntimeError(f'The service uid record {self.path} must be a private file of the start user.')
            try:
                value = json.loads(source.read(65536))
            except ValueError:
                value = None
        uids = [uid for entry in value.values() for uid in entry] if type(value) is dict else None
        if (uids is None or any(type(tag) is not str or not 1 <= len(tag) <= 64 or type(entry) is not list
                                or not 1 <= len(entry) <= 16 for tag, entry in value.items())
                or any(type(uid) is not int or not 0 < uid < 2**31 for uid in uids) or len(set(uids)) != len(uids)):
            raise RuntimeError(f'The service uid record {self.path} is malformed.')
        return value

    def reserve(self, candidates, count, *, tag):
        candidates = list(candidates)
        recorded = self.recorded.get(tag)
        if recorded is None:
            chosen = self.identities.reserve(candidates, count, tag=tag + self.tag_suffix)
        else:
            outside = [uid for uid in recorded if uid not in candidates]
            if len(recorded) != count or outside:
                raise RuntimeError(f"The state root records uids {recorded} for '{tag}', which this start cannot "
                                   f"reserve: it needs {count} uid(s) from its candidates"
                                   + (f', and {outside[0]} is not one.' if outside else '.'))
            try:
                chosen = self.identities.reserve(recorded, count, tag=tag + self.tag_suffix)
            except ProviderDenied as error:
                raise RuntimeError(f"The state root records uids {recorded} for '{tag}', and one of them is held. "
                                   f"Stop what holds it and start again. {error}") from error
        self.chosen[tag] = list(chosen)
        return chosen

    def complete(self):
        """Record the uids of this start for each tag that the state root does not record yet."""
        merged = {**self.chosen, **self.recorded}
        if merged == self.recorded:
            return
        temporary = self.path.with_name(f'.{self.NAME}.{os.getpid()}')
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(fd, 'w') as output:
                json.dump(merged, output, sort_keys=True)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        self.recorded = merged


class HostExperiment:
    def __init__(self, args):
        self.args, self.root = args, args.root.absolute()
        creation = None
        if getattr(args, 'fresh_current_creation', None) is not None:
            from scripts.current_database_creation import requested_creation
            creation = requested_creation(args)
        if os.geteuid() != 0:
            raise RuntimeError("Trusted root host invocation required.")
        if self.root.exists():
            raise RuntimeError("Use a fresh private experiment root.")
        # ADR 0043: with a state root, the services' durable state lives there
        # and is reopened; the run root holds only this run's sockets, logs,
        # jails and scratch. Without one, the run root is the state root, as
        # for every qualification run.
        state = getattr(args, "state_root", None)
        self.state = Path(state).absolute() if state else self.root
        self.reopen = state is not None and self.initialised_state()
        # Existing provider constructor validates root-owned path ancestry.
        JailerBackend(self.root, args.artifacts)
        self.root.chmod(0o711)
        if self.state != self.root:
            if not self.reopen and self.state.exists() and any(self.state.iterdir()):
                prepared = creation is not None and creation._allow_uninitialized_state(self.state)
                if not prepared:
                    raise RuntimeError("State root exists but was never initialised; use an empty or an initialised one.")
            self.state.mkdir(mode=0o711, exist_ok=True)
            self.state.chmod(0o711)
            JailerBackend(self.state, args.artifacts)
        self.verify_services()
        # Reserved under the short host allocation lock so concurrent fixtures on
        # this host never share a service identity; released at cleanup.
        self.identities = IdentityReservations()
        self.reserved_uids = []
        self.cleanup_callbacks = []
        self.processes = {}
        self.servers = []
        self.group = None
        self._apply_uid_exclusion()
        try:
            # The source of the service identities of this start, where it is not the host reservations.
            self.allocations = self.select_allocations()
            # The 'custody' tag and the three identities stay as they were, so existing worlds keep their
            # allocations in both editions.
            self.kms_uid, self.custody_uid, self.audit_uid = self.reserve(
                range(300000, 400000), 3, tag="custody")
            # The kms directory holds the run's server certificate, which the web listener serves.
            for name, uid in (("kms", self.kms_uid), ("custody", self.custody_uid), ("audit", self.audit_uid), ("operator", 0)):
                path = self.state / name
                path.mkdir(mode=0o700, exist_ok=True)
                self.own(path, uid)
            (self.root / "run").mkdir(mode=0o711)
            # A service-level umask of 0077 must not remove traversal needed by
            # separately owned socket services. Private state stays mode 0700.
            (self.root / "run").chmod(0o711)
            for name, uid in (("audit", self.audit_uid), ("custody", self.custody_uid)):
                path = self.root / "run" / name
                path.mkdir(mode=0o750)
                os.chown(path, uid, self.custody_uid)
                path.chmod(0o750)
            self.prepare_directories()
            self.harness_stage('bound')
            if creation is not None:creation._bind_experiment(self)
            self._fresh_current_creation = creation
        except BaseException as primary:
            self._restore_uid_exclusion()
            # No service starts in this constructor. Keep retained paths for
            # inspection, but do not strand this failed caller's reservations.
            if self.reserved_uids:
                try:
                    self.identities.release(tuple(self.reserved_uids))
                    self.reserved_uids.clear()
                except BaseException as cleanup:
                    primary.add_note('Experiment reservation cleanup also failed: ' + type(cleanup).__name__)
                    raise primary from cleanup
            raise

    def initialised_state(self):
        """docs/editions.md: an open world's prepared control-plane profile marks it as initialised."""
        return (launch_edition_of(self.args) == 'open'
                and (self.state / 'profiles' / 'control-plane.json').exists())

    def verify_services(self):
        """Check the further host services of the start before any reservation; this edition has none."""

    def select_allocations(self):
        """The source of the service identities of this start other than the host reservations, or None; a harness
        of an extension gives its own. A start with a state root reserves the uids that the state root records
        (``RecordedAllocations``); a start without a state root has none."""
        if self.state == self.root:
            return None
        return RecordedAllocations(self.state, self.identities, tag_suffix=f':{self.root}')

    def record_allocations(self):
        """After the services of the start have their identities: record the uids that the state root does not record
        yet. The class test runs in this module, which made the source, whichever name the start loaded it under."""
        source = getattr(self, 'allocations', None)
        if isinstance(source, RecordedAllocations):
            source.complete()

    def harness_stage(self, stage, error=None):
        """A stage of this harness: ``bound`` (at the end of the constructor), ``cleanup`` (when cleanup begins),
        ``release-failed`` (the release of the reservations failed with ``error``), ``group`` (before the control
        group is emptied), ``group-empty`` (before it is removed) and ``cleaned`` (when cleanup returns). This edition
        does nothing at them."""

    def prepare_directories(self):
        """Make the further service directories under the state root; this edition has none."""

    @staticmethod
    def own(path, uid):
        """Hand service data to its identity; retain root database selection markers.

        A service-written marker stays untrusted and fails its checked reader.
        This handoff must never turn service bytes into root authority.
        """
        os.chown(path, uid, uid)
        for child in path.rglob("*"):
            if not child.is_symlink() and not child.name.endswith('.postgresql-required.json'):
                os.chown(child, uid, uid)

    def no_swap(self, *, group=None):
        """Use a fresh group; a trusted caller can pre-record its exact name."""
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        # The tracker contains no key material and outlives individual children.
        # Start it outside the experiment group so normal teardown can remove it.
        from multiprocessing import resource_tracker
        resource_tracker.ensure_running()
        self.original_group = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::", 1)[1].lstrip("/")
        cpus = getattr(self.args, 'service_cpus', None)
        if cpus is not None:
            if type(cpus) is not int or cpus not in (4, 8):
                raise RuntimeError('Explicit supported service CPU allowance required.')
            # A private root-level group avoids changing controllers on the
            # shared custody parent while another world is running.
            parent = Path('/sys/fs/cgroup')
        else:
            parent = Path("/sys/fs/cgroup/agent-platform-custody")
            parent.mkdir(exist_ok=True)
            (parent / "cgroup.subtree_control").write_text("+memory +pids")
        if group is None:
            group = parent / (('ap-dedicated-services-' if cpus is not None else '') + str(uuid4()))
        elif (not isinstance(group, Path) or cpus is None or group.parent != parent
              or group.name != 'ap-dedicated-services-' + str(UUID(group.name.removeprefix('ap-dedicated-services-')))):
            raise RuntimeError('Exact planned dedicated service group required.')
        group.mkdir()
        self.group = group
        # Sized for one owner's services plus 1.5 GiB and 128 pids for each
        # further owner sharing this control plane (a model worker, a reviewer
        # and a guardian each); at the limit the cgroup thrashes instead of
        # failing, which looked like a slow key service (2026-09-13).
        owners = max(1, int(getattr(self.args, 'owners', 1) or 1))
        (self.group / "memory.max").write_text(str(4 * 1024**3 + (owners - 1) * 1536 * 1024**2))
        (self.group / "memory.swap.max").write_text("0")
        (self.group / "pids.max").write_text(str(512 + (owners - 1) * 128))
        if cpus is not None:
            (self.group / 'cpu.max').write_text(f'{cpus*100000} 100000')
        (self.group / "cgroup.procs").write_text(str(os.getpid()))
        # The fixture steps of a launch service (demo_runtime.HostSteps.fixture_group_ready), when a start
        # composed this harness.
        steps = getattr(self, 'start_steps', None)
        if steps is not None:
            steps.fixture_group_ready(self)
        # The world of the start (demo_runtime.launch_world), when a start composed this harness.
        world = getattr(self, 'world', None)
        if world is not None:
            world.group_ready(self)

    def stop(self, name):
        process = self.processes.get(name)
        if process is None:
            return
        if name in ('private-postgres', 'qualification-postgres') and isinstance(process, subprocess.Popen):
            # Fast PostgreSQL shutdown closes residual clients and flushes the
            # owned cluster; smart TERM can wait indefinitely for idle clients.
            process.send_signal(signal.SIGINT)
        else:
            process.terminate()
        if isinstance(process, subprocess.Popen):
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        else:
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
            if process.is_alive():
                raise RuntimeError('A tracked process is still running.')
        del self.processes[name]

    def pki_roles(self):
        """The certificates of the run (``pki``): the ``server`` certificate of the web listener."""
        return (("server", "kms", self.kms_uid),)

    def prepare_pki(self):
        """The run's CA and certificates; a reopened state root keeps its own, owned by the service of each role."""
        roles = self.pki_roles()
        if self.reopen:
            for _role, directory, uid in roles:
                if uid != 0:
                    os.chown(self.state / directory / "tls.key", uid, uid)
            return
        pki(self.state, roles, days=3650 if self.state != self.root else 1)

    def setup(self, tenants):
        self.no_swap()
        self.prepare_pki()
        self.configure_services()
        from workspaces.extensions import launch_part
        self.audit_config = self.audit_settings()
        # The further audit settings of the launch services (part ``record_sink_options``).
        options = launch_part('record_sink_options')
        if options is not None:
            self.audit_config.update(options(self))
        if getattr(self, '_fresh_current_creation', None) is not None:
            from scripts.current_database_preparation import prepare_current_database
            prepare_current_database(self)
        else:
            self.start_audit()
        return self.start_services(tenants)

    def audit_settings(self):
        """The settings of the audit of the start: the socket that its consumers name and the capacity of their
        delivery records (an interactive start keeps long records). A harness of an extension adds its own."""
        return {"socket": str(self.root / "run" / "audit" / "audit.sock"),
                "capacity": 262144 if getattr(self.args, 'interactive_seconds', 0) else 4096}

    def configure_services(self):
        """Configure the further services before the audit starts; this edition has none."""

    def start_audit(self):
        """Start the audit of a start without a fresh creation; this edition has none."""

    def start_services(self, tenants):
        """Start the further services of ``tenants``. This edition starts none: a consumer that names the audit
        socket reaches NullAudit, which keeps no record."""
        from workspaces.edition import serve_null_audit
        audit_dir = Path(self.audit_config['socket']).parent
        audit_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chown(audit_dir, self.audit_uid, self.custody_uid)
        self.null_audit = serve_null_audit(self.audit_config['socket'], uid=self.audit_uid, gid=self.custody_uid)
        self.tenant_names = {}
        creation = getattr(self, '_fresh_current_creation', None)
        if creation is not None:
            # A fresh preparation is sealed once the services have started.
            creation._seal_preparation(self)

    def provision_tenant(self, tenant):
        """ADR 0107: a company assigned to this world needs no key in this edition (docs/editions.md decision 4), so the
        world provisioner readies it at once."""
        return None

    def reserve(self, candidates, count, *, tag):
        selected = getattr(self, 'allocations', None)
        # The Community uid layout: an open start reserves the uids that its state root records (service-uids.json)
        # and takes the first free uids from 300100 and 510100 only for a tag that it does not record yet. Every
        # release keeps this layout, so that a release before the record, after an upgrade or a rollback, selects
        # the uids that the pins name.
        if launch_edition_of(self.args) == 'open':
            candidates = [uid for uid in candidates
                          if not (300000 <= uid < 300100 or 510000 <= uid < 510100)]
        # A private fixture must never take a uid that an install on the same host can use: a stopped install
        # holds none in the reservation store. The fixture's runner names the further ranges to keep clear of
        # (--private-uid-exclusion).
        excluded = getattr(self.args, 'private_uid_exclusion', None) or ()
        candidates = [uid for uid in candidates if not any(low <= uid <= high for low, high in excluded)]
        chosen = (selected.reserve(candidates,count,tag=tag) if selected is not None else
                  self.identities.reserve(candidates, count, tag=f"{tag}:{self.root}"))
        self.reserved_uids.extend(chosen)
        return chosen

    def _apply_uid_exclusion(self):
        excluded = getattr(self.args, 'private_uid_exclusion', None) or ()
        if not excluded:
            return
        formatted = format_uid_exclusions(excluded)
        if not hasattr(self, '_prior_uid_exclusion'):
            self._prior_uid_exclusion = os.environ.get(UID_EXCLUSION_ENV, _UNSET)
        os.environ[UID_EXCLUSION_ENV] = formatted

    def _restore_uid_exclusion(self):
        if not hasattr(self, '_prior_uid_exclusion'):
            return
        prior = self._prior_uid_exclusion
        del self._prior_uid_exclusion
        if prior is _UNSET:
            os.environ.pop(UID_EXCLUSION_ENV, None)
        else:
            os.environ[UID_EXCLUSION_ENV] = prior

    def release_services(self):
        """Release what the further services hold in this process at cleanup; this edition holds nothing."""

    def cleanup(self):
        try:
            self._cleanup()
        finally:
            self._restore_uid_exclusion()

    def _cleanup(self):
        self.harness_stage('cleanup')
        while self.cleanup_callbacks:
            self.cleanup_callbacks.pop()()
        names = list(self.processes)
        databases = [name for name in ('private-postgres', 'qualification-postgres') if name in names]
        names = [name for name in names if name not in databases] + databases
        # A launch service can stop its effect producers before their audit stores (part ``stop_order``); the
        # fixture keeps its historical order so qualification evidence is stable.
        from workspaces.extensions import required_launch_part
        from workspaces.edition import EditionRefused
        refusal = None
        try:
            stop_order = required_launch_part('stop_order')
            if stop_order is not None:
                from copy import copy
                from types import MappingProxyType
                # The orderer may read the original named handles but cannot replace or remove one.
                view = copy(self)
                view.processes = MappingProxyType(self.processes.copy())
                try:
                    ordered = stop_order(view, names.copy())
                    if (not isinstance(ordered, (list, tuple)) or any(type(name) is not str for name in ordered)
                            or len(ordered) != len(names) or set(ordered) != set(names)):
                        raise EditionRefused('The stop_order launch part returned an invalid process order.')
                    names = list(ordered)
                except EditionRefused:
                    raise
                except Exception as exc:
                    raise EditionRefused('The stop_order launch part cannot order the tracked processes.') from exc
        except EditionRefused as exc:
            # These processes still belong to this run. Finish their cleanup under their reserved identities.
            refusal = exc
        try:
            for name in names:
                if name == 'private-postgres':
                    from django.db import connections
                    connections.close_all()
                self.stop(name)
            for server, thread in self.servers:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
            self.release_services()
            if self.group:
                self.harness_stage('group')
                (self.original_group / "cgroup.procs").write_text(str(os.getpid()))
                steps = getattr(self, 'start_steps', None)
                if steps is not None:
                    steps.fixture_group_stopped(self)
                # Whatever is still in the world's cgroup now outlived the service
                # that started it (a prepared guardian of a stopped publisher,
                # 2026-09-14) and would keep the cgroup, and the next world's
                # start, busy: it is killed and counted, then the group waits to
                # empty before removal.
                survivors = (self.group / "cgroup.procs").read_text().split()
                if survivors:
                    print(f"world cleanup: killing {len(survivors)} process(es) left in the world's cgroup", flush=True)
                    (self.group / "cgroup.kill").write_text("1")
                deadline = time.monotonic() + 5
                while (self.group / "cgroup.procs").read_text().split() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.harness_stage('group-empty')
                self.group.rmdir()
            if self.processes:
                raise RuntimeError('Tracked processes remain after cleanup.')
            try:
                self.identities.release(self.reserved_uids)
            except Exception as error:
                self.harness_stage('release-failed', error)  # The store reclaims a stale reservation after exit.
            self.harness_stage('cleaned')
        except Exception as cleanup_error:
            if refusal is not None:
                raise refusal from cleanup_error
            raise
        if refusal is not None:
            raise refusal
