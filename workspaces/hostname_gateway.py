"""Durable hostname gateway coordination, connection authority and attempt audit for proposed ADR 0026.

The coordinator and a conforming trusted dialer form a network-reachability broker boundary.
The coordinator alone is an application guard and is not an operating-system packet boundary.
The connection store holds generation-bound connection authority metadata.
It installs no packet or conntrack authority.
Terminal connection records remain allocated and consume bounded capacity without compaction.
The gateway audit store holds bounded evidence reservations for gateway attempts.
It authorizes no connection, dial, route, or packet path.
`CachedHostnameAuthority` is the ADR 0177 host-only cached route revalidation contract.
This module opens no socket and retains no request body, credential, or TLS material.
"""

from __future__ import annotations

from copy import deepcopy
import ipaddress
import json
from pathlib import Path
import threading
from typing import Protocol

from .hostname_mapping import HostnameMappingDenied, HostnameMappingError
from .hostname_policy import SCHEMA, HostnamePolicyError, normalize_hostname
from .hostname_state import (
    HostnameOperation as Op,
    execute as _hostname_execute,
    begin as _hostname_begin,
    selected_store as _hostname_selected_store,
)
from .identifiers import validators


class CachedHostnameAuthority(Protocol):
    def revalidate(self, synthetic_destination: str, *, protocol: str = "https",
                   port: int = 443) -> tuple[dict, dict]:
        """Return the original route's current policy and binding.

        Identity comes from the generation service, never from the caller.
        An expired mapping needs fresh trusted resolution and DNS audit capacity.
        Raise ProviderDenied on uncertainty; this call never dials an upstream.
        """
        ...


OUTCOMES = frozenset({"denied", "closed", "failed", "uncertain", "fenced", "expired"})
MAX_AUDIT_BYTES = 16 * 1024
MAX_AUDIT_CAPACITY = 1_000_000


class HostnameGatewayAuditError(ValueError):
    """Gateway audit input or durable evidence is invalid or unavailable."""


class HostnameGatewayAuditDenied(HostnameGatewayAuditError):
    """No exact gateway audit reservation is available."""


_audit_canonical, _audit_digest, _audit_uuid, _audit_integer, _audit_owner, _audit_hex = validators(
    HostnameGatewayAuditError, "Invalid gateway audit encoding.", maximum=MAX_AUDIT_BYTES,
    oversized="Gateway audit evidence exceeds its size limit.", owner="Invalid gateway audit owner.")


def _receipt_digest(receipt):
    if receipt is None:
        return None
    _audit_uuid(receipt, "gateway dial receipt")
    return _audit_digest({"receipt": receipt})


