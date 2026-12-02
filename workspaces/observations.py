"""Guest observations and collection gaps under ADR 0036.

A sensor inside the guest reports bounded batches over the authenticated channel.
This ledger records each batch as a guest observation bound to one admitted worker
generation, and records a gap whenever the host can tell that reports are missing:
the sensor never started, a sequence skipped, a round went silent, the sensor
stopped, the channel closed, or a batch was rejected.

A gap record is trusted service evidence: it states what the host did not receive.
The absence of a gap is not a claim that the sensor saw everything, only that the
host saw a consistent sequence. Nothing here promotes an observation to host
evidence, and no observation content is interpreted.

Operations whose review depends on knowing what ran are withheld while a gap is
open. The gap does not revoke authority; policy and admission do that.
"""
from copy import deepcopy
import json
import time

from .firecracker import ProviderDenied
from .identifiers import canonical_uuid
from .model_protocol import validate_observation_batch

GAP_STATES = ("open", "accepted", "closed")
# Operation classes and whether an open gap withholds them, from ADR 0036.
PERMITTED_WITH_GAP = {
    "model-turn": True,
    "guest-tool": True,
    "host-read": True,
    "external-write": False,
    "cascading-write": False,
    "promotion": False,
}
REVIEWER_LIMIT = 320


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f"Invalid observation {what}.")


