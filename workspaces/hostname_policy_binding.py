"""Durable host metadata binding for compiled hostname policies.

This application guard creates no DNS, gateway, connection, or packet authority.
"""

from __future__ import annotations

from .hostname_state import (
    HostnameOperation as Op,
    execute as _hostname_execute,
    begin as _hostname_begin,
    selected_store as _hostname_selected_store,
)

from copy import deepcopy
import json
from pathlib import Path
import threading

from .hostname_policy import SCHEMA, HostnamePolicyError, _checked_document
from .identifiers import is_hex_digest, validators


BINDING_FIELDS = frozenset({
    "schema",
    "owner",
    "generation",
    "window",
    "window_expires_at",
    "policy_digest",
    "policy_expires_at",
    "expires_at",
})
MAX_BINDING_BYTES = 4096


class HostnamePolicyBindingError(ValueError):
    """Trusted host binding input or durable state is invalid."""


class HostnamePolicyBindingDenied(HostnamePolicyBindingError):
    """No current exact hostname policy binding is available."""


_canonical, _digest, _uuid, _integer, _owner, _ = validators(
    HostnamePolicyBindingError, "Invalid hostname policy binding encoding.", maximum=MAX_BINDING_BYTES,
    oversized="Hostname policy binding exceeds its size limit.", owner="Invalid hostname policy owner.")


def _policy(value):
    try:
        body = _checked_document(value)
    except HostnamePolicyError as exc:
        raise HostnamePolicyBindingError("Invalid compiled hostname policy.") from exc
    return body, value["digest"]


def create_binding(policy, *, owner, generation, window, window_expires_at, now):
    """Create one canonical exact host binding without storing it."""
    policy_body, policy_digest = _policy(policy)
    owner = _owner(owner)
    generation = _integer(generation, "workspace generation", minimum=1)
    window = _uuid(window, "access window")
    window_expires_at = _integer(window_expires_at, "access window expiry")
    now = _integer(now, "binding time")
    if now < policy_body["evaluated_at"] or now >= policy_body["expires_at"]:
        raise HostnamePolicyBindingError("Compiled hostname policy is not current.")
    if window_expires_at <= now:
        raise HostnamePolicyBindingError("Access window is expired.")
    body = {
        "schema": SCHEMA,
        "owner": owner,
        "generation": generation,
        "window": window,
        "window_expires_at": window_expires_at,
        "policy_digest": policy_digest,
        "policy_expires_at": policy_body["expires_at"],
        "expires_at": min(window_expires_at, policy_body["expires_at"]),
    }
    return {**body, "binding_digest": _digest(body)}


def _checked_binding(value):
    if (not isinstance(value, dict)
            or set(value) != BINDING_FIELDS | {"binding_digest"}):
        raise HostnamePolicyBindingError("Invalid hostname policy binding schema.")
    body = {field: deepcopy(value[field]) for field in BINDING_FIELDS}
    if value["binding_digest"] != _digest(body):
        raise HostnamePolicyBindingError("Hostname policy binding digest mismatch.")
    _owner(body["owner"])
    _integer(body["generation"], "workspace generation", minimum=1)
    _uuid(body["window"], "access window")
    for field in ("window_expires_at", "policy_expires_at", "expires_at"):
        _integer(body[field], field)
    if (body["expires_at"] != min(body["window_expires_at"], body["policy_expires_at"])
            or not is_hex_digest(body["policy_digest"])):
        raise HostnamePolicyBindingError("Invalid hostname policy binding values.")
    return body


def binding_covers(current, admitted):
    """A same-window renewal covers old evidence only within its original expiry.

    This does not extend a mapping deadline. A direct-address connection
    follows its own renewed window (ADR 0177 amendment, 2026-10-30).
    Both digests must still authenticate the complete closed binding shape.
    """
    current_body = _checked_binding(current)
    admitted_body = _checked_binding(admitted)
    identity = ('schema', 'owner', 'generation', 'window', 'policy_digest', 'policy_expires_at')
    return (all(current_body[key] == admitted_body[key] for key in identity)
            and current_body['window_expires_at'] >= admitted_body['window_expires_at']
            and current_body['expires_at'] >= admitted_body['expires_at'])


