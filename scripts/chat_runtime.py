"""Shared chat service composition and lifecycle for the local world.

Interactive start waits for readiness without running browser/model probes.
"""
import asyncio
from contextlib import contextmanager
import fcntl
import grp
import json
import logging
import os
from pathlib import Path
import socket
import ssl
import stat
import subprocess
import threading
import time
from uuid import UUID, uuid4

from aiohttp import web

from chat_host import ChatHost
from dispatch_policy_store import open_store as open_dispatch_policy_store
from bot_dispatch_policy_fixture import context as policy_context
from host_support import ReadinessFailed, free_port, private_file, wait_for, service_log
from desktop_edge import mount_shell, speech_sender, speech_stream_opener
from runtime_composition import public_origin_allowed_host
from control_plane import dezk_env
from workspaces.bot_watch import mount_bot_watch
from workspaces.chat_service import ChatCoordinator, mount_chat
from workspaces.desktop_admission import DesktopAdmission
from workspaces.desktop_gateway import app_expiry_server, create_app, publication_server
from workspaces.service_rpc import require_endpoint_ready, rpc
from workspaces.dispatch_queue import WorkspaceAdmission
from workspaces.admission_owner import owner_checked
from workspaces.database_tasks import database_task
from workspaces.firecracker import Owner, ProviderDenied, durable_json
from workspaces.edition import launch_edition_of


def web_debug(args):
    """Django debug pages only for a local fixture: any public origin or a Community Edition start serves
    ordinary error pages, because a debug page lists the environment and settings to whoever reaches the edge. A
    launch service can give the web process its own value (the ``environment`` phase)."""
    # docs/editions.md: a Community Edition start is always an install, never a local fixture; it never serves debug pages.
    local = not (getattr(args, 'public_origin', None) or launch_edition_of(args) == 'open')
    return 'true' if local else 'false'


def public_pages(args, *, environ=os.environ):
    """Whether the web process serves the public about, privacy and terms pages (ADR 0167). A Community Edition
    start serves them when the operator sets ``DEZK_PUBLIC_PAGES=1`` in the service environment (docs/editions.md, owner
    decision of 2026-11-25). Any other start serves none, unless a launch service gives the web process its own
    value (the ``environment`` phase)."""
    return launch_edition_of(args) == 'open' and dezk_env.get('DEZK_PUBLIC_PAGES', environ=environ) == '1'


def unlink_edge_socket(sock_path, expected_identity):
    """Remove ``sock_path`` only if it still refers to the socket inode this instance bound."""
    try:
        st = os.lstat(sock_path)
    except FileNotFoundError:
        return False
    if stat.S_ISSOCK(st.st_mode) and (st.st_dev, st.st_ino) == expected_identity:
        Path(sock_path).unlink(missing_ok=True)
        return True
    return False


class BoundEdgeSocket:
    """Bound Unix domain edge socket guarded by an exclusive companion lockfile."""

    def __init__(self, *, path, identity, lock_fd):
        self.path = path
        self.identity = identity
        self.lock_fd = lock_fd

    def __fspath__(self):
        return str(self.path)

    def close(self):
        if self.lock_fd is None:
            return
        try:
            unlink_edge_socket(self.path, self.identity)
        finally:
            fd, self.lock_fd = self.lock_fd, None
            os.close(fd)


async def bind_edge_site(runner, *, listen_address, port, ssl_context=None, edge_socket='', edge_socket_group=''):
    """Bind the chat edge to a 0660 Unix domain socket or loopback TLS TCP port."""
    if edge_socket:
        gid = None
        if edge_socket_group:
            try:
                gid = int(edge_socket_group) if edge_socket_group.isdigit() else grp.getgrnam(edge_socket_group).gr_gid
            except (KeyError, ValueError) as exc:
                raise RuntimeError(f'Unknown edge socket group: {edge_socket_group!r}') from exc
        sock_path = Path(edge_socket)
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = sock_path.with_name(sock_path.name + '.lock')
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(lock_fd)
            raise RuntimeError('Refusing active edge socket path.') from exc
        site = None
        bound = False
        try:
            if os.path.lexists(sock_path):
                if not stat.S_ISSOCK(os.lstat(sock_path).st_mode):
                    raise RuntimeError('Refusing non-socket edge socket path.')
                try:
                    _reader, writer = await asyncio.wait_for(
                        asyncio.open_unix_connection(str(sock_path)),
                        timeout=0.5,
                    )
                except (ConnectionRefusedError, FileNotFoundError):
                    pass
                except (OSError, TimeoutError) as exc:
                    raise RuntimeError('Refusing active edge socket path.') from exc
                else:
                    writer.close()
                    await writer.wait_closed()
                    raise RuntimeError('Refusing active edge socket path.')
                sock_path.unlink(missing_ok=True)
            site = web.UnixSite(runner, str(sock_path))
            # Start owner-only (0600) so no unintended primary group can connect before chown().
            old_umask = os.umask(0o177)
            try:
                await site.start()
                bound = True
            finally:
                os.umask(old_umask)
            os.chmod(sock_path, 0o600)
            if gid is not None:
                os.chown(sock_path, -1, gid)
            os.chmod(sock_path, 0o660)
            st = os.lstat(sock_path)
            return site, BoundEdgeSocket(path=sock_path, identity=(st.st_dev, st.st_ino), lock_fd=lock_fd)
        except BaseException:
            if bound:
                sock_path.unlink(missing_ok=True)
            if site is not None:
                await site.stop()
            os.close(lock_fd)
            raise
    site = web.TCPSite(runner, listen_address, port, ssl_context=ssl_context)
    await site.start()
    return site, None


def edge_allowed_host(origin):
    """The edge's Django allowed host under the one public origin rule (ADR 0211 section 21)."""
    try:
        return public_origin_allowed_host(origin)
    except ValueError as exc:
        raise ProviderDenied(str(exc)) from None


def edge_allowed_hosts(public_origin=None):
    """The edge's Django allowed hosts: loopback and the public host. A launch service may give the web process
    further hosts in its environment phase."""
    hosts = ['127.0.0.1', 'localhost']
    if public_origin:
        hosts.append(edge_allowed_host(public_origin))
    return ','.join(hosts)


class MemberComputers:
    """The member computers that the chat edge reaches. In this edition each one is on this host. An extension can
    add a mixin (``workspaces.computer_host.host_class``, role ``member_computers``). This is packaging, not a security
    boundary."""

    def __new__(cls, *args, **kwargs):
        from workspaces.computer_host import host_class
        return object.__new__(host_class(cls, 'member_computers') if cls is MemberComputers else cls)

    def __init__(self, experiment, store, backend, adapter):
        self.experiment, self.store, self.backend, self.adapter = experiment, store, backend, adapter

    @staticmethod
    def owner(fields):
        return Owner(*(UUID(fields[k]) for k in ('tenant', 'subject', 'workspace')))

    def admit(self, owner, fields, *, room, ended, recover):
        """Make or recover the computer of ``owner``, admitted at runtime: True admits the owner, False ends the
        admission."""
        try:
            state = self.store.inspect(owner)
        except ProviderDenied:
            if ended:
                return False  # A finished room turn's workspace that is gone stays gone.
            self.store.provision(owner, uuid4())
        else:
            if ended and state['state'] in ('deleted', 'deleting'):
                return False
            if recover is not None:
                recover(owner)
        return True

    def before_guest_command(self, owner):
        """Before an operator's console diagnostic of the computer of ``owner`` (:func:`run_guest_command`); a
        refusal stops it."""

    def size_source(self, size_for):
        """After the connector registry starts: its member size source ``size_for``."""

    def inspect(self, fields):
        return self.store.inspect(self.owner(fields))

    def stream(self, action):
        """The connected stream ``action`` of the edge (``link(state)``), or None for the edge's own stream."""
        return None

    def update(self, fields):
        """The system update of a computer (ADR 0231)."""
        from workspaces.member_vm_recovery import system_update
        return system_update(self.store, self.owner(fields))

    def files(self):
        """The provider of the files edge and its further options (``mount_workspace_files``)."""
        from workspaces.workspace_file_edge import ProviderFiles
        return ProviderFiles(self.store, self.backend), {}


def run_guest_command(experiment, backend, store, principals, principal_names, computers=None):
    """An operator's diagnostic on one owner's running guest: ``guest-command.json``
    in the private run root names a principal and a shell command; the guest
    runs it on its console and the console's new lines land in
    ``guest-command-result.json``. Root-only by the run root's mode; the
    command runs as the guest's root like the fixture's own console probes,
    never through a bot turn or the page (ADR 0024 test 9, 2026-09-15)."""
    request_path = experiment.root / 'guest-command.json'
    if not request_path.exists():
        return
    from jailed_provider_experiment import shell_check
    from uuid import uuid4
    request = json.loads(request_path.read_text())
    request_path.unlink()
    principal_names = principal_names or ['synthetic'] + [f'synthetic{i}' for i in range(2, len(principals) + 1)]
    result = {'principal': request.get('principal'), 'ok': False}
    try:
        owner = principals[principal_names.index(request['principal'])]
        if computers is not None:
            computers.before_guest_command(owner)
        state = store.inspect(owner)
        if state['state'] != 'running':
            raise RuntimeError('Guest is not running: ' + state['state'])
        console = backend.jail(state).parent / 'console.log'
        offset = console.stat().st_size
        shell_check(backend, state, request['command'], str(uuid4()))
        with console.open('rb') as source:
            source.seek(offset)
            result['console'] = source.read(64 * 1024).decode('utf8', 'replace')[-8000:]
        result.update(ok=True, generation=state['generation'])
    except Exception as exc:  # noqa: BLE001 - the operator reads the outcome
        result['error'] = type(exc).__name__ + ': ' + str(exc)[:200]
    durable_json(experiment.root / 'guest-command-result.json', result)


def world_drain():
    """The drain of a world before its stop that an extension gives (a named part), or None. The open
    edition has none: a world serves until its deadline or stop marker. A tree with extensions that lacks the part,
    or a part without its calls (``holding``, ``queued`` and ``watch``), refuses (``EditionRefused``)."""
    from workspaces.extensions import provided
    part = provided('turn_drain')
    if part is not None and not all(callable(getattr(part, name, None)) for name in ('holding', 'queued', 'watch')):
        from workspaces.edition import EditionRefused
        raise EditionRefused('The drain part is malformed.')
    return part


