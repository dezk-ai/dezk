"""Bookkeeping ledgers keep a day (ADR 0078): terminal rows age out, pending
ones stay, an old schema upgrades in place, and a purge runs before a ceiling
refuses."""
import json
from pathlib import Path
import time
from unittest import TestCase
from uuid import uuid4

from .connector_call_log import ConnectorCallLog
from .service_rpc import Server, canonical
from .firecracker import ProviderDenied
from .policy_decision import compile_policy_input, compile_terminal_outcome
from .policy_fixture_records import fixture_policy_store
from .retention import PURGE_INTERVAL_SECONDS, RETENTION_SECONDS, RetainedLedger

def later():
    """A moment past the retention window for every row written before this call.
    Computed per use: the CI runner imports every test module at discovery and
    runs this one minutes later, so a module-level constant was older than the
    rows and nothing purged (2026-09-19)."""
    return time.time() + RETENTION_SECONDS + 60


class PublicationAuditRetentionTests(TestCase):
    """A retained ledger's service actions. The custody audit store's purge before its ceiling, the publication
    ledger that filled on 2026-09-18, is in workspaces/test_custody.py (docs/editions.md)."""

    def test_service_actions_reach_a_core_with_maintain_and_never_raise(self):
        calls = []

        class Core(RetainedLedger):
            def purge(self, now=None):
                calls.append(now)
                raise RuntimeError('purge failed')

        server = Server.__new__(Server)
        server.core = Core()
        server.service_actions()  # logged, not raised
        self.assertEqual(len(calls), 1)
        server.core = object()
        server.service_actions()


class PolicyDecisionRetentionTests(TestCase):
    def setUp(self):
        self.store = fixture_policy_store(capacity=2)
        self.addCleanup(self.store.close)
        self.owner = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}

    def value(self, request):
        return compile_policy_input(
            owner=self.owner, generation=2, run=str(uuid4()), dispatch=str(uuid4()), request=request,
            operation_class='tool', operation='records.read', arguments={'id': 'one'},
            destination=None, audience=None, ceiling=['records:read'], required_capability='records:read',
            restriction_revision=3, current_restriction_revision=3, policy_revisions={'company': 4},
            current_policy_revisions={'company': 4}, policy_effect='allow',
            evaluated_at=100.0, reevaluate_at=110.0, expires_at=120.0)

    def finished(self):
        request = str(uuid4())
        value = self.value(request)
        self.store.decide(request, value)
        self.store.finish(request, value, compile_terminal_outcome(
            state='confirmed', result={'status': 200}, evidence={'request': request}))
        return request


    def test_a_purge_runs_before_the_ceiling_refuses(self):
        done, other = self.finished(), self.finished()
        refused = str(uuid4())
        with self.assertRaisesRegex(ProviderDenied, 'capacity'):
            self.store.reserve(refused, self.value(refused))
        # Records that name no window, as the controller, model worker and browser ones, keep a day.
        self.store.records.rows[done]['recorded_at'] = time.time() - 3601
        with self.assertRaisesRegex(ProviderDenied, 'capacity'):
            self.store.reserve(refused, self.value(refused))
        self.store.records.rows[done]['recorded_at'] = time.time() - RETENTION_SECONDS - 1
        request = str(uuid4())
        self.store.reserve(request, self.value(request))
        self.assertEqual(set(self.store.records.rows), {other, request})
        # ADR 0078 amendment of 2026-11-11: the content delivery policy records purge every five minutes;
        # the other policy records keep the hourly purge.
        from .browser_execution_records import BrowserPolicyRecords
        from .content_delivery_postgresql import PostgreSQLDeliveryPolicyRecords
        from .controller_admission_postgresql import ControllerPolicyRecords
        from .model_worker_store_postgresql import PostgreSQLPolicyRecords
        from .policy_decision import PolicyDecisionStore
        def policy(records_class):
            core = PolicyDecisionStore.__new__(PolicyDecisionStore)
            core.records = records_class.__new__(records_class)
            return core
        for core, interval in ((policy(PostgreSQLDeliveryPolicyRecords), 300),
                               *((policy(other), 3600) for other in (ControllerPolicyRecords, PostgreSQLPolicyRecords,
                                                                     BrowserPolicyRecords, type(self.store.records)))):
            purges = []
            core.purge = purges.append
            for moment in (1000.0, 1000.0 + interval - 1, 1000.0 + interval + 1):
                core.maintain(moment)
            self.assertEqual(purges, [1000.0, 1000.0 + interval + 1], type(core.records if hasattr(core, 'records') else core))
        # Stores of one ledger in a process share its purge time, so a store that the controller opens
        # for each dispatch tick does not purge at once.
        from types import SimpleNamespace as Records
        shared = Records(ledger_key=('controller_execution.policy_decisions', str(uuid4())))
        purges = []
        for moment in (5000.0, 5001.0, 5000.0 + 3601):
            tick = PolicyDecisionStore.__new__(PolicyDecisionStore)
            tick.records, tick.purge = shared, purges.append
            tick.maintain(moment)
        self.assertEqual(purges, [5000.0, 5000.0 + 3601])
        # ADR 0227 amendment "ceiling check cadence": a ledger that purges at its ceiling checks it once
        # in each hundredth of its ceiling of writes, and at each write while it is full; one that does not
        # purge at its ceiling checks at each write.
        class Ledger:
            room = True
            def __init__(self):
                self.probes = 0
            def policy_capacity_available(self, capacity):
                self.probes += 1
                return self.room
            def policy_purge(self, cutoff):
                return 0
        class TurnLedger(Ledger):
            def policy_purge_oldest(self, limit, cutoff):
                return 0
        # Turn ledger: a new object probes at its first write, and with room at the 11th and 21st (3); full,
        # the next check comes 5 writes later and then each write probes before and after each purge
        # (3 + 19 * 3 = 60, total 63); with room again, the first write probes once and the count starts
        # over (1 + 2, total 66). Other records probe at each write: once with room, twice when full.
        for records, probes in ((TurnLedger(), [3, 63, 66]), (Ledger(), [25, 75, 100])):
            core = PolicyDecisionStore.__new__(PolicyDecisionStore)
            core.records, core.capacity, seen = records, 1000, []
            for room in (True, False, True):
                records.room = room
                for _ in range(25):
                    core._capacity_available()
                seen.append(records.probes)
            self.assertEqual(seen, probes, type(records).__name__)
