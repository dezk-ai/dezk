"""Identity-free guest observation reports for the authenticated worker channel."""

import time

from .protocol import canonical_json


class GuestObservationSensor:
    """Report bounded worker lifecycle observations without naming host identity."""

    def __init__(self, connection, *, sequence_start=1, wall=time.time):
        if type(sequence_start) is not int or sequence_start < 1:
            raise ValueError("Invalid observation sequence start.")
        self.connection = connection
        self.wall = wall
        self.started_at = wall()
        self.sequence = sequence_start - 1
        self.reported = False
        self.stopped = False

    def _send(self, round_number, observations):
        self.sequence += 1
        report = {
            "operation": "model.observation",
            "schema": 2,
            "round": round_number,
            "sequence": self.sequence,
            "sensor_started_at": self.started_at,
            "observations": observations,
        }
        self.connection.sendall(canonical_json(report) + b"\n")
        self.reported = True
        return self.sequence

    def round(self, round_number):
        now = self.wall()
        detail = "sensor started; model round requested" if not self.reported else "model round requested"
        return self._send(round_number, [{"kind": "sensor", "at": now, "detail": detail}])

    def report_plugins(self, round_number, loads):
        """ADR 0096: whether each offered company plugin loaded, as this guest saw it."""
        now = self.wall()
        return self._send(round_number, [{"kind": "plugin", "at": now, "detail": f"{outcome} {name} {revision}"}
                                         for name, revision, outcome in loads])

    def stop(self, round_number):
        if self.stopped:
            return self.sequence
        self.stopped = True
        return self._send(round_number, [{
            "kind": "exit", "at": self.wall(), "detail": "worker turn stopped",
        }])
