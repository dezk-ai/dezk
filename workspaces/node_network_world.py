"""One world-owned network refresh loop; runtime calls never read Django."""
from contextlib import contextmanager
from copy import deepcopy
import logging
import threading
import time

from .errors import ProviderDenied
from .hostname_node_network import NodeHostnameNetwork
from .hostname_egress_runtime import generation_context, launch_mode, receipt
from .node_authority import checked_hostname_policy, _reuse_node_document


FAILING_WARN_SECONDS = 10
SLOW_REFRESH_SECONDS = 3


def _refusal(exc):
    """The refusal and its first cause, as fixed refusal text and type names, for the refresh
    warning. A failed install keeps the company's node reads closed, so its reason must be readable."""
    cause = exc.__cause__ or exc.__context__
    text = f'{type(exc).__name__}: {str(exc)[:160]}'
    # Which host service and action refused, as the model worker failure log names them.
    service, action = getattr(exc, 'rpc_service', None), getattr(exc, 'rpc_action', None)
    if isinstance(service, str):
        text += f' refused_by={service}:{action if isinstance(action, str) else "-"}'
    return text + (f' (cause {type(cause).__name__}: {str(cause)[:160]})' if cause is not None else '')


class NodeDocumentPolicySource:
    """The generation policy source of a node network world (ADR 0246 slice 2).

    `NodeNetworkWorld` installs each generation's policy from the applied node document, so it never calls the
    lifecycle's policy source. This source keeps the egress stores and services that a source enables, reads no
    Django model or setting, and refuses a direct call, so the egress of a node world needs no control-plane login.
    It is an application guard."""

    def __init__(self, mode):
        self.mode = launch_mode(mode)

    def __call__(self, context):
        raise ProviderDenied('The node document gives the hostname policy of a node world generation.')


class RefreshFirstLock:
    """The re-entrant lock of a node world. A waiting document refresh takes it before every other waiter.

    The stop of a computer can hold the lock for seconds on a busy server. With several stops in a row, a new
    node document waited until the applied one had expired, and every running turn of the node ended."""

    def __init__(self):
        self._free = threading.Condition()
        self._owner, self._depth, self._refreshing = None, 0, 0

    # threading.Condition asks these of its lock; a wait releases every level of a nested hold.
    def _is_owned(self):
        return self._owner == threading.get_ident()

    def locked(self):
        return self._owner is not None

    def _release_save(self):
        with self._free:
            depth, self._depth = self._depth, 1
            self.release()
        return depth

    def _acquire_restore(self, depth):
        self.acquire()
        self._depth = depth

    def acquire(self, blocking=True, timeout=-1, *, first=False):
        """As `threading.RLock.acquire`: False when the lock did not become free in time."""
        limit = (None if timeout < 0 else timeout) if blocking else 0
        with self._free:
            if not self._is_owned():
                self._refreshing += first
                try:
                    if not self._free.wait_for(
                            lambda: self._owner is None and (first or not self._refreshing), limit):
                        return False
                finally:
                    self._refreshing -= first
                self._owner = threading.get_ident()
            self._depth += 1
        return True

    def release(self):
        with self._free:
            if not self._is_owned():
                raise RuntimeError('World lock is not held by this thread.')
            self._depth -= 1
            if not self._depth:
                self._owner = None
                self._free.notify_all()

    __enter__ = acquire

    def __exit__(self, *_exc):
        self.release()

    @contextmanager
    def first(self):
        self.acquire(first=True)
        try:
            yield
        finally:
            self.release()


