"""Local, network-disabled provider harness. Not a dispatch-ready WorkspaceProvider.

The control journal is trusted host state. HMAC authenticates ownership metadata;
it does not encrypt diagnostic disks. No customer data belongs in this harness.
"""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
import ctypes
import fcntl
import hashlib
import hmac
import json
import logging
import math
import os
from os import fstat as _provider_lock_fstat
from pathlib import Path
import secrets
import signal
import stat
import shutil
import subprocess
import tempfile
import time
from uuid import UUID, uuid5

from .errors import FreshnessUnavailable as FreshnessUnavailable, ProviderDenied, StartupCapacityUnavailable


# A new computer booted in 6 s, and one missed 20 s while the host was under disk load.
# On a busy host a room computer reached its login prompt just after 60 s. The login wait
# now ends 60 s after the console last grew, and no later than GUEST_LOGIN_CEILING_SECONDS.
GUEST_LOGIN_SECONDS = 60
# Either line proves the serial autologin. On a test install on 2026-11-14 (3 of about 140 starts) the
# console lost the login line after "Ubuntu 26.04.1 L", the shell prompt still followed, and the
# host waited out its login bound.
GUEST_LOGIN_MARKERS = ("ubuntu-fc-uvm login: root (automatic login)", "root@ubuntu-fc-uvm:")
GUEST_LOGIN_CEILING_SECONDS = 180
CONSOLE_PART = 1024 * 1024


def console_scan(console, markers, offset=0):
    """Whether the guest console holds one of `markers` at or after `offset`, and the size read.

    The guest writes the console, so the host reads it in parts of CONSOLE_PART bytes and never whole."""
    needles = [item.encode() for item in markers]
    keep = max(map(len, needles)) - 1
    tail = b""
    with console.open("rb") as source:
        source.seek(max(0, offset - keep))
        while True:
            part = source.read(CONSOLE_PART)
            if not part:
                return False, max(offset, source.tell())
            data = tail + part
            if any(item in data for item in needles):
                return True, source.tell()
            tail = data[-keep:] if keep else b""


# ADR 0287 rule 4: the out-of-memory score of each computer's processes (host services keep 0).
COMPUTER_OOM_SCORE_ADJ = 500


@dataclass(frozen=True)
class Owner:
    tenant: UUID
    subject: UUID
    workspace: UUID

    def fields(self):
        return {name: str(UUID(str(getattr(self, name)))) for name in
                ("tenant", "subject", "workspace")}


# The launch's drives. The root is read-only. ADR 0240: the guest's trims punch holes in the sparse host
# disk file. Writeback offers the guest the virtio flush feature, and each guest flush runs fsync on the
# host disk. The Unsafe default offers no flush, so a host power loss lost writes that the guest had flushed.
LAUNCH_DRIVES = (
    {"drive_id": "rootfs", "path_on_host": "/rootfs", "is_root_device": True, "is_read_only": True},
    {"drive_id": "data", "path_on_host": "/data.ext4", "is_root_device": False, "is_read_only": False,
     "discard": True, "cache_type": "Writeback"},
)


def same_disk(identity, recorded):
    """The provider's disk is the file the journal recorded: the same inode of
    the same size, and for an encrypted disk under the same key handle. The device number is not
    part of that identity: it is the kernel's enumeration of the filesystem on
    this boot, and a disk migration or an NVMe reorder renumbers it while the
    file, its inode and its ciphertext stay exactly what they were (after a disk
    migration on 2026-09-19, every boot of a shared install failed "Owned disk
    unavailable."). Journals written before this still carry a device; both sides
    are compared without it."""
    if not isinstance(identity, dict) or not isinstance(recorded, dict):
        return False
    def strip(value):
        return {key: item for key, item in value.items() if key != "device"}

    return strip(identity) == strip(recorded)


def durable_json(path, value):
    temporary = path.with_suffix(".pending")
    with open(temporary, "w", opener=lambda p, f: os.open(p, f, 0o600)) as out:
        json.dump(value, out, sort_keys=True, separators=(",", ":"))
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# The marker files of a computer root whose lifecycle an extension owns (stored names, docs/editions.md).
LIFECYCLE_MARKERS = ('managed-wake-profile', 'managed-wake-profile.pending')
LIFECYCLE_REFUSAL = 'This computer root needs a part that this edition does not offer.'


def lifecycle_part():
    """docs/editions.md: the lifecycle part of a computer root, which an extension may give as a named part of the
    ``providers`` registry (``workspaces.extensions.provided``). None in the open edition."""
    from .extensions import provided
    return provided('computer_root_lifecycle')


def journal_states(kind):
    """The further journal states of ``kind`` that the lifecycle part names (its ``JOURNAL_STATES``): ``running``,
    the states that a guardian serves as running, and ``asleep``, the states that read as a computer at rest. Empty
    without the part, as in the open edition, so that a journal in such a state refuses (fails closed). A part that
    names no tuple of states for ``kind`` refuses (``EditionRefused``)."""
    from .edition import EditionRefused, open_tree
    if open_tree():
        return ()
    part = lifecycle_part()
    if part is None:
        # A commercial tree never takes the open answer (the review pattern).
        raise EditionRefused('The lifecycle part names no journal states.')
    states = getattr(part, 'JOURNAL_STATES', None)
    value = states.get(kind) if type(states) is dict else None
    if type(value) is not tuple or any(type(state) is not str for state in value):
        raise EditionRefused('The lifecycle part names no journal states.')
    return value


# Explicit outer VM state machine and nested 15-phase repair state machine.
VM_STATES = frozenset({
    "provisioning", "stopped", "starting", "running", "stopping",
    "repairing", "resetting", "deleting", "deleted",
})
VM_TRANSITIONS = {
    "provisioning": frozenset({"stopped"}),
    "stopped": frozenset({"stopped", "starting", "stopping", "repairing", "resetting", "deleting"}),
    "starting": frozenset({"starting", "running", "stopping"}),
    "running": frozenset({"running", "stopping"}),
    "stopping": frozenset({"stopping", "stopped"}),
    "repairing": frozenset({"repairing", "stopped"}),
    "resetting": frozenset({"stopped"}),
    "deleting": frozenset({"deleted"}),
    "deleted": frozenset(),
}
REPAIR_ACTIVE_PHASES = frozenset({
    "audit_reserved",
    "candidate_staged",
    "start_attempted",
    "ready",
    "candidate_fence_uncertain",
    "candidate_fenced",
    "committed",
    "predecessor_retire_uncertain",
    "predecessor_retired",
    "candidate_cleanup_uncertain",
    "candidate_cleanup_fenced",
    "candidate_retire_uncertain",
    "candidate_retired",
})
REPAIR_TERMINAL_PHASES = frozenset({"completed", "failed"})
REPAIR_UNCERTAIN_PHASES = frozenset({
    "candidate_fence_uncertain",
    "predecessor_retire_uncertain",
    "candidate_cleanup_uncertain",
    "candidate_retire_uncertain",
})
REPAIR_PHASE_TRANSITIONS = {
    "audit_reserved": frozenset({
        "candidate_staged", "candidate_cleanup_uncertain", "candidate_cleanup_fenced",
    }),
    "candidate_staged": frozenset({
        "start_attempted", "candidate_cleanup_uncertain", "candidate_cleanup_fenced",
    }),
    "start_attempted": frozenset({
        "ready", "candidate_cleanup_uncertain", "candidate_cleanup_fenced",
    }),
    "ready": frozenset({
        "candidate_fence_uncertain", "candidate_fenced",
        "candidate_cleanup_uncertain", "candidate_cleanup_fenced",
    }),
    "candidate_fence_uncertain": frozenset({
        "candidate_fence_uncertain", "candidate_fenced",
    }),
    "candidate_fenced": frozenset({
        "candidate_fenced", "committed",
        "candidate_cleanup_uncertain", "candidate_cleanup_fenced",
    }),
    "committed": frozenset({
        "committed", "predecessor_retire_uncertain", "predecessor_retired",
    }),
    "predecessor_retire_uncertain": frozenset({
        "committed", "predecessor_retire_uncertain", "predecessor_retired",
    }),
    "predecessor_retired": frozenset({"completed"}),
    "completed": frozenset(),
    "candidate_cleanup_uncertain": frozenset({
        "candidate_cleanup_uncertain", "candidate_cleanup_fenced",
    }),
    "candidate_cleanup_fenced": frozenset({
        "candidate_cleanup_fenced", "candidate_retire_uncertain", "candidate_retired",
    }),
    "candidate_retire_uncertain": frozenset({
        "candidate_retire_uncertain", "candidate_retired",
    }),
    "candidate_retired": frozenset({"failed"}),
    "failed": frozenset(),
}


def _transition_state(state, target):
    """Advance ``state['state']`` along :data:`VM_TRANSITIONS`.

    Extension-defined outer states from :func:`journal_states` may transition to
    core lifecycle targets (``starting``, ``stopping``, ``stopped``, ``running``)
    or another extension journal state so Enterprise records remain stoppable and startable.
    """
    current = state.get("state")
    allowed = VM_TRANSITIONS.get(current)
    if allowed is None:
        extra = frozenset(journal_states("running")) | frozenset(journal_states("asleep"))
        if current in extra:
            allowed = frozenset({"starting", "stopping", "stopped", "running"}) | extra
    if allowed is None or target not in allowed:
        raise ProviderDenied(
            f"Invalid workspace state transition: {current!r} -> {target!r}."
        )
    state["state"] = target
    return state


def _transition_repair_phase(state, target, *, terminal=None):
    """Advance ``state['repair']['phase']`` along :data:`REPAIR_PHASE_TRANSITIONS`.

    Clears any stale ``terminal`` marker when leaving an uncertain phase for a
    non-uncertain, non-terminal-ready phase.
    """
    repair = state.get("repair")
    if not isinstance(repair, dict):
        raise ProviderDenied("Workspace repair state unavailable.")
    current = repair.get("phase")
    allowed = REPAIR_PHASE_TRANSITIONS.get(current)
    if allowed is None or target not in allowed:
        raise ProviderDenied(
            f"Invalid workspace repair phase transition: {current!r} -> {target!r}."
        )
    repair["phase"] = target
    if target in REPAIR_UNCERTAIN_PHASES:
        repair["terminal"] = "unknown" if terminal is None else terminal
    elif target == "completed":
        repair["terminal"] = "completed" if terminal is None else terminal
    elif target in ("candidate_retired", "failed"):
        if terminal is not None:
            repair["terminal"] = terminal
    else:
        repair.pop("terminal", None)
    return state


def _validate_repair_state(outer, repair):
    """Enforce outer/repair coupling and ``repair['terminal']`` invariants."""
    if repair is None:
        if outer == "repairing":
            raise ProviderDenied("Repairing workspace state requires repair record.")
        return None
    if not isinstance(repair, dict):
        raise ProviderDenied("Invalid workspace repair record.")
    phase = repair.get("phase")
    if not isinstance(phase, str) or phase not in REPAIR_PHASE_TRANSITIONS:
        raise ProviderDenied(f"Invalid workspace repair phase: {phase!r}.")
    if outer == "repairing":
        if phase not in REPAIR_ACTIVE_PHASES:
            raise ProviderDenied(
                f"Repairing workspace state requires active repair phase, got {phase!r}."
            )
    elif outer == "provisioning" or phase not in REPAIR_TERMINAL_PHASES:
        raise ProviderDenied(
            f"Workspace state {outer!r} conflicts with repair phase {phase!r}."
        )
    terminal = repair.get("terminal")
    if phase in REPAIR_UNCERTAIN_PHASES:
        if terminal != "unknown":
            raise ProviderDenied(
                f"Repair phase {phase!r} requires terminal='unknown'."
            )
    elif phase == "completed":
        if terminal != "completed":
            raise ProviderDenied(
                "Repair phase 'completed' requires terminal='completed'."
            )
    elif phase in ("candidate_retired", "failed"):
        if type(terminal) is not str or not terminal or terminal == "unknown":
            raise ProviderDenied(
                f"Repair phase {phase!r} requires a non-empty failure reason terminal."
            )
    elif "terminal" in repair:
        raise ProviderDenied(
            f"Repair phase {phase!r} must not carry terminal={terminal!r}."
        )
    return phase


