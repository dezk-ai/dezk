"""Durable compiled hostname policy selected before a generation starts.

This store is an application guard and grants no DNS, gateway, or packet authority.
"""

from .hostname_state import (
    HostnameOperation as Op,
    execute as _hostname_execute,
    begin as _hostname_begin,
    commit as _hostname_commit,
    rollback as _hostname_rollback,
    selected_store as _hostname_selected_store,
)
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import threading

from .errors import ProviderDenied
from .managed_policy_state import _private_file
from .node_authority import _integer, _uuid
from .hostname_egress_runtime import checked_context, generation_context
from .identifiers import canonical_json
from .hostname_policy import HostnamePolicyError, _checked_document, compile_policy
from .hostname_policy_binding import HostnamePolicyBindingStore
from .public_suffixes import public_suffixes


def _context(value):
    return checked_context(value, "Invalid hostname egress policy context.")


def _canonical(value):
    return canonical_json(value, ProviderDenied, "Hostname egress generation policy is invalid.").decode("ascii")


def compile_hostname_policy(source):
    """One compiler configuration for legacy generations and node publication:
    the vendored public suffix list bounds wildcard rules, and the
    defaults-plus-team mode gets the fixed Ubuntu package hosts (ADR 0026)."""
    from .package_egress import apply_ubuntu_package_defaults
    try:
        return compile_policy(apply_ubuntu_package_defaults(source), public_suffixes=public_suffixes())
    except HostnamePolicyError as exc:
        raise ProviderDenied("Hostname egress generation policy is invalid.") from exc


def compile_generation_policy(context, source):
    """Compile the exact-hostname editor output for one host-selected mode."""
    context = _context(context)
    if not isinstance(source, dict) or source.get("mode") != context["mode"]:
        raise ProviderDenied("Hostname egress generation policy mode conflicts.")
    policy = compile_hostname_policy(source)
    if policy["mode"] != context["mode"]:
        raise ProviderDenied("Hostname egress generation policy mode conflicts.")
    return policy


