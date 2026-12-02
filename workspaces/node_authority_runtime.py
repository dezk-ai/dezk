"""Single-writer durable node state and a read-only trusted-host Unix service.

This adapter does not fetch from Django, authenticate remote publication, or
implement kernel egress enforcement. Restart requires confirmed re-enforcement.
"""
from contextlib import ExitStack
from dataclasses import asdict
import fcntl
import json
import os
from pathlib import Path
import stat
import time

from .service_rpc import RPC_MAX_RESPONSE_LIMIT, canonical, rpc
from .metric_hooks import authority_read_observed, publish_authority_state
from .firecracker import FreshnessUnavailable, ProviderDenied
from .managed_policy_state import _private_file
from .node_authority import (
    AtomicNodeAuthority, NodeAuthorityBinding, NodeAuthorityDocument,
    SessionEligibility, SubjectAuthority, _closed, _digest, _integer, _reuse_node_document,
)
from .boot_identity import same_file


class DurableNodeAuthority(AtomicNodeAuthority):
    """One company's node journal in the node process records (PostgreSQL only).

    A missing records backend refuses; no local journal file is opened or created.
    """
    def __init__(self, directory, binding, *, wall_ms=None, records=None):
        super().__init__(binding, wall_ms=wall_ms)
        self._records = records
        self._file_lock = None
        self._closed = False
        directory = Path(directory).absolute()
        try:
            if records is None:
                raise ProviderDenied('Node authority records required.')
            for parent in (directory, *directory.parents):
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode):
                    raise ProviderDenied('Node authority ancestry must be directories.')
                if parent == directory:
                    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                        raise ProviderDenied('Private node authority directory required.')
                elif info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
                    raise ProviderDenied('Node authority ancestry is writable.')
            expected=records.binding()
            original_lock=expected.get('process_lock')
            launch=(original_lock is not None and binding.tenant==json.loads(expected['launch_binding'])['tenant'])
            if launch:
                if str(directory/'node.lock')!=original_lock['path']:
                    raise ProviderDenied('Original admitted node process root required.')
                self._file_lock=os.open(directory/'node.lock',os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
            else:
                self._file_lock = _private_file(directory / 'node.lock')
            fcntl.flock(self._file_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if launch:
                pin=expected['process_lock'];info=os.fstat(self._file_lock)
                if (str(directory/'node.lock')!=pin['path'] or info.st_uid!=pin['uid'] or info.st_nlink!=1
                        or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o600
                        or not same_file(info,pin['inode'])):
                    raise ProviderDenied('Original held node process lock required.')
                # A restore can complete uncertainly during earlier catalog
                # admission. Check again under the original held lock before
                # any enrollment or startup mutation can occur.
                from .node_process_records import RESTORE_INTENT
                if os.path.lexists(directory/RESTORE_INTENT):
                    raise ProviderDenied('Original node restore outcome requires exact inspection.')
            with records.transaction():
                records.enroll_authority(asdict(binding))
                retained = records.authority(binding.tenant)
            row = (retained['binding'],retained['required_revision'],retained['candidate'])
            if row[0] != canonical(asdict(binding)):
                raise ProviderDenied('Node authority journal binding mismatch.')
            _integer(row[1])
            candidate = NodeAuthorityDocument.decode(row[2]) if row[2] is not None else None
            if candidate is not None and candidate.binding != binding:
                raise ProviderDenied('Node authority journal binding mismatch.')
            self._required_revision, self._candidate = row[1], candidate
            # A durable candidate is never evidence that current enforcers applied it.
        except Exception as exc:
            self.close()
            if isinstance(exc, ProviderDenied):
                raise
            raise ProviderDenied('Node authority journal unavailable.') from exc

    def _remember(self, candidate, required_revision):
        if self._closed:
            raise ProviderDenied('Node authority journal closed.')
        try:
            with self._records.transaction():
                self._records.remember(self.binding.tenant,required_revision,
                                       candidate.encode() if candidate is not None else None)
        except Exception as exc:
            # Stop this instance even if the records cannot confirm the write.
            self._closed = True
            raise ProviderDenied('Node authority persistence is unavailable.') from exc

    def _before_ack(self):
        if self._closed:
            raise ProviderDenied('Node authority journal closed.')

    @_reuse_node_document()
    def refresh(self, source, enforcer):
        """The source adapter authenticates the current publisher assignment."""
        with self._lock:
            if self._closed:
                raise ProviderDenied('Node authority refresh unavailable.')
        return self.install(source.current(self.binding), enforcer)

    def _current(self, minimum_revision=0):
        if self._closed:
            raise ProviderDenied('Current node authority is unavailable.')
        return super()._current(minimum_revision)

    def close(self):
        with self._lock:
            self._closed = True
            self._unavailable = True
            publish_authority_state(self)
            self._changed()
            if self._records is not None:
                self._records.close()
                self._records = None
            if self._file_lock is not None:
                os.close(self._file_lock)
                self._file_lock = None


class NodeAuthorityRegistry:
    """ADR 0107: one durable node journal per assigned company on this node.

    The launch company keeps the journal it was created with; every other
    company gets its own private directory, lock, journal, and epoch under
    ``tenants/``. A company without a journal answers exactly as a foreign
    one: the registry never falls back to another company's journal.
    """

    def __init__(self, root, launch, *, records_factory=None):
        if not isinstance(launch, AtomicNodeAuthority):
            raise ProviderDenied('Trusted node authority required.')
        if records_factory is None:
            raise ProviderDenied('Node authority records required.')
        self.root, self.launch = Path(root).absolute(), launch
        self.records_factory = records_factory
        self.node = launch.binding.node
        self._stores = {launch.binding.tenant: launch}
        self._lock = __import__('threading').RLock()

    def add(self, binding):
        """Open or create one company's journal; idempotent for its binding."""
        if type(binding) is not NodeAuthorityBinding or binding.node != self.node:
            raise ProviderDenied('Node authority scope mismatch.')
        with self._lock:
            existing = self._stores.get(binding.tenant)
            if existing is not None:
                if existing.binding != binding:
                    raise ProviderDenied('Node authority journal binding mismatch.')
                return existing
            directory = self.root / 'tenants' / binding.tenant
            directory.parent.mkdir(mode=0o700, exist_ok=True)
            directory.mkdir(mode=0o700, exist_ok=True)
            store = DurableNodeAuthority(directory, binding, records=self.records_factory.open_backend())
            store.on_change = self.launch.on_change
            self._stores[binding.tenant] = store
            return store

    def get(self, tenant):
        with self._lock:
            store = self._stores.get(tenant)
        if store is None:
            raise ProviderDenied('Current node owner is unavailable.')
        return store

    def stores(self):
        with self._lock:
            return list(self._stores.values())

    def tenants(self):
        with self._lock:
            return sorted(self._stores)

    def close(self):
        with self._lock:
            for tenant, store in list(self._stores.items()):
                if store is not self.launch:
                    store.close()
                    del self._stores[tenant]


class _SingleRegistry:
    """A lone journal behaves as a registry of one company."""

    def __init__(self, store):
        self.launch, self.node = store, store.binding.node

    def get(self, tenant):
        if tenant != self.launch.binding.tenant:
            raise ProviderDenied('Current node owner is unavailable.')
        return self.launch

    def stores(self):
        return [self.launch]


class NodeAuthorityReadService:
    """The socket's kernel peer UID selects trusted readers, never guest identity.

    ADR 0107: a request may name a ``tenant``; without one it means the launch
    company, as before. ``node.resolve`` without a tenant must resolve in
    exactly one company's journal. ``node.owner`` always follows the owner's
    company. ``node.binding`` answers a company's current binding.
    """
    def __init__(self, store, *, reader_uids):
        if isinstance(store, AtomicNodeAuthority):
            store = _SingleRegistry(store)
        if (not isinstance(store, (NodeAuthorityRegistry, _SingleRegistry)) or type(reader_uids) is not frozenset
                or not reader_uids or any(type(uid) is not int or uid < 0 for uid in reader_uids)):
            raise ProviderDenied('Trusted node authority readers required.')
        self.registry, self.reader_uids = store, reader_uids

    @property
    def store(self):
        return self.registry.launch

    @store.setter
    def store(self, store):
        if not isinstance(self.registry, _SingleRegistry) or not isinstance(store, AtomicNodeAuthority):
            raise ProviderDenied('Trusted node authority required.')
        self.registry = _SingleRegistry(store)

    @property
    def multi(self):
        # A service over one journal keeps the original closed shapes exactly;
        # only a registry-backed service accepts a named company.
        return isinstance(self.registry, NodeAuthorityRegistry)

    def _tenant_store(self, request, fields):
        """The store a request names, with its closed shape checked."""
        if self.multi and isinstance(request, dict) and 'tenant' in request:
            _closed(request, fields | {'tenant'})
            if type(request['tenant']) is not str:
                raise ProviderDenied('Unsupported node authority shape.')
            return self.registry.get(request['tenant'])
        _closed(request, fields)
        return self.registry.launch

    def _resolve_any(self, digest, minimum_revision):
        stores = self.registry.stores()
        if len(stores) == 1:
            # One company: exactly the single-journal answer, errors included.
            return stores[0].resolve(digest, minimum_revision=minimum_revision)
        found, lapsed = [], None
        for store in stores:
            try:
                found.append(store.resolve(digest, minimum_revision=minimum_revision))
            except ProviderDenied as exc:
                if isinstance(exc, FreshnessUnavailable) or getattr(exc, 'retryable', False) is True:
                    lapsed = exc
        if len(found) == 1:
            return found[0]
        if not found and lapsed is not None:
            raise lapsed
        raise ProviderDenied('Current node session is unavailable.')

    @authority_read_observed
    def handle(self, request, uid):
        return self._read(request, uid)

    def _read(self, request, uid):
        """The answer of one read; a subclass may answer further reads first (docs/editions.md)."""
        limit = RPC_MAX_RESPONSE_LIMIT
        action = request.get('action') if isinstance(request, dict) else None
        if type(uid) is not int or uid not in self.reader_uids:
            raise ProviderDenied('Node authority read denied.')
        if action == 'node.binding' and self.multi:
            _closed(request, {'action', 'tenant'})
            result = asdict(self.registry.get(request['tenant']).binding)
        elif action == 'node.models':
            store = self._tenant_store(request, {'action', 'minimum_revision'})
            result = store.model_settings(request['minimum_revision'])
        elif action == 'node.applied':
            # The tenant-wide receipt alone: the applied revision, restriction
            # mark and expiry a reader that names no session judges the
            # tenant's assignment by.
            store = self._tenant_store(request, {'action', 'minimum_revision'})
            _integer(request['minimum_revision'])
            result = asdict(store.applied(minimum_revision=request['minimum_revision']))
        elif action == 'node.revocation':
            store = self._tenant_store(request, {'action', 'session_digest', 'restriction_revision'})
            result = asdict(store.revocation(request['session_digest'], request['restriction_revision']))
        elif action == 'node.owner':
            _closed(request, {'action', 'owner', 'minimum_revision'})
            owner = request['owner']
            store = self.registry.get(owner.get('tenant') if isinstance(owner, dict) else None)
            result = store.resolve_owner(owner, minimum_revision=request['minimum_revision']).value()
        elif action == 'node.resolve':
            if self.multi and 'tenant' in request:
                store = self._tenant_store(request, {'action', 'session_digest', 'minimum_revision'})
                result = store.resolve(request['session_digest'],
                                       minimum_revision=request['minimum_revision']).value()
            elif self.multi:
                _closed(request, {'action', 'session_digest', 'minimum_revision'})
                result = self._resolve_any(request['session_digest'], request['minimum_revision']).value()
            else:
                _closed(request, {'action', 'session_digest', 'minimum_revision'})
                result = self.registry.launch.resolve(request['session_digest'],
                                                      minimum_revision=request['minimum_revision']).value()
        else:
            read = added_read(action)
            if read is None:
                raise ProviderDenied('Node authority read denied.')
            result, limit = read.read(self.registry, request), read.response_limit
        if len(canonical({'ok': True, 'result': result}).encode()) + 1 > limit:
            raise ProviderDenied('Node authority read exceeds transport bound.')
        return result


def added_read(action):
    """docs/editions.md: the further read ``action`` of the node authority service that a providers part gives, or
    None. The part is a mapping from an action name to a value with ``read(registry,
    request)`` and ``response_limit``. The open tree has no such part, so the service refuses every other action; a
    commercial tree decides by its tree, not by the environment, and refuses at its first read when the part is
    missing. An application guard on the read set."""
    from .edition import COMMERCIAL, open_tree
    from .extensions import provided
    if type(action) is not str or open_tree():
        return None
    reads = provided('added_node_reads', {'DEZK_EDITION': COMMERCIAL})
    return None if reads is None else reads.get(action)


FRESHNESS_WAIT_SECONDS = 60   # A node document that is not current is asked for again this long.
FRESHNESS_RETRY_SECONDS = 1
# A member's content request waits out the install of a changed document (under 1 s on a test install,
# 2026-11-08), but not the full turn bound, so a stopped publisher still fails a page read quickly.
# It stays under the 8 s host RPC wait, or the caller gives up first with a 503.
REQUEST_FRESHNESS_WAIT_SECONDS = 5
_sleep, _monotonic = time.sleep, time.monotonic


def held(read, *, wait=None, interval=None):
    """Call ``read`` again while it is refused by a lapse of published freshness.

    The node authority reader answers a hold while the next document is
    enforced or a restriction is ahead of the applied one; the callers that
    reach it outside the worker's measured host calls (the model session's
    admission check, the model policy read) ended the turn on the first
    refusal instead (iteration 52 on a shared install, 2026-09-19). A final
    denial, or a lapse outlasting the bound, is raised as it stands.
    """
    wait = FRESHNESS_WAIT_SECONDS if wait is None else wait
    interval = FRESHNESS_RETRY_SECONDS if interval is None else interval
    deadline = _monotonic() + wait
    while True:
        try:
            return read()
        except ProviderDenied as exc:
            transient = isinstance(exc, FreshnessUnavailable) or getattr(exc, 'retryable', False) is True
            if not transient or _monotonic() >= deadline:
                raise
            _sleep(interval)


def _named(request, binding, named):
    # ADR 0107: a read for a company other than the node's launch company
    # names it; a socket over one journal refuses a named company.
    if type(named) is not bool:
        raise ProviderDenied('Trusted node authority server required.')
    return {**request, 'tenant': binding.tenant} if named else request


def company_binding(launch, value, tenant, refusal='Current node owner is unavailable.'):
    """ADR 0107: the binding a trusted node service reported for ``tenant``.
    The launch company's must equal the launch binding; another company's must
    be on the same node. A named read then checks it is that company's current
    binding. Anything else refuses with ``refusal``."""
    try:
        _closed(value, {'node', 'tenant', 'tenant_epoch'})
        binding = NodeAuthorityBinding(**value)
    except (ProviderDenied, TypeError, ValueError) as exc:
        raise ProviderDenied(refusal) from exc
    if (type(launch) is not NodeAuthorityBinding or binding.tenant != tenant or binding.node != launch.node
            or (tenant == launch.tenant and binding != launch)):
        raise ProviderDenied(refusal)
    return binding


def current_company_binding(path, *, launch, server_uid, tenant, refusal='Current node owner is unavailable.'):
    """ADR 0107: the launch binding, or another company's current binding
    read from the node itself. A node that does not serve the company, or
    serves one journal only, refuses; so does every other failure."""
    if type(launch) is not NodeAuthorityBinding or type(tenant) is not str:
        raise ProviderDenied(refusal)
    if tenant == launch.tenant:
        return launch
    try:
        binding = read_node_binding(path, server_uid=server_uid, tenant=tenant)
    except (ProviderDenied, OSError) as exc:
        raise ProviderDenied(refusal) from exc
    return company_binding(launch, asdict(binding), tenant, refusal)


def read_node_login(path, *, launch, server_uid, session_digest, minimum_revision=0):
    """ADR 0107: resolve a login across the node's companies. The node answers
    from the one company whose journal holds it; the answer is checked against
    that company's binding on this node. With one company this is exactly
    ``read_node_authority`` for the launch binding."""
    if type(launch) is not NodeAuthorityBinding or type(server_uid) is not int or server_uid < 0:
        raise ProviderDenied('Trusted node authority server required.')
    _digest(session_digest)
    _integer(minimum_revision)
    value = rpc(path, {'action': 'node.resolve', 'session_digest': session_digest,
                      'minimum_revision': minimum_revision}, expected_uid=server_uid,
                response_limit=RPC_MAX_RESPONSE_LIMIT)
    try:
        reported = value['applied']['binding']
        tenant = reported['tenant']
    except (KeyError, TypeError) as exc:
        raise ProviderDenied('Node authority read binding mismatch.') from exc
    binding = company_binding(launch, reported, tenant, 'Node authority read binding mismatch.')
    return checked_node_response(value, binding=binding, session_digest=session_digest,
                                 minimum_revision=minimum_revision)


def read_node_authority(path, *, binding, server_uid, session_digest, minimum_revision=0, named=False):
    """One host read, with no cache or fallback to a consumer-specific copy."""
    if type(binding) is not NodeAuthorityBinding or type(server_uid) is not int or server_uid < 0:
        raise ProviderDenied('Trusted node authority server required.')
    _digest(session_digest)
    _integer(minimum_revision)
    value = rpc(path, _named({'action': 'node.resolve', 'session_digest': session_digest,
                      'minimum_revision': minimum_revision}, binding, named), expected_uid=server_uid,
                response_limit=RPC_MAX_RESPONSE_LIMIT)
    return checked_node_response(value, binding=binding, session_digest=session_digest,
                                 minimum_revision=minimum_revision)


def read_node_applied(path, *, binding, server_uid, minimum_revision=0, named=False):
    """The current document's receipt for the reader's tenant, with no session
    or subject: what a tenant-scoped reader needs where the legacy consumer read its own applied snapshot."""
    if type(binding) is not NodeAuthorityBinding or type(server_uid) is not int or server_uid < 0:
        raise ProviderDenied('Trusted node authority server required.')
    _integer(minimum_revision)
    value = rpc(path, _named({'action': 'node.applied', 'minimum_revision': minimum_revision}, binding, named),
                expected_uid=server_uid, response_limit=RPC_MAX_RESPONSE_LIMIT)
    return checked_applied(value, binding=binding, minimum_revision=minimum_revision)


def read_node_revocation(path, *, binding, server_uid, session_digest, restriction_revision, named=False):
    """The node's current applied receipt after the named login is absent."""
    if type(binding) is not NodeAuthorityBinding or type(server_uid) is not int or server_uid < 0:
        raise ProviderDenied('Trusted node authority server required.')
    _digest(session_digest)
    _integer(restriction_revision, 1)
    value = rpc(path, _named({'action': 'node.revocation', 'session_digest': session_digest,
                       'restriction_revision': restriction_revision}, binding, named), expected_uid=server_uid,
                response_limit=RPC_MAX_RESPONSE_LIMIT)
    applied = checked_applied(value, binding=binding)
    if applied['restriction_high_water'] < restriction_revision:
        raise ProviderDenied('Node revocation receipt misses its restriction.')
    return applied


def checked_applied(applied, *, binding, minimum_revision=0):
    _closed(applied, {'binding', 'revision', 'restriction_high_water', 'digest', 'expires_at_ms'})
    if applied['binding'] != asdict(binding):
        raise ProviderDenied('Node authority read binding mismatch.')
    _integer(applied['revision'], 1)
    _integer(applied['restriction_high_water'])
    _integer(applied['expires_at_ms'], 1)
    _digest(applied['digest'])
    if (applied['revision'] < minimum_revision
            or applied['restriction_high_water'] > applied['revision']
            or time.time_ns() // 1_000_000 >= applied['expires_at_ms']):
        # A document behind a restriction or past its lease is not yet current;
        # a held read asks again.
        raise FreshnessUnavailable('Node authority read conflict or expiry.')
    return applied


def read_node_owner(path, *, binding, server_uid, owner, minimum_revision=0):
    from .admission_owner import owner_checked
    owner_checked(owner)
    if (type(binding) is not NodeAuthorityBinding or owner['tenant'] != binding.tenant
            or type(server_uid) is not int or server_uid < 0):
        raise ProviderDenied('Trusted node owner reader required.')
    _integer(minimum_revision)
    value = rpc(path, {'action': 'node.owner', 'owner': owner, 'minimum_revision': minimum_revision},
                expected_uid=server_uid, response_limit=RPC_MAX_RESPONSE_LIMIT)
    _closed(value, {'applied', 'session', 'policy'})
    session = SessionEligibility.from_value(value['session'])
    if session.subject != owner['subject'] or session.workspace != owner['workspace']:
        raise ProviderDenied('Node owner read conflicts.')
    return checked_node_response(value, binding=binding, session_digest=session.session_digest,
                                 minimum_revision=minimum_revision)


def checked_node_response(value, *, binding, session_digest, minimum_revision):
    _closed(value, {'applied', 'session', 'policy'})
    applied = value['applied']
    _closed(applied, {'binding', 'revision', 'restriction_high_water', 'digest', 'expires_at_ms'})
    if applied['binding'] != asdict(binding):
        raise ProviderDenied('Node authority read binding mismatch.')
    _integer(applied['revision'], 1)
    _integer(applied['restriction_high_water'])
    _integer(applied['expires_at_ms'], 1)
    _digest(applied['digest'])
    session = SessionEligibility.from_value(value['session'])
    policy = SubjectAuthority.from_value(value['policy'])
    now = time.time_ns() // 1_000_000
    if (session.session_digest != session_digest or session.subject != policy.subject
            or session.expires_at_ms > applied['expires_at_ms'] or now >= session.expires_at_ms):
        raise ProviderDenied('Node authority read conflict or expiry.')
    if (applied['revision'] < minimum_revision
            or applied['restriction_high_water'] > applied['revision']
            or now >= applied['expires_at_ms']):
        # The document lags a restriction or its lease, not the session: a held
        # read asks again instead of ending the turn (iteration 181, 2026-09-23).
        raise FreshnessUnavailable('Node authority read conflict or expiry.')
    return value


def read_node_binding(path, *, server_uid, tenant):
    """ADR 0107: a company's current node binding, from the node itself."""
    if type(server_uid) is not int or server_uid < 0 or type(tenant) is not str:
        raise ProviderDenied('Trusted node authority server required.')
    value = rpc(path, {'action': 'node.binding', 'tenant': tenant}, expected_uid=server_uid,
                response_limit=RPC_MAX_RESPONSE_LIMIT)
    _closed(value, {'node', 'tenant', 'tenant_epoch'})
    binding = NodeAuthorityBinding(**value)
    if binding.tenant != tenant:
        raise ProviderDenied('Node authority read binding mismatch.')
    return binding