def _validate_state(state, previous=None):
    """Validate outer VM state, repair phase coupling, and repair phase transitions.

    Direct ``_save()`` calls in bootstrap records or external tests may omit ``state``
    (metadata-only) or jump outer state directly without ``retiring_disk``; production
    code transitions outer state through ``_transition_state()``.
    """
    if not isinstance(state, dict):
        raise ProviderDenied("Invalid workspace state.")
    if "state" not in state:
        if "repair" in state:
            raise ProviderDenied("Workspace repair record requires outer state.")
        return state
    outer = state.get("state")
    if type(outer) is not str:
        raise ProviderDenied(f"Invalid workspace state: {outer!r}.")
    outer_is_core = outer in VM_STATES
    if not outer_is_core:
        extra = frozenset(journal_states("running")) | frozenset(journal_states("asleep"))
        if outer not in extra:
            raise ProviderDenied(f"Invalid workspace state: {outer!r}.")

    repair = state.get("repair") if "repair" in state else None
    new_phase = _validate_repair_state(outer, repair)

    if previous is None or not isinstance(previous, dict) or "state" not in previous:
        return state
    prev_outer = previous.get("state")
    if type(prev_outer) is not str:
        raise ProviderDenied(f"Invalid previous workspace state: {prev_outer!r}.")
    if prev_outer not in VM_STATES:
        extra = frozenset(journal_states("running")) | frozenset(journal_states("asleep"))
        if prev_outer not in extra:
            raise ProviderDenied(f"Invalid previous workspace state: {prev_outer!r}.")

    prev_repair = previous.get("repair") if "repair" in previous else None
    prev_phase = prev_repair.get("phase") if isinstance(prev_repair, dict) else None
    if prev_outer != "repairing" and outer == "repairing":
        if prev_phase is not None and prev_phase not in REPAIR_TERMINAL_PHASES:
            raise ProviderDenied(
                f"Cannot start repair from non-terminal repair phase {prev_phase!r}."
            )
        if new_phase != "audit_reserved":
            raise ProviderDenied(
                f"New repair must start in 'audit_reserved', got {new_phase!r}."
            )
    elif prev_outer == "repairing" and outer in ("repairing", "stopped"):
        allowed = REPAIR_PHASE_TRANSITIONS.get(prev_phase)
        if allowed is None or new_phase not in allowed:
            raise ProviderDenied(
                f"Invalid workspace repair phase transition: {prev_phase!r} -> {new_phase!r}."
            )
        if outer == "stopped" and new_phase not in REPAIR_TERMINAL_PHASES:
            raise ProviderDenied(
                f"Cannot leave repairing state in non-terminal phase {new_phase!r}."
            )
    elif prev_outer != "repairing" and outer != "repairing":
        if new_phase != prev_phase:
            raise ProviderDenied(
                f"Repair phase changed outside repairing state: {prev_phase!r} -> {new_phase!r}."
            )
    return state