def drain_holding(experiment):
    """The call that tells a chat host of ``experiment`` that its world drains, or None without a drain."""
    drain = world_drain()
    return None if drain is None else (lambda: drain.holding(experiment.root))


def serve_interactive(experiment, origin, password, report, thread, errors, principals, principal_names=None,
                      guest_command=None, idle=None, busy=None):
    """Publish access only after services are ready; no browser or model probes.

    ``idle`` and ``busy`` say whether every chat host is between turns and which hosts are not, for an
    extension's drain (:func:`world_drain`). A stop marker or the deadline ends it as before."""
    if not thread.is_alive() or errors:
        raise RuntimeError('Interactive gateway stopped before handoff.')
    duration = experiment.args.interactive_seconds
    # docs/editions.md: a Community Edition start is an installed service; it runs until it is
    # stopped and never ends at a fixture deadline.
    open_edition = launch_edition_of(experiment.args) == 'open'
    deadline = None if open_edition else time.monotonic() + duration
    principal_names = principal_names or [
        'synthetic' if index == 1 else f'synthetic{index}'
        for index in range(1, len(principals) + 1)]
    if len(principal_names) != len(principals) or len(set(principal_names)) != len(principal_names):
        raise RuntimeError('Trusted principal names conflict.')
    # An open world with a first administrator has no synthetic member and publishes no password.
    first_admin = password is None
    access = {'origin': origin, 'username': None if first_admin else principal_names[0], 'password': password,
        'principals': {
            name: owner.fields() for name, owner in zip(principal_names, principals, strict=True)},
        'expires_at': time.time() + duration, 'synthetic_only': not first_admin, 'model_attempt_limit': 10,
        'desktop_verified': report['interactive_desktop_verified'],
        'chat_verified': report.get('interactive_chat_verified', False),
        'qualification_performed': report.get('qualification_performed', True)}
    # The further access file fields of the launch services (part ``access_fields``); the open edition has none.
    from workspaces.extensions import launch_part
    fields = launch_part('access_fields')
    if fields is not None:
        access.update(fields(experiment))
    from demo_runtime import steps_of
    access['web_load_users'] = steps_of(experiment).fixture_load_users(experiment)
    # The world of the start (demo_runtime.launch_world) checks that the start is ready.
    experiment.world.ready(experiment)
    durable_json(experiment.root / 'interactive.json', access)
    # Community hardening S4: the line names the run root, so a reader can tell this start from an earlier one.
    print(f'\nDezk is ready. Run root: {experiment.root}', flush=True)
    print('URL: ' + origin + '/', flush=True)
    if first_admin:
        print('Members sign in with their own password and authenticator app.', flush=True)
    else:
        print('Username: synthetic', flush=True)
        # The password stays out of standard output, which systemd keeps in a
        # journal the adm and systemd-journal groups can read (iteration 260).
        print('Password: in ' + str(experiment.root / 'interactive.json') + ' (owner-only file)', flush=True)
    print('Turns run on the model each company registered under Admin, Models.', flush=True)
    if not first_admin:
        print('Use synthetic data only.', flush=True)
    try:
        # An installed Community Edition start stops when a required child stops, so that its unit
        # restarts it; a dead connector service stayed down with no log line.
        serve_lifetime(experiment, report, thread, errors, deadline=deadline,
                       stop_marker='stop-interactive', guest_command=guest_command,
                       idle=idle, busy=busy, check_children=open_edition)
        report['interactive_session_completed'] = True
    finally:
        (experiment.root / 'interactive.json').unlink(missing_ok=True)


def serve_lifetime(experiment, report, thread, errors, *, deadline, stop_marker,
                   guest_command=None, idle=None, busy=None, check_children=False):
    """Watch one ready world until a deadline, stop marker, or the end of an extension's drain (:func:`world_drain`).

    A world that runs until it is stopped passes no deadline. This loop publishes no access credential or
    authority.
    """
    drain = world_drain()
    drained = None if drain is None else drain.watch(experiment.root, report, idle=idle, busy=busy)
    while (deadline is None or time.monotonic() < deadline) and not (experiment.root / stop_marker).exists():
        if not thread.is_alive() or errors:
            raise RuntimeError('Interactive gateway stopped unexpectedly.')
        # docs/editions.md (amendment of 2026-11-26): the periodic work of each launch service, in its order.
        from workspaces.extensions import launch_phase
        for tick in launch_phase('tick'):
            tick(experiment, report)
        if getattr(experiment, 'routine_services', None):
            from assistant_routines_runtime import tick as routine_tick
            routine_tick(experiment)
        if check_children:
            stopped = []
            for name, process in list(experiment.processes.items()):
                # A child that a launch service restarts in its own tick names itself in ``supervised_processes``.
                if (name in getattr(experiment, 'supervised_processes', ()) or name in getattr(experiment, 'routine_services', {})):
                    continue
                # A model worker lives for one turn, and that turn handles its end (``start_worker``).
                if name.startswith('model-worker-'):
                    continue
                # A room turn's end removes its reviewer, then closes it, on another thread.
                if process_exited(process) and experiment.processes.get(name) is process:
                    stopped.append(name)
            if stopped:
                # The install stops, and its unit's Restart= starts it again. One broker domain
                # process serves the connector services with the model authority, so all its instances stop.
                raise RuntimeError('Required service stopped: ' + ', '.join(sorted(stopped)))
        # The fixture steps of a launch service (scripts/demo_runtime.HostSteps.fixture_tick).
        from demo_runtime import steps_of
        steps_of(experiment).fixture_tick(experiment, report)
        if guest_command is not None:
            guest_command()
        if drained is not None and drained():
            break
        time.sleep(.5)


def app_wake_pending(hosts, owner):
    """True while an app request must wait for its workspace (ADR 0138).

    A workspace whose chat host does not exist yet, such as one
    whose owner enrolled after start and has not been admitted, is not ready;
    the request waits for the wake deadline and then answers 503."""
    chat_host = hosts.get(owner['workspace'])
    return chat_host is None or chat_host.app_wake_pending()


SCAN_SECONDS = 2.0
HEALTHY_SCAN_SECONDS = 60.0
DUE_SECONDS = 5.0
# How often a finished room turn's remaining workspace is looked for; the first look is at start.
FINISHED_ROOM_SECONDS = 300.0
BUSY_TICK_SECONDS = .2
RETRY_TICK_SECONDS = 2.0


async def host_pause(chat_host, wake):
    """The pause before a host's next tick. A host with work ticks
    again in 0.2 s; an idle one waits until nudged. An idle host
    has no timer of its own; the coordinator's one scan nudges hosts with work,
    so idle database load does not grow with workspaces."""
    if not getattr(chat_host, 'tick_idle', False):
        await asyncio.sleep(BUSY_TICK_SECONDS)
        return
    await wake.wait()


@contextmanager
def host_wake(chat_host, hub):
    """Share the edge listener; notices wake work but grant no authority."""
    from workspaces.stream_wake import owner_key
    follow = hub.follow((owner_key(chat_host.owner.fields()),)) if hub is not None else None
    wake = follow.event if follow is not None else asyncio.Event()
    chat_host.attach_wake(asyncio.get_running_loop(), wake)
    try:
        yield wake
    finally:
        if follow is not None:
            hub.leave(follow)


class TickFailures:
    """One journal line for each outage of a chat host's ticks, in place of a traceback every 2 s.

    An expected unavailability of a host service (an OSError, a refusal, a database operational error) logs
    one warning line with its type when the outage starts or its type changes. Another exception type also
    logs its traceback, once for each type in the outage. The first tick that succeeds logs one line.
    """
    EXPECTED = (OSError, ProviderDenied)

    def __init__(self, clock=time.monotonic):
        self.clock, self.since, self.failures, self.kinds = clock, None, 0, set()

    @classmethod
    def expected(cls, exc):
        return isinstance(exc, cls.EXPECTED) or type(exc).__name__ in ('OperationalError', 'InterfaceError')

    def failed(self, exc):
        log = logging.getLogger(__name__)
        if self.since is None:
            self.since = self.clock()
        self.failures += 1
        kind = type(exc).__name__
        if kind in self.kinds:
            return
        self.kinds.add(kind)
        if self.expected(exc):
            log.warning('Chat host tick failed; retrying every 2 s until it succeeds: %s', kind)
        else:
            log.exception('Chat host tick failed; retrying every 2 s until it succeeds: %s', kind)

    def succeeded(self):
        if self.since is None:
            return
        logging.getLogger(__name__).warning('Chat host ticks succeed again after %d failed ticks in %.0f s.',
                                            self.failures, self.clock() - self.since)
        self.since, self.failures, self.kinds = None, 0, set()


async def dispatch_host(chat_host, *, stopped, wake_hub, wakes, router, owners, principal_owners, admission_lock,
                        retry_seconds=RETRY_TICK_SECONDS):
    with host_wake(chat_host, wake_hub) as wake:
        wakes.append(wake)
        try:
            failures = TickFailures()
            recovered = False
            while not stopped.is_set() and not getattr(chat_host, 'retired', False):
                wake.clear()
                try:
                    if not recovered:
                        await database_task(chat_host.recover)
                        recovered = True
                    await database_task(chat_host.tick)
                except Exception as exc:
                    # A failure in recovery or one tick (a slow or unavailable host service) is
                    # not the end of the service; the next attempt retries from the durable
                    # queue. The cause goes to the journal, never to the page.
                    failures.failed(exc)
                    if stopped.is_set() or getattr(chat_host, 'retired', False):
                        break
                    await asyncio.sleep(retry_seconds)
                    continue
                failures.succeeded()
                if stopped.is_set() or getattr(chat_host, 'retired', False):
                    break
                await host_pause(chat_host, wake)
            # ADR 0300: turns run on their own threads; the loop ends after them, as it did after a tick.
            await database_task(chat_host.join_turns)
        finally:
            if wake in wakes:
                wakes.remove(wake)
    if getattr(chat_host, 'retired', False):
        # ADR 0133: a room turn's workspace is gone with its turn; so is its host.
        workspace = chat_host.owner.fields()['workspace']
        with admission_lock:
            if router.hosts.get(workspace) is chat_host:
                del router.hosts[workspace]
        for group in (owners, principal_owners):
            if chat_host.owner in group:
                group.remove(chat_host.owner)