class HostnameGatewayAuditStore:
    """Reserve worst-case gateway evidence before connection authority is opened."""

    def __init__(self, path, *, initialize=False, capacity=4096, records=None):
        if type(capacity) is not int or not 1 <= capacity <= MAX_AUDIT_CAPACITY:
            raise HostnameGatewayAuditError("Invalid gateway audit capacity.")
        self.path = Path(path)
        self.capacity = capacity
        self.lock = threading.RLock()
        if records is None:
            raise HostnameGatewayAuditError('Selected current hostname capability required.')
        if initialize:
            raise HostnameGatewayAuditError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'gateway-audit', (capacity,), error=HostnameGatewayAuditError)

    def close(self):
        self.db.close()

    @staticmethod
    def _denied():
        return HostnameGatewayAuditDenied("Gateway audit reservation unavailable.")

    @staticmethod
    def _reservation(*, attempt_id, connection_id, owner, generation, window,
                     synthetic_destination, protocol, port, now):
        body = {
            "schema": SCHEMA,
            "attempt_id": _audit_uuid(attempt_id, "gateway attempt identifier"),
            "connection_id": _audit_uuid(connection_id, "connection identifier"),
            "owner": _audit_owner(owner),
            "generation": _audit_integer(generation, "workspace generation", minimum=1),
            "window": _audit_uuid(window, "access window"),
            "synthetic_destination_digest": _audit_digest(
                {"synthetic_destination": synthetic_destination}),
            "protocol": protocol,
            "port": _audit_integer(port, "gateway port", minimum=1, maximum=65535),
            "reserved_at": _audit_integer(now, "gateway audit reservation time"),
        }
        if not isinstance(protocol, str) or protocol not in {"http", "https"}:
            raise HostnameGatewayAuditError("Invalid gateway audit protocol.")
        return body

    @staticmethod
    def _binding(attempt):
        try:
            body = {
                "schema": SCHEMA,
                "attempt_id": attempt["attempt_id"],
                "connection_id": attempt["connection_id"],
                "owner": deepcopy(attempt["owner"]),
                "generation": attempt["generation"],
                "window": attempt["window"],
                "policy_digest": attempt["policy_digest"],
                "binding_digest": attempt["binding_digest"],
                "connection_digest": attempt["connection_digest"],
                "mapping_digest": attempt["mapping_digest"],
                "request_digest": attempt["request_digest"],
                "upstream_digest": _audit_digest(
                    {"upstream_address": attempt["upstream_address"]}),
                "protocol": attempt["protocol"],
                "port": attempt["port"],
                "expires_at": attempt["expires_at"],
                "expiry_digest": _audit_digest({"expires_at": attempt["expires_at"]}),
            }
        except (KeyError, TypeError) as exc:
            raise HostnameGatewayAuditError("Incomplete gateway audit binding.") from exc
        _audit_uuid(body["attempt_id"], "gateway attempt identifier")
        _audit_uuid(body["connection_id"], "connection identifier")
        _audit_owner(body["owner"])
        _audit_integer(body["generation"], "workspace generation", minimum=1)
        _audit_uuid(body["window"], "access window")
        for field in (
                "policy_digest", "binding_digest", "connection_digest", "mapping_digest",
                "request_digest", "upstream_digest", "expiry_digest"):
            _audit_hex(body[field], field)
        if not isinstance(body["protocol"], str) or body["protocol"] not in {"http", "https"}:
            raise HostnameGatewayAuditError("Invalid gateway audit protocol.")
        _audit_integer(body["port"], "gateway port", minimum=1, maximum=65535)
        _audit_integer(body["expires_at"], "gateway expiry")
        return body

    @staticmethod
    def _public(row):
        reservation = json.loads(row[6])
        binding = json.loads(row[7]) if row[7] is not None else None
        terminal = json.loads(row[8]) if row[8] is not None else None
        if (reservation["attempt_id"] != row[0]
                or reservation["connection_id"] != row[1]
                or reservation["owner"]["workspace"] != row[2]
                or _audit_digest(reservation) != row[3]):
            raise HostnameGatewayAuditError("Gateway audit reservation digest mismatch.")
        if binding is None:
            if row[4] is not None:
                raise HostnameGatewayAuditError("Gateway audit binding is incomplete.")
        elif _audit_digest(binding) != row[4]:
            raise HostnameGatewayAuditError("Gateway audit binding digest mismatch.")
        if terminal is None:
            if row[9] is not None:
                raise HostnameGatewayAuditError("Gateway audit terminal evidence is incomplete.")
        elif _audit_digest(terminal) != row[9]:
            raise HostnameGatewayAuditError("Gateway audit terminal digest mismatch.")
        if ((row[5] == "reserved" and (binding is not None or terminal is not None))
                or (row[5] == "bound" and (binding is None or terminal is not None))
                or (row[5] == "terminal" and terminal is None)
                or row[5] not in {"reserved", "bound", "terminal"}):
            raise HostnameGatewayAuditError("Gateway audit evidence state mismatch.")
        return {
            "attempt_id": row[0],
            "connection_id": row[1],
            "reservation_digest": row[3],
            "binding_digest": row[4],
            "state": row[5],
            "reserved_at": reservation["reserved_at"],
            "binding": binding,
            "terminal": terminal,
        }

    def _row(self, attempt_id):
        return _hostname_execute(self.db, Op.GATEWAY_AUDIT_GET_EVENTS_ATTEMPT_ID_CONNECTION_ID_WORKSPACE_RESERVATION_DIGES, (attempt_id,)).fetchone()

    def reserve(self, **values):
        supplied_now = values["now"]
        reservation = self._reservation(**values)
        immutable = {key: value for key, value in reservation.items() if key != "reserved_at"}
        encoded = _audit_canonical(reservation).decode("ascii")
        digest = _audit_digest(reservation)
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = _hostname_execute(self.db, Op.GATEWAY_AUDIT_RESERVE_EVENTS_ATTEMPT_ID_CONNECTION_ID_RESERVATION_RESERVATION_DIG, (reservation['attempt_id'], reservation['connection_id'])).fetchone()
                if row is not None:
                    prior = json.loads(row[2])
                    prior_immutable = {key: value for key, value in prior.items()
                                       if key != "reserved_at"}
                    if (row[:2] != (reservation["attempt_id"], reservation["connection_id"])
                            or prior_immutable != immutable
                            or row[3] != _audit_digest(prior)):
                        raise HostnameGatewayAuditError(
                            "Conflicting gateway audit reservation.")
                    return self._public(self._row(reservation["attempt_id"]))
                if _hostname_execute(self.db, Op.GATEWAY_AUDIT_RESERVE_EVENTS_COUNT, ()).fetchone()[0] >= self.capacity:
                    raise HostnameGatewayAuditDenied("Gateway audit capacity unavailable.")
                _hostname_execute(self.db, Op.GATEWAY_AUDIT_RESERVE_EVENTS_INSERT, (reservation['attempt_id'], reservation['connection_id'], reservation['owner']['workspace'], encoded, digest))
                result = self._public(self._row(reservation["attempt_id"]))
                if result["reserved_at"] != supplied_now:
                    raise HostnameGatewayAuditError("Gateway audit reservation time changed.")
                return result
        except HostnameGatewayAuditError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameGatewayAuditError("Gateway audit reservation failed.") from exc

    def bind(self, attempt):
        binding = self._binding(attempt)
        encoded = _audit_canonical(binding).decode("ascii")
        digest = _audit_digest(binding)
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = self._row(binding["attempt_id"])
                if row is None or row[1] != binding["connection_id"]:
                    raise self._denied()
                reservation = json.loads(row[6])
                if (reservation["owner"] != binding["owner"]
                        or reservation["generation"] != binding["generation"]
                        or reservation["window"] != binding["window"]
                        or reservation["synthetic_destination_digest"] != _audit_digest(
                            {"synthetic_destination": attempt["synthetic_destination"]})
                        or reservation["protocol"] != binding["protocol"]
                        or reservation["port"] != binding["port"]
                        or reservation["reserved_at"] != attempt["created_at"]):
                    raise self._denied()
                if row[5] == "terminal":
                    raise self._denied()
                if row[5] == "bound":
                    if row[4] != digest or row[7] != encoded:
                        raise HostnameGatewayAuditError("Conflicting gateway audit binding.")
                    return self._public(row)
                _hostname_execute(self.db, Op.GATEWAY_AUDIT_BIND_EVENTS_BINDING_BINDING_DIGEST_STATE_BOUND, (encoded, digest, binding['attempt_id']))
                return self._public(self._row(binding["attempt_id"]))
        except HostnameGatewayAuditError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameGatewayAuditError("Gateway audit binding failed.") from exc

    def require_bound(self, attempt):
        expected = self._binding(attempt)
        try:
            with self.lock:
                row = self._row(expected["attempt_id"])
                if (row is None or row[5] != "bound" or row[1] != expected["connection_id"]
                        or row[4] != _audit_digest(expected)
                        or row[7] != _audit_canonical(expected).decode("ascii")):
                    raise self._denied()
                return self._public(row)
        except HostnameGatewayAuditError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameGatewayAuditError("Invalid gateway audit evidence.") from exc

    def finish(self, attempt_id, connection_id, *, owner, generation, window,
               outcome, observed_at, receipt=None):
        attempt_id = _audit_uuid(attempt_id, "gateway attempt identifier")
        connection_id = _audit_uuid(connection_id, "connection identifier")
        owner = _audit_owner(owner)
        generation = _audit_integer(generation, "workspace generation", minimum=1)
        window = _audit_uuid(window, "access window")
        if outcome not in OUTCOMES:
            raise HostnameGatewayAuditError("Invalid gateway audit outcome.")
        observed_at = _audit_integer(observed_at, "gateway audit observation time")
        terminal = {
            "schema": SCHEMA,
            "outcome": outcome,
            "observed_at": observed_at,
            "dial_receipt_digest": _receipt_digest(receipt),
        }
        encoded = _audit_canonical(terminal).decode("ascii")
        digest = _audit_digest(terminal)
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = self._row(attempt_id)
                if row is None or row[1] != connection_id:
                    raise self._denied()
                reservation = json.loads(row[6])
                if (reservation["owner"] != owner or reservation["generation"] != generation
                        or reservation["window"] != window
                        or observed_at < reservation["reserved_at"]):
                    raise self._denied()
                if outcome != "denied" and row[5] not in {"bound", "terminal"}:
                    raise self._denied()
                if row[5] == "terminal":
                    if row[8] != encoded:
                        raise HostnameGatewayAuditError(
                            "Conflicting gateway audit terminal outcome.")
                    return self._public(row)
                _hostname_execute(self.db, Op.GATEWAY_AUDIT_FINISH_EVENTS_STATE_TERMINAL_TERMINAL_TERMINAL_DIGEST, (encoded, digest, attempt_id))
                return self._public(self._row(attempt_id))
        except HostnameGatewayAuditError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameGatewayAuditError("Gateway audit finish failed.") from exc

    def inspect(self, attempt_id):
        attempt_id = _audit_uuid(attempt_id, "gateway attempt identifier")
        with self.lock:
            row = self._row(attempt_id)
            if row is None:
                raise self._denied()
            return self._public(row)


CONNECTION_FIELDS = frozenset({
    "schema",
    "connection_id",
    "owner",
    "generation",
    "window",
    "policy_digest",
    "binding_digest",
    "mapping_digest",
    "answer_digest",
    "hostname",
    "protocol",
    "port",
    "synthetic_destination",
    "upstream_addresses",
    "opened_at",
    "expires_at",
    "state",
    "terminal_outcome",
    "terminal_at",
})
TERMINAL_OUTCOMES = frozenset({"closed", "failed", "uncertain", "expired", "fenced"})
MAX_CONNECTION_BYTES = 32 * 1024
MAX_CAPACITY = 1_000_000


class HostnameConnectionError(ValueError):
    """Trusted connection authority input or durable state is invalid."""


class HostnameConnectionDenied(HostnameConnectionError):
    """No exact live generation-bound connection authority is available."""


_connection_canonical, _connection_digest, _connection_uuid, _connection_integer, _connection_owner, _hexdigest = validators(
    HostnameConnectionError, "Invalid hostname connection encoding.", maximum=MAX_CONNECTION_BYTES,
    oversized="Hostname connection exceeds its size limit.", owner="Invalid hostname connection owner.")


