"""Closed lifecycle contract and durable generation supervisor for generation-scoped hostname egress.

The runtime adapter owns operating-system and gateway setup outside this module.
This module validates host-selected modes and exact generation receipts.
The supervisor is an application guard around generation lifecycle ordering for the ADR 0026 egress processes.
The injected packet adapter represents the operating-system enforcement boundary.
"""

from copy import deepcopy
import fcntl
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import stat
import time
from typing import Protocol
from uuid import UUID

from .errors import ProviderDenied
from .hostname_policy import MODES
from .identifiers import validators


_canonical = validators(ProviderDenied, "Invalid hostname egress generation context.").canonical


def launch_mode(value):
    """Validate one host-owned product mode without accepting aliases."""
    if type(value) is not str or value not in MODES:
        raise ProviderDenied("Invalid hostname egress launch mode.")
    return value


def generation_context(state, mode):
    """Build the identity-bearing context from trusted workspace state."""
    mode = launch_mode(mode)
    try:
        owner = {key: str(UUID(state["owner"][key]))
                 for key in ("tenant", "subject", "workspace")}
        generation = state["generation"]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ProviderDenied("Invalid hostname egress generation context.") from exc
    if type(generation) is not int or generation < 1:
        raise ProviderDenied("Invalid hostname egress generation context.")
    body = {"schema": 1, "owner": owner, "generation": generation, "mode": mode}
    return {**body, "context_digest": sha256(_canonical(body)).hexdigest()}


def checked_context(value, message):
    """Return `value` when it is exactly the context its own owner, generation
    and mode derive; any other value raises ProviderDenied(message)."""
    try:
        expected = generation_context(
            {"owner": value["owner"], "generation": value["generation"]},
            value["mode"],
        )
    except (KeyError, TypeError, ProviderDenied) as exc:
        raise ProviderDenied(message) from exc
    if value != expected:
        raise ProviderDenied(message)
    return expected


def receipt(context, state):
    if state not in {"ready", "fenced", "absent"}:
        raise ProviderDenied("Invalid hostname egress lifecycle state.")
    return {"schema": 1, "context_digest": context["context_digest"], "state": state}


class HostnameEgressLifecycle:
    """Require exact adapter evidence before reporting readiness or fencing."""

    def __init__(self, adapter, *, mode="none"):
        if (not callable(getattr(adapter, "start", None))
                or not callable(getattr(adapter, "fence", None))
                or not callable(getattr(adapter, "absent", None))):
            raise ProviderDenied("Hostname egress runtime adapter unavailable.")
        self.adapter = adapter
        self.mode = launch_mode(mode)

    @staticmethod
    def _require(value, expected):
        if type(value) is not dict or value != expected:
            raise ProviderDenied("Hostname egress lifecycle receipt conflicts.")

    def start(self, state):
        context = generation_context(state, self.mode)
        self._require(self.adapter.start(deepcopy(context)), receipt(context, "ready"))
        return receipt(context, "ready")

    def fence(self, state):
        context = generation_context(state, self.mode)
        errors = []
        try:
            self._require(self.adapter.fence(deepcopy(context)), receipt(context, "fenced"))
        except Exception as exc:
            errors.append(exc)
        try:
            self._require(self.adapter.absent(deepcopy(context)), receipt(context, "absent"))
        except Exception as exc:
            errors.append(exc)
        if errors:
            raise ProviderDenied("Hostname egress generation cleanup is unconfirmed.") from errors[0]
        return receipt(context, "absent")


def component_receipt(context, state):
    return {
        "schema": 1,
        "context_digest": context["context_digest"],
        "state": state,
    }


def _require(value, context, state):
    if type(value) is not dict or value != component_receipt(context, state):
        raise ProviderDenied("Hostname egress component receipt conflicts.")