def scan_hosts(router, hub=None, *, now=None):
    """One global safety read, or the old fast scan without healthy notices.

    Local work needs no database read. A failed read nudges every host and
    retries on the fast scan cadence.
    """
    hosts = list(router.hosts.values())
    if not hosts:
        return
    # Local sessions keep the old cadence without an admission read.
    for host in hosts:
        if host.wants_tick():
            host.nudge()
    now = time.monotonic() if now is None else now
    if (hub is not None and hub.healthy and router.scanned_at is not None
            and now - router.scanned_at < HEALTHY_SCAN_SECONDS):
        return
    queue = router.scan_queue
    try:
        if queue is None:
            queue = hosts[0].queue()
            # A current admission view serves any thread, so the scan keeps
            # it; a legacy SQLite view is thread-bound and lasts one scan.
            if queue.records is not None:
                router.scan_queue = queue
        active = queue.active_owners()
        router.scanned_at = now
    except Exception as exc:
        logging.getLogger(__name__).warning('Host scan unavailable; ticking every host: %s', type(exc).__name__)
        active = None
        router.scan_queue = None
        router.scanned_at = None
    if queue is not None and router.scan_queue is not queue:
        try:
            queue.close()
        except Exception:
            pass
    for host in hosts:
        if active is None or owner_checked(host.owner.fields()) in active:
            host.nudge()


def flag_due_schedules(target, router):
    """One global due-schedule read for every host, not one per host."""
    try:
        due = rpc(target['socket'], {'action': 'schedule.due'}, expected_uid=target['uid'])
    except (ProviderDenied, OSError) as exc:
        logging.getLogger(__name__).warning('Scheduled turns unavailable: %s', exc)
        return
    for item in due:
        if isinstance(item, dict):
            router.due(item.get('owner'))


class HostRouter:
    """The coordinator's view of several owners' chat hosts: every callback is
    owner-checked, so it goes to the owner's host and nowhere else."""
    scan_queue = None  # The launcher scan's admission view.
    scanned_at = None

    def __init__(self, hosts):
        self.hosts = {str(host.owner.workspace): host for host in hosts}
        self._make_room_lock = threading.Lock()
        self._evicting = set()
        for host in hosts:
            if getattr(host, 'make_room', None) is None:
                host.make_room = self.make_room

    def make_room(self, host_name, *, exclude=None, min_idle_seconds=None):
        """Stop one idle computer on ``host_name`` to free memory for a waiting interactive turn.

        Orders background-idle computers ahead of interactive-idle computers, then longest idle first.
        Releases ``_make_room_lock`` while stopping a reserved candidate so concurrent wakes do not stall.
        """
        from scripts.chat_host import MAKE_ROOM_MIN_IDLE_SECONDS
        min_idle = MAKE_ROOM_MIN_IDLE_SECONDS if min_idle_seconds is None else min_idle_seconds
        tried = set()
        while True:
            chosen = None
            with self._make_room_lock:
                now = time.monotonic()
                candidates = []
                for workspace, candidate in list(self.hosts.items()):
                    if workspace == exclude or workspace in tried or workspace in self._evicting:
                        continue
                    try:
                        if candidate.placement_host() != host_name:
                            continue
                        rank = candidate.idle_eviction_candidate(now, min_idle_seconds=min_idle)
                    except Exception:  # noqa: BLE001 - one racy candidate must not break another turn's wake
                        continue
                    if rank is not None:
                        candidates.append((rank, workspace, candidate))
                if not candidates:
                    return False
                candidates.sort(key=lambda item: (item[0], item[1]))
                _rank, chosen_ws, chosen = candidates[0]
                self._evicting.add(chosen_ws)
                tried.add(chosen_ws)
            try:
                if chosen.evict_if_idle(min_idle_seconds=min_idle):
                    return True
            except Exception:  # noqa: BLE001 - try the next candidate
                continue
            finally:
                with self._make_room_lock:
                    self._evicting.discard(chosen_ws)

    def _host(self, owner, denial):
        host = self.hosts.get(owner.get('workspace')) if isinstance(owner, dict) else None
        if host is None or host.owner.fields() != owner:
            raise ProviderDenied(denial)
        return host

    def generation(self, owner):
        return self._host(owner, 'Workspace not found.').generation(owner)

    def fenced(self, proof):
        return self._host(proof.get('owner'), 'Workspace not found.').fenced(proof)

    def cancel(self, owner, run):
        return self._host(owner, 'Turn not found.').cancel(owner, run)

    def nudge(self, owner):
        """Wake the owner's host for a turn just queued; no host, no effect."""
        host = self.hosts.get(owner.get('workspace')) if isinstance(owner, dict) else None
        if host is not None and host.owner.fields() == owner:
            host.nudge()

    def due(self, owner):
        """Flag the owner's host for its due work. This list already found some, so the host's own pause between two
        checks does not hold it back."""
        host = self.hosts.get(owner.get('workspace')) if isinstance(owner, dict) else None
        if host is not None and host.owner.fields() == owner:
            host.due_pending, host.wake_checked = True, 0.0
            host.nudge()



def prepare_private_directory(directory, uid):
    """A private directory of this run's account ``uid``: it is re-owned by that account, which may differ from the
    last run's, because Django refuses a directory or file it does not own or that others can read, and each
    file in it is made private. A directory that holds a link or another entry that is not a file refuses."""
    directory = Path(directory)
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
    except FileExistsError:
        raise ProviderDenied('The sign-in secret directory is not a directory.') from None
    status = os.lstat(directory)
    if not stat.S_ISDIR(status.st_mode):
        raise ProviderDenied('The sign-in secret directory is not a directory.')
    for entry in directory.iterdir():
        entry_status = os.lstat(entry)
        if not stat.S_ISREG(entry_status.st_mode):
            raise ProviderDenied('The sign-in secret directory holds something other than files.')
        if entry_status.st_uid != uid:
            os.chown(entry, uid, uid)
        os.chmod(entry, 0o600)
    if status.st_uid != uid:
        os.chown(directory, uid, uid)
    os.chmod(directory, 0o700)
    return directory


def configure_web_database(environment):
    """Configure this closed web child on the configured database profile; never change the launcher environment."""
    from control_plane.database_profile import configure_service_database, from_environment, inherited_descriptors
    dezk_env.pop('DEZK_DISPOSABLE_DATABASE', None, environ=environment)
    if dezk_env.contains('DEZK_DB_PROFILE', environ=environment) or dezk_env.contains('DEZK_DB_PROFILE_FD', environ=environment):
        dezk_env.pop('DEZK_DB_PATH', None, environ=environment)
        descriptors = inherited_descriptors(environment)
        if descriptors:
            configure_service_database({'database_profile_fd': descriptors[0]}, 'web', environment)
        else:
            from_environment(environment).django(client='web')
            dezk_env.put(environment, 'DEZK_DB_CLIENT', 'web')
        return descriptors
    raise ProviderDenied('A configured profile or fresh private database fixture is required.')


def world_environment(source=None):
    """ADR 0107: the world that this launcher provisions, for the Django children.
    The web and operator processes assign a new company to settings.WORLD_ID, so a
    child without it assigns to world `default`, which no provisioner serves here."""
    source = os.environ if source is None else source
    return {'DEZK_WORLD_ID': dezk_env.get('DEZK_WORLD_ID', 'default', environ=source)}


def prepare_share_store(directory, uid, gid):
    """The host store of shared file copies, under the state root so a share survives
    restarts. The web, operator and web-worker processes hold `gid` as an extra group and the
    connector registry as its primary group; no guest and no other account reaches it. The
    folders are setgid, so each file keeps the group; an entry of an earlier group is moved to it."""
    directory = Path(directory)
    try:
        directory.mkdir(mode=0o2770, exist_ok=True)
    except FileExistsError:
        raise ProviderDenied('The share store is not a directory.') from None
    status = os.lstat(directory)
    if not stat.S_ISDIR(status.st_mode):
        raise ProviderDenied('The share store is not a directory.')
    for root, folders, files in os.walk(directory):
        for name in folders + files:
            path = os.path.join(root, name)
            entry = os.lstat(path)
            if stat.S_ISLNK(entry.st_mode):
                raise ProviderDenied('The share store holds a link.')
            if entry.st_gid != gid:
                os.chown(path, -1, gid, follow_symlinks=False)
    os.chown(directory, uid, gid)
    os.chmod(directory, 0o2770)
    return directory


def start_network_observation(experiment, python, runtime, world_root, reader_uid, profile_fd=None):
    """ADR 0120 observe mode: the node's observation report service, under this
    launcher's own account (the one that owns the egress world and the store
    its generation services write), answering the web account only. Returns
    the web process's settings for it."""
    store = Path(world_root) / 'network-observations.sqlite3'
    from workspaces.network_observation_selection import observation_configuration
    # The report service reads only the selected PostgreSQL store.
    if 'observation_profile_fd' not in observation_configuration(store, profile_fd):
        from workspaces.errors import ProviderDenied
        raise ProviderDenied('The observation report service needs its PostgreSQL profile.')
    extra = [] if profile_fd is None else ['--observation-profile-fd', str(profile_fd)]
    inherited = {} if profile_fd is None else {'pass_fds': (profile_fd,)}
    from workspaces.service_domain import Descriptor, selected_domains
    domains = selected_domains(experiment)
    if domains is not None and domains.has('node'):
        # An instance of the launcher's node domain process, with the same socket,
        # reader and group; the domain receives a copy of the profile descriptor.
        sockets = experiment.root / 'run' / 'node'
        sockets.mkdir(mode=0o750, parents=True, exist_ok=True)
        os.chown(sockets, os.geteuid(), experiment.custody_uid)
        path = str(sockets / 'domain.sock#network-observation')
        experiment.processes['network-observation'] = domains.start('node', 'network-observation',
            (store, path, [reader_uid], experiment.custody_uid, Descriptor(profile_fd)))
    else:
        sockets = experiment.root / 'run' / 'network-observation'
        sockets.mkdir(mode=0o750, exist_ok=True)
        os.chown(sockets, os.geteuid(), experiment.custody_uid)
        path = str(sockets / 'observation.sock')
        with service_log(experiment.root / 'network-observation.log') as log:
            experiment.processes['network-observation'] = subprocess.Popen(
                [python, 'scripts/network_observation_service.py', 'serve', '--store', str(store),
                 '--socket', path, '--reader-uid', str(reader_uid), '--group', str(experiment.custody_uid), *extra],
                cwd=runtime, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True, **inherited)

    def ready():
        process = experiment.processes['network-observation']
        if process_exited(process):
            raise ReadinessFailed('Network observation service exited during startup.')
        return require_endpoint_ready(path)
    wait_for(ready, timeout=10)
    return {'NETWORK_OBSERVATION_SOCKET': path, 'NETWORK_OBSERVATION_UID': str(os.geteuid())}


