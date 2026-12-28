"""ADR 0089 direct-address egress.

The audit store reserves capacity before a host dial and records each outcome.
The generation gateway authorizes, audits, dials and relays one generation's direct IPv4 TCP flow.
These are application guards; they grant no packet or connection authority,
and guest isolation and host packet policy are unchanged.
"""

from pathlib import Path
import json
import math
import select
import socket
import struct
import threading
import time
from uuid import UUID, uuid4

from .egress_hold import CallTokenRegistry, EgressHoldQueue
from .hostname_egress_generation_policy import GenerationHostnamePolicyStore
from .hostname_passthrough import relay_stream
from .hostname_policy import decide, decide_address
from .hostname_policy_binding import HostnamePolicyBindingStore, binding_covers
from .hostname_state import (
    HostnameOperation as Op,
    execute as _hostname_execute,
    begin as _hostname_begin,
    selected_store as _hostname_selected_store,
    memory_records,
)
from .network_observation import address_destination
from .network_observation_selection import open_observation_store
from .network_observation import BatchedObservations
from .network_platform_denials import host_interface_addresses
from .observed_policy import ObservedPolicyLoader
from .tls_client_hello import (HANDSHAKE, ClientHelloUnobservable, optional_server_name,
                               read_client_hello)


# Direct-address attempt audit.

OUTCOMES = frozenset({
    "denied", "connect-failed", "closed", "fenced", "expired", "failed",
})


class AddressEgressAuditError(ValueError):
    pass


class AddressEgressAuditDenied(AddressEgressAuditError):
    pass