def _private_root(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ProviderDenied("Private hostname egress supervisor root required.")


def _private_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise ProviderDenied("Private hostname egress supervisor file required.")


class GenerationPreparer(Protocol):
    def __call__(self, context: dict) -> None:
        """Prepare one exact audited namespace or refuse before services start."""
        ...


class HostnameEgressSupervisor:
    """Start services behind denial and withdraw packets before service cleanup."""

    def __init__(self, root, *, packets, services, records_parent=None,
                 prepare_generation: GenerationPreparer | None = None):
        self._adapters(root, packets, services)
        if records_parent is None:
            raise ProviderDenied('Selected current hostname capability required.')
        self._hostname_parent = records_parent
        self._preparer(prepare_generation)

    def _adapters(self, root, packets, services):
        for adapter, methods in (
                (packets, ("deny", "withdraw", "absent")),
                (services, ("start", "ready", "stop", "absent"))):
            if any(not callable(getattr(adapter, method, None)) for method in methods):
                raise ProviderDenied("Hostname egress supervisor dependency unavailable.")
        self.root = Path(root)
        _private_root(self.root)
        self.packets = packets
        self.services = services

    def _preparer(self, prepare_generation):
        if prepare_generation is not None and not callable(prepare_generation):
            raise ProviderDenied('Selected trusted hostname generation preparer required.')
        self._prepare_generation = prepare_generation

    def _journal(self, context, *, serving):
        """The supervisor journal of one generation; a subclass can keep it elsewhere."""
        from .hostname_state import SupervisorJournal
        return SupervisorJournal(self._hostname_parent, context, serving=serving)

    def _lock_path(self, context):
        return self.root / f'{context["owner"]["workspace"]}-g{context["generation"]}.lock'

    def _open(self, context, *, create, serving=False):
        context = checked_context(context, 'Invalid selected hostname supervisor context.')
        lock_path = self._lock_path(context)
        lock = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
        try:
            _private_file(lock_path)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            database = self._journal(context, serving=serving)
            return lock, database, database.state
        except BaseException:
            self._release(lock)
            raise

    @staticmethod
    def _state(database, state):
        database.set_state(state)

    @staticmethod
    def _call(adapter, method, context, state):
        value = getattr(adapter, method)(deepcopy(context))
        _require(value, context, state)

    @staticmethod
    def _close(lock, database):
        try:
            database.close()
        finally:
            HostnameEgressSupervisor._release(lock)

    @staticmethod
    def _release(lock):
        # A child that another thread starts at this moment holds a copy of the descriptor until its exec, and a
        # close alone leaves the lock with that copy: the next open was refused (load test, 2026-12-31).
        try:
            fcntl.flock(lock, fcntl.LOCK_UN)
        finally:
            os.close(lock)

    def start(self, context):
        # One closed line with the seconds of each egress start step.
        steps, started = {}, time.monotonic()

        def step(name):
            steps[name] = round(time.monotonic() - started - sum(steps.values()), 3)

        self.prepare_generation(context)
        step("prepare")
        lock, database, state = self._open(context, create=True, serving=True)
        step("open")
        try:
            if state == "ready":
                self._call(self.packets, "deny", context, "packets-denied")
                self._call(self.services, "ready", context, "services-ready")
                return receipt(context, "ready")
            if state not in {"new", "absent"}:
                raise ProviderDenied("Hostname egress supervisor requires recovery.")
            self._state(database, "starting")
            try:
                self._call(self.packets, "deny", context, "packets-denied")
                step("deny")
                self._call(self.services, "start", context, "services-started")
                step("services_start")
                self._call(self.services, "ready", context, "services-ready")
                step("services_ready")
                self._call(self.packets, "deny", context, "packets-denied")
            except Exception as exc:
                self._state(database, "recovering")
                self._cleanup(context)
                raise ProviderDenied(
                    "Hostname egress startup failed and requires confirmed cleanup."
                ) from exc
            self._state(database, "ready")
            self._purge_retired(context)
            step("finish")
            logging.getLogger(__name__).warning("Egress start steps: %s", json.dumps(steps, separators=(",", ":")))
            return receipt(context, "ready")
        finally:
            self._close(lock, database)

    def _purge_retired(self, context):
        """ADR 0229: a ready generation removes the egress detail of older absent generations.

        The purge is bookkeeping cleanup, not a lifecycle step: any failure
        leaves the rows for the next ready generation and never fails a start
        whose services are already ready. The log names the failure, because
        a purge that fails at each start delays each start.
        """
        try:
            for retired in self._hostname_parent.retired_generations(context):
                self._hostname_parent.purge_retired_generation(retired)
        except Exception as exc:
            logging.getLogger(__name__).warning("Retired egress detail not purged: reason=%s", type(exc).__name__)

    def _cleanup(self, context):
        errors = []
        for adapter, method, state in (
                (self.packets, "withdraw", "packets-withdrawn"),
                (self.packets, "absent", "packets-absent"),
                (self.services, "stop", "services-stopped"),
                (self.services, "absent", "services-absent")):
            try:
                self._call(adapter, method, context, state)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise ProviderDenied("Hostname egress cleanup is unconfirmed.") from errors[0]

    def recorded_mode(self, workspace, generation):
        """The egress mode this host journaled for one generation, or None.

        Under per-company modes (ADR 0026 amendment, 2026-10-13) a generation
        may run in a mode other than the launch mode; a fence after its world
        row was pruned must use the journaled mode, or the context conflicts
        and the slot is never released (iteration 846)."""
        from .hostname_state import recorded_mode
        return recorded_mode(self._hostname_parent, workspace, generation)

    def prepare_generation(self,context):
        if self._prepare_generation is not None:self._prepare_generation(deepcopy(context))
        else:self._enroll(context)

    def _enroll(self, context):
        self._hostname_parent.current_enrollment(context)

    def _unenrolled(self,context,*,cleanup):
        """Physical cleanup after a committed retirement floor, without new authority."""
        parent=self._hostname_parent
        if not parent.retired_unenrolled_generation(context):return False
        lock_path=self._lock_path(context)
        descriptor=os.open(lock_path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        try:
            _private_file(lock_path)
            fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if not parent.retired_unenrolled_generation(context):
                raise ProviderDenied('Unenrolled hostname cleanup changed.')
            if cleanup:self._cleanup(context)
            else:
                self._call(self.packets,'absent',context,'packets-absent')
                self._call(self.services,'absent',context,'services-absent')
            if not parent.retired_unenrolled_generation(context):
                raise ProviderDenied('Unenrolled hostname cleanup changed.')
            return True
        finally:self._release(descriptor)

    def fence(self, context):
        # A prepared guardian can retire before egress ever starts.  Retain a
        # journal, but still require packet withdrawal and service absence.
        if self._unenrolled(context,cleanup=True):return receipt(context,'fenced')
        lock, database, _state = self._open(context, create=True)
        try:
            self._state(database, "recovering")
            self._cleanup(context)
            self._state(database, "absent")
            return receipt(context, "fenced")
        finally:
            self._close(lock, database)

    def absent(self, context):
        if self._unenrolled(context,cleanup=False):return receipt(context,'absent')
        lock, database, state = self._open(context, create=False)
        try:
            errors = []
            for adapter, method, expected in (
                    (self.packets, "absent", "packets-absent"),
                    (self.services, "absent", "services-absent")):
                try:
                    self._call(adapter, method, context, expected)
                except Exception as exc:
                    errors.append(exc)
            if errors or state != "absent":
                cause = errors[0] if errors else ProviderDenied(
                    "Hostname egress supervisor has not fenced the generation.")
                raise ProviderDenied("Hostname egress absence is unconfirmed.") from cause
            return receipt(context, "absent")
        finally:
            self._close(lock, database)