def start_admin_round_service(experiment, model, audit_socket, django_uid):
    """ADR 0015 administrative round section: the administrative round
    service under its own reserved uid. Its socket admits the web account
    only; it reaches the model key socket and its round record sink through
    the shared service group, and it holds no other group (not the
    model gate owner's primary group). Returns the web process's settings
    for it."""
    uid = model.admin_round_uid
    from workspaces.service_domain import broker_domain
    broker = broker_domain(experiment)
    if broker is not None:
        sockets = experiment.root / 'run/broker'
        sockets.mkdir(mode=0o750, parents=True, exist_ok=True)
        os.chown(sockets, uid, experiment.custody_uid)
        path = str(sockets / 'domain.sock#admin-round')
    else:
        sockets = experiment.root / 'run' / 'admin-round'
        sockets.mkdir(mode=0o750)
        os.chown(sockets, uid, experiment.custody_uid)
        path = str(sockets / 'round.sock')
    config = {'socket': path, 'group': experiment.custody_uid, 'caller_uid': django_uid,
              'custody': {'socket': model.model_provider_custody, 'uid': experiment.custody_uid},
              'audit': {'socket': str(audit_socket), 'uid': 0}}
    config_path = experiment.root / 'admin-round.json'
    private_file(config_path, json.dumps(config).encode())
    if broker is not None:
        # ADR 0068 amendment 2026-11-02: an instance of the broker domain under the
        # connector account, which ``admin_round_uid`` names there.
        experiment.processes['admin-round'] = broker.start('broker', 'admin-round',
                                                           (config, uid, experiment.custody_uid))
    else:
        with service_log(experiment.root / 'admin-round.log') as log:
            experiment.processes['admin-round'] = subprocess.Popen(
                [model.python, 'scripts/admin_model_round.py', '--config', str(config_path),
                 '--uid', str(uid), '--gid', str(experiment.custody_uid)],
                cwd=model.runtime, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)

    def ready():
        process = experiment.processes['admin-round']
        if process_exited(process):
            raise ReadinessFailed('Administrative round service exited during startup.')
        return require_endpoint_ready(path)
    wait_for(ready, timeout=10)
    return {'ADMIN_ROUND_SOCKET': path, 'ADMIN_ROUND_UID': str(uid)}


def start_model_rounds(experiment, model, audit_root, dispatch_socket, *, content_uid, web_uid):
    """The round record service of a launch service, if any, and the administrative round service of one web world.
    Returns the web process's settings for the round service, or {} where it does not run."""
    admin_round_uid = getattr(model, 'admin_round_uid', None)
    admin_round = admin_round_uid is not None and bool(getattr(model, 'model_provider_custody', None))
    # Audit 17 (P2H-6): only an open tree runs without a model audit service; a tree with extensions without
    # the part refuses the start.
    from workspaces.extensions import launch_call, required_launch_part
    if required_launch_part('turn_records') is None:
        # docs/editions.md decision 5: no launch service gives a model audit service. Workers and the dispatcher use
        # NullAudit.
        model.model_audit_target = None
        if not admin_round:
            return {}
        # docs/editions.md decision 1: the Admin assistant is open. Its round service reserves each round
        # in NullAudit, served by this root launcher, because the round service admits audit uid 0 only.
        from workspaces.edition import serve_null_audit
        admin_audit = experiment.root / 'run' / 'admin-round-audit.sock'
        experiment.null_admin_round_audit = serve_null_audit(str(admin_audit))
        return start_admin_round_service(experiment, model, admin_audit, web_uid)
    # docs/editions.md: the required model audit service of a launch service starts before any optional numeric
    # collection binds, and gives the workers' target.
    model.model_audit_target = launch_call(
        'round_record_service', experiment, audit_root, dispatch_socket, model_uid=model.account.pw_uid,
        model_gid=experiment.custody_uid, admin_uid=admin_round_uid, content_uid=content_uid, publisher_uid=web_uid)
    return start_admin_round_service(experiment, model, dispatch_socket, web_uid) if admin_round else {}


def process_exited(process):
    """A child is a `Popen` handle, or a `DomainInstance` of a consolidated service."""
    return process.poll() is not None if hasattr(process, 'poll') else not process.is_alive()


def launch_admissions(world, model):
    """The guard bindings of the chat edge and of the desktop admission that the launch world gives (none in this
    edition). A start with a launch ceiling (``model.profile``) needs both guards, so a world that gives one without
    the other, or neither, refuses the start (fails closed). This is an application guard."""
    chat, desktop = world.admissions(model)
    if getattr(model, 'profile', None) is not None and not ('guard' in chat and 'guard' in desktop):
        raise ProviderDenied('A launch ceiling needs its admission guards.')
    return chat, desktop


def app_expiry_socket(root, edition):
    """The publication cycle's own edge socket, or None. Only the open edition ends a public app link
    (docs/editions.md decision 2f), so only it serves one."""
    return Path(root) / 'run/app-expiry.sock' if edition == 'open' else None


def serve_open_audit_sink(experiment):
    """docs/editions.md decision 5: no audit service and no audit socket. In an open tree each security
    record goes to the in-process NullAudit (``workspaces.edition.audit_sink``), so nothing listens at the socket
    path that these settings name; a commercial tree refuses a record there. Returns the settings."""
    security_socket = experiment.root / 'run/security-audit/audit.sock'
    return {'SECURITY_AUDIT_SOCKET': str(security_socket), 'SECURITY_AUDIT_UID': str(experiment.audit_sink_uid)}


def start_audit_sink(experiment, python, runtime, emitter_uids):
    """ADR 0103: the audit service that a launch service gives (docs/editions.md). Without one the launch
    serves the open settings (:func:`serve_open_audit_sink`), only in an open tree; a tree with extensions without the
    part refuses the start (audit 17 P2H-6). Returns the web process's settings for it."""
    from workspaces.extensions import required_launch_part
    service = required_launch_part('record_sink')
    if service is None:
        return serve_open_audit_sink(experiment)
    return service().start_audit_service(experiment, python, runtime, emitter_uids)


def public_origin_environment(public_origin, launcher_environment):
    """The web process's public origin and mail settings. The public origin follows ``--public-origin``; an
    explicit launcher value wins."""
    environment = {'DEZK_PUBLIC_ORIGIN': public_origin} if public_origin else {}
    environment.update({key: value for key, value in launcher_environment.items()
                        # ADR 0109: the mail provider (Amazon SES). The app origin is a frame source of the web pages.
                        if key.startswith(dezk_env.prefixes('DEZK_EMAIL_')) or dezk_env.is_name(key, 'DEZK_PUBLIC_ORIGIN')
                        or dezk_env.is_name(key, 'DEZK_APP_ORIGIN')})
    return environment


def prepare_web_mail_secret(environment, uid):
    """The web process reads the SMTP password when its settings load. Its
    account may differ from the last run's, so the password's private
    directory is re-owned to this run's web account, like the sign-in client
    secrets. Other services never receive the mail settings."""
    password_file = dezk_env.get('DEZK_EMAIL_PASSWORD_FILE', environ=environment)
    if dezk_env.get('DEZK_EMAIL_HOST', environ=environment) and password_file:
        prepare_private_directory(Path(password_file).parent, uid)