class GenerationHostnamePolicyStore:
    """Pin one immutable compiled policy to each trusted workspace generation."""

    def __init__(self, path, *, initialize=False, records=None):
        self.path = Path(path)
        self.lock = threading.RLock()
        if records is None:
            raise ProviderDenied('Selected current hostname capability required.')
        if initialize:
            raise ProviderDenied('Current hostname stores require explicit enrollment.')
        self.database = _hostname_selected_store(records, 'policy', (), error=ProviderDenied)

    def close(self):
        self.database.close()

    @contextmanager
    def _transaction(self):
        """One immediate write transaction. Under isolation_level=None,
        ``with self.database:`` opens none, so a read and its write were not
        atomic across the guardian and service processes."""
        _hostname_begin(self.database)
        try:
            yield
        except BaseException:
            _hostname_rollback(self.database)
            raise
        _hostname_commit(self.database)

    @contextmanager
    def lifecycle_lock(self):
        """Order policy installation plus service start against restriction cleanup."""
        with self.lock:
            descriptor = _private_file(self.path.with_suffix('.lifecycle.lock'))
            locked = False
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                locked = True
                yield
            finally:
                try:
                    if locked:
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)

    def _allow_tenant(self, tenant):
        if _hostname_execute(self.database, Op.POLICY_DENIAL_GET_NODE_NETWORK_DENIALS_1, (tenant,)).fetchone():
            raise ProviderDenied('Node restriction denies generation networking.')

    def deny_tenant(self, tenant, revision):
        _uuid(tenant)
        _integer(revision, 1)
        with self.lock:
            _hostname_execute(self.database, Op.POLICY_DENIAL_ADVANCE_NODE_NETWORK_DENIALS_INSERT, (tenant, revision))

    def tenant_contexts(self, tenant):
        """Include retired rows: logical retirement does not prove physical absence."""
        _uuid(tenant)
        with self.lock:
            contexts = []
            for workspace, generation, digest, raw in _hostname_execute(self.database, Op.POLICY_LIST_GENERATIONS_WORKSPACE_GENERATION_CONTEXT_DIGEST_CONTEXT, ()):
                try:
                    context = _context(json.loads(raw))
                    if (context['owner']['workspace'] != workspace or context['generation'] != generation
                            or context['context_digest'] != digest):
                        raise ValueError
                except (ValueError, KeyError, TypeError) as exc:
                    raise ProviderDenied('Generation network inventory is corrupt.') from exc
                if context['owner']['tenant'] == tenant:
                    contexts.append(context)
            return contexts

    def generation_context(self, workspace, generation):
        """One retained generation's context by its key, or None; a corrupt row is refused."""
        _uuid(workspace)
        _integer(generation)
        with self.lock:
            row = _hostname_execute(self.database, Op.POLICY_GET_GENERATIONS_CONTEXT_DIGEST_CONTEXT, (workspace, generation)).fetchone()
        if row is None:
            return None
        try:
            context = _context(json.loads(row[1]))
            if (context['owner']['workspace'] != workspace or context['generation'] != generation
                    or context['context_digest'] != row[0]):
                raise ValueError
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderDenied('Generation network inventory is corrupt.') from exc
        return context

    def allow_tenant(self, tenant, restriction_revision):
        _uuid(tenant)
        _integer(restriction_revision)
        with self.lock:
            _hostname_execute(self.database, Op.POLICY_DENIAL_ADVANCE_NODE_NETWORK_DENIALS_DELETE, (tenant, restriction_revision))
            self._allow_tenant(tenant)

    def install(self, context, source):
        return self.install_compiled(context, compile_generation_policy(context, source))

    def _checked_install(self, context, policy):
        from .node_authority import checked_hostname_policy
        context = _context(context)
        self._allow_tenant(context['owner']['tenant'])
        policy = checked_hostname_policy(_canonical(policy).encode('ascii'))
        if policy['mode'] != context['mode']:
            raise ProviderDenied('Generation hostname mode conflicts.')
        workspace, generation = context["owner"]["workspace"], context["generation"]
        encoded_context, encoded_policy = _canonical(context), _canonical(policy)
        row = _hostname_execute(self.database, Op.POLICY_INSTALL_GENERATIONS_CONTEXT_DIGEST_CONTEXT_POLICY_DIGEST_POLICY_STATE, (workspace, generation)).fetchone()
        expected = (
            context["context_digest"], encoded_context,
            policy["digest"], encoded_policy, "active",
        )
        if row is not None:
            if row != expected:
                raise ProviderDenied("Hostname egress generation policy conflicts.")
            return context, policy, encoded_context, encoded_policy, True
        highwater = _hostname_execute(self.database, Op.POLICY_INSTALL_GENERATIONS_MAX_GENERATION, (workspace, workspace)).fetchone()[0]
        if highwater is not None and generation <= highwater:
            raise ProviderDenied("Hostname egress generation policy replay denied.")
        return context, policy, encoded_context, encoded_policy, False

    def check_installable(self, context, policy):
        """Verify tenant admission and generation replay guards without writing a row."""
        with self.lock:
            self._checked_install(context, policy)

    def install_compiled(self, context, policy):
        with self.lock:
            with self._transaction():
                context, policy, encoded_context, encoded_policy, duplicate = self._checked_install(context, policy)
                if duplicate:
                    return {"installed": True, "duplicate": True,
                            "policy_digest": policy["digest"]}
                _hostname_execute(self.database, Op.POLICY_INSTALL_GENERATIONS_INSERT, (
                    context["owner"]["workspace"], context["generation"],
                    context['context_digest'], encoded_context,
                    policy['digest'], encoded_policy, 'active',
                ))
            return {"installed": True, "duplicate": False,
                    "policy_digest": policy["digest"]}

    def require(self, context, *, now):
        with self.lock:
            context = _context(context)
            self._allow_tenant(context['owner']['tenant'])
            if type(now) is not int or now < 0:
                raise ProviderDenied("Hostname egress policy clock is invalid.")
            try:
                row = _hostname_execute(self.database, Op.POLICY_INSTALL_GENERATIONS_CONTEXT_DIGEST_CONTEXT_POLICY_DIGEST_POLICY_STATE, (context['owner']['workspace'], context['generation'])).fetchone()
                if (row is None or row[0] != context["context_digest"]
                        or json.loads(row[1]) != context or row[4] != "active"):
                    raise ProviderDenied("Hostname egress generation policy unavailable.")
                policy = json.loads(row[3])
                _checked_document(policy)
                if policy["digest"] != row[2] or not policy["evaluated_at"] <= now < policy["expires_at"]:
                    raise ProviderDenied("Hostname egress generation policy unavailable.")
                return deepcopy(policy)
            except (json.JSONDecodeError, HostnamePolicyError, KeyError, TypeError) as exc:
                raise ProviderDenied("Hostname egress generation policy is corrupt.") from exc

    def _active_row(self, context):
        row = _hostname_execute(self.database, Op.POLICY_INSTALL_GENERATIONS_CONTEXT_DIGEST_CONTEXT_POLICY_DIGEST_POLICY_STATE, (context['owner']['workspace'], context['generation'])).fetchone()
        if (row is None or row[0] != context["context_digest"]
                or json.loads(row[1]) != context or row[4] != "active"):
            raise ProviderDenied("Hostname egress generation policy unavailable.")
        return row

    def succeed(self, context, predecessor_digest, policy):
        """Replace an active generation's policy with a successor and keep the
        predecessor (ADR 0121). The caller has established that the successor
        is a pure widening; this store checks only identity and state."""
        from .node_authority import checked_hostname_policy
        with self.lock:
            context = _context(context)
            self._allow_tenant(context['owner']['tenant'])
            policy = checked_hostname_policy(_canonical(policy).encode('ascii'))
            if policy['mode'] != context['mode']:
                raise ProviderDenied('Generation hostname mode conflicts.')
            workspace, generation = context["owner"]["workspace"], context["generation"]
            try:
                with self._transaction():
                    row = self._active_row(context)
                    if row[2] != predecessor_digest or policy["digest"] == predecessor_digest:
                        raise ProviderDenied("Hostname egress generation policy conflicts.")
                    _hostname_execute(self.database, Op.POLICY_WIDEN_SUPERSEDED_POLICIES_INSERT, (workspace, generation, row[2], row[3]))
                    _hostname_execute(self.database, Op.POLICY_WIDEN_GENERATIONS_POLICY_DIGEST_POLICY, (policy['digest'], _canonical(policy), workspace, generation))
            except json.JSONDecodeError as exc:
                raise ProviderDenied("Hostname egress generation policy write failed.") from exc
            return {"succeeded": True, "predecessor": predecessor_digest,
                    "policy_digest": policy["digest"]}

    def superseded(self, context, policy_digest, *, now):
        """Return a predecessor policy of an active generation, while it is valid."""
        with self.lock:
            context = _context(context)
            self._allow_tenant(context['owner']['tenant'])
            if type(now) is not int or now < 0:
                raise ProviderDenied("Hostname egress policy clock is invalid.")
            try:
                self._active_row(context)
                row = _hostname_execute(self.database, Op.POLICY_SUPERSEDED_GET_SUPERSEDED_POLICIES_POLICY, (context['owner']['workspace'], context['generation'], policy_digest)).fetchone()
                if row is None:
                    raise ProviderDenied("Hostname egress generation policy unavailable.")
                policy = json.loads(row[0])
                _checked_document(policy)
                if policy["digest"] != policy_digest or not policy["evaluated_at"] <= now < policy["expires_at"]:
                    raise ProviderDenied("Hostname egress generation policy unavailable.")
                return deepcopy(policy)
            except (json.JSONDecodeError, HostnamePolicyError, KeyError, TypeError) as exc:
                raise ProviderDenied("Hostname egress generation policy is corrupt.") from exc

    def prune_fenced(self, context):
        """Delete one fenced row after its physical absence was confirmed.

        Every node document install fences each stored row again, because
        logical retirement does not prove physical absence. With 1,867 rows
        that took 58 s of a 60 s start wait (iteration 346, 2026-09-27). The
        caller prunes only after a fence returned the absent receipt.
        """
        with self.lock:
            context = _context(context)
            workspace, generation = context["owner"]["workspace"], context["generation"]
            with self._transaction():
                row = _hostname_execute(self.database, Op.POLICY_PRUNE_GENERATIONS_CONTEXT_DIGEST_STATE, (workspace, generation)).fetchone()
                if row is None or row != (context["context_digest"], "fenced"):
                    return False
                _hostname_execute(self.database, Op.POLICY_PRUNE_PRUNED_GENERATIONS_INSERT, (workspace, generation))
                _hostname_execute(self.database, Op.POLICY_PRUNE_GENERATIONS_DELETE, (workspace, generation))
                _hostname_execute(self.database, Op.POLICY_PRUNE_SUPERSEDED_POLICIES_DELETE, (workspace, generation))
            return True

    def row_state(self, workspace, generation):
        """(context_digest, state) of a generation's policy row, or None: the node network's read."""
        with self.lock:
            row = _hostname_execute(self.database, Op.POLICY_PRUNE_GENERATIONS_CONTEXT_DIGEST_STATE,
                                    (workspace, generation)).fetchone()
        return None if row is None else tuple(row)

    def pending_denial(self, tenant):
        """The held restriction of a tenant, or None: the node network's read, in its lifecycle section."""
        return _hostname_execute(self.database, Op.POLICY_DENIAL_GET_NODE_NETWORK_DENIALS_1, (tenant,)).fetchone()

    def fence(self, context):
        with self.lock:
            context = _context(context)
            workspace, generation = context["owner"]["workspace"], context["generation"]
            with self._transaction():
                row = _hostname_execute(self.database, Op.POLICY_PRUNE_GENERATIONS_CONTEXT_DIGEST_STATE, (workspace, generation)).fetchone()
                if row is None:
                    return {"fenced": True, "duplicate": True,
                            "generation": generation}
                if row[0] != context["context_digest"]:
                    raise ProviderDenied("Hostname egress generation policy unavailable.")
                if row[1] == "fenced":
                    return {"fenced": True, "duplicate": True, "generation": generation}
                if row[1] != "active":
                    raise ProviderDenied("Hostname egress generation policy conflicts.")
                _hostname_execute(self.database, Op.POLICY_FENCE_GENERATIONS_STATE_FENCED, (workspace, generation))
            return {"fenced": True, "duplicate": False, "generation": generation}