def _checked_connection(value):
    """A stored connection (:func:`_connection_body`) with at least one upstream address."""
    body = _connection_body(value)
    if not body["upstream_addresses"]:
        raise HostnameConnectionError("Invalid connection address metadata.")
    return body


def connection_body(value):
    """The checked body of a stored connection; its upstream set may be empty, which :func:`_checked_connection`
    refuses and a connection store of an extension may admit (``checked``)."""
    if (not isinstance(value, dict)
            or set(value) != CONNECTION_FIELDS | {"connection_digest"}):
        raise HostnameConnectionError("Invalid stored hostname connection schema.")
    body = {field: deepcopy(value[field]) for field in CONNECTION_FIELDS}
    if value["connection_digest"] != _connection_digest(body):
        raise HostnameConnectionError("Stored hostname connection digest mismatch.")
    if body["schema"] != SCHEMA or type(body["schema"]) is not int:
        raise HostnameConnectionError("Unsupported hostname connection schema.")
    _connection_uuid(body["connection_id"], "connection identifier")
    _connection_owner(body["owner"])
    _connection_integer(body["generation"], "workspace generation", minimum=1)
    _connection_uuid(body["window"], "access window")
    for field in ("policy_digest", "binding_digest", "mapping_digest", "answer_digest"):
        _hexdigest(body[field], field)
    try:
        if (not isinstance(body["hostname"], str)
                or body["hostname"].startswith("*.")
                or normalize_hostname(body["hostname"]) != body["hostname"]):
            raise HostnamePolicyError("Noncanonical hostname.")
    except HostnamePolicyError as exc:
        raise HostnameConnectionError("Invalid connection hostname.") from exc
    if not isinstance(body["protocol"], str) or body["protocol"] not in {"http", "https"}:
        raise HostnameConnectionError("Invalid connection protocol.")
    _connection_integer(body["port"], "connection port", minimum=1, maximum=65535)
    _connection_integer(body["opened_at"], "connection open time")
    _connection_integer(body["expires_at"], "connection expiry")
    if body["expires_at"] <= body["opened_at"]:
        raise HostnameConnectionError("Invalid connection lifetime.")
    try:
        synthetic = ipaddress.ip_address(body["synthetic_destination"])
        if str(synthetic) != body["synthetic_destination"]:
            raise ValueError
        addresses = body["upstream_addresses"]
        if not isinstance(addresses, list) or len(addresses) > 32:
            raise ValueError
        canonical_addresses = []
        for address in addresses:
            parsed = ipaddress.ip_address(address)
            if str(parsed) != address:
                raise ValueError
            canonical_addresses.append(address)
        if len(set(canonical_addresses)) != len(canonical_addresses):
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise HostnameConnectionError("Invalid connection address metadata.") from exc
    if body["state"] == "active":
        if body["terminal_outcome"] is not None or body["terminal_at"] is not None:
            raise HostnameConnectionError("Active connection has a terminal outcome.")
    elif body["state"] == "terminal":
        if body["terminal_outcome"] not in TERMINAL_OUTCOMES:
            raise HostnameConnectionError("Invalid connection terminal outcome.")
        _connection_integer(body["terminal_at"], "connection terminal time")
        if body["terminal_at"] < body["opened_at"]:
            raise HostnameConnectionError("Connection terminal time precedes open time.")
    else:
        raise HostnameConnectionError("Invalid connection state.")
    return body


_connection_body = connection_body


def _terminal(connection, outcome, at):
    body = {field: deepcopy(connection[field]) for field in CONNECTION_FIELDS}
    body["state"] = "terminal"
    body["terminal_outcome"] = outcome
    body["terminal_at"] = at
    return {**body, "connection_digest": _connection_digest(body)}