def _require_no_lifecycle_marker(root):
    """Without the lifecycle part, a root that holds one of its markers refuses, so a root that another edition
    wrote fails closed; an unreadable marker path refuses too."""
    for name in LIFECYCLE_MARKERS:
        try:
            (Path(root) / name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise ProviderDenied(LIFECYCLE_REFUSAL) from None
        raise ProviderDenied(LIFECYCLE_REFUSAL)


# docs/editions.md: the refusal texts of the open stand-ins name no feature.
FLEET_REFUSAL = 'This host part is not offered in this edition.'
# Note: the fields of a computer journal that the core writes and checks. A field that an extension
# gives at a computer start (``computer.starting``) is never one of them.
JOURNAL_FIELDS = frozenset({
    'boot_mode', 'disk_generation', 'disk_generation_high_watermark', 'disk_grow', 'disk_identity', 'generation',
    'hold', 'image', 'last_command', 'last_fenced_generation', 'owner', 'provision_command', 'repair',
    'repair_custody', 'retirement', 'retiring_disk', 'sealed', 'state', 'storage_profile', 'uid'})


def _tree_contribution(event, **arguments):
    """docs/editions.md: the contributions of the hooks of ``event`` (``workspaces.extensions``), read by the
    tree and not by the environment. An open tree has none and gets an empty dict; a tree with extensions refuses
    when no hook of the event is registered. Imported at the call, because workspaces.extensions imports this
    module."""
    from .extensions import required_contribution
    return required_contribution(event, **arguments)


def node_groups():
    """docs/editions.md (amendment of 2026-11-26): the further node service groups and their effect operations, which an
    extension may give as the ``node_groups`` entry of the ``providers`` registry. Without one, as in the open
    edition, a caller refuses (``NotOffered``)."""
    from .extensions import registry
    return registry('providers').require('node_groups')['value']()


def _provider(point):
    """The value of an extension point (``workspaces.extensions.provider``); None in the open edition. Imported at
    the call, because workspaces.extensions imports this module."""
    from .extensions import provider
    return provider(point)


# The retention extension point can give the claim calls of a provider root (:func:`root_claims`). The open
# stand-in below refuses a provider root that holds a file of the extension. These are application guards, not a
# security boundary.
CLAIM_REFUSAL = 'This admission is not offered in this edition.'


class NoRootClaims:
    """The open stand-in of the claim calls: no claim. A provider root that holds a stored file of the extension
    refuses, and so does any option of it or any other call."""
    # The stored files of the extension in a provider root (stored names).
    FILES = ('restore-admission.sqlite3', '.restore-admission.current', '.restore-admission.profile',
             'restore-services', 'restore-services.pending')

    def _check_root(self, provider_root):
        import os
        from pathlib import Path
        if any(os.path.lexists(Path(provider_root) / name) for name in self.FILES):
            raise ProviderDenied(CLAIM_REFUSAL)

    def relocation_claims(self, provider_root, key, *, source=None, required=False):
        """The claims that a disk relocation reads: none; an option or a stored file refuses."""
        from .disk_relocation import RelocationRefused
        try:
            if source is not None or required is not False:
                raise ProviderDenied(CLAIM_REFUSAL)
            self._check_root(provider_root)
            return frozenset()
        except (OSError, ValueError, TypeError, KeyError, ProviderDenied) as exc:
            raise RelocationRefused('The root claims are unreadable.') from exc

    def __getattr__(self, name):
        raise ProviderDenied(CLAIM_REFUSAL)


def open_store(root, backend, **options):
    """The provider store at ``root``. docs/editions.md: a store of further options is the retention
    extension point's (``open_store``); the open edition names none, so a store with options refuses."""
    if not options:
        return LocalWorkspaceStore(root, backend)
    retention = _provider('retention')
    if retention is None:
        raise ProviderDenied(CLAIM_REFUSAL)
    return retention.open_store(root, backend, **options)


def root_claims():
    """The claim calls of a provider root from the retention extension point, or :class:`NoRootClaims` in the
    open edition."""
    retention = _provider('retention')
    return NoRootClaims() if retention is None else retention.root_claim_calls()


class LocalWorkspaceStore:
    """Single-host ownership, generations, and crash-recovery journal.

    A store lock excludes every workspace for metadata and root claim coordination.
    An owner lock serializes lifecycle effects for one workspace generation.
    There is no distributed lease or customer authorization entry point here.
    """
    @classmethod
    def open_existing(cls, root, retirement_view):
        """Read existing authenticated metadata without a writable store facade."""
        from .desktop_provider import _ExistingDesktopRetirement
        if cls is not LocalWorkspaceStore or type(retirement_view) is not _ExistingDesktopRetirement:
            raise ProviderDenied('Exact existing desktop retirement view required.')
        return _ExistingWorkspaceReader(root, retirement_view)

    def __init__(self, root, backend):
        self._open(root, backend)

    def _open(self, root, backend, *, existing=False, opened=None):
        """Open the store at ``root``. ``existing`` opens only a root, a lock and a key that exist; ``opened(store)``
        runs under the store lock once the key is read. docs/editions.md: an extension opens a store of its
        own options this way (``open_store``); this document does not cover them."""
        # docs/editions.md: the retention and hosts extension points (workspaces.extensions.provider); the
        # open edition registers neither.
        retention, hosts = _provider('retention'), _provider('hosts')
        self.root = Path(root).absolute()
        if not existing:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = self.root.lstat()
        if self.root.is_symlink() or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise ProviderDenied("Provider root must be private and host-owned.")
        self.backend = backend
        with self.locked(existing=existing):
            key_path = self.root / "manifest.key"
            new_key = not key_path.exists()
            if existing and new_key:
                raise ProviderDenied('Manifest key missing.')
            if new_key:
                # Never replace an absent key when existing ownership state exists.
                if (list(self.root.glob("*.json"))
                        or os.path.lexists(self.root / "fleet-state")
                        or os.path.lexists(self.root / "fleet-state.pending")
                        or os.path.lexists(self.root / "restore-services")
                        or os.path.lexists(self.root / "restore-services.pending")
                        or os.path.lexists(self.root / "fleet-migration")
                        or any(os.path.lexists(self.root / name) for name in LIFECYCLE_MARKERS)
                        or os.path.lexists(self.root / "fleet-migration-blocked")):
                    raise ProviderDenied("Manifest key missing.")
                fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out:
                    out.write(secrets.token_bytes(32))
                    out.flush()
                    os.fsync(out.fileno())
            self.key = key_path.read_bytes()
            if len(self.key) != 32:
                raise ProviderDenied("Invalid manifest key.")
            # docs/editions.md: each extension point may add the files of its own to a new provider root.
            if new_key and hosts is not None:
                hosts.store_created(self)
            if new_key and retention is not None:
                retention.store_created(self)
            if opened is not None:
                opened(self)
            self.reconcile_retired_jails()

    def _managed_lifecycle(self):
        """The lifecycle that the extension's part gives this root, or None (docs/editions.md)."""
        part = lifecycle_part()
        if part is None:
            _require_no_lifecycle_marker(self.root)
            return None
        return part.lifecycle(self)

    def _require_unmanaged(self, effect):
        """Refuse ``effect`` when the extension's lifecycle owns this root; its part words the refusal."""
        if self._managed_lifecycle() is not None:
            raise ProviderDenied(lifecycle_part().REFUSALS[effect])

    def reconcile_retired_jails(self):
        """Reclaim only generations proved retired by an authenticated journal.

        The caller holds the provider lock, so no workspace can boot while the
        sweep checks its journal and host resources.
        """
        retire = getattr(self.backend, "retire_jail", None)
        if not callable(retire):
            return
        directory = self.root / "jails" / "firecracker"
        if not directory.exists():
            return
        if directory.is_symlink():
            raise ProviderDenied("Jail directory unavailable.")
        import logging
        # Descending names normally visit the newest generation first, so a
        # long history updates its high-water marker only a few times.
        for jail in sorted(directory.iterdir(), key=lambda entry: entry.name, reverse=True):
            if not jail.is_dir() or jail.is_symlink():
                continue
            try:
                if len(jail.name) < 38:
                    continue
                workspace = UUID(jail.name[:36])
                if jail.name[36] != '-' or jail.name[:36] != str(workspace):
                    continue
                generation = int(jail.name[37:])
                if generation < 1 or str(generation) != jail.name[37:]:
                    continue
                record = json.loads((self.root / f"{workspace}.json").read_text())
                fields = record["state"]["owner"]
                owner = Owner(*(UUID(fields[name]) for name in ("tenant", "subject", "workspace")))
                state = self._load(owner)
                if generation > state.get("last_fenced_generation", 0) or generation >= state["generation"]:
                    continue
                retire({**state, "generation": generation})
            except (OSError, ValueError, KeyError, TypeError, ProviderDenied) as exc:
                logging.getLogger(__name__).warning(
                    "Retired jail reconciliation skipped %s: %s", jail.name, type(exc).__name__)

    @contextmanager
    def _locked_path(self, path, *, deadline=None, shared=False, existing=False):
        if type(existing) is not bool:
            raise ProviderDenied('Invalid provider lock selection.')
        if deadline is not None and (type(deadline) not in (int, float) or not math.isfinite(deadline)):
            raise ProviderDenied("Invalid provider lock deadline.")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | (0 if existing else os.O_CREAT) |
                         os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            raise ProviderDenied("Provider lock unavailable.") from exc
        with os.fdopen(fd, "a") as lock:
            info = _provider_lock_fstat(lock.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise ProviderDenied("Provider lock unavailable.")
            operation = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            if deadline is None:
                fcntl.flock(lock, operation)
            else:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProviderDenied("Provider lock deadline expired.")
                    try:
                        fcntl.flock(lock, operation | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        time.sleep(min(.01, remaining))
                if time.monotonic() >= deadline:
                    raise ProviderDenied("Provider lock deadline expired.")
            yield

    @contextmanager
    def locked(self, *, deadline=None, existing=False):
        """Exclude workspace operations; an observer can require an existing lock."""
        with self._locked_path(self.root / "provider.lock", deadline=deadline, existing=existing):
            yield

    @contextmanager
    def workspace_locked(self, owner, *, deadline=None):
        """Serialize one owner while allowing unrelated workspaces to proceed."""
        workspace = str(UUID(owner.fields()["workspace"]))
        with self._locked_path(self.root / "provider.lock", deadline=deadline, shared=True):
            with self._locked_path(
                    self.root / f"workspace-{workspace}.lock", deadline=deadline):
                yield

    def _path(self, owner):
        return self.root / f"{owner.fields()['workspace']}.json"

    def _read_raw_state(self, owner):
        """Read raw persisted ``state``/``repair`` fields without full ``_load`` validation.

        Missing or unreadable/damaged records return ``None`` so ``_save`` keeps its
        recovery path and can overwrite a corrupted journal file.
        """
        path = self._path(owner)
        try:
            record = json.loads(path.read_text())
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return None
        if not isinstance(record, dict) or not isinstance(record.get("state"), dict):
            return None
        return record["state"]

    def _save(self, owner, state):
        _validate_state(state, previous=self._read_raw_state(owner))
        # docs/editions.md: an extension may add its records to the journal before the save (``computer.saving``).
        # Its failure marks the journal and never prevents the save.
        _tree_contribution('computer.saving', store=self, owner=owner, state=state)
        self._write_state(owner, state)

    def _write_state(self, owner, state):
        body = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        durable_json(self._path(owner), {
            "state": state, "mac": hmac.digest(self.key, body, "sha256").hex(),
        })
        # docs/editions.md: an extension may observe each durable journal write (``computer.recorded``).
        _tree_contribution('computer.recorded', store=self, owner=owner, state=state)

    def _storage_profile(self, state):
        """Return the host-selected immutable or overlay storage identity."""
        from .storage_profile import storage_profile_checked

        method = getattr(self.backend, "storage_profile", None)
        if callable(method):
            profile = method(state)
        else:
            # Existing test and provider doubles have no image metadata API.
            # Keep their old immutable-root behavior while giving the journal
            # a stable, authenticated profile for future compatibility checks.
            profile = {
                "schema": 1, "format": "immutable-root-v1",
                "lower_digest": hashlib.sha256(state["image"].encode()).hexdigest(),
                "architecture": "unknown", "kernel_digest": hashlib.sha256(
                    (state["image"] + ":kernel").encode()).hexdigest(),
                "cpu_template": "none",
                "owner": state["owner"], "disk_generation": state["disk_generation"],
            }
        return storage_profile_checked(profile, owner=state["owner"],
                                       disk_generation=state["disk_generation"])

    def _recorded_storage_profile(self, state):
        """Validate journal evidence without consulting the current boot pin."""
        from .storage_profile import storage_profile_checked

        stored = state.get("storage_profile")
        if stored is not None:
            return storage_profile_checked(
                stored, owner=state["owner"], disk_generation=state["disk_generation"])
        method = getattr(self.backend, "storage_profile", None)
        if callable(method):
            current = self._storage_profile(state)
            if (state["image"] != self.backend.image_revision
                    or current["format"] != "immutable-root-v1"):
                raise ProviderDenied("Workspace storage profile requires migration.")
            return current
        # Journals predating storage profiles used an immutable root and bound
        # its identity to the recorded image revision.
        legacy = {
            "schema": 1, "format": "immutable-root-v1",
            "lower_digest": hashlib.sha256(state["image"].encode()).hexdigest(),
            "architecture": "unknown", "kernel_digest": hashlib.sha256(
                (state["image"] + ":kernel").encode()).hexdigest(),
            "cpu_template": "none", "owner": state["owner"],
            "disk_generation": state["disk_generation"],
        }
        return storage_profile_checked(
            legacy, owner=state["owner"], disk_generation=state["disk_generation"])

    def _pinned_image(self, owner):
        """The trusted image label for an owner's next boot; a backend may bind a
        per-owner size (ADR 0139). Only a boot asks: provisioning and journal
        checks keep the provider's default label, which a cold boot then moves."""
        method = getattr(self.backend, "image_revision_for", None)
        return method(owner) if callable(method) else self.backend.image_revision

    def _select_boot_image(self, state):
        """Select the trusted pin for a compatible, already-fenced cold boot."""
        from .storage_profile import compatible_boot_profile

        selector = getattr(self.backend, "boot_image_for", None)
        pinned = selector(state) if callable(selector) else self._pinned_image(state["owner"])
        selected = {**state, "image": pinned}
        selected_profile = self._storage_profile(selected)
        if state["image"] == pinned:
            if state["storage_profile"] != selected_profile:
                raise ProviderDenied("Pinned image conflicts with workspace storage.")
        else:
            compatible_boot_profile(
                state["storage_profile"], selected_profile,
                owner=state["owner"], disk_generation=state["disk_generation"],
            )
        return {**state, "image": pinned, "storage_profile": selected_profile}

    def _load(self, owner):
        try:
            record = json.loads(self._path(owner).read_text())
            state = record["state"]
            body = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
            if not hmac.compare_digest(record["mac"], hmac.digest(self.key, body, "sha256").hex()):
                raise ValueError
            if state["owner"] != owner.fields():
                raise ValueError
            stored_profile = state.get("storage_profile")
            if "disk_generation" in state:
                high_watermark = state.get(
                    "disk_generation_high_watermark", state["disk_generation"]
                )
                if (type(high_watermark) is not int
                        or not 1 <= state["disk_generation"] <= high_watermark <= 2**63 - 1):
                    raise ValueError
                state = {**state, "disk_generation_high_watermark": high_watermark}
                recorded_profile = self._recorded_storage_profile(state)
                state = {**state, "storage_profile": recorded_profile}
            elif stored_profile is not None:
                raise ValueError
            elif state["image"] != self.backend.image_revision:
                # Metadata-only bootstrap records have no disk profile from
                # which compatibility can be established.
                raise ValueError
            # docs/editions.md: an extension checks the fields that it keeps in the record
            # (``computer.loading``); the open edition keeps none and reads none.
            _tree_contribution('computer.loading', state=state)
            return state
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProviderDenied("Workspace unavailable.") from exc

    def provision(self, owner, command, *, disk_generation=1, generation_floor=0):
        """Make the computer of ``owner`` once for ``command`` and leave it stopped. ``disk_generation`` is the
        generation of its first disk (1 by default). A ``generation_floor`` above 0 starts it with that generation
        fenced, so its first admission is above that generation. A computer past provisioning is returned unchanged."""
        command = str(UUID(str(command)))
        if type(disk_generation) is not int or not 1 <= disk_generation <= 2**63 - 1:
            raise ProviderDenied("Invalid disk generation.")
        if type(generation_floor) is not int or not 0 <= generation_floor < 2**62:
            raise ProviderDenied("Invalid generation floor.")
        with self.locked():
            self._require_host_open()
            if self._path(owner).exists():
                state = self._load(owner)
                if state["provision_command"] != command or state["state"] == "deleted":
                    raise ProviderDenied("Workspace unavailable.")
                if state["state"] != "provisioning":
                    return state
            else:
                state = {
                    "owner": owner.fields(), "image": self.backend.image_revision,
                    "provision_command": command, "state": "provisioning",
                    "generation": 0, "disk_generation": disk_generation,
                    "disk_generation_high_watermark": disk_generation,
                    "uid": self.backend.allocate_uid(), "last_command": command,
                }
                if generation_floor:
                    state.update(generation=generation_floor + 1, last_fenced_generation=generation_floor)
                state["storage_profile"] = self._storage_profile(state)
                self._save(owner, state)
            state["disk_identity"] = self.backend.create_disk(state)
            _transition_state(state, "stopped")
            self._save(owner, state)
            return state

    def _require_host_open(self):
        """Caller retains the provider lock throughout all admitted effects. The hosts extension point can check
        the host's own state here; the open edition has none."""
        hosts = _provider('hosts')
        if hosts is not None:
            hosts.require_open(self)

    def inspect(self, owner):
        with self.workspace_locked(owner):
            return self._load(owner)

    def base_series_move(self, owner):
        """ADR 0231: the base series a disk must move to before its next cold
        boot, or None. Only Repair system moves a disk to another series."""
        from .storage_profile import base_series
        with self.workspace_locked(owner):
            state = self._load(owner)
            if "storage_profile" not in state:
                return None
            pinned = self._pinned_image(state["owner"])
            if pinned == state["image"]:
                return None
            target = base_series(self._storage_profile({**state, "image": pinned}))
            return None if target == base_series(state["storage_profile"]) else target

    def peek(self, owner):
        """An observer's read of the record as last durably written, without the
        owner lock. A boot holds that lock for the guest's whole start, so an
        observer that only wants to know whether an owner is running, stopped or
        in transition can avoid waiting for that owner's start to finish
        (exit audit row 20, 2026-09-14). The record is replaced atomically, so
        the read is a consistent state; a transition in progress reads as it."""
        return self._load(owner)

    @staticmethod
    def _require_not_held(state, operation):
        """A stored hold or seal denies each lifecycle operation that calls this.
        docs/editions.md: an extension places and releases the hold; the open
        provider only refuses, so it never disposes of a held workspace."""
        hold = state.get("hold")
        if hold is not None:
            from .denials import diagnostic
            denied = ProviderDenied(f"Workspace is held; {operation} is denied.")
            denied.diagnostic = diagnostic("workspace-held")
            raise denied
        # An extension writes the seal; a sealed workspace changes only through that extension.
        if state.get("sealed") is not None:
            raise ProviderDenied(f"Workspace is sealed; {operation} is denied.")

    def _require_root_settled(self, owner):
        """Called under the provider lock, including for pre-journal orphans. The retention extension point can check
        its own state here; the open edition has none."""
        retention = _provider('retention')
        if retention is not None:
            retention.require_root_settled(self, owner)

    def boot(self, owner, command, expected_generation, *, boot_mode=None, preflight=None):
        if boot_mode is not None and (type(boot_mode) is not str or boot_mode not in ('desktop', 'automated')):
            raise ProviderDenied('Invalid host-selected boot mode.')
        if preflight is not None and not callable(preflight):
            raise ProviderDenied('Trusted boot preflight required.')
        command = str(UUID(str(command)))
        # A launcher may give a backend a guard of its boot image selection (``boot_selection``).
        selection = getattr(self.backend, 'boot_selection', nullcontext)
        # docs/editions.md: an extension may admit a boot before its owner lock (``computer.booting``).
        _tree_contribution('computer.booting', store=self, owner=owner)
        with self.workspace_locked(owner):
            lifecycle = self._managed_lifecycle()
            if lifecycle is not None:
                lifecycle_part().require_start(lifecycle, owner, expected_generation, command)
            self._require_host_open()
            state = self._load(owner)
            self._require_root_settled(owner)
            self._require_not_held(state, "wake")
            if state["state"] == "running" and state["last_command"] == command:
                if state.get('boot_mode', 'desktop') != (boot_mode or 'desktop'):
                    raise ProviderDenied('Boot mode conflicts with the admitted generation.')
                if expected_generation != state["generation"] - 1:
                    raise ProviderDenied("Stale generation.")
                if not self.backend.running(state):
                    raise ProviderDenied("Process lost; recover before boot.")
                if preflight is not None:
                    preflight(deepcopy(state))
                return state
            if state["state"] != "stopped" or state["generation"] != expected_generation:
                raise ProviderDenied("Workspace is not fenced or generation is stale.")
            with selection():
                with self._startup_admission(lifecycle, state):
                    if preflight is not None:
                        preflight(deepcopy(state))
                    state = self._grow_disk(owner, state, self._select_boot_image(state), command)
                    state.pop('boot_mode', None)
                    if boot_mode is not None:
                        state['boot_mode'] = boot_mode
                    _transition_state(state, "starting")
                    state.update(generation=expected_generation + 1, last_command=command)
                    # docs/editions.md: an extension may set its own fields of the starting record
                    # (``computer.starting``); a field that it gives as None leaves the record. A field of the core
                    # refuses, so an extension never replaces or removes one.
                    for key, value in _tree_contribution('computer.starting', state=deepcopy(state),
                                                         boot_mode=boot_mode, reserved=JOURNAL_FIELDS).items():
                        if value is None:
                            state.pop(key, None)
                        else:
                            state[key] = value
                    # Persist the generation before any process can attach its disk.
                    self._save(owner, state)
                if preflight is not None:
                    preflight(deepcopy(state))
                self.backend.start(state)
                _transition_state(state, "running")
                self._save(owner, state)
                return state

    @contextmanager
    def _startup_admission(self, lifecycle, state):
        """Count and persist preparation; release the count lock before launch.

        The caller holds its workspace lock and writes starting before exit.
        The lifecycle of an extension already owns durable preparation and resource admission.
        A provider guest memory budget also counts the memory of
        every starting, running and stopping guest of this root: its declared
        memory, or its measured use where the provider measures it (ADR 0287
        rule 1).
        """
        with self._startup_capacity(lifecycle, state):
            yield

    def check_startup_capacity(self, owner):
        """Refuse now, before any dispatch effect is admitted, when
        a cold boot of this workspace would not fit. The owner's own guest is
        not counted, because its preparation stops it first. This is advisory:
        a concurrent boot can still take the capacity before this one starts."""
        with self.workspace_locked(owner):
            state = self._load(owner)
        with self._startup_capacity(self._managed_lifecycle(), state):
            pass

    @contextmanager
    def _startup_capacity(self, lifecycle, state):
        limit = getattr(self.backend, 'startup_preparation_limit', None)
        budget = getattr(self.backend, 'guest_memory_budget_mib', None)
        if lifecycle is not None or (limit is None and budget is None):
            yield
            return
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 64):
            raise ProviderDenied('Invalid provider startup preparation limit.')
        if budget is not None and (type(budget) is not int or not 1 <= budget <= 2**24):
            raise ProviderDenied('Invalid provider guest memory budget.')
        # The new guest's size is the one its boot image selects. A size source
        # may be a control-plane read, so it runs before the host-wide lock.
        demand = self.backend.guest_mib_of(self._select_boot_image(state), strict=True) if budget else 0
        charge = getattr(self.backend, 'charged_mib', None)
        if budget and not callable(charge):
            charge = self.backend.guest_mib_of
        own = UUID(state['owner']['workspace'])
        with self._locked_path(self.root / 'startup-admission.lock'):
            held = 0
            for current in self._inventory(skip=own):
                if current['state'] in ('starting', 'stopping'):
                    held += 1
                # A stopping guest holds its memory until it is fenced. ADR 0287 rule 1: a provider
                # that measures its guests charges their measured use; any other charges declared memory.
                if budget and current['state'] in ('starting', 'running', 'stopping'):
                    demand += charge(current)
            if (limit is not None and held >= limit) or (budget and demand > budget):
                raise StartupCapacityUnavailable('Computer startup capacity is busy. Try again shortly.')
            # ADR 0287 rule 4: below the last mark (Red) the host starts no computer, whatever
            # the charges say, and the turn stays queued. The level comes from the backend's ComputerDensity.
            density = getattr(self.backend, 'computer_density', None) if budget else None
            if callable(density):
                from .computer_density import RED
                if density().level() == RED:
                    logging.getLogger(__name__).warning('Startup refused at the red memory level.')
                    raise StartupCapacityUnavailable('Computer startup capacity is busy. Try again shortly.')
            yield

    def _inventory(self, skip=None):
        """Each authenticated workspace record in this provider root, except the workspace ``skip``."""
        for path in self.root.glob('*.json'):
            try:
                workspace = UUID(path.stem)
            except ValueError:
                continue
            if workspace == skip:
                continue
            # The untrusted decoded owner only locates the signed record.
            # _load authenticates it and checks its exact owner and filename.
            try:
                fields = json.loads(path.read_bytes())['state']['owner']
                candidate = Owner(*(UUID(fields[name]) for name in ('tenant', 'subject', 'workspace')))
                if candidate.workspace != workspace:
                    raise ValueError
                current = self._load(candidate)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ProviderDenied('Startup inventory unavailable.') from exc
            yield current

    def declared_demand_mib(self):
        """docs/editions.md decision 2e: the declared memory of every starting, running or stopping computer
        in this provider root, for the open level. Read without the admission lock: advisory."""
        return sum(self.backend.guest_mib_of(current) for current in self._inventory()
                   if current['state'] in ('starting', 'running', 'stopping'))

    def _grow_disk(self, owner, state, selected, command):
        """ADR 0139 amendment 2026-10-15: before a cold boot attaches the disk,
        grow it to the bytes of the selected size when they are larger. A disk
        never shrinks. The record sink takes a reservation before the grow and
        then its exact outcome; it gets the outcome fields of the grow, and the
        record composer resolves before any effect. A
        rolled-back failure boots the old disk; any other failure keeps the
        journal's pending grow and refuses the boot.

        The caller holds the workspace lock on a fenced, stopped workspace.
        These are application guards around host disk tools; the guest takes no
        part and sees only the resulting block device."""
        target_for = getattr(self.backend, "disk_bytes_for", None)
        if not callable(target_for) or state.get("repair_custody") is not None:
            return selected
        from .desktop_node_guardian import channel_records
        records = channel_records()

        def booted(identity):
            result = {**selected, "disk_identity": identity}
            result.pop("disk_grow", None)
            return result
        audit = getattr(self.backend, "disk_audit", None)
        grow = getattr(self.backend, "grow_disk", None)
        recorded = state["disk_identity"].get("bytes") if type(state.get("disk_identity")) is dict else None
        if type(recorded) is not int or recorded < 1:
            raise ProviderDenied("Owned disk unavailable.")
        pending = state.get("disk_grow")
        if pending is not None:
            if (type(pending) is not dict
                    or set(pending) - {"failed"} != {"event", "from", "to"}
                    or pending.get("failed", True) is not True
                    or pending["from"] != recorded or type(pending["to"]) is not int
                    or pending["to"] <= recorded):
                raise ProviderDenied("Workspace disk grow record conflicts.")
        if pending is None or pending.get("failed"):
            target = target_for(selected)
            if type(target) is not int or target < 1:
                raise ProviderDenied("Workspace disk size unavailable.")
            if pending is None and target <= recorded:
                return booted(state["disk_identity"])
        if not callable(audit) or not callable(grow):
            raise ProviderDenied("Workspace disk grow unavailable.")

        def metadata(record):
            fields = {"owner": state["owner"], "disk_generation": state["disk_generation"],
                      "old_bytes": record["from"], "new_bytes": record["to"],
                      "operator_uid": os.geteuid()}
            from .desktop_node_guardian import channel_record
            return channel_record(records, "workspace-disk-grow", fields)

        def finish(record, outcome):
            from .edition import audit_accepted
            if not audit_accepted(audit({"action": "finish", "event": record["event"], "outcome": outcome})):
                raise ProviderDenied("Workspace disk grow audit unavailable.")

        if pending is not None and pending.get("failed"):
            # A recorded rollback whose audit outcome may be lost; settle it first.
            finish(pending, "denied")
            state.pop("disk_grow")
            self._save(owner, state)
            pending = None
            if target <= recorded:
                return booted(state["disk_identity"])
        if pending is None:
            pending = {"event": str(uuid5(UUID(command), (
                f"workspace-disk-grow/v1:{state['disk_generation']}:{recorded}:{target}"))),
                       "from": recorded, "to": target}
            state["disk_grow"] = pending
            # The intent is durable before any audit or disk effect.
            self._save(owner, state)
        if audit({"action": "reserve", "event": pending["event"],
                  "metadata": metadata(pending)}) != pending["event"]:
            raise ProviderDenied("Workspace disk grow audit unavailable.")
        try:
            identity = grow(state, pending["from"], pending["to"])
        except ProviderDenied as exc:
            if getattr(exc, "rolled_back", False) is not True:
                raise
            import logging
            logging.getLogger(__name__).warning(
                "Workspace disk grow failed; the old disk is kept: %s", type(exc).__name__)
            state["disk_grow"] = {**pending, "failed": True}
            self._save(owner, state)
            finish(pending, "denied")
            state.pop("disk_grow")
            self._save(owner, state)
            return booted(state["disk_identity"])
        if (type(identity) is not dict or identity.get("bytes") != pending["to"]
                or not same_disk({**identity, "bytes": recorded}, state["disk_identity"])):
            raise ProviderDenied("Owned disk unavailable.")
        finish(pending, "created")
        state["disk_identity"] = identity
        state.pop("disk_grow")
        self._save(owner, state)
        return booted(identity)

    def stop(self, owner, expected_generation, *, expected_command=None):
        if expected_command is not None:
            expected_command = str(UUID(str(expected_command)))
        with self.workspace_locked(owner):
            lifecycle = self._managed_lifecycle()
            if lifecycle is not None:
                lifecycle_part().require_fence(lifecycle, owner, expected_generation, expected_command)
            state = self._load(owner)
            if expected_command is not None and state.get('last_command') != expected_command:
                raise ProviderDenied('Provider retirement command conflicts.')
            self._require_root_settled(owner)
            if state["state"] == "stopped" and state.get("last_fenced_generation") == expected_generation:
                return state
            if state["generation"] != expected_generation or state["state"] == "deleted":
                raise ProviderDenied("Workspace unavailable.")
            if state["state"] == "stopped":
                return state
            if state["state"] not in ("starting", "running", "stopping"):
                raise ProviderDenied("Workspace unavailable.")
            if state["state"] == "running":
                prepare_stop = getattr(self.backend, "prepare_stop", None)
                if prepare_stop is not None:
                    try:
                        prepare_stop(state)
                    except Exception as exc:
                        # A guest availability flush cannot obstruct host fencing.
                        import logging
                        logging.getLogger(__name__).warning(
                            "Workspace pre-stop unavailable: %s", type(exc).__name__)
            _transition_state(state, "stopping")
            self._save(owner, state)
            # This must fence even when start crashed before returning a PID.
            self.backend.fence(state)
            _transition_state(state, "stopped")
            state.update(last_fenced_generation=state["generation"],
                         generation=state["generation"] + 1)
            self._save(owner, state)
            retire = getattr(self.backend, "retire_jail", None)
            if callable(retire):
                try:
                    retire({**state, "generation": expected_generation})
                except (OSError, ProviderDenied) as exc:
                    import logging
                    logging.getLogger(__name__).warning(
                        "Fenced jail retirement deferred: %s", type(exc).__name__)
            return state

    def fence_unstarted(self, owner, command):
        """Fence the first generation of a workspace that never booted, with no boot.

        The journal then holds what a stopped first desktop boot leaves (stopped,
        generation 2, generation 1 fenced), so a room turn boots once, or not at all
        when it is deferred (ADR 0243 section 4). The backend must observe that no
        part of generation 1 exists. This is an application guard over the
        authenticated journal; the observation is local, not signed evidence.
        """
        command = str(UUID(str(command)))
        with self.workspace_locked(owner):
            self._require_unmanaged('unstarted fence')
            self._require_host_open()
            state = self._load(owner)
            self._require_root_settled(owner)
            self._require_not_held(state, "wake")
            if (state["state"] == "stopped" and state["generation"] == 2
                    and state.get("last_fenced_generation") == 1 and state["last_command"] == command):
                return state
            if (state["state"] != "stopped" or state["generation"] != 0
                    or any(key in state for key in (
                        "last_fenced_generation", "retirement", "boot_mode"))):
                raise ProviderDenied("Workspace has already started.")
            confirmed = getattr(self.backend, "unstarted_retirement_confirmed", None)
            if not callable(confirmed) or confirmed(state, 1) is not True:
                raise ProviderDenied("Unstarted generation is not confirmed absent.")
            state.update(last_fenced_generation=1, generation=2, last_command=command)
            self._save(owner, state)
            return state

    def repair(self, owner, request, expected_generation, *, actor, audit, exclusion):
        """Replace a stopped writable system disk through a crash-safe successor."""
        self._require_unmanaged('maintenance')
        from .desktop_authority import canonical_bytes
        from .workspace_repair import validate_request

        request = validate_request(request)
        if (type(expected_generation) is not int or expected_generation < 0
                or not callable(exclusion)
                or not callable(getattr(audit, "reserve", None))
                or not callable(getattr(audit, "finish", None))):
            raise ProviderDenied("Workspace repair prerequisites unavailable.")
        request_digest = hashlib.sha256(canonical_bytes(request)).hexdigest()
        with self.workspace_locked(owner):
            self._require_unmanaged('maintenance')
            self._require_host_open()
            state = self._load(owner)
            self._require_root_settled(owner)
            self._require_not_held(state, "repair")
            if self._repair_admit_or_resume(
                owner, state, request, expected_generation,
                actor=actor, audit=audit, exclusion=exclusion,
                request_digest=request_digest,
            ):
                return state
            return self._repair_advance(owner, state, audit, exclusion)

    def _repair_admit_or_resume(
        self, owner, state, request, expected_generation, *,
        actor, audit, exclusion, request_digest,
    ):
        command = request["command_id"]
        existing = state.get("repair")
        if existing is not None:
            same = (existing.get("command_id") == command
                    and existing.get("request_digest") == request_digest
                    and existing.get("expected_generation") == expected_generation
                    and existing.get("actor") == actor)
            if same and existing.get("phase") in REPAIR_TERMINAL_PHASES:
                return True
            if not same:
                if (existing.get("phase") in REPAIR_TERMINAL_PHASES
                        and state["state"] == "stopped"
                        and state["generation"] == expected_generation):
                    state.pop("repair")
                    existing = None
                else:
                    raise ProviderDenied("Conflicting workspace repair command.")
        if existing is None:
            self._repair_reserve(
                owner, state, request, expected_generation,
                actor=actor, audit=audit, exclusion=exclusion,
                request_digest=request_digest,
            )
        return False

    def _repair_check_admissible(
        self, owner, state, command, expected_generation, request_digest, exclusion
    ):
        if state["state"] != "stopped" or state["generation"] != expected_generation:
            raise ProviderDenied("Workspace is not fenced or generation is stale.")
        if state["storage_profile"]["format"] != "overlayfs-v1":
            raise ProviderDenied("Workspace repair requires a compatible overlay.")
        for method in (
            "clone_disk_for_repair", "reconcile_repair_clone",
            "retire_disk", "start", "fence",
        ):
            if not callable(getattr(self.backend, method, None)):
                raise ProviderDenied("Backend does not support workspace repair.")
        proof = {
            "owner": owner.fields(),
            "command_id": command,
            "expected_generation": expected_generation,
            "request_digest": request_digest,
        }
        if exclusion(proof) is not True:
            raise ProviderDenied("Exclusive workspace repair admission required.")
        high_watermark = max(
            state.get("disk_generation_high_watermark", state["disk_generation"]),
            state["disk_generation"],
        )
        if high_watermark >= 2**63 - 1:
            raise ProviderDenied("Workspace disk generation exhausted.")
        return proof, high_watermark

    def _repair_plan(self, owner, state, request, actor, request_digest, high_watermark):
        from .desktop_authority import canonical_bytes

        command = request["command_id"]
        predecessor = {key: state[key] for key in (
            "owner", "uid", "image", "generation", "disk_generation",
            "disk_identity", "storage_profile",
        )}
        candidate = {
            "owner": state["owner"],
            "uid": state["uid"],
            "image": self._pinned_image(state["owner"]),
            "generation": state["generation"] + 1,
            "disk_generation": high_watermark + 1,
            "state": "starting",
            "repair_mode": "system-v1",
        }
        candidate["storage_profile"] = self._storage_profile(candidate)
        target_digest = hashlib.sha256(
            canonical_bytes(candidate["storage_profile"])
        ).hexdigest()
        namespace = UUID(command)
        binding = {
            "schema": 1,
            "operation": "workspace.repair",
            "command_id": command,
            "event": str(uuid5(namespace, "audit-event")),
            "request": str(uuid5(namespace, "audit-request")),
            "owner": owner.fields(),
            "actor": actor,
            "attempt_id": str(uuid5(namespace, "workspace.repair/v1")),
            "expected_revision": request["expected_revision"],
            "source_generation": state["generation"],
            "source_disk_generation": state["disk_generation"],
            "request_digest": request_digest,
            "target_profile_digest": target_digest,
        }
        return predecessor, candidate, binding

    def _repair_reserve(
        self, owner, state, request, expected_generation, *,
        actor, audit, exclusion, request_digest,
    ):
        command = request["command_id"]
        proof, high_watermark = self._repair_check_admissible(
            owner, state, command, expected_generation, request_digest, exclusion
        )
        predecessor, candidate, binding = self._repair_plan(
            owner, state, request, actor, request_digest, high_watermark
        )
        receipt = audit.reserve(binding)
        self._require_repair_audit_receipt(binding, receipt, "reserved", None)
        custody = {
            "version": 1,
            "command_id": command,
            "attempt_id": binding["attempt_id"],
            "audit_binding_digest": receipt["binding_digest"],
            "audit_receipt": receipt,
            "source_disk_generation": predecessor["disk_generation"],
            "candidate_disk_generation": candidate["disk_generation"],
        }
        predecessor["repair_custody"] = custody
        candidate["repair_custody"] = custody
        _transition_state(state, "repairing")
        state.update(
            generation=candidate["generation"],
            disk_generation_high_watermark=candidate["disk_generation"],
            repair={
                "command_id": command,
                "request_digest": request_digest,
                "expected_generation": expected_generation,
                "actor": actor,
                "proof": proof,
                "binding": binding,
                "custody": custody,
                "predecessor": predecessor,
                "candidate": candidate,
                "audit_binding_digest": receipt["binding_digest"],
                "phase": "audit_reserved",
            },
        )
        self._save(owner, state)

    def _repair_advance(self, owner, state, audit, exclusion):
        repair = state["repair"]
        if repair["phase"] in {
                "candidate_cleanup_uncertain", "candidate_cleanup_fenced",
                "candidate_retire_uncertain"}:
            return self._repair_failed(
                owner, state, audit, repair["failure_reason"]
            )
        if repair["phase"] == "candidate_retired":
            return self._repair_finish_failed(owner, state, audit)
        if repair["phase"] in {"audit_reserved", "candidate_staged", "start_attempted"}:
            result = self._repair_stage_and_start(owner, state, audit)
            if result is not None:
                return result
        if repair["phase"] in {"ready", "candidate_fence_uncertain"}:
            result = self._repair_fence_candidate(owner, state, audit)
            if result is not None:
                return result
        if repair["phase"] == "candidate_fenced":
            result = self._repair_commit_candidate(owner, state, audit, exclusion)
            if result is not None:
                return result
        if repair["phase"] in {"predecessor_retire_uncertain", "committed"}:
            result = self._repair_retire_predecessor(owner, state, audit)
            if result is not None:
                return result
        if repair["phase"] == "predecessor_retired":
            self._repair_complete(owner, state, audit)
        return state

    def _repair_mark_unresolved(self, owner, state, audit, phase):
        repair = state["repair"]
        binding = repair["binding"]
        receipt = audit.finish(
            binding["event"], binding["request"],
            {"status": "unresolved", "reason_code": "unknown"},
        )
        self._require_repair_audit_receipt(
            binding, receipt, "unresolved", "unknown"
        )
        self._set_repair_custody_receipt(repair, receipt)
        _transition_repair_phase(state, phase, terminal="unknown")
        self._save(owner, state)
        return state

    def _repair_finish_failed(self, owner, state, audit):
        repair = state["repair"]
        binding = repair["binding"]
        receipt = audit.finish(
            binding["event"], binding["request"],
            {"status": "failed", "reason_code": repair["terminal"]},
        )
        self._require_repair_audit_receipt(
            binding, receipt, "failed", repair["terminal"]
        )
        _transition_state(state, "stopped")
        _transition_repair_phase(state, "failed")
        self._save(owner, state)
        return state

    def _repair_stage_and_start(self, owner, state, audit):
        repair = state["repair"]
        candidate = repair["candidate"]
        predecessor = repair["predecessor"]
        binding = repair["binding"]
        if repair["phase"] == "audit_reserved":
            self._require_repair_audit_reservation(audit, binding)
            try:
                candidate["disk_identity"] = self.backend.clone_disk_for_repair(
                    predecessor, candidate, repair["audit_binding_digest"],
                )
            except Exception:
                return self._repair_failed(owner, state, audit, "replacement_failed")
            _transition_repair_phase(state, "candidate_staged")
            self._save(owner, state)
        if repair["phase"] == "candidate_staged":
            self._require_repair_audit_reservation(audit, binding)
            _transition_repair_phase(state, "start_attempted")
            self._save(owner, state)
            try:
                self.backend.start(candidate)
            except Exception:
                return self._repair_failed(owner, state, audit, "readiness_failed")
            _transition_repair_phase(state, "ready")
            self._save(owner, state)
        if repair["phase"] == "start_attempted":
            return self._repair_failed(owner, state, audit, "readiness_failed")
        return None

    def _repair_fence_candidate(self, owner, state, audit):
        repair = state["repair"]
        candidate = repair["candidate"]
        binding = repair["binding"]
        if repair["phase"] == "ready":
            try:
                self._require_repair_audit_reservation(audit, binding)
            except ProviderDenied:
                return self._repair_failed(owner, state, audit, "audit_unavailable")
        try:
            self.backend.fence(candidate)
        except Exception:
            return self._repair_mark_unresolved(
                owner, state, audit, "candidate_fence_uncertain"
            )
        _transition_repair_phase(state, "candidate_fenced")
        self._save(owner, state)
        return None

    def _repair_commit_candidate(self, owner, state, audit, exclusion):
        repair = state["repair"]
        candidate = repair["candidate"]
        binding = repair["binding"]
        try:
            receipt = self._require_repair_audit_reservation(
                audit, binding, allow_unresolved=True
            )
        except ProviderDenied:
            return self._repair_failed(owner, state, audit, "audit_unavailable")
        if self._set_repair_custody_receipt(repair, receipt):
            self._save(owner, state)
        try:
            allowed = exclusion(repair["proof"])
        except ProviderDenied:
            # Current authority may be revoked during reconciliation.
            # Cleanup is still required, while the forward commit is denied.
            return self._repair_failed(owner, state, audit, "missing_authority")
        if allowed is not True:
            return self._repair_failed(owner, state, audit, "missing_authority")
        _transition_state(state, "repairing")
        state.update(
            image=candidate["image"],
            generation=candidate["generation"] + 1,
            last_fenced_generation=candidate["generation"],
            disk_generation=candidate["disk_generation"],
            disk_identity=candidate["disk_identity"],
            storage_profile=candidate["storage_profile"],
        )
        _transition_repair_phase(state, "committed")
        self._save(owner, state)
        return None

    def _repair_retire_predecessor(self, owner, state, audit):
        repair = state["repair"]
        predecessor = repair["predecessor"]
        binding = repair["binding"]
        if repair["phase"] == "predecessor_retire_uncertain":
            _transition_repair_phase(state, "committed")
        receipt = self._require_repair_audit_reservation(
            audit, binding, allow_unresolved=True
        )
        if self._set_repair_custody_receipt(repair, receipt):
            self._save(owner, state)
        try:
            self.backend.retire_disk(predecessor)
        except Exception:
            return self._repair_mark_unresolved(
                owner, state, audit, "predecessor_retire_uncertain"
            )
        _transition_repair_phase(state, "predecessor_retired")
        self._save(owner, state)
        return None

    def _repair_complete(self, owner, state, audit):
        repair = state["repair"]
        binding = repair["binding"]
        receipt = audit.finish(
            binding["event"], binding["request"],
            {"status": "completed", "reason_code": "completed"},
        )
        self._require_repair_audit_receipt(
            binding, receipt, "completed", "completed"
        )
        _transition_state(state, "stopped")
        _transition_repair_phase(state, "completed", terminal="completed")
        self._save(owner, state)

    def _repair_failed(self, owner, state, audit, reason_code):
        repair = state["repair"]
        candidate = repair["candidate"]
        binding = repair["binding"]
        if repair["phase"] not in {"candidate_cleanup_fenced", "candidate_retire_uncertain"}:
            try:
                self.backend.reconcile_repair_clone(repair["predecessor"], candidate)
                self.backend.fence(candidate)
            except Exception:
                receipt = audit.finish(
                    binding["event"], binding["request"],
                    {"status": "unresolved", "reason_code": "unknown"},
                )
                self._require_repair_audit_receipt(
                    binding, receipt, "unresolved", "unknown"
                )
                self._set_repair_custody_receipt(repair, receipt)
                _transition_repair_phase(
                    state, "candidate_cleanup_uncertain", terminal="unknown"
                )
                repair["failure_reason"] = reason_code
                self._save(owner, state)
                return state
            _transition_repair_phase(state, "candidate_cleanup_fenced")
            repair["failure_reason"] = reason_code
            self._save(owner, state)
        receipt = self._require_repair_audit_reservation(
            audit, binding, allow_unresolved=True
        )
        if self._set_repair_custody_receipt(repair, receipt):
            self._save(owner, state)
        try:
            self.backend.retire_disk(candidate)
        except Exception:
            receipt = audit.finish(
                binding["event"], binding["request"],
                {"status": "unresolved", "reason_code": "unknown"},
            )
            self._require_repair_audit_receipt(
                binding, receipt, "unresolved", "unknown"
            )
            self._set_repair_custody_receipt(repair, receipt)
            _transition_repair_phase(
                state, "candidate_retire_uncertain", terminal="unknown"
            )
            repair["failure_reason"] = reason_code
            self._save(owner, state)
            return state
        predecessor = repair["predecessor"]
        _transition_state(state, "repairing")
        state.update(
            image=predecessor["image"],
            generation=candidate["generation"] + 1,
            last_fenced_generation=candidate["generation"],
            disk_generation=predecessor["disk_generation"],
            disk_identity=predecessor["disk_identity"],
            storage_profile=predecessor["storage_profile"],
        )
        _transition_repair_phase(state, "candidate_retired", terminal=reason_code)
        self._save(owner, state)
        receipt = audit.finish(
            binding["event"], binding["request"],
            {"status": "failed", "reason_code": reason_code},
        )
        self._require_repair_audit_receipt(
            binding, receipt, "failed", reason_code
        )
        _transition_state(state, "stopped")
        _transition_repair_phase(state, "failed")
        self._save(owner, state)
        return state

    @staticmethod
    def _require_repair_audit_reservation(audit, binding, *, allow_unresolved=False):
        """Revalidate the exact reservation before every forward effect."""
        from .desktop_authority import canonical_bytes

        inspect = getattr(audit, "inspect", None)
        if not callable(inspect):
            raise ProviderDenied("Repair audit reservation unavailable.")
        expected_digest = hashlib.sha256(canonical_bytes(binding)).hexdigest()
        receipt = inspect(binding["event"])
        expected = {
            "event": binding["event"],
            "request": binding["request"],
            "binding_digest": expected_digest,
            "attempt_id": binding["attempt_id"],
        }
        if (type(receipt) is dict
                and allow_unresolved and receipt.get("status") == "unresolved"
                and receipt.get("reason_code") == "unknown"):
            expected["status"], expected["reason_code"] = "unresolved", "unknown"
        else:
            expected["status"], expected["reason_code"] = "reserved", None
        if receipt != expected:
            raise ProviderDenied("Repair audit reservation conflicts.")
        return receipt

    @staticmethod
    def _set_repair_custody_receipt(repair, receipt):
        custody = repair.get("custody")
        predecessor = repair.get("predecessor")
        candidate = repair.get("candidate")
        if (not isinstance(custody, dict) or not isinstance(predecessor, dict)
                or not isinstance(candidate, dict)
                or predecessor.get("repair_custody") != custody
                or candidate.get("repair_custody") != custody):
            raise ProviderDenied("Repair custody binding conflicts.")
        if custody.get("audit_receipt") == receipt:
            return False
        updated = {**custody, "audit_receipt": receipt}
        repair["custody"] = updated
        predecessor["repair_custody"] = dict(updated)
        candidate["repair_custody"] = dict(updated)
        return True

    @staticmethod
    def _require_repair_audit_receipt(binding, receipt, status, reason_code):
        from .desktop_authority import canonical_bytes

        digest = hashlib.sha256(canonical_bytes(binding)).hexdigest()
        expected = {
            "event": binding["event"],
            "request": binding["request"],
            "binding_digest": digest,
            "attempt_id": binding["attempt_id"],
            "status": status,
            "reason_code": reason_code,
        }
        if receipt != expected:
            raise ProviderDenied("Exact repair audit receipt required.")

    def reset(self, owner, command, expected_generation):
        self._require_unmanaged('maintenance')
        return self._retire(owner, command, expected_generation, deleting=False)

    def delete(self, owner, command, expected_generation, *, purpose=None):
        """``purpose`` is an extension's short name for why it retires the disk. The journal keeps it in
        the retirement request, so the extension acts later only on the retirements that it made."""
        self._require_unmanaged('deletion')
        return self._retire(owner, command, expected_generation, deleting=True, purpose=purpose)

    def _retire(self, owner, command, expected_generation, *, deleting, purpose=None):
        command = str(UUID(str(command)))
        if purpose is not None and (type(purpose) is not str or not 1 <= len(purpose) <= 32):
            raise ProviderDenied("Invalid retirement purpose.")
        action = "delete" if deleting else "reset"
        transitional = "deleting" if deleting else "resetting"
        with self.workspace_locked(owner):
            self._require_unmanaged('storage retirement')
            if not deleting:
                self._require_host_open()
            state = self._load(owner)
            self._require_root_settled(owner)
            self._require_not_held(state, action)
            request = {"command": command, "action": action, "expected": expected_generation}
            if purpose is not None:
                request["purpose"] = purpose
            if state.get("retirement", {}).get("command") == command and state["retirement"] != request:
                raise ProviderDenied("Conflicting retirement command.")
            if state.get("retirement") == request:
                if state["state"] == ("deleted" if deleting else "stopped"):
                    return state
                if state["state"] != transitional:
                    raise ProviderDenied("Workspace unavailable.")
            else:
                if state["state"] != "stopped" or state["generation"] != expected_generation:
                    raise ProviderDenied("Workspace is not fenced or generation is stale.")
                if not hasattr(self.backend, "retire_disk"):
                    raise ProviderDenied("Backend does not support key retirement.")
                old = {key: state[key] for key in ("owner", "uid", "image", "generation",
                       "disk_generation", "disk_identity", "storage_profile")}
                _transition_state(state, transitional)
                state.update(retirement=request, retiring_disk=old,
                             generation=state["generation"] + 1)
                self._save(owner, state)
            # Retry from the journal after either retirement or allocation fails.
            self.backend.retire_disk(state["retiring_disk"])
            if deleting:
                _transition_state(state, "deleted")
            else:
                state["disk_generation"] = max(
                    state.get("disk_generation_high_watermark", 0),
                    state["retiring_disk"]["disk_generation"],
                ) + 1
                state["disk_generation_high_watermark"] = state["disk_generation"]
                state["storage_profile"] = self._storage_profile(state)
                state["disk_identity"] = self.backend.create_disk(state)
                _transition_state(state, "stopped")
            state.pop("retiring_disk")
            self._save(owner, state)
            return state


class _ExistingWorkspaceReader:
    """Finite existing-only facade; no lifecycle or journal mutation methods."""
    _path = LocalWorkspaceStore._path
    _recorded_storage_profile = LocalWorkspaceStore._recorded_storage_profile
    _storage_profile = LocalWorkspaceStore._storage_profile

    @staticmethod
    def _file_identity(info):
        # Reading can change atime; it cannot change these admitted facts.
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def __init__(self, root, backend):
        from .original_baseline_exclusion import canonical_root, private_directory, private_file
        if os.geteuid() != 0:
            raise ProviderDenied('Root existing provider reader required.')
        self.root = canonical_root(root)
        if self.root != backend.root:
            raise ProviderDenied('Existing provider roots conflict.')
        self.backend = backend
        self._root_identity = private_directory(self.root)
        if self.root.lstat().st_mode & 0o077:
            raise ProviderDenied('Existing provider root must stay private.')
        self._lock_identity = private_file(self.root / 'provider.lock')
        self._key_identity = private_file(self.root / 'manifest.key')
        self.key = self._read_key()
        if len(self.key) != 32:
            raise ProviderDenied('Existing manifest key unavailable.')

    def _read_key(self):
        path = self.root / 'manifest.key'
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            before = os.fstat(fd)
            if (before.st_dev, before.st_ino) != self._key_identity:
                raise ProviderDenied('Existing manifest key changed.')
            value = os.read(fd, 33)
            if (self._file_identity(os.fstat(fd)) != self._file_identity(before)
                    or self._file_identity(path.lstat()) != self._file_identity(before)):
                raise ProviderDenied('Existing manifest key changed.')
            return value
        finally:
            os.close(fd)

    def _check(self):
        from .original_baseline_exclusion import private_directory, private_file
        if (os.geteuid() != 0 or private_directory(self.root) != self._root_identity
                or self.root.lstat().st_mode & 0o077
                or private_file(self.root / 'provider.lock') != self._lock_identity
                or private_file(self.root / 'manifest.key') != self._key_identity
                or self._read_key() != self.key):
            raise ProviderDenied('Existing provider identity changed.')
        self.backend.check()

    @contextmanager
    def locked(self, *, deadline=None, existing=True):
        if existing is not True:
            raise ProviderDenied('Existing-only provider lock required.')
        self._check()
        with LocalWorkspaceStore._locked_path(self, self.root / 'provider.lock', deadline=deadline, existing=True):
            self._check()
            yield
            self._check()

    def _load(self, owner):
        from .original_baseline_exclusion import private_file
        self._check()
        path = self._path(owner)
        identity = private_file(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            before = os.fstat(fd)
            if (before.st_dev, before.st_ino) != identity:
                raise ProviderDenied('Existing ownership journal changed.')
            result = LocalWorkspaceStore._load(self, owner)
            if (self._file_identity(os.fstat(fd)) != self._file_identity(before)
                    or self._file_identity(path.lstat()) != self._file_identity(before)):
                raise ProviderDenied('Existing ownership journal changed.')
            self._check()
            return result
        finally:
            os.close(fd)


# The consoles of failed starts that the host keeps for an operator, and the bytes of each.
FAILED_CONSOLES_KEPT = 5
FAILED_CONSOLE_BYTES = 256 * 1024


class JailerBackend:
    """Pinned diagnostic guest, owned ext4 disk, no NIC, cgroup process fencing."""

    KERNEL_SHA = "d0fa6b694b32c9d12c5b1575180c888d9c83ff8955d21fe74debb4fe4832db22"
    ROOT_SHA = "b7f9ecb1298bfc6897d7af13f0689be1d623dee9644f86a1df4332744b4dd281"
    FC_SHA = "99ad0f5cd0514a88aad0e9ae8cfdb3cc3b4ab9d190e1194602406c786b5de7a5"
    JAILER_SHA = "65ef226e96f0ceda55ba643f445801ef2cc0ea667ef67cad8ac4f406c9c8434f"
    FIRECRACKER_VERSION = "1.17.0"
    # The development host does not support Firecracker's T2 template.
    # Record the explicit absence of a named template in the storage profile.
    CPU_TEMPLATE = "none"
    ARCHITECTURE = "x86_64"
    image_revision = f"fc-1.17.0:{KERNEL_SHA}:{ROOT_SHA}"
    root_filename = "ubuntu-24.04.squashfs"
    BASE_SERIES = "ubuntu-24.04"

    def storage_profile(self, state):
        from .storage_profile import with_base_series
        return with_base_series({"schema": 1, "format": "immutable-root-v1",
                                 "lower_digest": self.ROOT_SHA, "architecture": self.ARCHITECTURE,
                                 "kernel_digest": self.KERNEL_SHA, "cpu_template": self.CPU_TEMPLATE,
                                 "owner": state["owner"], "disk_generation": state["disk_generation"]},
                                self.BASE_SERIES)

    def __init__(self, root, artifacts, *, disk_root=None,
                 require_disk_writeback_isolation=False):
        if os.geteuid() != 0:
            raise ProviderDenied("Jailer backend requires a trusted root host invocation.")
        self.root = Path(root).absolute()
        # Refuse a host root writable by another user, including any ancestor.
        for parent in (self.root, *self.root.parents):
            if parent.exists():
                st = parent.lstat()
                if parent.is_symlink() or st.st_uid != 0 or st.st_mode & 0o022:
                    raise ProviderDenied("Jailer storage requires a root-owned private ancestry.")
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if type(require_disk_writeback_isolation) is not bool:
            raise ProviderDenied("Invalid guest disk writeback profile.")
        self.disk_root = (Path(disk_root).absolute() if disk_root is not None
                          else self.root / "disks")
        self.disk_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        for parent in (self.disk_root, *self.disk_root.parents):
            if parent.exists():
                st = parent.lstat()
                if parent.is_symlink() or st.st_uid != 0 or st.st_mode & 0o022:
                    raise ProviderDenied("Guest disk storage requires root-owned private ancestry.")
        self.require_disk_writeback_isolation = require_disk_writeback_isolation
        self.disk_writeback_profile = self._check_disk_writeback()
        self.artifacts = Path(artifacts).absolute()
        self.fc = Path("/usr/local/lib/firecracker/v1.17.0/firecracker")
        self.jailer = self.fc.with_name("jailer")
        for path, expected in ((self.fc, self.FC_SHA), (self.jailer, self.JAILER_SHA)):
            self.verify(path, expected)
        self.processes = {}

    @staticmethod
    def verify(path, digest):
        with path.open("rb") as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        if actual != digest:
            raise ProviderDenied("Pinned artifact mismatch.")

    IMAGE_STAGE_LOCK_SECONDS = 60

    @contextmanager
    def _image_stage_locked(self, images, digest):
        # Keep the lock inode: unlinking it would split existing and new waiters.
        try:
            descriptor = os.open(images / f".{digest}.lock", os.O_WRONLY | os.O_CREAT |
                                 os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            raise ProviderDenied("Pinned image lock unavailable.") from exc
        with os.fdopen(descriptor, "ab") as lock:
            info = os.fstat(lock.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
                raise ProviderDenied("Pinned image lock unavailable.")
            deadline = time.monotonic() + self.IMAGE_STAGE_LOCK_SECONDS
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProviderDenied("Pinned image lock deadline expired.")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(min(.05, remaining))
            if time.monotonic() >= deadline:
                raise ProviderDenied("Pinned image lock deadline expired.")
            yield

    def staged_artifact(self, source_name, digest):
        """The verified, read-only copy of a pinned artifact under this provider
        root, made once (content-addressed by its digest) and shared by every
        jail through hard links. A partial copy is never adopted: it is
        verified and synced under a temporary name and renamed into place."""
        # One cache per host when the provider root shares its filesystem
        # (the production shape: an image is on a host once); otherwise per
        # provider root, since a hard link cannot cross filesystems.
        images = self.root / "images"
        host_cache = Path("/var/lib/agent-platform/images")
        try:
            if os.geteuid() == 0 and host_cache.parent.is_dir() and host_cache.parent.stat().st_dev == self.root.stat().st_dev:
                images = host_cache
        except OSError:
            pass
        staged = images / digest
        if staged.exists():
            return staged
        images.mkdir(mode=0o711, exist_ok=True)
        with self._image_stage_locked(images, digest):
            if staged.exists():
                return staged
            descriptor, name = tempfile.mkstemp(prefix=f".{digest}.", dir=images)
            os.close(descriptor)
            temporary = Path(name)
            try:
                shutil.copyfile(self.artifacts / source_name, temporary)
                self.verify(temporary, digest)
                temporary.chmod(0o444)
                with temporary.open("rb") as copied:
                    os.fsync(copied.fileno())
                os.rename(temporary, staged)
            finally:
                temporary.unlink(missing_ok=True)
        return staged

    def allocate_uid(self):
        # Private persistent allocations survive process and coordinator restart.
        # The choice is made under the host allocation lock and reserved while
        # this controller lives, so concurrent roots never pick the same uid
        # between the scan and the guest's first process.
        from workspaces.service_identities import IdentityReservations
        journal = set()
        for path in self.root.glob("*.json"):
            try:
                UUID(path.stem)
            except ValueError:
                continue
            journal.add(json.loads(path.read_text())["state"]["uid"])
        return IdentityReservations().reserve(
            range(100000, 200000), 1, tag=f"jailer:{self.root}", extra_used=journal)[0]

    def disk(self, state):
        root = getattr(self, "disk_root", self.root / "disks")
        return root / f"{state['owner']['workspace']}-{state['disk_generation']}.ext4"

    def _check_disk_writeback(self):
        if not getattr(self, "require_disk_writeback_isolation", False):
            return None
        from .disk_writeback import disk_writeback_profile
        return disk_writeback_profile(self.root, self.disk_root)

    def create_disk(self, state):
        self._check_disk_writeback()
        disk = self.disk(state)
        if disk.exists():
            return self.disk_identity(state)
        temporary = disk.with_suffix(".building")
        with temporary.open("wb") as out:
            out.truncate(64 * 1024 * 1024)
        subprocess.run(["/usr/sbin/mkfs.ext4", "-q", "-F", str(temporary)], check=True)
        os.chown(temporary, state["uid"], state["uid"])
        os.chmod(temporary, 0o600)
        with temporary.open("rb") as source:
            os.fsync(source.fileno())
        os.replace(temporary, disk)
        fd = os.open(disk.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return self.disk_identity(state)

    def disk_identity(self, state):
        profile = self._check_disk_writeback()
        disk = self.disk(state)
        if not disk.is_file() or disk.is_symlink():
            raise ProviderDenied("Owned disk unavailable.")
        st = disk.stat()
        if st.st_uid != state["uid"] or st.st_size != 64 * 1024 * 1024 or st.st_mode & 0o077:
            raise ProviderDenied("Owned disk unavailable.")
        if profile is not None and f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}" != profile["disk_device"]:
            raise ProviderDenied("Guest disk writeback isolation unavailable.")
        return {"device": st.st_dev, "inode": st.st_ino, "bytes": st.st_size}

    def jail_id(self, state):
        return f"{state['owner']['workspace']}-{state['generation']}"

    def jail(self, state):
        return self.root / "jails" / "firecracker" / self.jail_id(state) / "root"

    def retired_jail_marker(self, state):
        return self.root / "retired-jails" / f"{state['owner']['workspace']}.json"

    def retired_jail_generation(self, state):
        marker = self.retired_jail_marker(state)
        if marker.parent.is_symlink():
            raise ProviderDenied("Retired jail marker unavailable.")
        if not marker.exists() and not marker.is_symlink():
            return 0
        if marker.is_symlink() or not marker.is_file():
            raise ProviderDenied("Retired jail marker unavailable.")
        try:
            generation = json.loads(marker.read_text())["generation"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProviderDenied("Retired jail marker unavailable.") from exc
        if type(generation) is not int or generation < 1:
            raise ProviderDenied("Retired jail marker unavailable.")
        return generation

    def jail_resources_absent(self, state):
        return not self.cgroup(state).exists()

    def retire_jail(self, state):
        """Reclaim a journal-confirmed retired generation after host teardown."""
        if not self.jail_resources_absent(state):
            raise ProviderDenied("Jail resources remain attached.")
        jail = self.jail(state).parent
        if jail.is_symlink():
            raise ProviderDenied("Jail directory unavailable.")
        marker = self.retired_jail_marker(state)
        previous = self.retired_jail_generation(state)
        if previous < state["generation"]:
            marker.parent.mkdir(mode=0o700, exist_ok=True)
            durable_json(marker, {"generation": state["generation"]})
        if jail.exists():
            if any(os.path.ismount(path) or any(os.path.ismount(Path(path) / name) for name in dirs)
                   for path, dirs, _files in os.walk(jail)):
                raise ProviderDenied("Mounted jail directory cannot be retired.")
            shutil.rmtree(jail)

    def cgroup(self, state):
        return Path("/sys/fs/cgroup/agent-platform-m1") / self.jail_id(state)

    def running(self, state):
        group = self.cgroup(state)
        return group.exists() and "populated 1" in (group / "cgroup.events").read_text()

    def oom_kills(self, state):
        """ADR 0287 rule 4: the processes of the computer that the kernel killed for memory, from
        its cgroup's ``oom_kill`` count, or None when the cgroup is gone or unreadable."""
        try:
            events = dict(line.split() for line in (self.cgroup(state) / "memory.events").read_text().splitlines())
            return int(events.get("oom_kill", 0))
        except (OSError, ValueError):
            return None

    def host_cgroup_profile(self):
        from .firecracker_host import cgroup_launch_profile
        return cgroup_launch_profile()

    def start(self, state):
        started = time.monotonic()
        with self.image_guard(state):
            return self._start(state, guard_seconds=time.monotonic() - started)

    def image_guard(self, state):
        """The guard of the boot images of one start; a launcher may give a backend its own."""
        return nullcontext()

    def link_artifact(self, staged, target):
        """Link one pinned boot artifact into a jail; a launcher may give a backend its own verified link."""
        os.link(staged, target)
        if os.stat(target).st_ino != os.stat(staged).st_ino:
            raise ProviderDenied("Pinned artifact mismatch.")

    def _start(self, state, *, guard_seconds=0.0):
        # One closed line with the seconds of each VM start step.
        steps, started = {"image_guard": round(guard_seconds, 3)}, time.monotonic()

        def step(name):
            steps[name] = round(time.monotonic() - started - sum(steps.values()) + guard_seconds, 3)

        jail = self.jail(state)
        if (jail.exists() or jail.is_symlink() or self.cgroup(state).exists()
                or self.retired_jail_generation(state) >= state["generation"]):
            raise ProviderDenied("Generation already has host resources; recover first.")
        # Preserve the generation-reuse refusal without requiring host readiness.
        # Measure controllers before staging a jail or attaching a guest disk.
        self.host_cgroup_profile()
        step("cgroup_profile")
        jail.mkdir(parents=True, mode=0o700)
        selector = getattr(self, "boot_artifacts", None)
        artifacts = selector(state) if callable(selector) else None
        if artifacts is None:
            artifacts = [(name, self.staged_artifact(source, sha)) for name, source, sha in (
                ("vmlinux", "vmlinux-6.18.44", self.KERNEL_SHA),
                ("rootfs", self.root_filename, self.ROOT_SHA))]
        for name, staged in artifacts:
            # A pinned, read-only image is staged once per provider root and
            # hard-linked into every jail. Copying the 600 MB root image per
            # boot filled the filesystem journal and stalled every other
            # service's fsync for seconds (the publisher stalls of issues 10
            # and 11); a link writes nothing.
            self.link_artifact(staged, jail / name)
        step("artifacts")
        if not same_disk(self.disk_identity(state), state["disk_identity"]):
            raise ProviderDenied("Owned disk unavailable.")
        self.attach_disk(state, jail / "data.ext4")
        step("attach_disk")
        config = {
            "boot-source": {"kernel_image_path": "/vmlinux", "boot_args":
                "console=ttyS0 reboot=k panic=1 pci=off root=/dev/vda ro rootfstype=squashfs"},
            "drives": deepcopy(list(LAUNCH_DRIVES)),
            "machine-config": {"vcpu_count": 1, "mem_size_mib": 256, "smt": False},
        }
        self.configure(state, config)
        durable_json(jail / "config.json", config)
        (jail / "config.json").chmod(0o444)
        parent_group = self.cgroup(state).parent
        parent_group.mkdir(exist_ok=True)
        (parent_group / "cgroup.subtree_control").write_text("+cpu +memory +pids")
        group = self.cgroup(state)
        group.mkdir()
        limits = getattr(self, "resource_limits_for", None)
        for name, value in (limits(state) if callable(limits) else self.resource_limits()).items():
            (group / name).write_text(value)
        # ADR 0287 rule 4: an out-of-memory kill takes the whole computer, never part of it.
        (group / "memory.oom.group").write_text("1")
        parent_pid = os.getpid()

        def enter_generation():
            # This harness is single-threaded. A child cannot survive a parent
            # crash before it has joined the durably named fencing cgroup.
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
                os._exit(126)
            if os.getppid() != parent_pid:
                os._exit(126)
            # ADR 0287 rule 4: the kernel kills a computer before any host service, whose score
            # stays 0. The jailer and Firecracker inherit the score; raising one's own needs no privilege.
            with open("/proc/self/oom_score_adj", "w") as score:
                score.write(str(COMPUTER_OOM_SCORE_ADJ))
            (group / "cgroup.procs").write_text(str(os.getpid()))

        log = (jail.parent / "console.log").open("wb")
        try:
            process = subprocess.Popen([
                *self.launch_prefix(state), str(self.jailer),
                "--id", self.jail_id(state), "--exec-file", str(self.fc),
                "--uid", str(state["uid"]), "--gid", str(state["uid"]),
                "--chroot-base-dir", str(self.root / "jails"),
                "--cgroup-version", "2", "--parent-cgroup", f"agent-platform-m1/{self.jail_id(state)}",
                "--resource-limit", "no-file=256", "--resource-limit",
                f"fsize={self.file_size_limit()}",
                *self.jailer_arguments(state),
                "--", *(self.api_arguments(state)), "--config-file", "/config.json",
            ], stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, preexec_fn=enter_generation)
        finally:
            log.close()
        self.processes[self.jail_id(state)] = process
        step("launch")
        self.wait_console(state, GUEST_LOGIN_MARKERS, timeout=GUEST_LOGIN_SECONDS,
                          ceiling=GUEST_LOGIN_CEILING_SECONDS)
        step("guest_login")
        logging.getLogger(__name__).warning("VM start steps: generation=%s %s", state.get("generation"),
                                            json.dumps(steps, separators=(",", ":")))

    def api_arguments(self, state):
        # A launch has no API socket.
        return ["--no-api"]

    def configure(self, state, config):
        pass

    def launch_prefix(self, state):
        return ["/usr/bin/unshare", "--net"]

    def jailer_arguments(self, state):
        return []

    def resource_limits(self):
        return {"memory.max": "536870912", "memory.swap.max": "0",
                "pids.max": "64", "cpu.max": "100000 100000"}

    def file_size_limit(self):
        return 134217728

    def wait_console(self, state, marker, timeout=20, ceiling=None):
        """Wait for `marker` (or any of a tuple of markers) in the guest console. Without `ceiling` the wait ends after `timeout`
        seconds. With `ceiling`, a console that keeps growing renews the wait, so it ends
        `timeout` seconds after the last new output, and never later than `ceiling` seconds."""
        markers = (marker,) if isinstance(marker, str) else tuple(marker)
        start = time.monotonic()
        deadline = start + timeout
        console = self.jail(state).parent / "console.log"
        seen, size = -1, 0
        while time.monotonic() < deadline:
            found, size = console_scan(console, markers, size)
            if found:
                return
            if ceiling is not None and size != seen:
                seen = size
                deadline = min(start + max(ceiling, timeout), max(deadline, time.monotonic() + timeout))
            process = self.processes.get(self.jail_id(state))
            if process is not None and process.poll() is not None:
                self.keep_console(state, console)
                from .denials import diagnostic
                denied = ProviderDenied("Diagnostic guest exited; inspect its host console log.")
                denied.diagnostic = diagnostic('computer-not-started')
                raise denied
            time.sleep(0.1)
        self.keep_console(state, console)
        from .denials import diagnostic
        denied = ProviderDenied("Diagnostic guest readiness timed out.")
        denied.diagnostic = diagnostic('computer-start-timeout')
        raise denied

    def keep_console(self, state, console):
        """A failed start's console, kept for an operator after its jail is removed: root-only
        files under the provider root, the newest few, at most the last 256 KiB each. The guest's
        output is never written to the journal; the journal names only the kept file."""
        try:
            kept = self.root / "failed-consoles"
            kept.mkdir(mode=0o700, exist_ok=True)
            target = kept / f"{self.jail_id(state)}-{time.time_ns()}.log"
            with console.open("rb") as source:
                source.seek(max(0, console.stat().st_size - FAILED_CONSOLE_BYTES))
                data = source.read(FAILED_CONSOLE_BYTES)
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
            for old in sorted(kept.glob("*.log"), key=lambda path: path.stat().st_mtime)[:-FAILED_CONSOLES_KEPT]:
                old.unlink(missing_ok=True)
            logging.getLogger(__name__).warning("Guest console of a failed start kept: %s", target)
        except (OSError, AttributeError):
            pass  # Keeping the console is a diagnostic; the start's own refusal stands.

    def attach_disk(self, state, target):
        os.link(self.disk(state), target)

    def fence(self, state):
        # Provider lock excludes concurrent launch. Every generation has one cgroup,
        # so no saved PID is needed and PID reuse cannot kill an unrelated process.
        group = self.cgroup(state)
        process = self.processes.get(self.jail_id(state))
        if group.exists():
            (group / "cgroup.kill").write_text("1")
            deadline = time.monotonic() + 5
            while self.running(state):
                if time.monotonic() >= deadline:
                    raise ProviderDenied("Fencing not confirmed.")
                time.sleep(0.05)
            group.rmdir()
        if process is not None:
            # Also catch a failed jailer which never reached cgroup assignment.
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdin.close()
            # A reaped jailer is forgotten; the map no longer grows for the
            # host's life. A failed wait keeps it for the next fence.
            self.processes.pop(self.jail_id(state), None)
        # docs/editions.md: an extension may clean up its own files of a fenced generation (``computer.fenced``).
        _tree_contribution('computer.fenced', backend=self, state=state)