class GenerationPolicyLifecycle:
    """Pin policy before closed services start and retire it on every fence."""

    policy_store_types = (GenerationHostnamePolicyStore,)
    binding_store_types = (HostnamePolicyBindingStore,)
    window_store_types = ()
    # The node authorities that `hostname_node_network` trusts with this lifecycle, beside its durable one.
    node_authorities = ()

    def __init__(self, runtime, store, source, *, binding_store=None,
                 window_audit_store=None, world_root=None, records_parent=None):
        # docs/editions.md: the open edition accepts only its own stores; the extension that gives the other
        # hostname groups names the window store types of its edition, and a subclass can name other store types
        # (`policy_store_types`, `binding_store_types` and `window_store_types`).
        from .hostname_state import groups_extension
        from .hostname_window_sink import SinkWindowStore
        groups = groups_extension()
        window_types = (*(() if groups is None else groups.window_store_types()), *self.window_store_types)
        policy_types, binding_types = self.policy_store_types, self.binding_store_types
        if (not callable(getattr(runtime, "start", None))
                or not callable(getattr(runtime, "fence", None))
                or not isinstance(store, policy_types)
                or binding_store is not None
                and not isinstance(binding_store, binding_types)
                or window_audit_store is not None
                and not isinstance(window_audit_store, (*window_types, SinkWindowStore))
                or not callable(source)):
            raise ProviderDenied("Hostname egress policy lifecycle dependency unavailable.")
        self.runtime = runtime
        self.store = store
        self.source = source
        self.mode = runtime.mode
        self.binding_store = binding_store
        self.window_audit_store = window_audit_store
        self.world_root = Path(world_root).resolve() if world_root is not None else None
        self.hostname_records = records_parent

    def for_mode(self, mode):
        """Use a retained generation mode with the same host stores and drivers."""
        from .hostname_egress_runtime import HostnameEgressLifecycle
        return type(self)(HostnameEgressLifecycle(self.runtime.adapter, mode=mode),
            self.store, self.source, binding_store=self.binding_store,
            window_audit_store=self.window_audit_store, world_root=self.world_root, records_parent=self.hostname_records)

    def guardian_configuration(self, state):
        # Only the node world (NodeNetworkWorld) configures a guardian.
        raise ProviderDenied("Node network ownership is required for hostname egress.")

    def policy_expiry(self, state, *, now):
        """When this generation's pinned policy expires (wall clock), or None
        when no active policy is installed for it. A held generation must end
        before then: the supervisor fences it at expiry (2026-09-18)."""
        try:
            policy = self.store.require(generation_context(state, self.runtime.mode), now=int(now))
        except ProviderDenied:
            return None
        expires = policy.get("expires_at")
        return expires if type(expires) is int else None

    def start(self, state):
        with self.store.lifecycle_lock():
            return self._start_locked(state)

    def _start_locked(self, state):
        context = generation_context(state, self.runtime.mode)
        try:
            source = self.source(deepcopy(context))
            installed = self.store.install(context, source)
            if (type(installed) is not dict or set(installed) != {
                    "installed", "duplicate", "policy_digest"}
                    or installed["installed"] is not True
                    or type(installed["duplicate"]) is not bool):
                raise ProviderDenied("Hostname egress policy installation conflicts.")
            return self.runtime.start(state)
        except Exception as exc:
            try:
                self.store.fence(context)
            except Exception:
                pass
            raise ProviderDenied("Hostname egress generation policy startup failed.") from exc

    def fence(self, state):
        context = generation_context(state, self.runtime.mode)
        errors = []
        result = None
        if self.binding_store is not None:
            try:
                binding = self.binding_store.fence(
                    owner=context["owner"], generation=context["generation"])
                if (type(binding) is not dict or set(binding) != {
                        "fenced", "duplicate", "generation"}
                        or binding["fenced"] is not True
                        or binding["generation"] != context["generation"]
                        or type(binding["duplicate"]) is not bool):
                    raise ProviderDenied(
                        "Hostname egress generation binding fence conflicts.")
            except Exception as exc:
                errors.append(exc)
        try:
            result = self.runtime.fence(state)
        except Exception as exc:
            errors.append(exc)
        try:
            policy = self.store.fence(context)
            if (type(policy) is not dict or set(policy) != {
                    "fenced", "duplicate", "generation"}
                    or policy["fenced"] is not True
                    or policy["generation"] != context["generation"]
                    or type(policy["duplicate"]) is not bool):
                raise ProviderDenied("Hostname egress policy fence conflicts.")
        except Exception as exc:
            errors.append(exc)
        if errors:
            raise ProviderDenied("Hostname egress generation policy cleanup is unconfirmed.") from errors[0]
        return result