class HostnameConnectionStore:
    """Record bounded connection authority and terminal observations durably."""

    # The check of a stored connection: one with no upstream address refuses.
    checked = staticmethod(_checked_connection)

    def __init__(self, path, *, initialize=False, capacity=4096, records=None):
        if type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY:
            raise HostnameConnectionError("Invalid hostname connection capacity.")
        self.path = Path(path)
        self.capacity = capacity
        self.lock = threading.RLock()
        if records is None:
            raise HostnameConnectionError('Selected current hostname capability required.')
        if initialize:
            raise HostnameConnectionError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'connections', (capacity,), error=HostnameConnectionError)

    def close(self):
        self.db.close()

    @staticmethod
    def _denied():
        return HostnameConnectionDenied("Hostname connection unavailable.")

    @staticmethod
    def _row_owner(row):
        return {"tenant": row[0], "subject": row[1], "workspace": row[2]}

    def _workspace(self, workspace):
        return _hostname_execute(self.db, Op.CONNECTION_WORKSPACE_GET_WORKSPACES_TENANT_SUBJECT_WORKSPACE_GENERATION_HWM_STATE, (workspace,)).fetchone()

    def _retire_before(self, workspace, generation, now):
        rows = _hostname_execute(self.db, Op.CONNECTION_FENCE_CONNECTIONS_CONNECTION_ID_BODY, (workspace, generation)).fetchall()
        for connection_id, encoded in rows:
            connection = json.loads(encoded)
            body = self.checked(connection)
            if body["state"] != "active" or now < body["opened_at"]:
                raise HostnameConnectionError(
                    "Connection generation transition precedes an active open.")
            terminal = _terminal(body, "fenced", now)
            _hostname_execute(self.db, Op.CONNECTION_FENCE_CONNECTIONS_BODY_STATE_TERMINAL, (_connection_canonical(terminal).decode('ascii'), connection_id))

    def open(self, policy, binding_store, mapping_store, *, connection_id, owner,
             generation, window, synthetic_destination, protocol, port, now):
        """Admit one connection record from an exact live synthetic mapping."""
        connection_id = _connection_uuid(connection_id, "connection identifier")
        owner = _connection_owner(owner)
        generation = _connection_integer(generation, "workspace generation", minimum=1)
        window = _connection_uuid(window, "access window")
        now = _connection_integer(now, "connection open time")
        try:
            mapping = mapping_store.resolve_synthetic(
                policy,
                binding_store,
                synthetic_destination,
                owner=owner,
                generation=generation,
                window=window,
                protocol=protocol,
                port=port,
                now=now,
            )
        except (HostnameMappingError, HostnameMappingDenied) as exc:
            raise self._denied() from exc
        body = {
            "schema": SCHEMA,
            "connection_id": connection_id,
            "owner": owner,
            "generation": generation,
            "window": window,
            "policy_digest": mapping["policy_digest"],
            "binding_digest": mapping["binding_digest"],
            "mapping_digest": mapping["mapping_digest"],
            "answer_digest": mapping["answer_digest"],
            "hostname": mapping["hostname"],
            # The admitted route of this connection; plain http on 80 reuses an https mapping.
            "protocol": protocol,
            "port": port,
            "synthetic_destination": synthetic_destination,
            "upstream_addresses": deepcopy(mapping["upstream_addresses"]),
            "opened_at": now,
            "expires_at": mapping["expires_at"],
            "state": "active",
            "terminal_outcome": None,
            "terminal_at": None,
        }
        connection = {**body, "connection_digest": _connection_digest(body)}
        # The store's own check before any write: a connection with no upstream refuses here (``checked``).
        self.checked(connection)
        encoded = _connection_canonical(connection).decode("ascii")
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                prior = _hostname_execute(self.db, Op.CONNECTION_INSERT_CONNECTIONS_BODY_STATE, (connection_id,)).fetchone()
                if prior is not None:
                    previous = json.loads(prior[0])
                    self.checked(previous)
                    if prior[1] == "active" and previous == connection:
                        mapping_store.resolve_synthetic(
                            policy,
                            binding_store,
                            synthetic_destination,
                            owner=owner,
                            generation=generation,
                            window=window,
                            protocol=protocol,
                            port=port,
                            now=now,
                        )
                        return {**deepcopy(previous), "duplicate": True}
                    raise HostnameConnectionError(
                        "Connection identifier already has another lifecycle.")
                workspace = self._workspace(owner["workspace"])
                if workspace is None:
                    _hostname_execute(self.db, Op.CONNECTION_INSERT_WORKSPACES_INSERT, (owner['workspace'], owner['tenant'], owner['subject'], generation))
                else:
                    if self._row_owner(workspace) != owner:
                        raise self._denied()
                    if generation < workspace[3] or (
                            generation == workspace[3] and workspace[4] != "active"):
                        raise self._denied()
                    if generation > workspace[3]:
                        self._retire_before(owner["workspace"], generation, now)
                        _hostname_execute(self.db, Op.CONNECTION_INSERT_WORKSPACES_GENERATION_HWM_STATE_ACTIVE, (generation, owner['workspace']))
                if _hostname_execute(self.db, Op.CONNECTION_INSERT_CONNECTIONS_COUNT, ()).fetchone()[0] >= self.capacity:
                    raise HostnameConnectionDenied("Hostname connection capacity unavailable.")
                mapping_store.resolve_synthetic(
                    policy,
                    binding_store,
                    synthetic_destination,
                    owner=owner,
                    generation=generation,
                    window=window,
                    protocol=protocol,
                    port=port,
                    now=now,
                )
                _hostname_execute(self.db, Op.CONNECTION_INSERT_CONNECTIONS_INSERT, (connection_id, owner['workspace'], generation, encoded))
            return {**deepcopy(connection), "duplicate": False}
        except HostnameConnectionError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameConnectionError("Hostname connection open failed.") from exc

    def require(self, policy, binding_store, mapping_store, connection_id, *, owner,
                generation, window, protocol, port, now):
        """Return one exact active connection while its mapping remains current."""
        try:
            connection_id = _connection_uuid(connection_id, "connection identifier")
            owner = _connection_owner(owner)
            generation = _connection_integer(generation, "workspace generation", minimum=1)
            window = _connection_uuid(window, "access window")
            now = _connection_integer(now, "connection decision time")
            with self.lock:
                row = _hostname_execute(self.db, Op.CONNECTION_INSERT_CONNECTIONS_BODY_STATE, (connection_id,)).fetchone()
                if row is None or row[1] != "active":
                    raise self._denied()
                connection = json.loads(row[0])
                body = self.checked(connection)
                if (body["state"] != row[1] or body["owner"] != owner
                        or body["generation"] != generation
                        or body["window"] != window or body["protocol"] != protocol
                        or body["port"] != port or now < body["opened_at"]
                        or now >= body["expires_at"]):
                    raise self._denied()
                mapping = mapping_store.resolve_synthetic(
                    policy,
                    binding_store,
                    body["synthetic_destination"],
                    owner=owner,
                    generation=generation,
                    window=window,
                    protocol=protocol,
                    port=port,
                    now=now,
                )
                if (mapping["mapping_digest"] != body["mapping_digest"]
                        or mapping["binding_digest"] != body["binding_digest"]
                        or mapping["answer_digest"] != body["answer_digest"]
                        or mapping["upstream_addresses"] != body["upstream_addresses"]):
                    raise self._denied()
                return deepcopy(connection)
        except HostnameConnectionDenied:
            raise
        except (HostnameConnectionError, HostnameMappingError, json.JSONDecodeError,
                TypeError, KeyError) as exc:
            raise self._denied() from exc

    def finish(self, connection_id, *, owner, generation, window, outcome, now):
        """Record one exact terminal observation without requiring live authority."""
        connection_id = _connection_uuid(connection_id, "connection identifier")
        owner = _connection_owner(owner)
        generation = _connection_integer(generation, "workspace generation", minimum=1)
        window = _connection_uuid(window, "access window")
        if outcome not in TERMINAL_OUTCOMES:
            raise HostnameConnectionError("Invalid connection terminal outcome.")
        now = _connection_integer(now, "connection terminal time")
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = _hostname_execute(self.db, Op.CONNECTION_INSERT_CONNECTIONS_BODY_STATE, (connection_id,)).fetchone()
                if row is None:
                    raise self._denied()
                connection = json.loads(row[0])
                body = self.checked(connection)
                if (body["state"] != row[1] or body["owner"] != owner
                        or body["generation"] != generation
                        or body["window"] != window):
                    raise self._denied()
                if row[1] == "terminal":
                    if body["terminal_outcome"] == outcome and body["terminal_at"] == now:
                        return {**deepcopy(connection), "duplicate": True}
                    raise HostnameConnectionError("Connection already has a terminal outcome.")
                if now < body["opened_at"]:
                    raise HostnameConnectionError("Connection terminal time precedes open time.")
                terminal = _terminal(body, outcome, now)
                _hostname_execute(self.db, Op.CONNECTION_FENCE_CONNECTIONS_BODY_STATE_TERMINAL, (_connection_canonical(terminal).decode('ascii'), connection_id))
                return {**deepcopy(terminal), "duplicate": False}
        except HostnameConnectionError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameConnectionError("Hostname connection finish failed.") from exc

    def fence(self, *, owner, generation, now):
        """Terminalize every active record for one exact current generation."""
        owner = _connection_owner(owner)
        generation = _connection_integer(generation, "workspace generation", minimum=1)
        now = _connection_integer(now, "connection fence time")
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                workspace = self._workspace(owner["workspace"])
                if workspace is None or self._row_owner(workspace) != owner:
                    raise self._denied()
                if generation < workspace[3]:
                    return {"fenced": 0, "generation": generation, "duplicate": True}
                if generation > workspace[3]:
                    raise self._denied()
                rows = _hostname_execute(self.db, Op.CONNECTION_FENCE_CONNECTIONS_CONNECTION_ID_BODY_2, (owner['workspace'], generation)).fetchall()
                for connection_id, encoded in rows:
                    connection = json.loads(encoded)
                    body = self.checked(connection)
                    if body["state"] != "active" or now < body["opened_at"]:
                        raise HostnameConnectionError("Connection fence time precedes open time.")
                    terminal = _terminal(body, "fenced", now)
                    _hostname_execute(self.db, Op.CONNECTION_FENCE_CONNECTIONS_BODY_STATE_TERMINAL, (_connection_canonical(terminal).decode('ascii'), connection_id))
                _hostname_execute(self.db, Op.CONNECTION_FENCE_WORKSPACES_STATE_RETIRED, (owner['workspace'],))
                return {
                    "fenced": len(rows),
                    "generation": generation,
                    "duplicate": workspace[4] == "retired" and not rows,
                }
        except HostnameConnectionError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameConnectionError("Hostname connection fence failed.") from exc


ATTEMPT_FIELDS = frozenset({
    "schema", "attempt_id", "connection_id", "owner", "generation", "window",
    "policy_digest", "binding_digest", "connection_digest", "mapping_digest",
    "audit_digest", "hostname", "synthetic_destination",
    "upstream_address", "protocol", "port", "created_at", "expires_at",
    "request_digest", "state", "dial_receipt", "terminal_outcome", "observed_at",
})
DIAL_REQUEST_FIELDS = frozenset({
    "schema", "idempotency_key", "hostname", "upstream_address", "protocol", "port",
    "expires_at",
})
DIAL_RESULT_FIELDS = frozenset({
    "schema", "idempotency_key", "request_digest", "status", "upstream_address",
    "protocol", "port", "receipt",
})
CLOSE_RESULT_FIELDS = frozenset({
    "schema", "idempotency_key", "request_digest", "receipt", "close_receipt",
    "status",
})
DIAL_STATUSES = frozenset({"absent", "connected", "failed", "unknown"})
MAX_GATEWAY_BYTES = 32 * 1024
MAX_GATEWAY_CAPACITY = 1_000_000


