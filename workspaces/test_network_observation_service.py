"""The observation report socket and client (ADR 0120 observe mode)."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from uuid import uuid4

from .service_rpc import serve
from .firecracker import ProviderDenied
from .network_observation import NetworkObservationClient, NetworkObservationService
from .network_observation import observation_key


NOW = 2_000_000_000
DIGEST = "b" * 64


class FakeObservationStore:
    """An in-process store for the socket and service tests; the PostgreSQL store has its own tests."""

    def __init__(self):
        self.rows = {}

    def record(self, *, tenant, subject, policy_revision, policy_digest, kind, destination, reason, now):
        key = observation_key(tenant=tenant, subject=subject, policy_revision=policy_revision,
                              policy_digest=policy_digest, kind=kind, destination=destination, reason=reason)
        count, first, _last = self.rows.get(key, (0, now, now))
        self.rows[key] = (count + 1, first, now)
        return 'recorded'

    def record_batch(self, entries):
        for key, (added, first, last) in entries.items():
            count, old_first, old_last = self.rows.get(key, (0, first, last))
            self.rows[key] = (count + added, min(first, old_first), max(last, old_last))
        return {key: 'recorded' for key in entries}

    def report(self, tenant, *, policy_revision, since, limit=500):
        if type(policy_revision) is not int or policy_revision < 1:
            raise ProviderDenied('Invalid observation policy revision.')
        rows = [dict(subject=key[1], kind=key[4], destination=key[5], reason=key[6], count=count,
                     first_seen=first, last_seen=last)
                for key, (count, first, last) in self.rows.items()
                if key[0] == tenant and key[2] == policy_revision and last >= since]
        rows.sort(key=lambda row: (-row['count'], row['destination'], row['subject'], row['kind'], row['reason']))
        return {'rows': rows[:limit], 'overflow': 0, 'rows_total': len(rows)}

    def expire(self, before):
        return 0

    def close(self):
        pass


class NetworkObservationServiceTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.store = FakeObservationStore()
        self.tenant = str(uuid4())
        self.subject = str(uuid4())
        self.store.record(tenant=self.tenant, subject=self.subject, policy_revision=2, policy_digest=DIGEST,
                          kind="hostname", destination="docs.example.com", reason="restricted", now=NOW)
        self.clock = lambda: NOW + 10
        self.service = NetworkObservationService(self.store, reader_uids=frozenset({os.getuid()}), clock=self.clock)

    def test_only_a_reader_uid_and_the_closed_report_request_are_answered(self):
        request = {"action": "report", "tenant": self.tenant, "policy_revision": 2, "since": NOW}
        self.assertEqual(self.service.handle(request, os.getuid())["rows"][0]["destination"], "docs.example.com")
        for bad_request, uid in (
                (request, os.getuid() + 1),
                ({**request, "action": "record"}, os.getuid()),
                ({**request, "extra": 1}, os.getuid()),
                ({"action": "report", "tenant": self.tenant}, os.getuid()),
                ("report", os.getuid())):
            with self.subTest(request=bad_request, uid=uid), self.assertRaises(ProviderDenied):
                self.service.handle(bad_request, uid)


    def test_the_client_reads_through_the_socket_and_reports_unavailability_as_denial(self):
        path = self.root / "observation.sock"
        server = serve(path, self.service)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()

        def stop():
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()
        self.addCleanup(stop)
        client = NetworkObservationClient(path, os.getuid())
        report = client.report(self.tenant, policy_revision=2, since=NOW)
        self.assertEqual((report["rows_total"], report["overflow"], report["rows"][0]["count"]), (1, 0, 1))
        with self.assertRaises(ProviderDenied):
            client.report(self.tenant, policy_revision=0, since=NOW)
        with self.assertRaises(ProviderDenied):
            NetworkObservationClient(self.root / "absent.sock", os.getuid()).report(
                self.tenant, policy_revision=2, since=NOW)
        with self.assertRaises(ProviderDenied):
            NetworkObservationClient(path, os.getuid() + 1).report(self.tenant, policy_revision=2, since=NOW)
