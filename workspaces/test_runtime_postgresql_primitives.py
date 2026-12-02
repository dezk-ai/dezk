"""Profile import independence and the retained shared admission objects."""
import itertools
from pathlib import Path
import os
import pickle
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from . import (model_ledger_database, network_observation_database,
               runtime_postgresql_primitives, runtime_postgresql_profile)
from .firecracker import ProviderDenied
from .hostname_state import HostnameConnectionFactory, hostname_slot_budget
from .runtime_postgresql_profile import BoundedServiceConnectionFactory
from .test_network_observation_database import ObservationProfileFixture


class ProfilePrimitiveCompatibilityTests(ObservationProfileFixture, SimpleTestCase):

    def test_five_slot_budgets_share_admission_and_hostname_factories_refuse_nested_transactions(self):
        # One slot holds one connection. A hostname factory refuses a
        # transaction nested in this thread's own open transaction at once and
        # takes no slot for it. A factory without the setting, and a new outer
        # in another thread, still wait the bounded time and refuse.
        class Connection:
            def attach_slot(self, descriptor, release):
                self.slot, self.release = descriptor, release

            def close(self):
                if self.slot is not None:
                    self.release(self.slot)
                self.slot = None

        def factory(refuse):
            value = BoundedServiceConnectionFactory.__new__(BoundedServiceConnectionFactory)
            value.profile = SimpleNamespace(database='db', user='role', password='secret', host='127.0.0.1',
                                            port=5432, sslrootcert=str(self.ca))
            value.expected_uid, value.application_name = os.geteuid(), 'synthetic-nested'
            value.refusal, value.failure_type, value.refuse_nested = 'Nested refusal.', ProviderDenied, refuse
            value.budget = runtime_postgresql_primitives.ObservationConnectionBudget(str(self.budget_path))
            self.addCleanup(value.budget.close)
            return value

        self.assertTrue(HostnameConnectionFactory.refuse_nested)
        guarded, plain = factory(True), factory(False)
        other = plain.budget.acquire()
        clock = SimpleNamespace(monotonic=Mock(side_effect=itertools.count(0, 0.6)), sleep=Mock())
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(runtime_postgresql_profile, '_ca'), \
                patch.object(runtime_postgresql_primitives, 'time', clock), \
                patch.object(runtime_postgresql_profile._BudgetedConnection, 'connect',
                             side_effect=lambda **kwargs: Connection()), \
                self.assertLogs('workspaces.runtime_postgresql_profile', level='WARNING') as logs:
            outer = guarded.transaction_connection()
            self.assertIsNotNone(outer.slot)
            with self.assertRaisesMessage(ProviderDenied, 'Nested refusal.'):
                guarded.transaction_connection()
            clock.sleep.assert_not_called()
            outer.close()
            guarded.transaction_ended()
            self.assertNotIn(guarded, guarded._depths())
            outer = plain.transaction_connection()
            with self.assertRaisesMessage(ProviderDenied, 'Nested refusal.'):
                plain.transaction_connection()
            outer.close()
            plain.transaction_ended()
            first = guarded.transaction_connection()
            self.assertIsNotNone(first.slot)
            refused = []
            def other_thread():
                try:
                    guarded.transaction_connection()
                except ProviderDenied:
                    refused.append(True)
            thread = threading.Thread(target=other_thread)
            thread.start()
            thread.join()
            self.assertEqual(refused, [True])
            first.close()
            guarded.transaction_ended()
        self.assertEqual([line.split('phase=')[1].split()[0] for line in logs.output],
                         ['nested-transaction', 'connection-budget', 'connection-budget'])
        os.close(other)

        for index in range(2, 5):
            (self.budget_path / str(index)).touch(mode=0o600)
        first = runtime_postgresql_primitives.ObservationConnectionBudget(
            str(self.budget_path), slots=None, max_slots=5)
        self.addCleanup(first.close)
        second = network_observation_database.ObservationConnectionBudget(
            str(self.budget_path), slots=None, max_slots=5)
        self.addCleanup(second.close)
        # The bounded waits use a synthetic clock, so the test takes no real second.
        clock = SimpleNamespace(monotonic=Mock(side_effect=itertools.count(0, 0.6)), sleep=Mock())
        with patch.object(runtime_postgresql_primitives, 'time', clock):
            held = [first.acquire() for _ in range(5)]
            try:
                with self.assertRaisesMessage(ProviderDenied, network_observation_database.REFUSAL):
                    second.acquire()
                os.close(held.pop())
                held.append(second.acquire())
                first.close()
                # Closing the directory does not release already acquired slot locks.
                with self.assertRaisesMessage(ProviderDenied, network_observation_database.REFUSAL):
                    second.acquire()
            finally:
                for descriptor in held:
                    os.close(descriptor)
            descriptor = second.acquire()
            os.close(descriptor)
        # A thread that waits for a slot sleeps until a release in this process wakes it,
        # instead of scanning every slot file every 10 ms.
        held = [second.acquire() for _ in range(5)]
        opened, scanned, woken = [], second._open, threading.Event()
        with patch.object(second, 'poll_seconds', 30), patch.object(
                second, '_open', side_effect=lambda index: opened.append(index) or scanned(index)):
            waiter = threading.Thread(target=lambda: (held.append(second.acquire()), woken.set()), daemon=True)
            waiter.start()
            self.assertFalse(woken.wait(0.2))
            second.release(held.pop(0))
            self.assertTrue(woken.wait(2))
        self.assertLessEqual(len(opened), 10)
        for descriptor in held:
            os.close(descriptor)
        # A slot that another process frees after more than 1 s still reaches a hostname caller,
        # where the default bounded wait refuses. The synthetic clock advances 0.6 s on each read.
        for index in range(2, 5):
            (self.budget_path / str(index)).unlink()
        for budget, admitted in ((runtime_postgresql_primitives.ObservationConnectionBudget(str(self.budget_path)), False),
                                 (hostname_slot_budget(runtime_postgresql_primitives.ObservationConnectionBudget(
                                     str(self.budget_path))), True)):
            self.addCleanup(budget.close)
            held = [budget.acquire() for _ in range(2)]
            reads = itertools.count()
            clock = SimpleNamespace(monotonic=lambda: next(reads) * 0.6, sleep=Mock())
            with patch.object(runtime_postgresql_primitives, 'time', clock), patch.object(
                    budget.freed.condition, 'wait', side_effect=lambda *_: held and next(reads) > 3 and os.close(held.pop())):
                if admitted:
                    os.close(budget.acquire())
                else:
                    with self.assertRaises(ProviderDenied):
                        budget.acquire()
            for descriptor in held:
                os.close(descriptor)