class HostnameGatewayError(ValueError):
    """Trusted gateway input, dialer output, or durable state is invalid."""


class HostnameGatewayDenied(HostnameGatewayError):
    """No exact current hostname gateway attempt is available."""


class HostnameGatewayUncertain(HostnameGatewayError):
    """A dial attempt has a durable uncertain terminal outcome."""


_canonical, _digest, gateway_uuid, _integer, _owner, _hex = validators(
    HostnameGatewayError, "Invalid hostname gateway encoding.", maximum=MAX_GATEWAY_BYTES,
    oversized="Hostname gateway record exceeds its size limit.", owner="Invalid hostname gateway owner.")
_uuid = gateway_uuid


def _dial_request(attempt):
    body = {
        "schema": SCHEMA,
        "idempotency_key": attempt["attempt_id"],
        "hostname": attempt["hostname"],
        "upstream_address": attempt["upstream_address"],
        "protocol": attempt["protocol"],
        "port": attempt["port"],
        "expires_at": attempt["expires_at"],
    }
    if set(body) != DIAL_REQUEST_FIELDS:
        raise HostnameGatewayError("Invalid gateway dial request.")
    return {**body, "request_digest": _digest(body)}


def _checked_attempt(value):
    """A stored gateway attempt (:func:`_attempt_body`) that names its upstream address."""
    body = _attempt_body(value)
    if body["upstream_address"] is None:
        raise HostnameGatewayError("Invalid gateway upstream address.")
    return body


def attempt_body(value):
    """The checked body of a stored gateway attempt; its upstream address may be None, which
    :func:`_checked_attempt` refuses and a coordinator of an extension may admit (``checked_attempt``)."""
    if not isinstance(value, dict) or set(value) != ATTEMPT_FIELDS | {"attempt_digest"}:
        raise HostnameGatewayError("Invalid stored gateway attempt schema.")
    body = {field: deepcopy(value[field]) for field in ATTEMPT_FIELDS}
    if value["attempt_digest"] != _digest(body):
        raise HostnameGatewayError("Stored gateway attempt digest mismatch.")
    if body["schema"] != SCHEMA or type(body["schema"]) is not int:
        raise HostnameGatewayError("Unsupported gateway attempt schema.")
    _uuid(body["attempt_id"], "gateway attempt identifier")
    _uuid(body["connection_id"], "connection identifier")
    _owner(body["owner"])
    _integer(body["generation"], "workspace generation", minimum=1)
    _uuid(body["window"], "access window")
    for field in (
            "policy_digest", "binding_digest", "connection_digest", "mapping_digest",
            "audit_digest", "request_digest"):
        _hex(body[field], field)
    try:
        if body["upstream_address"] is not None:
            address = ipaddress.ip_address(body["upstream_address"])
            if str(address) != body["upstream_address"]:
                raise ValueError
        synthetic = ipaddress.ip_address(body["synthetic_destination"])
        if str(synthetic) != body["synthetic_destination"]:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise HostnameGatewayError("Invalid gateway upstream address.") from exc
    if (not isinstance(body["hostname"], str) or not body["hostname"]
            or not body["hostname"].isascii() or len(body["hostname"].encode("ascii")) > 253
            or not isinstance(body["protocol"], str)
            or body["protocol"] not in {"http", "https"}):
        raise HostnameGatewayError("Invalid gateway route metadata.")
    _integer(body["port"], "gateway port", minimum=1, maximum=65535)
    _integer(body["created_at"], "gateway attempt time")
    _integer(body["expires_at"], "gateway attempt expiry")
    if body["expires_at"] <= body["created_at"]:
        raise HostnameGatewayError("Invalid gateway attempt lifetime.")
    if _dial_request(body)["request_digest"] != body["request_digest"]:
        raise HostnameGatewayError("Gateway dial request digest mismatch.")
    state = body["state"]
    if state in {"prepared", "started"}:
        if any(body[field] is not None for field in (
                "dial_receipt", "terminal_outcome", "observed_at")):
            raise HostnameGatewayError("Pending gateway attempt has terminal metadata.")
    elif state == "connected":
        _uuid(body["dial_receipt"], "dial receipt")
        if body["terminal_outcome"] is not None:
            raise HostnameGatewayError("Connected gateway attempt is terminal.")
        _integer(body["observed_at"], "gateway connect observation time")
        if body["observed_at"] < body["created_at"]:
            raise HostnameGatewayError("Gateway observation precedes its attempt.")
    elif state in {"finishing", "terminal"}:
        if body["terminal_outcome"] not in TERMINAL_OUTCOMES:
            raise HostnameGatewayError("Invalid gateway terminal outcome.")
        if body["dial_receipt"] is not None:
            _uuid(body["dial_receipt"], "dial receipt")
        _integer(body["observed_at"], "gateway terminal observation time")
        if body["observed_at"] < body["created_at"]:
            raise HostnameGatewayError("Gateway observation precedes its attempt.")
    else:
        raise HostnameGatewayError("Invalid gateway attempt state.")
    return body


_attempt_body = attempt_body


def _record(body):
    return {**body, "attempt_digest": _digest(body)}


def _unknown_result(request):
    """The dial result recorded when neither dial nor reconcile answered."""
    return {
        "schema": SCHEMA,
        "idempotency_key": request["idempotency_key"],
        "request_digest": request["request_digest"],
        "status": "unknown",
        "upstream_address": request["upstream_address"],
        "protocol": request["protocol"],
        "port": request["port"],
        "receipt": None,
    }


def _result(value, request):
    if not isinstance(value, dict) or set(value) != DIAL_RESULT_FIELDS:
        raise HostnameGatewayError("Invalid trusted dial result schema.")
    if (value["schema"] != SCHEMA or type(value["schema"]) is not int
            or value["idempotency_key"] != request["idempotency_key"]
            or value["request_digest"] != request["request_digest"]
            or value["upstream_address"] != request["upstream_address"]
            or value["protocol"] != request["protocol"]
            or value["port"] != request["port"]
            or not isinstance(value["status"], str)
            or value["status"] not in DIAL_STATUSES):
        raise HostnameGatewayError("Trusted dial result conflicts with its request.")
    if value["status"] == "connected":
        _uuid(value["receipt"], "dial receipt")
    elif value["receipt"] is not None:
        raise HostnameGatewayError("Nonconnected dial result carries a receipt.")
    return deepcopy(value)


def _close_result(value, request, receipt):
    if (not isinstance(value, dict) or set(value) != CLOSE_RESULT_FIELDS
            or value["schema"] != SCHEMA or type(value["schema"]) is not int
            or value["idempotency_key"] != request["idempotency_key"]
            or value["request_digest"] != request["request_digest"]
            or value["receipt"] != receipt or value["status"] != "closed"):
        raise HostnameGatewayError("Trusted dial close result conflicts with its request.")
    _uuid(value["close_receipt"], "dial close receipt")
    return deepcopy(value)