class AddressEgressAuditStore:
    def __init__(self, path, *, initialize=False, capacity=4096, records=None):
        if type(capacity) is not int or not 1 <= capacity <= 65536:
            raise AddressEgressAuditError("Invalid address audit capacity.")
        self.path = Path(path)
        self.capacity = capacity
        self.lock = threading.RLock()
        if records is None:
            raise AddressEgressAuditError('Selected current hostname capability required.')
        if initialize:
            raise AddressEgressAuditError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'address-audit', (capacity,), error=AddressEgressAuditError)

    def close(self):
        self.db.close()

    def reserve(self, context, decision, *, now):
        try:
            owner = context["owner"]
            values = tuple(str(UUID(owner[field])) for field in (
                "tenant", "subject", "workspace"))
            generation = context["generation"]
            digest = decision["policy_digest"]
            address = decision["address"]
            address_class = decision["address_class"]
            protocol = decision["protocol"]
            port = decision["port"]
            rule = decision["rule"]
            result = decision["decision"]
            reason = decision["reason"]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise AddressEgressAuditError("Invalid address audit identity.") from exc
        if (generation is True or type(generation) is not int or generation < 1
                or not isinstance(digest, str) or len(digest) != 64
                or address_class not in {"public", "private", "special"}
                or result not in {"allow", "deny"}
                or not isinstance(reason, str)
                or type(now) is not int or now < 0):
            raise AddressEgressAuditError("Invalid address audit reservation.")
        encoded_rule = (None if rule is None else json.dumps(
            rule, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
        attempt = str(uuid4())
        with self.lock, self.db:
            _hostname_begin(self.db)
            if _hostname_execute(self.db, Op.ADDRESS_AUDIT_RESERVE_ATTEMPTS_COUNT, ()).fetchone()[0] >= self.capacity:
                raise AddressEgressAuditDenied("Address audit capacity unavailable.")
            _hostname_execute(self.db, Op.ADDRESS_AUDIT_RESERVE_ATTEMPTS_INSERT, (attempt,) + values + (generation, digest, address, address_class, protocol, port, encoded_rule, result, reason, now))
        return attempt

    def finish(self, attempt, *, outcome, bytes_relayed):
        try:
            if str(UUID(attempt)) != attempt:
                raise ValueError
        except (TypeError, ValueError, AttributeError) as exc:
            raise AddressEgressAuditError("Invalid address audit attempt.") from exc
        if (outcome not in OUTCOMES or type(bytes_relayed) is not int
                or bytes_relayed < 0):
            raise AddressEgressAuditError("Invalid address audit outcome.")
        with self.lock, self.db:
            _hostname_begin(self.db)
            row = _hostname_execute(self.db, Op.ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_BYTES_2, (attempt,)).fetchone()
            if row is None:
                raise AddressEgressAuditDenied("Address audit reservation unavailable.")
            if row[0] is not None:
                if row != (outcome, bytes_relayed):
                    raise AddressEgressAuditError("Conflicting address audit outcome.")
                return {"finished": True, "duplicate": True}
            _hostname_execute(self.db, Op.ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_BYTES, (outcome, bytes_relayed, attempt))
        return {"finished": True, "duplicate": False}

    def fence_pending(self):
        """Finalize attempts left open when the generation process was killed."""
        with self.lock, self.db:
            _hostname_begin(self.db)
            pending = _hostname_execute(self.db, Op.ADDRESS_AUDIT_FINISH_ATTEMPTS_COUNT, ()).fetchone()[0]
            _hostname_execute(self.db, Op.ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_FENCED, ())
        return {"fenced": True, "attempts": pending}

    def records(self):
        with self.lock:
            rows = _hostname_execute(self.db, Op.ADDRESS_AUDIT_GET_ATTEMPTS_ATTEMPT_TENANT_SUBJECT_WORKSPACE_GENERATION_POLICY_D, ()).fetchall()
        keys = (
            "attempt", "tenant", "subject", "workspace", "generation",
            "policy_digest", "address", "address_class", "protocol", "port",
            "rule", "decision", "reason", "started_at", "outcome", "bytes",
        )
        records = [dict(zip(keys, row, strict=True)) for row in rows]
        for record in records:
            if record["rule"] is not None:
                record["rule"] = json.loads(record["rule"])
        return records


# Generation-bound direct IPv4 TCP enforcement and relay.

# Bound on reading one ClientHello once its first byte has arrived.
CLIENT_HELLO_SECONDS = 10


SO_ORIGINAL_DST = 80
CONFIGURATION_FIELDS = frozenset({
    "schema", "context", "generation_policy_store",
    "binding_store", "window_audit_store", "state_root",
})
# ADR 0120 observe mode: the node store the generation reports to.
OPTIONAL_CONFIGURATION_FIELDS = frozenset({"observation_store", "observation_profile_fd"})


class AddressEgressError(ValueError):
    pass


def original_ipv4_destination(connection):
    """Read the pre-redirect destination retained by Linux conntrack."""
    if not isinstance(connection, socket.socket):
        raise AddressEgressError("Invalid direct-address connection.")
    try:
        raw = connection.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
        family = struct.unpack_from("=H", raw)[0]
        port = struct.unpack_from("!H", raw, 2)[0]
        address = socket.inet_ntop(socket.AF_INET, raw[4:8])
    except (OSError, struct.error, ValueError) as exc:
        raise AddressEgressError("Original direct-address destination unavailable.") from exc
    if family != socket.AF_INET or not 1 <= port <= 65535:
        raise AddressEgressError("Original direct-address destination is invalid.")
    return address, port


class GenerationAddressGateway:
    """Authorize, audit, dial, and relay one generation's direct TCP flow."""

    # ADR 0120 observe mode, absent until the configuration names a store.
    observed = None
    observations = None
    observation_errors = 0
    # A byte meter ``meter(path, outbound, inbound)`` that an extension gives the closed service, or None.
    meter = None
    hold_queue = None
    token_registry = None

    def __init__(self, configuration, *, connection_factory=socket.create_connection,
                 clock=time.time, audit_capacity=4096,
                 host_addresses=host_interface_addresses, records_factory=None, shared=None,
                 hold_queue: EgressHoldQueue | None = None,
                 token_registry: CallTokenRegistry | None = None):
        if (not isinstance(configuration, dict)
                or set(configuration) - OPTIONAL_CONFIGURATION_FIELDS != CONFIGURATION_FIELDS
                or ('observation_profile_fd' in configuration and
                    ('observation_store' not in configuration or type(configuration['observation_profile_fd']) is not int
                     or configuration['observation_profile_fd'] < 3))
                or configuration["schema"] != 1
                or not callable(connection_factory) or not callable(clock)
                or not callable(host_addresses)):
            raise AddressEgressError("Invalid direct-address gateway configuration.")
        if hold_queue is not None and token_registry is None:
            raise AddressEgressError("Direct-address hold queue requires a token registry.")
        self.hold_queue = hold_queue
        self.token_registry = token_registry
        self._select(records_factory, shared)
        # `shared` is this child's DNS authority, opened on the same three store paths; the
        # gateway uses its policy, binding and window stores and the authority closes them.
        self._borrowed = () if shared is None else ("windows", "bindings", "policies")
        self.context = configuration["context"]
        self.hostname_enrollment = (None if self.hostname_records is None
                                    else self.hostname_records.recent_enrollment(self.context))
        self.connection_factory = connection_factory
        self.clock = clock
        self.host_addresses = host_addresses
        root = Path(configuration["state_root"])
        self.observed = ObservedPolicyLoader(root)
        self.observations = None
        self.observation_errors = 0
        try:
            if "observation_store" in configuration:
                store_path = Path(configuration["observation_store"])
                if not store_path.is_absolute():
                    raise AddressEgressError("Invalid direct-address gateway configuration.")
                # Counted in memory, written every few seconds.
                self.observations = BatchedObservations(self._observation_store(store_path, configuration))
            if self._owned_stores():
                return
            if shared is not None:
                self.policies, self.bindings, self.windows = shared.policies, shared.bindings, shared.audit
            else:
                self.policies = GenerationHostnamePolicyStore(
                    configuration["generation_policy_store"],
                    records=records_factory.world_records('policy'))
                self.bindings = HostnamePolicyBindingStore(configuration["binding_store"],
                    records=records_factory.world_records('bindings'))
                self.windows = records_factory.open_window_store(configuration["window_audit_store"])
            audit_path = root / "address-connections.sqlite3"
            self.audit = AddressEgressAuditStore(
                audit_path,
                capacity=audit_capacity,
                # ADR 0026 amendment of 2026-11-12: only a denial is written durably.
                records=memory_records(records_factory.generation_records(
                    self.hostname_enrollment,self.context,'address-audit'),'address-audit'),
            )
        except BaseException:
            self.close()
            raise

    HOLDABLE_DENY_REASONS = frozenset({"not-granted"})

    def revoke_call(self, call_id: str) -> int:
        """Revoke any per-call egress token and cancel parked holds for `call_id`."""
        if self.token_registry is not None:
            self.token_registry.revoke(call_id)
        if self.hold_queue is None:
            return 0
        return self.hold_queue.revoke_call(call_id)

    def _select(self, records_factory, shared):
        """This child's selected hostname records (issue 461); a subclass can select another source of its stores."""
        if records_factory is None:
            raise AddressEgressError("Selected current hostname capability required.")
        self.hostname_records = records_factory

    def _observation_store(self, path, configuration):
        return open_observation_store(path, configuration.get('observation_profile_fd'))

    def _owned_stores(self):
        """Whether this gateway's stores are another owner's, which a subclass sets here; this gateway opens its own."""
        return False

    def _now(self):
        value = self.clock()
        if (type(value) not in (int, float) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            raise AddressEgressError("Direct-address clock is invalid.")
        return math.floor(value)

    def _observe(self, address, port, now):
        """ADR 0120 observe mode: record an admitted address flow the observed
        candidate would deny. Counted on failure, never raised; the enforced
        decision already admitted the flow and nothing here changes it."""
        if self.observations is None or self.observed is None:
            return
        try:
            candidate = self.observed.current()
            if candidate is None:
                return
            decision = decide_address(
                candidate, address=address, protocol="tcp", port=port, at=now)
            if decision["decision"] != "allow":
                self.observations.record(
                    tenant=self.context["owner"]["tenant"],
                    subject=self.context["owner"]["subject"],
                    policy_revision=candidate["policy_revision"],
                    policy_digest=candidate["digest"],
                    kind="address",
                    destination=address_destination(address, port),
                    reason=decision["reason"],
                    now=now,
                )
        except Exception:
            self.observation_errors += 1

    def handle(self, guest, *, address, port, call_id=None, call_token=None):
        now = self._now()
        policy = self.policies.require(self.context, now=now)
        binding = self.bindings.current(
            policy,
            owner=self.context["owner"],
            generation=self.context["generation"],
            now=now,
        )
        decision = decide_address(
            policy, address=address, protocol="tcp", port=port, at=now)
        if address in self.host_addresses():
            decision = {
                **decision,
                "address_class": "special",
                "decision": "deny",
                "reason": "platform-denied",
            }
        if decision["decision"] != "allow":
            approved = False
            if (self.hold_queue is not None
                    and self.token_registry is not None
                    and decision.get("reason") in self.HOLDABLE_DENY_REASONS
                    and isinstance(call_id, str) and call_id
                    and self.token_registry.verify(call_id, call_token or "")):
                try:
                    approved = self.hold_queue.hold(call_id, address, port)
                except Exception:
                    approved = False
                if approved:
                    # Re-check policy, binding, host addresses, and token after waiting for approval.
                    try:
                        now = self._now()
                        policy = self.policies.require(self.context, now=now)
                        binding = self.bindings.current(
                            policy,
                            owner=self.context["owner"],
                            generation=self.context["generation"],
                            now=now,
                        )
                        recheck = decide_address(
                            policy, address=address, protocol="tcp", port=port, at=now)
                        if (not self.token_registry.verify(call_id, call_token or "")
                                or address in self.host_addresses()
                                or (recheck["decision"] != "allow"
                                    and recheck.get("reason") not in self.HOLDABLE_DENY_REASONS)):
                            approved = False
                        else:
                            decision = {**recheck, "decision": "allow", "reason": "approved-by-hold"}
                    except Exception:
                        approved = False
            if not approved:
                attempt = self.audit.reserve(self.context, decision, now=now)
                self.audit.finish(attempt, outcome="denied", bytes_relayed=0)
                return {"outcome": "denied", "bytes": 0}
        attempt = self.audit.reserve(self.context, decision, now=now)
        self._observe(address, port, now)
        upstream = None
        outcome = "failed"
        bytes_relayed = 0
        try:
            self.windows.consume(
                policy,
                owner=self.context["owner"],
                generation=self.context["generation"],
                window=binding["window"],
                kind="connection",
                now=now,
            )
            try:
                upstream = self.connection_factory((address, port), 2.0)
            except OSError:
                outcome = "connect-failed"
                return {"outcome": outcome, "bytes": 0}
            if not isinstance(upstream, socket.socket):
                raise AddressEgressError("Direct-address dial returned no socket.")

            def current():
                exact = self.bindings.require(
                    policy,
                    owner=self.context["owner"],
                    generation=self.context["generation"],
                    window=binding["window"],
                    now=self._now(),
                )
                if not binding_covers(exact, binding):
                    raise AddressEgressError("Direct-address authority changed.")
                # ADR 0177 amendment: the same window, renewed, carries the connection.
                return exact["expires_at"]

            initial = self._first_flight(guest, upstream, policy, port=port,
                                         deadline=binding["expires_at"], current=current)
            if initial is None:
                outcome = "denied"
                return {"outcome": outcome, "bytes": 0}
            result = relay_stream(
                guest,
                upstream,
                current=current,
                deadline=binding["expires_at"],
                clock=self.clock,
                initial=initial,
                meter=None if self.meter is None else (
                    lambda sent, received: self.meter("address", sent, received)),
            )
            outcome = "closed"
            bytes_relayed = result["bytes"]
            return result
        except AddressEgressError:
            outcome = "fenced"
            raise
        finally:
            if upstream is not None:
                upstream.close()
            self.audit.finish(
                attempt, outcome=outcome, bytes_relayed=bytes_relayed)

    def _first_flight(self, guest, upstream, policy, *, port, deadline, current):
        """ADR 0089: an address allow does not turn a denied hostname into an
        allowed one. A guest can skip DNS, dial an allowed shared-front address
        and name a denied host in its TLS handshake (backlog row "Reconcile
        ADR 0089 with the address gateway", 2026-10-02). Before any guest byte
        reaches the upstream, a TLS ClientHello's server name must pass the
        hostname policy as an https route on this port. A hello naming no
        server keeps the address decision; one that hides or garbles its name
        is refused. Traffic that is not TLS, or where the upstream speaks first,
        keeps the address decision. Returns the bytes already read, or None
        when the connection is refused. This is an application guard: an
        encrypted client hello is refused, but a front that serves one site
        under another site's name (domain fronting) is not visible here."""
        while True:
            deadline = max(deadline, current())
            now = self.clock()
            if now >= deadline:
                raise AddressEgressError("Direct-address authority expired.")
            ready, _, _ = select.select([guest, upstream], [], [], min(1.0, deadline - now))
            if guest in ready:
                try:
                    first = guest.recv(1, socket.MSG_PEEK)
                except (BlockingIOError, InterruptedError):
                    continue
                if first != bytes([HANDSHAKE]):
                    return b""
                try:
                    hello = read_client_hello(
                        guest, deadline=min(deadline, self.clock() + CLIENT_HELLO_SECONDS),
                        clock=self.clock)
                    named = optional_server_name(hello)
                except ClientHelloUnobservable:
                    return None
                if named is None:
                    return hello
                decision = decide(policy, hostname=named, protocol="https", port=port,
                                  at=self._now())
                return hello if decision["decision"] == "allow" else None
            if upstream in ready:
                return b""

    def close(self):
        for name in ("audit", "windows", "bindings", "policies", "observations"):
            value = getattr(self, name, None)
            if name in getattr(self, "_borrowed", ()):
                setattr(self, name, None)
            elif value is not None:
                try:
                    value.close()
                finally:
                    setattr(self, name, None)
