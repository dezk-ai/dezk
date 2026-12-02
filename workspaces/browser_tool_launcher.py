"""Host launcher for browser tool services: one process per bound run (ADR 0030).

This implements ``browser_tool_contract.BrowserToolLauncher``. The chat host
supplies the generation's guardian socket, jail vsock path, hostname stores and
current access window; the model fixture supplies the run's grant and governed
reviewer. Nothing here comes from the guest or the model.

``bind`` starts the service, binds the run, and returns the worker entry, or
``None`` when a prerequisite is absent; the service is then stopped. It raises
only when a started service could not be confirmed stopped. ``unbind`` retires
the binding and stops the service after the worker exits.
"""
from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import subprocess
import time

from .browser_tool_config import CAPABILITY, worker_entry
from .browser_tool_contract import browser_features
from .service_rpc import rpc
from .firecracker import ProviderDenied

READY_SECONDS = 10
SOCKET_NAME = 'b.sock'
# A release ships the service compiled (ADR 0301), and `python -m` cannot run an extension module.
SERVICE_ENTRY = 'from workspaces.browser_tool_service import main; main()'
MAX_UNIX_PATH_BYTES = 107


def run_features(features, *, client, session, input_lock):
    """One run's browser features: the image's, without the agent session or the tool kind features it does
    not use.

    A run uses its agent's own session only when the host names one, the image's relay routes it, and
    the run is not beside the member's desktop, which keeps the shared browser (ADR 0110).
    docs/editions.md: a tool kind of the tools registry keeps the relay features that it adds and that the run
    uses (its browser part ``run_features``); ``client`` (whether the run has a tool client entry of the kind) and
    its own session decide. The open edition has no such feature."""
    from .browser_console import BROWSER_SESSION, OPEN_BROWSER_FEATURES, browser_tool_kinds, narrowed_browser_features
    from .edition import EditionRefused
    own_session = session is not None and input_lock is None and BROWSER_SESSION in features
    kept = [feature for feature in features if own_session or feature != BROWSER_SESSION]
    if set(kept) - OPEN_BROWSER_FEATURES:
        for kind in browser_tool_kinds():
            browser = kind['browser']
            if 'run_features' in browser or 'features' in browser:
                select = browser.get('run_features')
                if not callable(select):
                    raise EditionRefused('A browser tool kind gives no feature filter.')
                offered = frozenset(kept)
                selected = select(list(kept), bound=bool(client), own_session=own_session)
                selected = narrowed_browser_features(offered, selected)
                kept = [name for name in kept if name in selected]
    return kept