class HostnameGatewayCoordinator:
    """Persist and reconcile one idempotent dial attempt per admitted connection."""

    # The check of a stored attempt: one with no upstream address refuses.
    checked_attempt = staticmethod(_checked_attempt)

    def __init__(self, path, connection_store, mapping_store, binding_store, audit_store,
                 dialer, *,
                 packet_lifecycle=None, initialize=False, capacity=4096, records=None):
        if type(capacity) is not int or not 1 <= capacity <= MAX_GATEWAY_CAPACITY:
            raise HostnameGatewayError("Invalid gateway attempt capacity.")
        if (not callable(getattr(dialer, "dial", None))
                or not callable(getattr(dialer, "reconcile", None))
                or not callable(getattr(dialer, "close", None))):
            raise HostnameGatewayError("Trusted gateway dialer is unavailable.")
        if any(not callable(getattr(audit_store, method, None))
               for method in ("reserve", "bind", "require_bound", "finish")):
            raise HostnameGatewayError("Gateway audit evidence store is unavailable.")
        if (packet_lifecycle is not None
                and any(not callable(getattr(packet_lifecycle, method, None))
                        for method in ("acquire", "release"))):
            raise HostnameGatewayError("Trusted packet lifecycle is unavailable.")
        self.path = Path(path)
        self.connection_store = connection_store
        self.mapping_store = mapping_store
        self.binding_store = binding_store
        self.audit_store = audit_store
        self.dialer = dialer
        self.packet_lifecycle = packet_lifecycle
        self.capacity = capacity
        self.lock = threading.RLock()
        if records is None:
            raise HostnameGatewayError('Selected current hostname capability required.')
        if initialize:
            raise HostnameGatewayError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'gateway', (capacity,), error=HostnameGatewayError)

    def close(self):
        self.db.close()

    @staticmethod
    def _denied():
        return HostnameGatewayDenied("Hostname gateway attempt unavailable.")

    @staticmethod
    def _upstream_matches(attempt, connection):
        """The attempt's upstream is one that the connection allows."""
        return attempt["upstream_address"] in connection["upstream_addresses"]

    def _require_upstream(self, connection):
        """A connection with no upstream is never dialed. It is refused in ``prepare``, so that the connection, the
        reservation and the audit reservation end as for any other denial."""
        if not connection["upstream_addresses"]:
            raise HostnameConnectionDenied("Hostname connection unavailable.")

    def _choose(self, connection):
        addresses = connection["upstream_addresses"]
        if not addresses:
            # prepare refuses a connection with no upstream before this point; this check only backs that up.
            raise self._denied()
        synthetic_family = ipaddress.ip_address(connection["synthetic_destination"]).version
        same_family = [address for address in addresses
                       if ipaddress.ip_address(address).version == synthetic_family]
        return (same_family or addresses)[0]

    def _load(self, attempt_id):
        row = _hostname_execute(self.db, Op.GATEWAY_GET_ATTEMPTS_BODY_STATE, (attempt_id,)).fetchone()
        if row is None:
            raise self._denied()
        attempt = json.loads(row[0])
        body = self.checked_attempt(attempt)
        if body["state"] != row[1]:
            raise HostnameGatewayError("Gateway attempt state mismatch.")
        return attempt

    def _reserve(self, attempt_id, connection_id, owner, generation):
        with self.lock, self.db:
            _hostname_begin(self.db)
            existing = _hostname_execute(self.db, Op.GATEWAY_RESERVE_ATTEMPTS_ATTEMPT_ID_CONNECTION_ID, (attempt_id, connection_id)).fetchone()
            if existing is not None:
                if existing != (attempt_id, connection_id):
                    raise HostnameGatewayError(
                        "Gateway identifiers already have another lifecycle.")
                return "attempt"
            reserved = _hostname_execute(self.db, Op.GATEWAY_RESERVE_RESERVATIONS_ATTEMPT_ID_CONNECTION_ID_WORKSPACE_GENERATION, (attempt_id, connection_id)).fetchone()
            expected = (attempt_id, connection_id, owner["workspace"], generation)
            if reserved is not None:
                if reserved != expected:
                    raise HostnameGatewayError(
                        "Gateway identifiers already have another reservation.")
                return "reservation"
            used = _hostname_execute(self.db, Op.GATEWAY_RESERVE_ATTEMPTS_SELECT_COUNT, ()).fetchone()[0]
            if used >= self.capacity:
                raise HostnameGatewayDenied("Hostname gateway capacity unavailable.")
            _hostname_execute(self.db, Op.GATEWAY_RESERVE_RESERVATIONS_INSERT, expected)
            return "new"

    def _release_reservation(self, attempt_id):
        with self.lock, self.db:
            _hostname_execute(self.db, Op.GATEWAY_RELEASE_RESERVATION_RESERVATIONS_DELETE, (attempt_id,))

    @staticmethod
    def _context(attempt, owner, generation, window):
        if (attempt["owner"] != owner or attempt["generation"] != generation
                or attempt["window"] != window):
            raise HostnameGatewayDenied("Hostname gateway attempt unavailable.")

    def prepare(self, policy, *, attempt_id, connection_id, owner, generation, window,
                synthetic_destination, protocol, port, now):
        """Durably bind one dial request to newly admitted connection authority."""
        attempt_id = _uuid(attempt_id, "gateway attempt identifier")
        connection_id = _uuid(connection_id, "connection identifier")
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        window = _uuid(window, "access window")
        now = _integer(now, "gateway prepare time")
        try:
            audit = self.audit_store.reserve(
                attempt_id=attempt_id,
                connection_id=connection_id,
                owner=owner,
                generation=generation,
                window=window,
                synthetic_destination=synthetic_destination,
                protocol=protocol,
                port=port,
                now=now,
            )
        except (HostnameGatewayAuditDenied, HostnameGatewayAuditError) as exc:
            raise self._denied() from exc
        if audit["state"] == "terminal":
            raise self._denied()
        admission_now = audit["reserved_at"]
        try:
            reservation = self._reserve(attempt_id, connection_id, owner, generation)
        except HostnameGatewayError:
            self.audit_store.finish(
                attempt_id,
                connection_id,
                owner=owner,
                generation=generation,
                window=window,
                outcome="denied",
                observed_at=now,
            )
            raise
        if reservation == "attempt":
            with self.lock:
                prior = self._load(attempt_id)
            self._context(prior, owner, generation, window)
            if (prior["connection_id"] != connection_id
                    or prior["synthetic_destination"] != synthetic_destination
                    or prior["protocol"] != protocol or prior["port"] != port):
                raise HostnameGatewayError("Gateway prepare retry changed its request.")
            try:
                evidence = self.audit_store.require_bound(prior)
            except HostnameGatewayAuditError as exc:
                raise HostnameGatewayError("Gateway audit evidence unavailable.") from exc
            if evidence["binding_digest"] != prior["audit_digest"]:
                raise HostnameGatewayError("Gateway audit evidence changed.")
            return {**deepcopy(prior), "duplicate": True}
        opened = None
        try:
            opened = self.connection_store.open(
                policy,
                self.binding_store,
                self.mapping_store,
                connection_id=connection_id,
                owner=owner,
                generation=generation,
                window=window,
                synthetic_destination=synthetic_destination,
                protocol=protocol,
                port=port,
                now=admission_now,
            )
            connection = self.connection_store.require(
                policy,
                self.binding_store,
                self.mapping_store,
                connection_id,
                owner=owner,
                generation=generation,
                window=window,
                protocol=protocol,
                port=port,
                now=now,
            )
            self._require_upstream(connection)
        except (HostnameConnectionDenied, HostnameConnectionError) as exc:
            if opened is not None:
                try:
                    self.connection_store.finish(
                        connection_id,
                        owner=owner,
                        generation=generation,
                        window=window,
                        outcome="uncertain",
                        now=now,
                    )
                except HostnameConnectionError:
                    pass
            self._release_reservation(attempt_id)
            self.audit_store.finish(
                attempt_id,
                connection_id,
                owner=owner,
                generation=generation,
                window=window,
                outcome="denied",
                observed_at=now,
            )
            raise self._denied() from exc
        body = {
            "schema": SCHEMA,
            "attempt_id": attempt_id,
            "connection_id": connection_id,
            "owner": owner,
            "generation": generation,
            "window": window,
            "policy_digest": connection["policy_digest"],
            "binding_digest": connection["binding_digest"],
            "connection_digest": connection["connection_digest"],
            "mapping_digest": connection["mapping_digest"],
            "audit_digest": None,
            "hostname": connection["hostname"],
            "synthetic_destination": connection["synthetic_destination"],
            "upstream_address": self._choose(connection),
            "protocol": connection["protocol"],
            "port": connection["port"],
            "created_at": admission_now,
            "expires_at": connection["expires_at"],
            "request_digest": None,
            "state": "prepared",
            "dial_receipt": None,
            "terminal_outcome": None,
            "observed_at": None,
        }
        body["request_digest"] = _dial_request(body)["request_digest"]
        try:
            evidence = self.audit_store.bind(body)
        except HostnameGatewayAuditError as exc:
            raise HostnameGatewayError("Gateway audit binding failed.") from exc
        body["audit_digest"] = evidence["binding_digest"]
        attempt = _record(body)
        encoded = _canonical(attempt).decode("ascii")
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = _hostname_execute(self.db, Op.GATEWAY_PREPARE_ATTEMPTS_BODY, (attempt_id, connection_id)).fetchone()
                if row is not None:
                    prior = json.loads(row[0])
                    self.checked_attempt(prior)
                    if prior == attempt:
                        return {**deepcopy(prior), "duplicate": True}
                    raise HostnameGatewayError("Gateway attempt already has another lifecycle.")
                reserved = _hostname_execute(self.db, Op.GATEWAY_RESERVE_RESERVATIONS_ATTEMPT_ID_CONNECTION_ID_WORKSPACE_GENERATION, (attempt_id, connection_id)).fetchone()
                expected = (attempt_id, connection_id, owner["workspace"], generation)
                if reserved != expected:
                    raise HostnameGatewayError("Gateway attempt reservation unavailable.")
                # The update moves the reserved row to prepared, so no reserved row is left to delete.
                _hostname_execute(self.db, Op.GATEWAY_PREPARE_ATTEMPTS_INSERT, (attempt_id, connection_id, owner['workspace'], generation, encoded))
            return {**deepcopy(attempt), "duplicate": False}
        except HostnameGatewayError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameGatewayError("Hostname gateway prepare failed.") from exc

    def _replace(self, attempt, *, state, receipt, outcome, observed_at):
        body = {field: deepcopy(attempt[field]) for field in ATTEMPT_FIELDS}
        body["state"] = state
        body["dial_receipt"] = receipt
        body["terminal_outcome"] = outcome
        body["observed_at"] = observed_at
        updated = _record(body)
        _hostname_execute(self.db, Op.GATEWAY_REPLACE_ATTEMPTS_BODY_STATE, (_canonical(updated).decode('ascii'), state, attempt['attempt_id']))
        return updated

    def _finish(self, attempt, outcome, now, *, receipt=None):
        with self.lock, self.db:
            _hostname_begin(self.db)
            current = self._load(attempt["attempt_id"])
            if current["state"] == "terminal":
                if (current["terminal_outcome"] == outcome
                        and current["observed_at"] == now
                        and current["dial_receipt"] == receipt):
                    return current
                raise HostnameGatewayError("Gateway attempt already has a terminal outcome.")
            if current["state"] == "finishing":
                if (current["terminal_outcome"] != outcome
                        or current["observed_at"] != now
                        or current["dial_receipt"] != receipt):
                    raise HostnameGatewayError("Gateway terminal intent changed.")
                intent = current
            else:
                intent = self._replace(
                    current, state="finishing", receipt=receipt, outcome=outcome,
                    observed_at=now)
        if receipt is not None:
            try:
                _close_result(
                    self.dialer.close(_dial_request(intent), receipt),
                    _dial_request(intent),
                    receipt,
                )
            except HostnameGatewayError:
                raise
            except Exception as exc:
                raise HostnameGatewayError("Trusted dial close failed.") from exc
        if self.packet_lifecycle is not None:
            try:
                self.packet_lifecycle.release(intent)
            except Exception as exc:
                raise HostnameGatewayError("Packet release or generation fence failed.") from exc
        try:
            self.connection_store.finish(
                intent["connection_id"],
                owner=intent["owner"],
                generation=intent["generation"],
                window=intent["window"],
                outcome=outcome,
                now=now,
            )
        except HostnameConnectionError as exc:
            raise HostnameGatewayError("Connection terminal recording failed.") from exc
        try:
            self.audit_store.finish(
                intent["attempt_id"],
                intent["connection_id"],
                owner=intent["owner"],
                generation=intent["generation"],
                window=intent["window"],
                outcome=outcome,
                observed_at=now,
                receipt=receipt,
            )
        except HostnameGatewayAuditError as exc:
            raise HostnameGatewayError("Gateway audit terminal recording failed.") from exc
        with self.lock, self.db:
            _hostname_begin(self.db)
            current = self._load(attempt["attempt_id"])
            if current["state"] == "terminal":
                if (current["terminal_outcome"] == outcome
                        and current["observed_at"] == now
                        and current["dial_receipt"] == receipt):
                    return current
                raise HostnameGatewayError("Gateway attempt already has a terminal outcome.")
            if current["state"] != "finishing":
                raise HostnameGatewayError("Gateway terminal intent was lost.")
            return self._replace(
                current, state="terminal", receipt=receipt, outcome=outcome,
                observed_at=now)

    def _connection(self, policy, attempt, now):
        return self.connection_store.require(
            policy,
            self.binding_store,
            self.mapping_store,
            attempt["connection_id"],
            owner=attempt["owner"],
            generation=attempt["generation"],
            window=attempt["window"],
            protocol=attempt["protocol"],
            port=attempt["port"],
            now=now,
        )

    def _audit(self, attempt):
        try:
            evidence = self.audit_store.require_bound(attempt)
        except HostnameGatewayAuditError as exc:
            raise HostnameGatewayDenied("Gateway audit evidence unavailable.") from exc
        if evidence["binding_digest"] != attempt["audit_digest"]:
            raise HostnameGatewayDenied("Gateway audit evidence unavailable.")
        return evidence

    def _confirm_connected(self, policy, attempt, now):
        try:
            connection = self._connection(policy, attempt, now)
        except HostnameConnectionError as exc:
            self._finish(
                attempt, "fenced", now, receipt=attempt["dial_receipt"])
            raise self._denied() from exc
        if (connection["connection_digest"] != attempt["connection_digest"]
                or connection["mapping_digest"] != attempt["mapping_digest"]
                or not self._upstream_matches(attempt, connection)):
            self._finish(
                attempt, "uncertain", now, receipt=attempt["dial_receipt"])
            raise HostnameGatewayUncertain("Connected gateway route changed.")
        return connection

    def _accept_result(self, attempt, result, now):
        request = _dial_request(attempt)
        try:
            result = _result(result, request)
        except HostnameGatewayError as exc:
            self._finish(attempt, "uncertain", now)
            raise HostnameGatewayUncertain("Trusted dial result conflicted with its request.") from exc
        if result["status"] == "connected":
            with self.lock, self.db:
                _hostname_begin(self.db)
                current = self._load(attempt["attempt_id"])
                if current["state"] == "connected":
                    if current["dial_receipt"] == result["receipt"]:
                        return current
                    raise HostnameGatewayError("Gateway dial receipt changed.")
                if current["state"] != "started":
                    raise HostnameGatewayError("Gateway attempt is not awaiting a dial result.")
                return self._replace(
                    current, state="connected", receipt=result["receipt"], outcome=None,
                    observed_at=now)
        if result["status"] == "failed":
            return self._finish(attempt, "failed", now)
        if result["status"] == "unknown":
            self._finish(attempt, "uncertain", now)
            raise HostnameGatewayUncertain("Trusted dial outcome is unknown.")
        return None

    def execute(self, policy, attempt_id, *, owner, generation, window, now):
        """Reconcile or perform one persisted idempotent trusted dial attempt."""
        attempt_id = _uuid(attempt_id, "gateway attempt identifier")
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        window = _uuid(window, "access window")
        now = _integer(now, "gateway execute time")
        packet_acquired = fresh = False
        with self.lock:
            attempt = self._load(attempt_id)
            self._context(attempt, owner, generation, window)
        if attempt["state"] == "finishing":
            terminal = self._finish(
                attempt,
                attempt["terminal_outcome"],
                attempt["observed_at"],
                receipt=attempt["dial_receipt"],
            )
            return {**deepcopy(terminal), "duplicate": True}
        if attempt["state"] == "terminal":
            return {**deepcopy(attempt), "duplicate": True}
        if attempt["state"] == "connected":
            self._audit(attempt)
            self._confirm_connected(policy, attempt, now)
            if self.packet_lifecycle is not None:
                try:
                    self.packet_lifecycle.acquire(policy, attempt)
                except Exception as exc:
                    self._finish(
                        attempt, "fenced", now, receipt=attempt["dial_receipt"])
                    raise self._denied() from exc
            return {**deepcopy(attempt), "duplicate": True}
        if attempt["state"] == "prepared":
            try:
                connection = self._connection(policy, attempt, now)
            except HostnameConnectionError as exc:
                self._finish(attempt, "fenced", now)
                raise self._denied() from exc
            if (connection["connection_digest"] != attempt["connection_digest"]
                    or connection["mapping_digest"] != attempt["mapping_digest"]
                    or not self._upstream_matches(attempt, connection)):
                self._finish(attempt, "uncertain", now)
                raise HostnameGatewayUncertain("Prepared gateway route changed.")
            self._audit(attempt)
            if self.packet_lifecycle is not None:
                try:
                    self.packet_lifecycle.acquire(policy, attempt)
                    packet_acquired = True
                except Exception as exc:
                    self._finish(attempt, "fenced", now)
                    raise self._denied() from exc
            with self.lock, self.db:
                _hostname_begin(self.db)
                current = self._load(attempt_id)
                if current["state"] != "prepared":
                    raise HostnameGatewayError("Gateway attempt changed during execution.")
                attempt = self._replace(
                    current, state="started", receipt=None, outcome=None, observed_at=None)
                fresh = True
        request = _dial_request(attempt)
        if attempt["state"] == "started":
            if not fresh:
                # A fresh attempt read its audit evidence above, and reads it
                # again right before the dial; a resumed one reads it here.
                self._audit(attempt)
            if self.packet_lifecycle is not None and not packet_acquired:
                try:
                    self.packet_lifecycle.acquire(policy, attempt)
                except Exception as exc:
                    self._finish(attempt, "fenced", now)
                    raise self._denied() from exc
            try:
                reconciled = _result(self.dialer.reconcile(deepcopy(request)), request)
            except Exception:
                reconciled = _unknown_result(request)
            accepted = self._accept_result(attempt, reconciled, now)
            if accepted is not None:
                if accepted["state"] == "connected":
                    self._confirm_connected(policy, accepted, now)
                return {**deepcopy(accepted), "duplicate": True}
            try:
                connection = self._connection(policy, attempt, now)
            except HostnameConnectionError as exc:
                self._finish(attempt, "fenced", now)
                raise self._denied() from exc
            if (connection["mapping_digest"] != attempt["mapping_digest"]
                    or not self._upstream_matches(attempt, connection)):
                self._finish(attempt, "uncertain", now)
                raise HostnameGatewayUncertain("Gateway route changed before dial.")
            self._audit(attempt)
            try:
                result = self.dialer.dial(deepcopy(request))
            except Exception:
                try:
                    result = self.dialer.reconcile(deepcopy(request))
                except Exception:
                    result = _unknown_result(request)
            accepted = self._accept_result(attempt, result, now)
            if accepted is None:
                self._finish(attempt, "uncertain", now)
                raise HostnameGatewayUncertain("Dialer did not retain its attempt.")
            if accepted["state"] == "connected":
                self._confirm_connected(policy, accepted, now)
            return {**deepcopy(accepted), "duplicate": False}
        raise HostnameGatewayError("Unsupported gateway attempt state.")

    def abort(self, attempt_id, *, owner, generation, window, now):
        """Close a quiesced trusted exchange without retrying its dial.

        The caller must have stopped its executor; this is not a concurrent
        cancellation interface for a dial still running in another thread.
        """
        attempt_id = _uuid(attempt_id, "gateway attempt identifier")
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        window = _uuid(window, "access window")
        now = _integer(now, "gateway abort time")
        with self.lock:
            attempt = self._load(attempt_id)
            self._context(attempt, owner, generation, window)
            if attempt['state'] == 'terminal':
                return deepcopy(attempt)
            if attempt['state'] == 'finishing':
                return self._finish(attempt, attempt['terminal_outcome'],
                                    attempt['observed_at'], receipt=attempt['dial_receipt'])
            outcome = 'failed' if attempt['state'] == 'prepared' else 'uncertain'
            return self._finish(attempt, outcome, now, receipt=attempt['dial_receipt'])

    def finish(self, attempt_id, *, owner, generation, window, outcome, now):
        """Record the exact terminal result of one connected gateway attempt."""
        # A relay fenced by its window ends "fenced", as the gateway's own
        # route check already records; refusing it left the attempt connected
        # forever and raised out of the relay (2026-10-03).
        if outcome not in {"closed", "failed", "uncertain", "fenced"}:
            raise HostnameGatewayError("Invalid gateway completion outcome.")
        attempt_id = _uuid(attempt_id, "gateway attempt identifier")
        owner = _owner(owner)
        generation = _integer(generation, "workspace generation", minimum=1)
        window = _uuid(window, "access window")
        now = _integer(now, "gateway completion time")
        with self.lock:
            attempt = self._load(attempt_id)
            self._context(attempt, owner, generation, window)
        if attempt["state"] == "finishing":
            if attempt["terminal_outcome"] != outcome:
                raise HostnameGatewayError("Gateway terminal intent changed.")
            terminal = self._finish(
                attempt,
                outcome,
                attempt["observed_at"],
                receipt=attempt["dial_receipt"],
            )
            return {**deepcopy(terminal), "duplicate": True}
        if attempt["state"] == "terminal":
            if attempt["terminal_outcome"] == outcome and attempt["observed_at"] == now:
                return {**deepcopy(attempt), "duplicate": True}
            raise HostnameGatewayError("Gateway attempt already has a terminal outcome.")
        if attempt["state"] != "connected":
            raise HostnameGatewayError("Gateway attempt never connected.")
        terminal = self._finish(
            attempt, outcome, now, receipt=attempt["dial_receipt"])
        return {**deepcopy(terminal), "duplicate": False}