def _generation(value):
    if type(value) is not int or not 1 <= value <= 2**31:
        raise ProviderDenied("Invalid observation generation.")
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class ObservationLedger:
    """Durable guest observations and gap records for one host.

    `admit` registers an admitted worker generation with its boot time and the
    readiness budget its sensor has to report first. `record` takes a batch from
    the guest bound to the trusted generation and run. `round_complete` and `stop`
    are host lifecycle calls that detect silence. `permits` answers the action
    table for one operation class.
    The records are the model ledger PostgreSQL records of one worker run.
    No SQLite ledger exists.
    """

    @classmethod
    def from_records(cls,records,*,clock=time.time):
        result=cls.__new__(cls);result.records=records;result.clock=clock
        return result

    def close(self):
        self.records.close()

    # Registration and lifecycle

    def admit(self, generation, run, *, readiness_budget=30.0, booted_at=None,
              sensor_expected=True):
        """Register an admitted generation and say whether a sensor is expected of it.

        `sensor_expected=False` is the honest state of a deployment whose guest image
        carries no sensor: silence is then not a gap, because nothing was ever asked
        to report. Recording that is the difference between a ledger that can be
        turned on before the sensor exists and one that would withhold every external
        write from every worker on the day it is wired.
        """
        generation, run = _generation(generation), _uuid(run, "run")
        if type(readiness_budget) not in (int, float) or not 0 < readiness_budget <= 3600:
            raise ProviderDenied("Invalid observation readiness budget.")
        if type(sensor_expected) is not bool:
            raise ProviderDenied("Invalid observation sensor expectation.")
        booted = self.clock() if booted_at is None else booted_at
        if type(booted) not in (int, float):
            raise ProviderDenied("Invalid observation boot time.")
        with self.records.transaction():
            existing = self.records.generation(generation)
            if existing is not None:
                if ((existing["run"], existing["readiness_budget"], bool(existing["sensor_expected"]))
                        != (run, float(readiness_budget), sensor_expected)):
                    raise ProviderDenied("Conflicting observation generation.")
                return generation
            self.records.insert_generation((generation, run, float(booted), float(readiness_budget),int(sensor_expected)))
        return generation

    def sensor_expected(self, generation):
        return bool(self._generation_row(_generation(generation))["sensor_expected"])

    def next_sequence(self, generation):
        """Return the next guest sequence for an authenticated reconnect."""
        generation = _generation(generation)
        self._generation_row(generation)
        top = self._last_sequence(generation)
        return 1 if top is None else top + 1

    def _generation_row(self, generation):
        row = self.records.generation(generation)
        if row is None:
            raise ProviderDenied("Unknown observation generation.")
        return row

    def _gap(self, generation, kind, detail, *, state="open"):
        """Record one gap; identical open gaps are not duplicated."""
        encoded = canonical(detail)
        with self.records.transaction():
            existing = self.records.open_gap((generation, kind, encoded))
            if existing is not None:
                return existing["id"]
            return self.records.insert_gap((generation, kind, encoded, state, self.clock()))

    # Guest reports

    def record(self, generation, run, batch):
        """Record one guest batch bound to the trusted generation and run.

        A batch that fails validation or binding is refused and recorded as
        `gap:rejected` with a reason class only; the payload is never stored.
        """
        generation, run = _generation(generation), _uuid(run, "run")
        row = self._generation_row(generation)
        if row["run"] != run:
            self._gap(generation, "rejected", {"reason": "binding"})
            raise ProviderDenied("Observation batch binding denied.")
        try:
            value = validate_observation_batch(batch)
        except ProviderDenied:
            self._gap(generation, "rejected", {"reason": "malformed"})
            raise ProviderDenied("Observation batch malformed.") from None
        if value["generation"] != generation or value["run"] != run:
            self._gap(generation, "rejected", {"reason": "binding"})
            raise ProviderDenied("Observation batch binding denied.")
        sequence, round_number = value["sequence"], value["round"]
        rejection=None
        with self.records.transaction():
            row=self._generation_row(generation)
            existing=self.records.batch((generation,sequence))
            if existing is not None:
                if existing['round_number']==round_number and existing['observations']==canonical(value['observations']):
                    return sequence
                rejection='Conflicting observation batch.'
            highest=self.records.last_sequence(generation)
            expected=1 if highest is None else highest+1
            if rejection is None and sequence<expected:
                rejection='Stale observation sequence.'
            late=bool(row['fenced'])
            if rejection is None:
                self.records.insert_batch((generation,sequence,round_number,value['sensor_started_at'],
                    canonical(value['observations']),self.clock(),int(late)))
        if rejection is not None:
            # Rejection evidence must survive the refused batch operation.
            self._gap(generation,'rejected',{'reason':'replay'})
            raise ProviderDenied(rejection)
        if sequence > expected:
            # The host cannot recover what it never received; the range is the record.
            self._gap(generation, "missing", {"from": expected, "to": sequence - 1})
        if late:
            # An observation after the fence is linked, never merged into the live run.
            self._gap(generation, "channel", {"after_fence_sequence": sequence}, state="closed")
        else:
            self._close_silence(generation, round_number)
        return sequence

    def _close_silence(self, generation, round_number):
        with self.records.transaction():
            self.records.close_silence((self.clock(), generation, canonical({"round": round_number})))

    def round_complete(self, generation, round_number):
        """Called by the host when a model round ends; silence for the round is a gap."""
        generation = _generation(generation)
        row = self._generation_row(generation)
        if type(round_number) is not int or round_number < 1:
            raise ProviderDenied("Invalid observation round.")
        if not row["sensor_expected"]:
            return None  # Nothing was asked to report, so silence is not a gap.
        seen = self.records.round_count((generation, round_number))
        if seen:
            return None
        if self._first_batch(generation) is None and not self._budget_expired(row):
            return None  # The sensor still has its readiness budget.
        return self._gap(generation, "silent", {"round": round_number})

    def _first_batch(self, generation):
        return self.records.first_sequence(generation)

    def _budget_expired(self, row):
        return self.clock() - row["booted_at"] > row["readiness_budget"]

    def readiness_check(self, generation):
        """Record `gap:absent` once the readiness budget passes with no batch."""
        generation = _generation(generation)
        row = self._generation_row(generation)
        if (not row["sensor_expected"] or self._first_batch(generation) is not None
                or not self._budget_expired(row)):
            return None
        return self._gap(generation, "absent", {"readiness_budget": row["readiness_budget"]})

    def sensor_stopped(self, generation, *, last_sequence=None):
        """The guest reported its sensor exited before the worker stopped."""
        generation = _generation(generation)
        self._generation_row(generation)
        top = self._last_sequence(generation) if last_sequence is None else last_sequence
        return self._gap(generation, "stopped", {"last_sequence": top})

    def _last_sequence(self, generation):
        return self.records.last_sequence(generation)

    def stop(self, generation, *, final_sequence=None, channel_lost=False, fence_outcome=None):
        """Fence the generation and record what the stop shows was never received."""
        generation = _generation(generation)
        row = self._generation_row(generation)
        with self.records.transaction():
            self.records.fence_generation(generation)
        recorded = []
        top = self._last_sequence(generation)
        if not row["sensor_expected"]:
            pass  # No sensor was asked for; only an explicit channel loss is a gap.
        elif top is None:
            recorded.append(self._gap(generation, "absent", {"readiness_budget": row["readiness_budget"]}))
        elif final_sequence is not None and top < final_sequence:
            recorded.append(self._gap(generation, "missing", {"from": top + 1, "to": final_sequence}))
        elif final_sequence is None:
            recorded.append(self._gap(generation, "stopped", {"last_sequence": top}))
        if channel_lost:
            recorded.append(self._gap(generation, "channel", {"fence_outcome": fence_outcome or "unknown"}))
        return recorded

    # Evidence and the action table

    def gaps(self, generation, *, state=None):
        generation = _generation(generation)
        if state is not None and state not in GAP_STATES:
            raise ProviderDenied("Invalid observation gap state.")
        return [{"id": row["id"], "kind": row["kind"], "detail": json.loads(row["detail"]),
                 "state": row["state"], "recorded_at": row["recorded_at"],
                 "reviewer": row["reviewer"], "class": "trusted-service-evidence"}
                for row in self.records.gaps(generation,state)]

    def open_gaps(self, generation):
        return self.gaps(generation, state="open")

    def accept(self, generation, gap_id, reviewer):
        """A reviewer accepts one open gap explicitly, which unblocks withheld classes."""
        generation = _generation(generation)
        if not isinstance(reviewer, str) or not reviewer or len(reviewer.encode()) > REVIEWER_LIMIT:
            raise ProviderDenied("Invalid observation gap reviewer.")
        with self.records.transaction():
            row = self.records.gap((gap_id, generation))
            if row is None:
                raise ProviderDenied("Unknown observation gap.")
            if row["state"] != "open":
                return False
            self.records.accept_gap((reviewer, self.clock(), gap_id))
        return True

    def permits(self, generation, operation_class):
        """Whether one operation class may proceed given the generation's open gaps."""
        if operation_class not in PERMITTED_WITH_GAP:
            raise ProviderDenied("Unknown observation operation class.")
        if PERMITTED_WITH_GAP[operation_class]:
            return True
        return not self.open_gaps(generation)

    def require(self, generation, operation_class):
        if not self.permits(generation, operation_class):
            raise ProviderDenied("Observation collection gap withholds this operation.")
        return True

    def observations(self, generation):
        """Recorded guest observations, each labelled with its evidence class."""
        return [{"sequence": row["sequence"], "round": row["round_number"],
                 "sensor_started_at": row["sensor_started_at"], "late": bool(row["late"]),
                 "observations": json.loads(row["observations"]), "received_at": row["received_at"],
                 "class": "guest-observation"}
                for row in self.records.batches(_generation(generation))]