class HostnamePolicyBindingStore:
    """Keep one replay-fenced hostname policy binding per workspace."""

    def __init__(self, path, *, initialize=False, records=None):
        self.path = Path(path)
        self.lock = threading.RLock()
        if records is None:
            raise HostnamePolicyBindingError('Selected current hostname capability required.')
        if initialize:
            raise HostnamePolicyBindingError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'bindings', (), error=HostnamePolicyBindingError)

    def close(self):
        self.db.close()

    @staticmethod
    def _row_owner(row):
        return {"tenant": row[0], "subject": row[1], "workspace": row[2]}

    @staticmethod
    def _unavailable():
        return HostnamePolicyBindingDenied("Hostname policy binding unavailable.")

    def _workspace(self, workspace):
        return _hostname_execute(self.db, Op.BINDING_WORKSPACE_GET_WORKSPACES_TENANT_SUBJECT_WORKSPACE_GENERATION_HWM_BINDING_STAT, (workspace,)).fetchone()

    def install(self, policy, *, owner, generation, window, window_expires_at, now):
        """Install a current binding or return an exact idempotent retry."""
        binding = create_binding(
            policy,
            owner=owner,
            generation=generation,
            window=window,
            window_expires_at=window_expires_at,
            now=now,
        )
        body = _checked_binding(binding)
        encoded = _canonical(binding).decode("ascii")
        workspace = body["owner"]["workspace"]
        with self.lock, self.db:
            _hostname_begin(self.db)
            row = self._workspace(workspace)
            window_row = _hostname_execute(self.db, Op.BINDING_BIND_WINDOWS_WORKSPACE_GENERATION_BINDING_DIGEST, (body['window'],)).fetchone()
            if window_row is not None and window_row != (
                    workspace, body["generation"], binding["binding_digest"]):
                raise HostnamePolicyBindingError("Access window is already bound.")
            if row is None:
                _hostname_execute(self.db, Op.BINDING_BIND_WORKSPACES_INSERT, (workspace, body['owner']['tenant'], body['owner']['subject'], body['generation'], encoded, 'active'))
            else:
                if self._row_owner(row) != body["owner"]:
                    raise self._unavailable()
                highwater, prior, state = row[3], row[4], row[5]
                if body["generation"] < highwater:
                    raise self._unavailable()
                if body["generation"] == highwater:
                    if state == "active" and prior == encoded:
                        return {**deepcopy(binding), "duplicate": True}
                    if state != "closed" or window_row is not None:
                        raise HostnamePolicyBindingError(
                            "Workspace generation already has a conflicting binding.")
                _hostname_execute(self.db, Op.BINDING_BIND_WORKSPACES_GENERATION_HWM_BINDING_STATE_ACTIVE, (body['generation'], encoded, workspace))
            _hostname_execute(self.db, Op.BINDING_BIND_WINDOWS_INSERT, (body['window'], workspace, body['generation'], binding['binding_digest']))
        return {**deepcopy(binding), "duplicate": False}

    def renew(self, policy, *, owner, generation, window, window_expires_at, now):
        """Extend one exact live window without replacing its policy or identity."""
        binding = create_binding(
            policy,
            owner=owner,
            generation=generation,
            window=window,
            window_expires_at=window_expires_at,
            now=now,
        )
        body = _checked_binding(binding)
        encoded = _canonical(binding).decode("ascii")
        workspace = body["owner"]["workspace"]
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = self._workspace(workspace)
                if (row is None or self._row_owner(row) != body["owner"]
                        or row[3] != body["generation"] or row[5] != "active"
                        or row[4] is None):
                    raise self._unavailable()
                prior = json.loads(row[4])
                prior_body = _checked_binding(prior)
                window_row = _hostname_execute(self.db, Op.BINDING_BIND_WINDOWS_WORKSPACE_GENERATION_BINDING_DIGEST, (body['window'],)).fetchone()
                if (prior_body["window"] != body["window"]
                        or prior_body["policy_digest"] != body["policy_digest"]
                        or prior_body["policy_expires_at"] != body["policy_expires_at"]
                        or window_row != (
                            workspace, body["generation"], prior["binding_digest"])
                        or body["window_expires_at"] < prior_body["window_expires_at"]):
                    raise HostnamePolicyBindingError(
                        "Hostname policy window renewal conflicts.")
                if prior == binding:
                    return {**deepcopy(binding), "duplicate": True}
                _hostname_execute(self.db, Op.BINDING_RENEW_WORKSPACES_BINDING, (encoded, workspace))
                _hostname_execute(self.db, Op.BINDING_RENEW_WINDOWS_BINDING_DIGEST, (binding['binding_digest'], body['window']))
            return {**deepcopy(binding), "duplicate": False}
        except HostnamePolicyBindingError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnamePolicyBindingError(
                "Hostname policy binding renewal failed.") from exc

    def succeed(self, predecessor_policy, policy, *, owner, generation, window, successor,
                window_expires_at, now):
        """Bind a successor window under a pure widening in the same generation (ADR 0121).

        The predecessor binding is kept, unrenewed, for the flows and mappings
        it admitted; it lapses at its own expiry and ends with the generation.
        The caller has established that ``policy`` purely widens
        ``predecessor_policy``; this store checks identity and state only.
        """
        _predecessor_body, predecessor_digest = _policy(predecessor_policy)
        binding = create_binding(
            policy,
            owner=owner,
            generation=generation,
            window=successor,
            window_expires_at=window_expires_at,
            now=now,
        )
        body = _checked_binding(binding)
        window = _uuid(window, "access window")
        encoded = _canonical(binding).decode("ascii")
        workspace = body["owner"]["workspace"]
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = self._workspace(workspace)
                if (row is None or self._row_owner(row) != body["owner"]
                        or row[3] != body["generation"] or row[5] != "active"
                        or row[4] is None):
                    raise self._unavailable()
                prior_body = _checked_binding(json.loads(row[4]))
                if (prior_body["window"] != window or window == body["window"]
                        or prior_body["policy_digest"] != predecessor_digest
                        or body["policy_digest"] == predecessor_digest
                        or _hostname_execute(self.db, Op.BINDING_SUCCEED_WINDOWS_1, (body['window'],)).fetchone() is not None):
                    raise HostnamePolicyBindingError(
                        "Hostname policy window succession conflicts.")
                _hostname_execute(self.db, Op.BINDING_SUCCEED_SUPERSEDED_WINDOWS_DELETE, (workspace, body['generation']))
                _hostname_execute(self.db, Op.BINDING_SUCCEED_SUPERSEDED_WINDOWS_INSERT, (window, workspace, body['generation'], row[4]))
                _hostname_execute(self.db, Op.BINDING_RENEW_WORKSPACES_BINDING, (encoded, workspace))
                _hostname_execute(self.db, Op.BINDING_BIND_WINDOWS_INSERT, (body['window'], workspace, body['generation'], binding['binding_digest']))
            return {**deepcopy(binding), "duplicate": False}
        except HostnamePolicyBindingError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnamePolicyBindingError(
                "Hostname policy window succession failed.") from exc

    def require(self, policy, *, owner, generation, window, now):
        """Return only a current exact binding for the supplied trusted context.

        A window superseded by a pure widening of the same active generation
        (ADR 0121) is returned for its own policy until its own expiry."""
        policy_body, policy_digest = _policy(policy)
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        window = _uuid(window, "access window")
        now = _integer(now, "binding decision time")
        try:
            with self.lock:
                row = self._workspace(owner["workspace"])
                if (row is None or self._row_owner(row) != owner or row[3] != generation
                        or row[5] != "active" or row[4] is None):
                    raise self._unavailable()
                binding = json.loads(row[4])
                body = _checked_binding(binding)
                if body["window"] != window:
                    superseded = _hostname_execute(self.db, Op.BINDING_SUPERSEDED_GET_SUPERSEDED_WINDOWS_BINDING, (window, owner['workspace'], generation)).fetchone()
                    if superseded is None:
                        raise self._unavailable()
                    binding = json.loads(superseded[0])
                    body = _checked_binding(binding)
                    if body["owner"] != owner or body["generation"] != generation:
                        raise self._unavailable()
                if (body["window"] != window or body["policy_digest"] != policy_digest
                        or body["policy_expires_at"] != policy_body["expires_at"]
                        or now < policy_body["evaluated_at"] or now >= body["expires_at"]):
                    raise self._unavailable()
                return deepcopy(binding)
        except HostnamePolicyBindingError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnamePolicyBindingError("Invalid durable hostname policy binding.") from exc

    def current(self, policy, *, owner, generation, now):
        """Return the current window chosen by the host-bound generation service."""
        policy_body, policy_digest = _policy(policy)
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        now = _integer(now, "binding decision time")
        try:
            with self.lock:
                row = self._workspace(owner["workspace"])
                if (row is None or self._row_owner(row) != owner or row[3] != generation
                        or row[5] != "active" or row[4] is None):
                    raise self._unavailable()
                binding = json.loads(row[4])
                body = _checked_binding(binding)
                if (body["policy_digest"] != policy_digest
                        or body["policy_expires_at"] != policy_body["expires_at"]
                        or now < policy_body["evaluated_at"] or now >= body["expires_at"]):
                    raise self._unavailable()
                return deepcopy(binding)
        except HostnamePolicyBindingError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnamePolicyBindingError("Invalid durable hostname policy binding.") from exc

    def _retirement_row(self, owner):
        """Validate lifecycle state; a closed window is not a retired generation."""
        try:
            row = self._workspace(owner['workspace'])
            if row is None:
                return None
            if (self._row_owner(row) != owner or type(row[3]) is not int or row[3] < 1
                    or row[5] not in ('active', 'closed', 'retired')
                    or row[5] in ('active', 'closed') and row[4] is None):
                raise self._unavailable()
            if row[4] is not None:
                binding = _checked_binding(json.loads(row[4]))
                if binding['owner'] != owner or binding['generation'] != row[3]:
                    raise self._unavailable()
            return row
        except (ValueError, TypeError, KeyError) as exc:
            raise self._unavailable() from exc

    def require_generation_open(self, *, owner, generation):
        """A retired binding also closes offline world starts."""
        owner = _owner(owner)
        generation = _integer(generation, 'workspace generation', minimum=1)
        with self.lock:
            row = self._retirement_row(owner)
            if row is None:
                return
            if (self._row_owner(row) != owner or type(row[3]) is not int
                    or row[3] < 1 or row[5] not in ('active', 'closed', 'retired')
                    or generation < row[3] or generation == row[3] and row[5] == 'retired'):
                raise self._unavailable()

    def fence(self, *, owner, generation):
        """Retire authority through the host-fenced generation, even without a window."""
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        with self.lock, self.db:
            _hostname_begin(self.db)
            row = self._workspace(owner["workspace"])
            if row is None:
                _hostname_execute(self.db, Op.BINDING_FENCE_WORKSPACES_INSERT, (owner['workspace'], owner['tenant'], owner['subject'], generation))
                return {"fenced": True, "generation": generation,
                        "duplicate": False}
            if self._row_owner(row) != owner:
                raise self._unavailable()
            if generation < row[3]:
                return {"fenced": True, "generation": generation, "duplicate": True}
            if generation > row[3]:
                _hostname_execute(self.db, Op.BINDING_FENCE_WORKSPACES_GENERATION_HWM_BINDING_NULL_STATE_RETIRED, (generation, owner['workspace']))
                return {"fenced": True, "generation": generation, "duplicate": False}
            if row[5] == "retired":
                return {"fenced": True, "generation": generation, "duplicate": True}
            _hostname_execute(self.db, Op.BINDING_FENCE_WORKSPACES_STATE_RETIRED, (owner['workspace'],))
            return {"fenced": True, "generation": generation, "duplicate": False}

    def close_window(self, *, owner, generation, window):
        """Close only the exact current window while retaining generation replay state."""
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        window = _uuid(window, "access window")
        workspace = owner["workspace"]
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = self._workspace(workspace)
                if row is None or self._row_owner(row) != owner:
                    raise self._unavailable()
                if generation < row[3]:
                    return {"closed": True, "generation": generation,
                            "window": window, "duplicate": True}
                if generation > row[3] or row[4] is None:
                    raise self._unavailable()
                binding = json.loads(row[4])
                body = _checked_binding(binding)
                if body["window"] != window:
                    raise self._unavailable()
                if row[5] in {"closed", "retired"}:
                    return {"closed": True, "generation": generation,
                            "window": window, "duplicate": True}
                if row[5] != "active":
                    raise HostnamePolicyBindingError(
                        "Hostname policy binding state conflicts.")
                _hostname_execute(self.db, Op.BINDING_FENCE_WORKSPACES_STATE_CLOSED, (workspace,))
            return {"closed": True, "generation": generation,
                    "window": window, "duplicate": False}
        except HostnamePolicyBindingError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnamePolicyBindingError(
                "Hostname policy window close failed.") from exc