class NodeNetworkWorld:
    """The world's network owner. ADR 0107: it holds one journal, enforcer, and
    publication source per assigned company, and every call selects them by
    the generation owner's company; a company it does not hold is refused as
    unavailable, never served from another company's document."""

    def __init__(self, node, lifecycle, source, *, interval=2, wake=None):
        if not 0 < interval <= 5:
            raise ProviderDenied('Invalid node refresh interval.')
        self.lifecycle = lifecycle
        self.launch_tenant = node.binding.tenant
        self.tenants = {self.launch_tenant: (node, NodeHostnameNetwork(node, lifecycle), source)}
        self.interval = interval
        self.lock = RefreshFirstLock()
        self._starting = 0
        self._starts_done = threading.Condition(self.lock)
        self.refresh_lock = threading.Lock()
        # When each other company's refresh began failing, while it still fails.
        self.failing_since = {}
        self.states = {}
        # The applied document each tracked generation last renewed under.
        self.renewed = {}
        # The bytes of each company's last installed document.
        self.installed = {}
        self.offline = set()
        self.ready = False
        self.stop_event = threading.Event()
        from .node_wake import NodeWakeEvent
        self.wake = NodeWakeEvent() if wake is None else wake
        self.thread = None

    @property
    def node(self):
        return self.tenants[self.launch_tenant][0]

    @property
    def network(self):
        return self.tenants[self.launch_tenant][1]

    @network.setter
    def network(self, network):
        node, _, source = self.tenants[self.launch_tenant]
        self.tenants[self.launch_tenant] = (node, network, source)

    @property
    def source(self):
        return self.tenants[self.launch_tenant][2]

    @source.setter
    def source(self, source):
        node, network, _ = self.tenants[self.launch_tenant]
        self.tenants[self.launch_tenant] = (node, network, source)

    def add_tenant(self, node, source):
        """Serve one more company with its own journal and publication source."""
        with self.lock:
            tenant = node.binding.tenant
            if node.binding.node != self.node.binding.node:
                raise ProviderDenied('Node authority scope mismatch.')
            current = self.tenants.get(tenant)
            if current is not None:
                if current[0] is not node:
                    raise ProviderDenied('World network company conflicts.')
                return
            self.tenants[tenant] = (node, NodeHostnameNetwork(node, self.lifecycle), source)

    def _entry(self, tenant):
        entry = self.tenants.get(tenant)
        if entry is None:
            raise ProviderDenied('World network owner unavailable.')
        return entry

    def _close_states(self, tenant=None):
        errors = []
        for _key, state in list(self.states.items()):
            if tenant is not None and state['owner']['tenant'] != tenant:
                continue
            try:
                self.fence(state)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise ProviderDenied('World network cleanup unconfirmed.') from errors[0]

    def refresh(self):
        with self.refresh_lock:
            launch_error = None
            for tenant in list(self.tenants):
                try:
                    self._refresh(tenant)
                    self.failing_since.pop(tenant, None)
                except Exception as exc:
                    if tenant == self.launch_tenant:
                        launch_error = exc
                    else:
                        self._company_refusal(tenant, exc)
            if launch_error is not None:
                raise launch_error

    def _company_refusal(self, tenant, exc):
        """Another company's refresh refusal is a warning only once it lasts. After a start of an install each
        company's 30-second node document has expired until the publisher renews it (`reason=expired` in the
        publisher log, 2026-11-18), and the next refresh a second later succeeds."""
        now = time.monotonic()
        since = self.failing_since.setdefault(tenant, now)
        lasting = now - since >= FAILING_WARN_SECONDS
        if lasting:
            self.failing_since[tenant] = now  # one warning in each period while it still fails
        logging.getLogger(__name__).log(
            logging.WARNING if lasting else logging.INFO,
            'Node network refresh unavailable for one company: tenant=%s seconds=%d %s', tenant, now - since,
            _refusal(exc))

    @_reuse_node_document()
    def _refresh(self, tenant):
        node, network, source = self._entry(tenant)
        # No lock across authenticated fetch: generation fencing cannot wait on the publisher.
        try:
            started = time.perf_counter()
            raw = source.current(node.binding)
            if self._unchanged(tenant, node, network, raw):
                return
            fetched = time.perf_counter()
            with self.lock.first():
                entered = time.perf_counter()
                node.install(raw, network)
                applied = node.applied()
                self.installed[tenant] = raw
                if tenant == self.launch_tenant:
                    self.ready = True
            installed = time.perf_counter()
            self._renew(tenant, applied, network)
            ended = time.perf_counter()
            if ended - started >= SLOW_REFRESH_SECONDS:
                logging.getLogger(__name__).warning(
                    'Node network refresh slow: fetch=%.1f lock=%.1f install=%.1f renew=%.1f', fetched - started,
                    entered - fetched, installed - entered, ended - installed)
        except Exception:
            with self.lock.first():
                # A fetch that fails while the applied document stands is
                # ridden out: every binding and kernel timeout already ends
                # with that document (renewal deadlines are bounded by its
                # expiry), so nothing widens, and the next refresh renews.
                # Closing every generation on one failed fetch turned each
                # restriction barrier (a schedule ending, a login) into a
                # loss of network for every running bot: the publisher cannot
                # republish the node document until the barrier clears, and
                # node.current refuses the old one (iteration 38, 2026-09-19).
                try:
                    node.applied()
                    standing = True
                except ProviderDenied:
                    standing = False
                if not standing:
                    if tenant == self.launch_tenant:
                        self.ready = False
                    node.invalidate()
                    self._close_states(tenant)
            raise

    def _pending(self, tenant, applied, network):
        """The running generations of a company that have not renewed under the applied document, the one with
        the earliest end first. The publisher replaces a document before it expires; an expired one renews,
        fails and fences."""
        ends = {key: self.renewed.get(key) for key, state in list(self.states.items())
                if key not in self.offline and state['owner']['tenant'] == tenant}
        return sorted((key for key, last in ends.items()
                       if last != applied or network.clock() * 1000 >= applied.expires_at_ms),
                      key=lambda key: 0 if ends[key] is None else ends[key].expires_at_ms)

    def _unchanged(self, tenant, node, network, raw):
        """True when the fetched document is the applied one and every generation has renewed under it, so
        this refresh needs no lock. A lapsed or restricted document has no applied value."""
        if self.installed.get(tenant) != raw:
            return False
        try:
            return not self._pending(tenant, node.applied(), network)
        except ProviderDenied:
            return False

    def _renew(self, tenant, applied, network):
        """Renew each generation under the applied document. The lock is free between two of them. After one
        interval the next refresh fetches first and then continues here, so a newer document never waits for
        all of them."""
        until = time.perf_counter() + self.interval
        for key in self._pending(tenant, applied, network):
            if self.stop_event.is_set():
                return
            with self.lock.first():
                state = self.states.get(key)
                if state is None or key in self.offline:
                    continue  # stopped since the list was made
                try:
                    network.renew(state)
                    self.renewed[key] = applied
                except Exception:
                    # A generation whose renewal fails (a denial, or a
                    # kernel command failing because the guest just died:
                    # CalledProcessError, 2026-09-19) is fenced and dropped;
                    # the other generations still renew this cycle.
                    try:
                        network.fence(state)
                    except Exception:
                        logging.getLogger(__name__).warning(
                            'Node network fence unconfirmed: generation=%s', state.get('generation'))
                    self.states.pop(key, None)
                    self.renewed.pop(key, None)
            if time.perf_counter() >= until:
                self.wake.request()
                return

    def run(self):
        if self.thread is not None:
            raise ProviderDenied('World network already running.')
        self.refresh()
        def loop():
            while True:
                self.wake.wait(self.interval)
                if self.stop_event.is_set():
                    return
                self.wake.clear()  # A request during refresh remains pending.
                try:
                    self.refresh()
                except Exception as exc:
                    logging.getLogger(__name__).warning('Node network refresh unavailable: %s', _refusal(exc))
        self.thread = threading.Thread(target=loop, name='node-network-refresh', daemon=True)
        self.thread.start()
        return self

    def start(self, state):
        with self.lock:
            if not self.ready or self.stop_event.is_set():
                raise ProviderDenied('World node network unavailable.')
            context = generation_context(state, 'none')
            from .hostname_policy_binding import HostnamePolicyBindingError
            try:
                self.lifecycle.binding_store.require_generation_open(
                    owner=context['owner'], generation=context['generation'])
            except HostnamePolicyBindingError as exc:
                raise ProviderDenied('World generation network is retired.') from exc
            node, network, _ = self._entry(context['owner']['tenant'])
            subject = node.policy(context['owner']['subject'])
            key = (state['owner']['workspace'], state['generation'])
            if subject.hostname_policy is None or checked_hostname_policy(subject.hostname_policy)['mode'] == 'none':
                prepare=getattr(self.lifecycle.runtime.adapter,'prepare_generation',None)
                if prepare is not None:prepare(context)
                self.lifecycle.runtime.adapter.packets.deny(context)
                self.offline.add(key)
                result = receipt(context, 'ready')
                self.states[key] = deepcopy(state)
                self.renewed.pop(key, None)
                return result
            prepare_start = getattr(network, '_prepare_start', None)
            if prepare_start is None:
                result = network.start(state)
                self.states[key] = deepcopy(state)
                self.renewed.pop(key, None)
                return result
            plan = prepare_start(state)
            self._starting += 1
        try:
            try:
                network._start_services(state, plan)
            except BaseException:
                with self.lock:
                    network._abort_start(plan)
                raise
            with self.lock:
                if not self.ready or self.stop_event.is_set():
                    network._abort_start(plan)
                    raise ProviderDenied('World node network unavailable.')
                result = network._finish_start(state, plan)
                self.states[key] = deepcopy(state)
                self.renewed.pop(key, None)
                return result
        finally:
            with self.lock:
                self._starting -= 1
                if self._starting == 0:
                    self._starts_done.notify_all()

    def fence(self, state):
        with self.lock:
            context = generation_context(state, 'none')
            tenant = context['owner']['tenant']
            _, network, _ = self._entry(tenant)
            key = (state['owner']['workspace'], state['generation'])
            # Backend cleanup can precede first boot; absence must still be observed.
            if key in self.states and key not in self.offline:
                result = network.fence(state)
            else:
                contexts = self.lifecycle.store.tenant_contexts(tenant)
                found = next((item for item in contexts if item['owner'] == state['owner']
                              and item['generation'] == state['generation']), None)
                if found is None:
                    # The generation's own journaled mode, not the launch mode: a company
                    # may run in another mode under per-company modes (ADR 0026 amendment).
                    supervisor = getattr(getattr(self.lifecycle, 'runtime', None), 'adapter', None)
                    recorded = getattr(supervisor, 'recorded_mode', lambda *args: None)(
                        state['owner']['workspace'], state['generation'])
                    lifecycle = (self.lifecycle.for_mode(recorded)
                                 if recorded and recorded != self.lifecycle.runtime.mode else self.lifecycle)
                    result = lifecycle.fence(state)
                else:
                    result = network.fence(state)
            self.states.pop(key, None)
            self.renewed.pop(key, None)
            self.offline.discard(key)
            return result

    def guardian_configuration(self, state):
        return {'network_owner': 'node'}

    def adopt(self, state):
        """At a dispatch boundary, apply a pending pure widening to a tracked
        generation in place (ADR 0121). An offline or untracked generation is
        left alone (``None``). A failed adoption fences the generation and
        drops it, so the caller reads it as fenced and boots a fresh one."""
        with self.lock:
            key = (state['owner']['workspace'], state['generation'])
            if key in self.offline or key not in self.states:
                return None
            tracked = self.states[key]
            _, network, _ = self._entry(tracked['owner']['tenant'])
            self.renewed.pop(key, None)
            try:
                return network.adopt(tracked)
            except Exception:
                self.states.pop(key, None)
                raise

    def policy_expiry(self, state, *, now):
        """None for an offline generation; ``now`` for a generation this loop
        does not track (fenced after a policy change or a failed renewal, or
        never started), which a held bot session reads as a fenced network
        and boots a fresh generation for; else the applied policy's expiry."""
        with self.lock:
            if (state['owner']['workspace'], state['generation']) in self.offline:
                return None
            if (state['owner']['workspace'], state['generation']) not in self.states:
                return now
            # Freshness belongs to this loop, not a viewer or held-session timer.
            _, network, _ = self._entry(state['owner']['tenant'])
            _, policy, _, _ = network._authority(state)
            return policy['expires_at']

    def close(self):
        self.stop_event.set()
        self.wake.request()
        if self.thread is not None:
            self.thread.join(timeout=12)
            if self.thread.is_alive():
                raise ProviderDenied('World network refresh thread did not stop.')
        with self.lock:
            self.ready = False
            for node, _, _ in self.tenants.values():
                node.invalidate()
            self._close_states()
            deadline = time.monotonic() + 20
            while self._starting > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProviderDenied('World network start did not finish before close.')
                self._starts_done.wait(timeout=remaining)
            for node, _, _ in self.tenants.values():
                node.close()
            for store in (self.lifecycle.store, self.lifecycle.binding_store, self.lifecycle.window_audit_store):
                store.close()