def member_size_source(registry):
    """The provider's ADR 0139 size callback: the registry's answer for the owner.
    Any failure to answer refuses the boot; it never falls back to another size."""
    def size_for(owner):
        # A new computer's home host is chosen from the provider's Owner, which is not a mapping;
        # a room computer and a new member's first boot failed "Member computer size unavailable".
        try:
            fields = owner.fields() if callable(getattr(owner, 'fields', None)) else owner
            return registry.computer_size(fields['tenant'], fields['subject'])
        except (ProviderDenied, OSError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            raise ProviderDenied('Member computer size unavailable.') from exc
    return size_for


def owner_admission(*, experiment, backend, store, adapter, model, source, targets, key, computers=None,
                    dispatch_socket, admission_path, policy_path, router, owners,
                    principal_owners, get_renewal, recover_owner=None):
    """Compose the runtime admission callback; callers supply trusted published owners.

    The room queue limits host work, not authority or guest isolation.
    Renewal is read when work starts because it is created later during startup.
    ``computers`` (:class:`MemberComputers`) makes or recovers each admitted owner's computer.
    """
    computers = MemberComputers(experiment, store, backend, adapter) if computers is None else computers
    admission_lock = threading.Lock()
    admitting = set()
    # Room turns admit their fresh workspaces at most this many at a time;
    # a member's own first login is admitted at once, as before.
    from workspaces.room_admission import DEFAULT_BOUND, BoundedAdmissions
    room_bound = getattr(experiment.args, 'room_admission_bound', None)
    room_admissions = BoundedAdmissions(DEFAULT_BOUND if room_bound is None else room_bound)
    admitted_hosts = []  # drained by the edge loop into dispatch tasks

    def admit_owner(fields, *, room=False, ended=False):
        workspace = fields.get('workspace')
        with admission_lock:
            if workspace in router.hosts or workspace in admitting:
                return
            admitting.add(workspace)

        def admit():
            try:
                renewal = get_renewal()
                newcomer = Owner(UUID(fields['tenant']), UUID(fields['subject']), UUID(workspace))
                if not computers.admit(newcomer, fields, room=room, ended=ended, recover=recover_owner):
                    return
                model.admit_owner(newcomer)
                new_host = ChatHost(owner=newcomer, backend=backend, store=store, adapter=adapter, model=model,
                    controller=getattr(experiment, 'controller_source', None),
                    source=source, targets=targets, key=key, audit_socket=dispatch_socket,
                    path=admission_path, generations=[],
                    policy_store=open_dispatch_policy_store(policy_path, controller=getattr(experiment, 'controller_source', None)),
                    policy_context=lambda claim, source: policy_context(source, time.time()),
                    qualify_network=not getattr(experiment.args, 'demo_start_only', False),
                    drain=drain_holding(experiment), make_room=router.make_room)
                if ended:
                    # Its turn ended before a restart; the dispatch loop deletes the workspace.
                    new_host.room_turn = new_host.room_turn_ended = True
                if renewal is not None:
                    renewal.admit_owner(newcomer)
                owners.append(newcomer)
                principal_owners.append(newcomer)
                # A host admitted for due work asks for it on its first tick, not at the next poll.
                new_host.due_pending = True
                with admission_lock:
                    router.hosts[workspace] = new_host
                    admitted_hosts.append(new_host)
                logging.getLogger(__name__).warning('Owner admitted at runtime: workspace=%s', workspace[:8])
            except Exception:
                logging.getLogger(__name__).exception('Owner admission failed: workspace=%s', workspace[:8])
            finally:
                with admission_lock:
                    admitting.discard(workspace)
        if room:
            room_admissions.submit(admit)
        else:
            threading.Thread(target=admit, name='owner-admission', daemon=True).start()
    return admit_owner, admission_lock, admitted_hosts


async def admit_due(target, router, admit_owner, action, *, room):
    """Read the owners with due work: flag a loaded host, and admit an owner with none."""
    try:
        due = await asyncio.to_thread(rpc, target['socket'], {'action': action},
                                      expected_uid=target['uid'])
    except (ProviderDenied, OSError):
        return
    for item in due:
        if not isinstance(item, dict):
            continue
        if item.get('owner', {}).get('workspace') not in router.hosts:
            admit_owner(item['owner'], room=room)
        else:
            router.due(item['owner'])  # Its host wakes it, without a poll of its own.


async def admit_room_turns(target, router, admit_owner):
    """Read published due room owners and select the bounded admission path."""
    await admit_due(target, router, admit_owner, 'room.due', room=True)


async def admit_finished_rooms(target, router, admit_owner, checked):
    """A room turn's workspace that remains after its turn ended, because the
    controller restarted before the delete, gets an ended room host that deletes it.
    A loaded host that is not yet a room host is marked so; ``checked`` keeps each
    other workspace to one admission per controller run."""
    try:
        finished = await asyncio.to_thread(rpc, target['socket'], {'action': 'room.finished'},
                                           expected_uid=target['uid'])
    except (ProviderDenied, OSError):
        return
    for item in finished:
        owner = item.get('owner') if isinstance(item, dict) else None
        workspace = owner.get('workspace') if isinstance(owner, dict) else None
        host = router.hosts.get(workspace)
        if host is not None:
            if host.owner.fields() == owner and not getattr(host, 'room_turn', False):
                host.room_turn = host.room_turn_ended = True
                host.nudge()
        elif workspace is not None and workspace not in checked:
            checked.add(workspace)
            admit_owner(owner, room=True, ended=True)


async def admit_agent_messages(target, router, admit_owner):
    """ADR 0260: a message or a reply waits for this read, as a due room turn does. ADR 0316 section 3: so does a
    background job, until it ends; the owner's host queues a pending one and copies the state of the others.
    Section 4: so does the waiting report of an ended job."""
    await admit_due(target, router, admit_owner, 'message.due', room=False)
    await admit_due(target, router, admit_owner, 'job.due', room=False)
    await admit_due(target, router, admit_owner, 'job.reports', room=False)


ROOM_DUE_AGAIN_SECONDS = 1.0


async def read_due_work(target, router, admit_owner, due, notices=None, *, now=None):
    """The runtime's due reads: all of them every ``DUE_SECONDS``, as the fallback.

    A notice from the publisher that it published the authority of a turn reads the due room turns, agent
    messages and background jobs at once, and once more a second later, because the node can install that
    authority after the notice. A notice names no company and grants nothing: the
    read is the same ``room.due``, and each host checks its owner. An application guard.
    """
    now = time.monotonic() if now is None else now
    noticed = notices is not None and bool(notices.take())
    if now - due['checked'] >= DUE_SECONDS:
        due['checked'], due['again'] = now, now + ROOM_DUE_AGAIN_SECONDS if noticed else None
        await asyncio.to_thread(flag_due_schedules, target, router)
        await admit_room_turns(target, router, admit_owner)
        await admit_agent_messages(target, router, admit_owner)
    elif noticed or (due['again'] is not None and now >= due['again']):
        due['again'] = now + ROOM_DUE_AGAIN_SECONDS if noticed else None
        await admit_room_turns(target, router, admit_owner)
        await admit_agent_messages(target, router, admit_owner)


def exercise_chat(*, experiment, owner, backend, store, adapter, model, source, targets, key,
                  admission_path, generations, publisher_uid, database, password, report, owners=None,
                  principal_owners=None, principal_names=None, recover_owner=None, alerts=None,
                  service_identities=None):
    from scripts.demo_service_identities import ServiceIdentities, web_process_identity
    if type(service_identities) is not ServiceIdentities or service_identities.publisher != publisher_uid:
        raise ProviderDenied('Closed trusted chat service identities required.')
    args = getattr(experiment, 'args', None)
    edge_socket = getattr(args, 'edge_socket', '') or ''
    edge_socket_group = getattr(args, 'edge_socket_group', '') or ''
    if edge_socket_group and not edge_socket:
        raise RuntimeError('--edge-socket-group requires --edge-socket.')
    if edge_socket and not getattr(args, 'demo_start_only', False):
        raise RuntimeError('--edge-socket is only supported in start-only serving mode.')
    web_uid, registry_uid = service_identities.web, service_identities.registry
    # The world of this start (demo_runtime.launch_world).
    world = experiment.world
    # The caller's list, not a copy: an owner admitted at runtime joins it, so
    # the run's cleanup fences that owner's generation too.
    owners = owners if owners else [owner]
    principal_owners = list(principal_owners) if principal_owners else owners
    # The default mode hosts the gateway and controller in one process. The
    # controller retains launching handles until process loss. Combined-loss
    # recovery must retire the guest without those original handles.
    adapter.backend, adapter.store = backend, store
    computers = MemberComputers(experiment, store, backend, adapter)
    controller = getattr(experiment, 'controller_source', None)
    from workspaces.controller_selection import admission_records
    queue = WorkspaceAdmission(admission_path, records=admission_records(controller, admission_path), eligible=lambda *args: False,
        generation=adapter.admission_generation, fenced=lambda *args: False)
    queue.close()
    # The further steps of the start (scripts/demo_runtime.HostSteps).
    from demo_runtime import steps_of
    steps = steps_of(experiment)
    steps.chat_started(store=store, adapter=adapter, model=model, channels=admission_path,
                       node_runtime=experiment.private_node_runtime, report=report, owners=owners)
    audit_root = experiment.state / 'dispatch-audit'
    audit_root.mkdir(mode=0o700, exist_ok=True)
    dispatch_socket = experiment.root / 'run' / 'dispatch-audit.sock'
    edition = launch_edition_of(getattr(experiment, 'args', None))
    admin_round_environment = start_model_rounds(experiment, model, audit_root, dispatch_socket,
                                                 content_uid=targets['content']['uid'], web_uid=web_uid)
    policy_path = audit_root / 'policy.db'
    policy_store = open_dispatch_policy_store(policy_path, controller=controller)
    hosts = []
    for each in owners:
        hosts.append(ChatHost(owner=each, backend=backend, store=store, adapter=adapter, model=model,
            controller=controller, source=source, targets=targets, key=key, audit_socket=dispatch_socket,
            path=admission_path, generations=generations if each is owner else [],
            policy_store=open_dispatch_policy_store(policy_path, controller=getattr(experiment, 'controller_source', None)) if each is not owner else policy_store,
            policy_context=lambda claim, source: policy_context(source, time.time()),
            qualify_network=not getattr(experiment.args, 'demo_start_only', False),
            drain=drain_holding(experiment)))
    host = hosts[0]
    router = HostRouter(hosts)
    adapter.chat_host = host  # A desktop request ends an idle bot session (ADR 0041).
    adapter.chat_hosts = router.hosts

    # ADR 0059 test 1: an owner enrolled after the world started. Their login
    # is published like any other; the first request under it reaches the
    # edge with an owner the router has no host for. Admission then does, once
    # and in the background, what the start did for every owner: the
    # workspace, the model worker root, a chat host with its own dispatch
    # loop, preparation. The content service creates their conversation key
    # under that login on its first read.
    admit_owner, admission_lock, admitted_hosts = owner_admission(
        experiment=experiment, backend=backend, store=store, adapter=adapter, model=model,
        source=source, targets=targets, key=key, computers=computers, dispatch_socket=dispatch_socket,
        admission_path=admission_path, policy_path=policy_path, router=router, owners=owners,
        principal_owners=principal_owners, get_renewal=lambda: renewal, recover_owner=recover_owner)
    chat_admission, workspace_admission = launch_admissions(world, model)
    # ADR 0091: the host's own skill hub, when the deployment names the pinned
    # Hermes source and an interpreter that carries its hub dependencies; the
    # hub's own state lives under this root, never under a workspace.
    from workspaces.skill_hub import hub_from_config
    skill_hub = hub_from_config({
        'python': os.environ['SKILL_HUB_PYTHON'], 'source': os.environ['SKILL_HUB_SOURCE'],
        'home': str(experiment.root / 'run/skill-hub'),
        **({'packages': os.environ['SKILL_HUB_PACKAGES']} if os.environ.get('SKILL_HUB_PACKAGES') else {}),
        # The worker drops to this user when the edge is root; it never runs the hub as root by default.
        **({'user': os.environ['SKILL_HUB_USER']} if os.environ.get('SKILL_HUB_USER') else {}),
    } if os.environ.get('SKILL_HUB_SOURCE') and os.environ.get('SKILL_HUB_PYTHON') else None)
    drain = world_drain()
    coordinator = ChatCoordinator(admission_path, source,
        lambda request: model.content(request['action'], request['cookie'],
            **{k: v for k, v in request.items() if k not in ('action', 'cookie')}),
        bot_version=model.bot_version, statement_version=model.statement_version,
        generation=router.generation, fenced=router.fenced, cancel_active=router.cancel,
        owner_seen=admit_owner, skill_hub=skill_hub, turn_queued=router.nudge, controller=controller,
        queued_wait=None if drain is None else (lambda: drain.queued(experiment.root)), **chat_admission)
    port, django_port = experiment.args.port or free_port(), free_port()
    gateway_port = steps.fixture_gateway_port(experiment, port)
    origin = f'https://127.0.0.1:{port}'
    publication = experiment.root / 'run/desktop-authority.sock'
    # docs/editions.md: the servers of the chat edge that a launch service gives; without one the edge serves none of them.
    from workspaces.extensions import launch_part
    edge_part = launch_part('edge_services')
    edge_services = None if edge_part is None else edge_part(experiment, model)
    renewal = None
    if experiment.args.web_renewable:
        from published_chat_renewal import NodeChatRenewal
        renewal = NodeChatRenewal(experiment, owner, backend, model, publication, owners=owners, store=store)
    # One public hostname in front of the edge (a Cloudflare tunnel, say): the
    # browser's Origin and Django's Host both carry it, so both checks admit it.
    public = experiment.args.public_origin
    origins = (origin, public) if public else (origin,)
    allowed_hosts = edge_allowed_hosts(public)
    environment = {'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1',
        'DJANGO_SECRET_KEY': os.environ['DJANGO_SECRET_KEY'], 'DJANGO_ALLOWED_HOSTS': allowed_hosts,
        'DJANGO_DEBUG': web_debug(experiment.args),
        'DESKTOP_EDGE_ENABLED': 'true',
        'NODE_AUTHORITY_ENABLED': '1',
        'DEZK_TEMPLATE_ROOT': str(experiment.root / 'web-templates'),
        'DESKTOP_AUTHORITY_SOCKET': str(publication), 'DESKTOP_AUTHORITY_UID': str(os.geteuid()),
        # docs/editions.md: the launch's edition, for information and for a child launcher; the web and operator
        # processes read their feature groups and parts from the tree, not from this value.
        'DEZK_EDITION': edition}
    environment.update(world_environment())
    # Only the trusted launch result crosses the closed web environment; the open edition prepares none.
    environment.update(dict(getattr(experiment, 'application_metric_environment', {})))
    # The company Skills page uses the same configured hub to scan plugins.
    environment.update({key: os.environ[key] for key in (
        'SKILL_HUB_PYTHON', 'SKILL_HUB_SOURCE', 'SKILL_HUB_PACKAGES',
        'SKILL_HUB_USER', 'SKILL_HUB_HOME') if key in os.environ})
    if not any(key.startswith('SKILL_HUB_') for key in environment):
        from workspaces.skill_hub import bundled_web_hub_environment
        environment.update(bundled_web_hub_environment(Path(__file__).resolve().parents[1]))
    if environment.get('SKILL_HUB_PYTHON') and environment.get('SKILL_HUB_SOURCE'):
        hub_home = experiment.root / 'skill-hub-django'
        hub_home.mkdir(mode=0o700, exist_ok=True)
        os.chown(hub_home, web_uid, web_uid)
        os.chmod(hub_home, 0o700)
        environment['SKILL_HUB_HOME'] = str(hub_home)
    environment.update(public_origin_environment(experiment.args.public_origin, os.environ))
    # docs/editions.md (amendment of 2026-11-26): the web process settings of each launch service.
    from workspaces.extensions import launch_phase
    for service_environment in launch_phase('environment'):
        environment.update(service_environment(experiment, experiment.args.public_origin, os.environ, web_uid))
    prepare_web_mail_secret(environment, web_uid)
    if public_pages(experiment.args):
        dezk_env.put(environment, 'DEZK_PUBLIC_PAGES', '1')
    # The Computers panel shows the bot's computer's trusted host sizing.
    from workspaces.desktop_provider import MEMBER_SIZES, RESOURCE_PROFILES
    sizing = RESOURCE_PROFILES.get(getattr(backend, 'resource_profile', None))
    if sizing is not None:
        # Member sizing creates the small size's disk (ADR 0139 amendment 2026-10-15).
        disk_mib = (MEMBER_SIZES['small']['disk_gib'] * 1024 if getattr(backend, 'member_sizing', False) is True
                    else getattr(backend, 'DISK_BYTES', 0) // (1024 * 1024))
        dezk_env.put(environment, 'DEZK_DESKTOP_RESOURCES', json.dumps({
            'profile': backend.resource_profile, 'memory_mib': sizing['guest_mib'], 'vcpus': sizing['vcpus'],
            'disk_mib': disk_mib}, separators=(',', ':')))
    if dezk_env.get('DEZK_SKILLS_HUB_READ') == '0':
        dezk_env.put(environment, 'DEZK_SKILLS_HUB_READ', '0')  # Pass on the launcher's choice to read no skill hub.
    # A PostgreSQL control plane (--control-plane-db) is the same variables in every child.
    environment.update({key: value for key, value in os.environ.items() if key.startswith(dezk_env.prefixes('DEZK_DB_'))})
    environment.update(steps.fixture_environment(experiment, 'background'))
    if renewal is not None:
        environment['DESKTOP_RENEWAL_ENABLED'] = '1'
    # The fixture steps of a launch service can configure the web database of a fixture (HostSteps).
    database_descriptors = steps.fixture_web_database(experiment, environment)
    if database_descriptors is None:
        database_descriptors = configure_web_database(environment)
    # The shared connector chain starts in every web world.
    django_groups = (experiment.custody_uid,)
    # Shared file copies; the registry writes a followed file's new version there too.
    experiment.share_store = prepare_share_store(experiment.state / 'share-store', web_uid, experiment.custody_uid)
    dezk_env.put(environment, 'DEZK_SHARE_STORE_ROOT', str(experiment.share_store))
    # ADR 0070: the Company drawer registers the company's model key through the
    # model key socket, as the registrar identity (Django's own uid). ADR 0076: the
    # key service runs in every web world, so an endpoint registered on the Models
    # tab has a key to use.
    if getattr(model, 'model_provider_custody', None):
        environment['MODEL_PROVIDER_CUSTODY_SOCKET'] = model.model_provider_custody
    # ADR 0076: the page's Test buttons ask the model-selection registry to
    # probe an endpoint; the registry admits Django's own uid for that.
    if getattr(model, 'model_selection_registry_socket', None):
        environment['MODEL_SELECTION_REGISTRY_SOCKET'] = model.model_selection_registry_socket
        environment['MODEL_SELECTION_REGISTRY_UID'] = str(getattr(model, 'model_selection_registry_uid', registry_uid))
    # ADR 0155: the built-in administrative assistant's model rounds, and its
    # Admin drawer tab where the launch turns it on and the service runs.
    environment.update(admin_round_environment)
    environment['ADMIN_ASSISTANT_ENABLED'] = (
        '1' if admin_round_environment and getattr(experiment.args, 'admin_assistant', False) else '0')
    # ADR 0209 phase 2: the assistant bots, only with the Admin assistant and --assistant-bots.
    # No control-plane worker answers a call of a bot run (ADR 0209 section 7).
    environment['ASSISTANT_BOTS_ENABLED'] = (
        '1' if environment['ADMIN_ASSISTANT_ENABLED'] == '1' and getattr(experiment.args, 'assistant_bots', False)
        else '0')
    # The egress mode this launcher serves: a saved policy in another mode
    # stops every generation of the tenant booting (a revision saved as
    # allow-all under a defaults-plus-team launcher, 2026-09-18).
    served_mode = getattr(experiment.args, 'hostname_egress_mode', None)
    if served_mode:
        environment['HOSTNAME_EGRESS_SERVED_MODE'] = served_mode
    # ADR 0026 amendment 2026-10-13 (ADR 0157 decision 6): under node authority the
    # node world compiles and enforces each company's own saved mode per generation,
    # so every mode is served; the launch mode only seeds a company without a policy.
    if served_mode:
        environment['HOSTNAME_EGRESS_SERVED_MODES'] = 'none,team-only,defaults-plus-team,allow-all'
    # ADR 0103: security changes give their outcome to the audit sink before they commit.
    # The web and operator processes, and this launcher's chat host, give outcomes.
    audit_settings = getattr(experiment, 'audit_sink_web_environment', None)
    if audit_settings is None or getattr(experiment, '_fresh_current_creation', None) is not None:
        audit_settings = start_audit_sink(
            experiment, model.python, model.runtime,
            (web_uid, publisher_uid, registry_uid, service_identities.connector, os.geteuid()))
    environment.update(audit_settings)
    # ADR 0120 observe mode: the Network tab reads the node's observation report.
    environment.update(getattr(experiment, 'network_observation', None) or {})
    from workspaces.security_record_sink import AuditSinkClient
    # A launch service may give the readers of each member's usage from the dispatch ledger, and the checks of the
    # model fixture before a turn's computer starts (``coordinator_readers``). Without one the coordinator has none,
    # and the line under each answer reads the content service's per-turn usage record (docs/editions.md decisions 2c and 2g).
    # Audit 17 (P2H-4): only an open tree has none; a tree with extensions without the part refuses the start.
    from workspaces.extensions import required_launch_part
    readers = required_launch_part('coordinator_readers')
    if readers is not None:
        readers(coordinator, dispatch_socket, model=model)
    if getattr(model, 'node_sessions', None) is not None:
        # ADR 0209 phase 2: the assistant kinds and the company call key from the published
        # model settings; absent while the control plane's ASSISTANT_BOTS_ENABLED is off.
        from workspaces.node_model_registry import NodeModelRegistry
        coordinator.assistant_reader = NodeModelRegistry(model.node_sessions).assistant
    coordinator.audit_sink = AuditSinkClient(audit_settings['SECURITY_AUDIT_SOCKET'], experiment.audit_sink_uid)
    # The connector service's writes give their outcomes to the same audit sink.
    experiment.audit_sink = {'socket': audit_settings['SECURITY_AUDIT_SOCKET'], 'uid': experiment.audit_sink_uid}
    # An operator's explicit request clears a quarantined host model gate once, before the chat
    # edge recovers its dispatch claims (`ChatHost.recover`).
    from fixture_helpers import HOST_MODEL_GATE
    from host_model_gate_reconcile import apply_request
    apply_request(experiment.state, getattr(model, 'host_gate_launcher', None), HOST_MODEL_GATE, coordinator.audit_sink)
    # docs/editions.md: the launch services that start before the connector chain (``connect``), with the web
    # settings and the chain host inputs that they give; their closes run when the chat edge stops.
    from workspaces.extensions import connect_services
    connected_environment, connected_inputs, connected_closes = connect_services(
        experiment, backend=backend, store=store, node=getattr(model, 'node_sessions', None),
        admission_path=admission_path, registrar_uid=web_uid, audit=coordinator.audit_sink)
    environment.update(connected_environment)
    from workspaces.service_domain import selected_domains
    from connector_demo_fixture import chain_class
    chain = chain_class()(experiment, model=model, admission_path=admission_path, database=database,
                           publisher_uid=publisher_uid, service_identities=service_identities, alerts_uid=alerts['uid'] if alerts else None,
                           alert_prepare=alerts.get('prepare') if alerts and selected_domains(experiment) is not None else None,
                           database_input=getattr(experiment.args, 'connector_databases', None),
                           require_current_databases=getattr(experiment.args, 'require_current_connector_databases', False),
                           host_inputs=dict(backend=backend, store=store, node=getattr(model, 'node_sessions', None),
                                            source=source, hosts=router.hosts, **connected_inputs)).start()
    # ADR 0139: once the control plane's registry runs, each member computer boots at
    # the size its administrator assigned; any failure to answer refuses that boot.
    # Without a registry the computers keep the host profile size.
    if getattr(backend, 'member_sizing', False) and chain.registry is not None:
        backend.size_for = member_size_source(chain.registry)
    if chain.registry is not None:
        computers.size_source(member_size_source(chain.registry))
    # The web process settings that a launch service gives from the launcher's state and the connector chain
    # (``web_settings``); a tree with extensions without the part refuses.
    from workspaces.extensions import required_launch_part
    web_settings = required_launch_part('web_settings')
    if web_settings is not None:
        environment.update(web_settings(experiment, environment, chain))
    # ADR 0075: the trust store and private-origin choices for registrations.
    environment.update({key: os.environ[key] for key in ('CONNECTOR_CA', 'CONNECTOR_ALLOW_PRIVATE') if key in os.environ})
    environment.update(chain.django_environment())
    # Django reaches the service sockets through the shared service group; each service still admits it by uid.
    model.host_connector_tools = chain.worker_configuration
    proxy_sources = chain.proxy_sources()
    if proxy_sources is not None:
        model.host_proxy_sources = proxy_sources
    # docs/editions.md: the configuration of the service that the tool client of a tool kind calls, or None.
    model.tool_client_service = getattr(chain, 'tool_client_service', None)
    # ADR 0263: the turn's MCP servers, and the ones that the host calls.
    model.guest_native_mcp = getattr(chain, 'native_mcp_labels', None)
    model.host_mcp_labels = getattr(chain, 'host_mcp_labels', None)
    # ADR 0230: Hermes's own web tools reach the company's provider through the proxy.
    model.guest_web_search = getattr(chain, 'guest_web_search', None)
    model.host_grant_signature = chain.grant_signature
    # docs/editions.md: the launch services that act once the chain's web settings are complete (``connected``).
    for connected in launch_phase('connected'):
        connected(experiment, model, publisher_uid=web_uid,
                  django_groups=django_groups, environment=environment, report=report)
    if alerts:
        # ADR 0097: the notifier's socket and uid; Django reaches it through custody_uid.
        # The registry domain started it already when the chain received its preparation.
        environment.update(chain.alert_environment if chain.alert_environment is not None
                           else alerts['start'](connectors=chain.alert_sources()))
    def start_web(command, web_environment, descriptors, launch=None):
        # The web process; the start steps (HostSteps.start_web) give its command, environment and descriptors.
        with service_log(experiment.root / 'web-server.log') as log:
            if launch is not None:
                return launch(log)
            return subprocess.Popen(command, env=web_environment,
                **web_process_identity(service_identities, custody_gid=experiment.custody_uid),
                cwd=model.runtime, stdout=log, stderr=log,
                stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=descriptors)
    experiment.processes['web'] = steps.start_web(
        experiment, model=model, environment=environment, django_port=django_port, web_uid=web_uid,
        groups=django_groups, descriptors=database_descriptors, report=report, start=start_web)
    def django_ready():
        if experiment.processes['web'].poll() is not None:
            raise ReadinessFailed('Django chat shell exited during startup.')
        with socket.create_connection(('127.0.0.1', django_port), timeout=.25) as probe:
            probe.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return True
    # An exited process fails at once; a slow but live start may take a minute.
    wait_for(django_ready, timeout=60)
    django_port = steps.fixture_web_started(experiment, model=model, web_uid=web_uid, groups=django_groups,
                                            django_port=django_port, port=port, gateway_port=gateway_port,
                                            report=report)
    # docs/editions.md (amendment of 2026-11-26): the launch services start their processes beside the web process, in
    # their order. A service may give the environment of the management commands that the launcher runs as the web
    # shell's identity; without one they use the web environment. A service that runs the assistant routines
    # reports them, so the launcher starts no routine worker of its own.
    operator_environment = None
    for start in launch_phase('start'):
        handoff = start(experiment, model=model, environment=environment, web_uid=web_uid, groups=django_groups,
                        database_descriptors=database_descriptors, report=report) or {}
        operator_environment = handoff.get('command_environment', operator_environment)
    if operator_environment is None:
        operator_environment = dict(environment)
        if database_descriptors:
            dezk_env.put(operator_environment, 'DEZK_DB_CLIENT', 'operator')
    if 'assistant_routines' not in report:
        # An internal issue, decision 1: the control plane's scheduler of assistant routines, as the web uid.
        from assistant_routines_runtime import start_routine_worker
        report['assistant_routines'] = start_routine_worker(experiment, model, web_uid, environment)
    fixture_company = getattr(experiment, 'fixture_model_company', None)
    if fixture_company is not None:
        # ADR 0200 amendment 2026-10-21: the synthetic company's model, through
        # the ordinary registration path, as the web shell's identity.
        from fixture_model import register as register_fixture_model
        register_fixture_model(experiment.args.fixture_model, company=fixture_company[0], python=model.python,
                               runtime=model.runtime, environment=operator_environment, uid=web_uid,
                               groups=django_groups, pass_fds=database_descriptors,
                               log_path=experiment.root / 'fixture-model.log', actor=fixture_company[1])
    if edge_services is not None:
        edge_services.prepare()
    ready, stopped = threading.Event(), threading.Event()
    errors = []
    edge_check = steps.edge_check

    async def edge():
        if edge_check is not None:
            await database_task(edge_check)
        from workspaces.desktop_node_authority import NodeDesktopAuthority
        registry = NodeDesktopAuthority(model.node_sessions)
        from desktop_window_policy_fixture import qualification_desktop_window_policy
        window_policy = qualification_desktop_window_policy(
            Path(admission_path).with_name('desktop-window-policy.sqlite3'), registry, controller=controller)
        admission = DesktopAdmission(admission_path, registry, adapter.admission_generation, adapter.admission_fenced,
            controller=controller,
            prepare_bound=adapter.prepare_bound, abort=adapter.abort_desktop, previous_fenced=adapter.preparation_fenced,
            recover=adapter.recover_desktop, window_policy=window_policy,
            coexisting=adapter.coexisting_bot, first_boot=adapter.first_desktop_boot,
            **workspace_admission)
        steps.fixture_observers(experiment, admission, backend, owner, owners, report)
        options = renewal.gateway_options() if renewal is not None else {}
        app = create_app(registry, adapter, origins, admission=admission, client_max_size=65536,
                         channel_state=experiment.state,
                         app_state=experiment.state / 'app-registry.json', **options)
        steps.fixture_gateway(experiment, app['gateway'], owner, owners)
        from workspaces.member_vm_recovery import MemberVmRecovery
        app['gateway'].member_vm_recovery = MemberVmRecovery(router.hosts)
        def announce(keys):
            # ADR 0225: an attached service wakes the open pages of the accounts whose shown state it changed.
            records = admission_records(controller, admission_path)
            try:
                records.announce(keys)
            finally:
                records.close()
        # docs/editions.md (amendment of 2026-11-26): the gateway attachments of the launch services, in their order.
        for attach in launch_phase('attach'):
            attach(experiment, app['gateway'], hosts=router.hosts, latest_login=coordinator.latest_login,
                   connectors=chain, app=app, announce=announce if controller is not None else None)
        from workspaces.member_deletion import MemberDeletion
        app['gateway'].member_deletion = MemberDeletion(adapter.store, router.hosts)
        # Two streams per owner: the page's own and one reopened during a reconnect.
        # A qualification may load the content service with the pre-2026-09-14
        # page rates (ADR 0056 acceptance): CHAT_EDGE_IDLE_POLL=0.5 CHAT_EDGE_READ_BOUND=10.
        # ADR 0141: the attachment spool, written by the edge, read by the model worker.
        # It lives in the persistent state root: under the iteration's own root a
        # restart dropped every earlier message's files while their records stayed
        # in the history, so neither the bot nor a preview could open them (2026-10-09).
        from workspaces.chat_attachments import AttachmentSpool
        attachment_spool = AttachmentSpool(experiment.state / 'attachments',
                                           uid=model.account.pw_uid, gid=model.account.pw_gid)
        model.attachment_spool = attachment_spool.root
        def typing_warmup(source):
            host = router.hosts.get(source['owner']['workspace'])
            return 'skipped' if host is None else host.request_typing_warmup(source)

        def wake_listener():
            # Open pages wake on runtime change notices.
            records = admission_records(controller, admission_path)
            try:
                return records.listener()
            finally:
                records.close()

        wake_hub = mount_chat(app, coordinator, origins, max_streams=max(8, 2 * len(owners)), attachments=attachment_spool,
                   typing_warmup=typing_warmup,
                   idle_poll_seconds=float(os.environ.get('CHAT_EDGE_IDLE_POLL', 3)),
                   read_bound_seconds=float(os.environ.get('CHAT_EDGE_READ_BOUND', 30)),
                   manual_handoff=app['gateway'].handoff_manual,
                   wake_listener=wake_listener if controller is not None else None,
                   # ADR 0305 slice 2 + streaming dictation: provider voice and Realtime STT session routes.
                   speech=speech_sender(f'http://127.0.0.1:{django_port}'),
                   speech_stream=speech_stream_opener(f'http://127.0.0.1:{django_port}'))
        if wake_hub is not None:
            # ADR 0024 amendment of 2026-11-12: a company's statement stays pinned until its change notice.
            from workspaces.stream_wake import StatementNotices
            model.statement_notices = StatementNotices()
            wake_hub.observers.append(model.statement_notices)
        inspect_fields, stream_of = computers.inspect, computers.stream
        mount_bot_watch(app, registry, origins, inspect=inspect_fields,
                        endpoint=lambda state: backend.jail(state) / 'browser.vsock',
                        active_bot=coordinator.active_bot, take_control=coordinator.take_control,
                        cursor=app['gateway'].watch_cursor,
                        release_input=getattr(app['gateway'], 'release_input_lock', None),
                        system_update=computers.update, link=stream_of('stream.desktop'))
        from workspaces.workspace_file_edge import HostFilesStart, mount_workspace_files
        files, file_options = computers.files()
        # ADR 0185 amendment: Files starts the owner's computer through that owner's chat host.
        mount_workspace_files(app, registry, files, origins,
                              audit=coordinator.audit_sink, admit=admission.admit_desktop,
                              start=HostFilesStart(router.hosts), **file_options)
        if experiment.audit_sink is not None:
            # ADR 0138: approved app links, mounted before the platform's catch-all route.
            from workspaces.app_edge import AppAudit, AppEdge, HostWake, VsockAppGuest

            def inspect_owner(owner):
                return inspect_fields(owner)
            AppEdge(app['gateway'].apps,
                    VsockAppGuest(inspect_owner, lambda state: backend.jail(state) / 'browser.vsock',
                                  link=stream_of('stream.app')),
                    HostWake(inspect_owner, coordinator.latest_login,
                             lambda owner, login, app: router.hosts[owner['workspace']].request_app_wake(login, app),
                             pending=lambda owner: app_wake_pending(router.hosts, owner)),
                    AppAudit.configured(experiment.audit_sink),
                    touch=lambda owner, generation: bool(
                        (chat_host := router.hosts.get(owner['workspace'])) is not None
                        and chat_host.touch_session(generation))).mount(app)
        mount_shell(app, f'http://127.0.0.1:{django_port}', Path('.artifacts/desktop-client/noVNC-1.7.0'),
                    private_replica_header=steps.fixture_replica_header(experiment))
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await runner.setup()
        server = await publication_server(publication, app['gateway'], web_uid,
            registry_uid=registry_uid if registry_uid != web_uid else None)
        expiry_socket = app_expiry_socket(experiment.root, edition)
        expiry_server = (None if expiry_socket is None
                         else await app_expiry_server(expiry_socket, app['gateway'], publisher_uid))
        if edge_services is not None:
            await edge_services.start(app['gateway'], registry)
        context = None
        if not edge_socket:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(experiment.state / 'kms/tls.pem', experiment.state / 'kms/tls.key')
        wakes = []
        async def dispatch(chat_host=host):
            await dispatch_host(
                chat_host,
                stopped=stopped,
                wake_hub=wake_hub,
                wakes=wakes,
                router=router,
                owners=owners,
                principal_owners=principal_owners,
                admission_lock=admission_lock,
            )
        # One dispatch loop per owner: a turn is synchronous inside its tick,
        # and one owner's model round must not hold up another's preparation.
        tasks = [asyncio.create_task(dispatch(chat_host)) for chat_host in hosts]
        # The publisher's notice of a published turn authority reads the due work before the next poll.
        from workspaces.stream_wake import ROOM_DUE
        room_notices = wake_hub.follow((ROOM_DUE,)) if wake_hub is not None else None
        bound_edge_socket = None
        try:
            _, bound_edge_socket = await bind_edge_site(
                runner,
                listen_address=experiment.args.listen_address,
                port=gateway_port,
                ssl_context=context,
                edge_socket=edge_socket,
                edge_socket_group=edge_socket_group,
            )
            ready.set()
            # ADR 0133: a room turn runs in a fresh workspace of its own, whose
            # host exists only once the turn's authority is published; the due
            # list admits it as a first request admits a newcomer's login.
            scanned, due, finished_checked = 0., {'checked': 0., 'again': None}, 0.
            finished_rooms = set()
            while not stopped.is_set():
                if edge_check is not None:
                    await database_task(edge_check)
                alive = []
                for each_task in tasks:
                    if each_task.done():
                        each_task.result()
                    else:
                        alive.append(each_task)
                tasks[:] = alive
                with admission_lock:
                    newcomers, admitted_hosts[:] = list(admitted_hosts), []
                for new_host in newcomers:
                    tasks.append(asyncio.create_task(dispatch(new_host)))
                await read_due_work(targets['content'], router, admit_owner, due, room_notices)
                if time.monotonic() - finished_checked >= FINISHED_ROOM_SECONDS:
                    finished_checked = time.monotonic()
                    await admit_finished_rooms(targets['content'], router, admit_owner, finished_rooms)
                if time.monotonic() - scanned >= SCAN_SECONDS:
                    scanned = time.monotonic()
                    await database_task(scan_hosts, router, wake_hub)
                await asyncio.sleep(.1)
        finally:
            stopped.set()
            if room_notices is not None:
                wake_hub.leave(room_notices)
            # An idle host waits on its wake with no timer; wake
            # every loop so shutdown does not wait out the edge thread's join.
            for wake in wakes:
                wake.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            if router.scan_queue is not None:
                router.scan_queue.close()
            server.close()
            await server.wait_closed()
            if expiry_server is not None:
                expiry_server.close()
                await expiry_server.wait_closed()
                expiry_socket.unlink(missing_ok=True)
            if edge_services is not None:
                await edge_services.close()
            await runner.cleanup()
            if bound_edge_socket is not None:
                bound_edge_socket.close()
    def serve():
        try:
            asyncio.run(edge())
        except Exception as exc:
            logging.getLogger(__name__).exception('Chat edge stopped.')
            errors.append(type(exc).__name__)
            ready.set()
    # Daemon: once cleanup has run, an executor call the edge's loop is still
    # waiting on (a host RPC that never answered) must not keep the finished
    # world alive holding its port — a world stayed up ten minutes after its
    # own report and the next one could not bind (2026-09-14). The cleanup
    # below still reports a thread that did not stop in time.
    thread = threading.Thread(target=serve, name='chat-edge', daemon=True)
    thread.start()
    try:
        if not ready.wait(10) or errors:
            raise RuntimeError('Chat edge failed to start.')
        startup_only = getattr(experiment.args, 'demo_start_only', False)
        if renewal is not None:
            renewal.start()
        if startup_only:
            report.update(interactive_desktop_verified=False,
                          interactive_chat_verified=False, qualification_performed=False)
            steps.fixture_serving(experiment, backend=backend, store=store, owner=owner, owners=owners, host=host,
                                  hosts=hosts, model=model, origin=origin, password=password, source=source,
                                  principal_owners=principal_owners, report=report)
            from workspaces.extensions import launch_part
            workload = launch_part('workload_callbacks')
            served = None
            if workload is not None:
                # A launch service's calls while this start serves, and its report after.
                served = workload(experiment, backend=backend, store=store, owner=owner, host=host, model=model,
                                  origin=origin, password=password)
            def idle():
                return all(each.idle() for each in list(router.hosts.values()))

            def busy():
                return [str(each.owner.workspace)[:8] for each in list(router.hosts.values()) if not each.idle()]
            # The world serves until its deadline or stop marker.
            world.serve(experiment, report, thread, errors, origin=origin, password=password,
                        principal_owners=principal_owners, principal_names=principal_names,
                        guest_command=lambda: run_guest_command(
                            experiment, backend, store, principal_owners, principal_names, computers),
                        idle=idle, busy=busy)
            if served is not None:
                served(report)
            steps.fixture_served(experiment, model, report)
            return
        from published_chat_qualification import qualify_chat
        qualify_chat(
            backend=backend,
            database=database,
            errors=errors,
            experiment=experiment,
            host=host,
            model=model,
            origin=origin,
            owner=owner,
            password=password,
            principal_names=principal_names,
            principal_owners=principal_owners,
            renewal=renewal,
            report=report,
            store=store,
            targets=targets,
            thread=thread,
        )
    finally:
        # ADR 0316: before this cleanup stops a computer under a running turn, so that the turn can resume.
        for each in list(router.hosts.values()):
            each.stop_serving()
        # The hosts share this model fixture, so its workers end once every host is stopping.
        stop_workers = getattr(model, 'stop_workers', None)
        if stop_workers is not None:
            stop_workers()
        stopped.set()
        for close in reversed(connected_closes):
            close()
        thread.join(timeout=45)
        if renewal is not None:
            renewal.close_preparation(store)
        report['host_failures'] = host.failures
        report['completed_model_turns'] = len(host.completed)
        if thread.is_alive() or errors:
            raise RuntimeError('Chat edge cleanup failed.')