class RunBrowserToolLauncher:
    # The command that starts one run's service; a subclass that reaches its computer another way starts
    # its own.
    service_entry = SERVICE_ENTRY

    def __init__(self, *, root, python, runtime, worker_uid, worker_gid, statement, audit, dispatch,
                 state, guard_socket, vsock, hostname, spawn=subprocess.Popen, call=rpc, database=None,
                 hostname_records=None, hostname_context=None, client_service=None):
        self.root, self.python, self.runtime = Path(root), str(python), str(runtime)
        self.worker_uid, self.worker_gid = worker_uid, worker_gid
        self.statement, self.audit, self.dispatch = deepcopy(statement), deepcopy(audit), deepcopy(dispatch)
        self.state = {'owner': deepcopy(state['owner']), 'generation': state['generation']}
        # The workspace's authenticated image label names what its guest relay
        # supports; no label means the original five tools.
        self.features = browser_features(state.get('image'))
        # docs/editions.md: the configuration of the service that the tool client of a tool kind calls, or None.
        self.client_service = deepcopy(client_service)
        self._reach(guard_socket, vsock, hostname=hostname, hostname_records=hostname_records,
                    hostname_context=hostname_context)
        self.hostname = deepcopy(hostname)
        self.spawn, self.call = spawn, call
        self.runs = {}
        self.namespaces = {}
        self.database = deepcopy(database)
        # Review and policy evidence live only in the PostgreSQL browser
        # namespace (ADR 0198); no capability means no browser tools.
        if database is None:
            raise ProviderDenied('Selected browser database capability required.')
        # The generation's hostname policy and binding stores are
        # PostgreSQL records since an internal issue. The service reads them through the
        # protected child channel of the hostname world, as its DNS and gateway
        # services do; without it no service could start and no turn had tools.
        # Without them the service gets no channel, refuses at start, and the run declares no tool.
        self.hostname_records = hostname_records if hostname_context is not None else None
        self.hostname_context = deepcopy(hostname_context) if hostname_records is not None else None
        marker = self.root / '.postgresql-selected.json'
        from .browser_execution_database import BrowserConnectionFactory
        self.database_factory = BrowserConnectionFactory(database, expected_uid=os.geteuid())
        self.root.mkdir(mode=0o711, exist_ok=True)
        selection = dict(service='browser-execution', profile_sha256=database['profile_sha256'])
        from .runtime_postgresql_profile import read_root_record
        if os.path.lexists(marker):
            if read_root_record(marker) != selection:
                self.database_factory.close()
                raise ProviderDenied('Browser database selection conflicts.')
        else:
            descriptor = os.open(marker, os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'w') as stream:
                json.dump(selection, stream)
                stream.flush()
                os.fsync(stream.fileno())
            descriptor = os.open(self.root, os.O_DIRECTORY|os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def _reach(self, guard_socket, vsock, **hostname):
        """The computer's guardian socket and the jail's vsock on this host; a subclass can reach it another way."""
        if guard_socket is None or vsock is None:
            raise ProviderDenied('Browser computer paths required.')
        self.guard_socket, self.vsock = str(guard_socket), str(vsock)

    def _reach_config(self, run):
        """The fields that this way of reaching the computer adds to the service configuration of ``run``: none."""
        return {}

    def _directory(self, run):
        self.root.mkdir(mode=0o711, exist_ok=True)
        directory = self.root / run
        directory.mkdir(mode=0o711)
        private = directory / 'private'
        private.mkdir(mode=0o700)
        return directory, private

    def _stop(self, run):
        process = self.runs.get(run)
        if process is None:
            return
        try:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            if process.poll() is None:
                raise ProviderDenied('Browser tool service retirement unconfirmed.')
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderDenied('Browser tool service retirement unconfirmed.') from exc
        self.runs.pop(run)
        try:
            self._release_namespace(run, close=True)
        except BaseException as exc:
            raise ProviderDenied('Browser database closure unconfirmed.') from exc

    def _release_namespace(self, run, *, close):
        records = self.namespaces.pop(run, None)
        if records is not None:
            try:
                if close:
                    records.close_namespace()
            finally:
                records.close()

    def _client_entry(self, entry):
        """The service bind's tool client entry, or None when the run gets no tools of that client.

        ``entry`` is the run's bot and admission slot from the trusted host. A tool kind (its browser part
        ``launcher_entry``) decides the entry. The open edition configures no service and registers no tool kind."""
        if self.client_service is None or entry is None:
            return None
        from .browser_console import browser_part
        return browser_part('launcher_entry')(self, entry)

    def bind(self, *, binding, window, dispatch, deadline, reviewer, client_entry=None, input_lock=None,
             session=None):
        ceiling = binding.get('ceiling')
        if window is None or type(ceiling) is not list or CAPABILITY not in ceiling:
            # Which condition left the run without a browser, so a deferred turn's failure names it.
            logging.getLogger(__name__).warning(
                'Browser tools not bound: window=%s ceiling=%s', 'present' if window is not None else 'none',
                'none' if type(ceiling) is not list else 'without-capability' if CAPABILITY not in ceiling else 'ok')
            return None
        run = binding['run']
        if run in self.runs:
            raise ProviderDenied('Browser tool service already bound for this run.')
        if input_lock is not None and (type(input_lock) is not dict or set(input_lock) != {'socket'}
                                       or type(input_lock['socket']) is not str):
            raise ProviderDenied('Invalid browser input lock.')
        from .browser_console import BROWSER_SESSION
        entry = self._client_entry(client_entry)
        features = run_features(self.features, client=entry is not None, session=session, input_lock=input_lock)
        reached = self._reach_config(run)
        directory, private = self._directory(run)
        socket_path = directory / SOCKET_NAME
        if len(os.fsencode(socket_path)) > MAX_UNIX_PATH_BYTES:
            raise ProviderDenied('Browser tool socket path exceeds the Unix pathname limit.')
        config = {
            'socket': str(socket_path), 'group': self.worker_gid, 'state': self.state,
            'worker_uid': self.worker_uid, 'controller_uid': os.geteuid(),
            'guardian': {'socket': self.guard_socket, 'uid': os.geteuid()},
            'audit': self.audit, 'vsock': self.vsock,
            'hostname': self.hostname, 'statement': self.statement, 'dispatch': self.dispatch,
            'deadline': deadline, 'features': features,
            'hostname_database': (None if self.hostname_records is None
                                  else self.hostname_records.child_selection(deepcopy(self.hostname_context))),
            'hostname_context': deepcopy(self.hostname_context),
            'client_service': deepcopy(self.client_service),
        }
        if input_lock is not None:
            # ADR 0110 (2026-11-14): each step of a run beside the member's desktop holds the gateway's input lock.
            config['input_lock'] = dict(input_lock)
        config.update(reached)
        if BROWSER_SESSION in features:
            # ADR 0300 amendment, rule A4: the run's commands go to its agent's own hidden Chrome.
            config['session'] = session
        if binding.get('owner') != self.state['owner']:
            raise ProviderDenied('Browser database owner conflicts.')
        from .browser_execution_contract import BrowserNamespace
        scope = BrowserNamespace(dict(binding['owner']), run, self.state['generation'], self.statement)
        records = self.database_factory.open_namespace(scope, enroll=True)
        self.namespaces[run] = records
        config['database'] = dict(self.database)
        config['database_binding'] = dict(owner=scope.owner, run=scope.run, generation=scope.generation)
        spawn_started = False
        try:
            config_path = private / 'config.json'
            descriptor = os.open(config_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'w') as stream:
                json.dump(config, stream)
            spawn_options = {'pass_fds': (self.database['profile_fd'],)}
            if self.hostname_records is not None:
                from .hostname_state import ENVIRONMENT
                channel = self.hostname_records.launch_channel(deepcopy(self.hostname_context))
                spawn_options = {'pass_fds': (self.database['profile_fd'], *(
                    channel['profiles'][group]['profile_fd'] for group in sorted(channel['profiles']))),
                    'env': {**os.environ, ENVIRONMENT: json.dumps(channel, sort_keys=True, separators=(',', ':'))}}
            with open(private / 'stderr.log', 'ab') as errors:
                spawn_started = True
                self.runs[run] = self.spawn(
                    [self.python, '-c', self.service_entry, '--config', str(config_path)],
                    cwd=self.runtime, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors, **spawn_options)
        except BaseException as error:
            # Popen's OSError means no child started. An injected spawn must
            # keep that contract; other launch failures can be uncertain.
            no_child = not spawn_started or isinstance(error, OSError)
            try:
                if run in self.runs:
                    self._stop(run)
                else:
                    self._release_namespace(run, close=no_child)
            except BaseException:
                error.add_note('Browser service retirement or database closure unconfirmed.')
            raise
        try:
            ready = time.monotonic() + READY_SECONDS
            while not socket_path.exists():
                if self.runs[run].poll() is not None or time.monotonic() >= ready:
                    raise ProviderDenied('Browser tool service did not start.')
                time.sleep(.05)
            self.call(socket_path, {'action': 'browser.bind', 'run': run, 'window': window,
                                    'dispatch': dispatch, 'deadline': deadline,
                                    'reviewer': deepcopy(reviewer),
                                    **({'client_entry': entry} if entry is not None else {})},
                      expected_uid=os.geteuid())
        except (ProviderDenied, OSError):
            # An absent prerequisite (no policy, no reviewer, no window) or a
            # failed start: stop the service, and the run declares no tool.
            self._stop(run)
            return None
        return worker_entry(binding, {'socket': str(socket_path), 'uid': os.geteuid()},
                            features=features)

    def close(self):
        """Release this launcher after its callers have stopped every run."""
        for run in tuple(self.runs):
            self._stop(run)
        if self.database_factory is not None:
            self.database_factory.close()
            self.database_factory = None

    def unbind(self, *, run):
        if run not in self.runs:
            return
        try:
            self.call(self.root / run / SOCKET_NAME, {'action': 'browser.unbind', 'run': run},
                      expected_uid=os.geteuid())
        except (ProviderDenied, OSError):
            pass  # The process stop below ends the binding either way.
        finally:
            self._stop(run)
