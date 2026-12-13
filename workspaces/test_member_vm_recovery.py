"""Application tests for the member command seam, not microVM qualification."""

import asyncio
from contextlib import closing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from django.test import SimpleTestCase

from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .dispatch_queue import WorkspaceAdmission
from .desktop_gateway import publication_server
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied
from .member_vm_recovery import HOST_ACTOR, MemberVmRecovery, system_update
from .test_provider_repair import RepairHost
from .service_rpc import rpc


class RecoveryHost(RepairHost):
    def retirement_confirmed(self, state, generation):
        return (0 < generation <= state.get('last_fenced_generation', 0)
                and (state['owner']['workspace'], generation) not in self.live)


class MemberVmRecoveryFixture(ControllerAdmissionPostgreSQLFixture, SimpleTestCase):
    databases = {'default'}

    def setUp(self):
        self.fresh_controller_admission()
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        backend = RecoveryHost()
        backend.root = root
        owner = Owner(uuid4(), uuid4(), uuid4())
        store = LocalWorkspaceStore(root, backend)
        store.provision(owner, uuid4())
        store.boot(owner, uuid4(), 0)
        self.host = SimpleNamespace(owner=owner, backend=backend, store=store,
                                    path=root / 'admission.db', lock=RLock(),
                                    audit_socket='synthetic-audit', session=None,
                                    adapter=SimpleNamespace(wait_prepared=Mock()))
        self.host.controller = self.controller_source(self.host.path)
        self.host.fenced = lambda proof: backend.retirement_confirmed(store.inspect(owner), proof['generation'])
        self.host.queue = lambda: self.admission_queue(self.host.path, eligible=lambda *_: False,
            generation=lambda _: store.inspect(owner)['generation'], fenced=self.host.fenced)
        self.owner = owner.fields()
        self.actor = {'kind': 'customer', 'id': str(uuid4())}
        self.service = MemberVmRecovery({self.owner['workspace']: self.host})
        self.events = {}

        def audit(_socket, operation, **_):
            if operation['action'] == 'reserve':
                self.events.setdefault(operation['event'], {'metadata': operation['metadata'], 'outcome': None})
                self.assertEqual(self.events[operation['event']]['metadata'], operation['metadata'])
                return operation['event']
            if operation['action'] == 'finish':
                self.events[operation['event']]['outcome'] = operation['outcome']
                return True
            raise AssertionError(operation)
        self.audit_patch = patch('workspaces.service_rpc.rpc', side_effect=audit)
        self.audit_patch.start()
        self.addCleanup(self.audit_patch.stop)
        # The tree chooses the maintenance sink. These cases check the reservation before each effect against
        # an AuditSink that answers, in either tree; the open tree's NullAudit case sets the open tree itself.
        self.tree_open = self.enterContext(patch('workspaces.member_vm_recovery.open_tree', return_value=False))

    def command(self, mode, identifier=None):
        return {'mode': mode, 'command': str(identifier or uuid4()),
                'confirmation': mode.upper()}


class MemberVmRecoveryTests(MemberVmRecoveryFixture):
    def test_reset_fences_idle_running_guest_rotates_disk_and_replay_is_safe(self):
        first = self.host.store.inspect(self.host.owner)
        command = self.command('reset')
        result = self.service.execute(self.owner, self.actor, command)
        current = self.host.store.inspect(self.host.owner)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(current['state'], 'stopped')
        self.assertEqual(current['disk_generation'], first['disk_generation'] + 1)
        self.assertIn((self.owner['workspace'], first['disk_generation']), self.host.backend.retired)
        self.assertEqual(self.service.execute(self.owner, self.actor, command), result)
        self.assertEqual(self.host.store.inspect(self.host.owner)['disk_generation'], current['disk_generation'])
        self.assertEqual(len(self.events), 1)
        self.assertEqual(next(iter(self.events.values()))['outcome'], 'retired')

    def test_active_desktop_refuses_without_audit_or_disk_retirement(self):
        queue = self.admission_queue(self.host.path, eligible=lambda *_: True,
                                   generation=lambda _: self.host.store.inspect(self.host.owner)['generation'],
                                   fenced=self.host.fenced)
        queue.acquire(self.owner, 'desktop')
        queue.close()
        result = self.service.execute(self.owner, self.actor, self.command('reset'))
        self.assertEqual(result['status'], 'busy')
        self.assertEqual(self.host.store.inspect(self.host.owner)['state'], 'running')
        self.assertFalse(self.host.backend.retired)
        self.assertFalse(self.events)

    def test_repair_preserves_home_moves_base_series_and_refuses_foreign_owner(self):
        command = self.command('repair')
        result = self.service.execute(self.owner, self.actor, command)
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(self.host.backend.clones)
        self.assertEqual(self.service.execute(self.owner, self.actor, command), result)
        foreign = {**self.owner, 'subject': str(uuid4())}
        with self.assertRaises(ProviderDenied):
            self.service.execute(foreign, self.actor, self.command('reset'))
        with self.assertRaises(ProviderDenied):
            self.service.execute(self.owner, HOST_ACTOR, self.command('repair'))
        # ADR 0231: once a 26.04 image is pinned, the host moves a stopped disk
        # through Repair system before it boots again; never while it runs.
        backend, store = self.host.backend, self.host.store
        profile = backend.storage_profile
        backend.storage_profile = lambda state: (
            {**profile(state), 'base_series': 'ubuntu-26.04'} if state['image'] == 'image-2604' else profile(state))
        self.assertIsNone(self.service.move_base_series(self.host))
        before = store.boot(self.host.owner, uuid4(), store.inspect(self.host.owner)['generation'])
        backend.image_revision = 'image-2604'
        clones = len(backend.clones)
        self.assertIsNone(self.service.move_base_series(self.host))
        self.assertEqual(system_update(store, self.host.owner), {'status': 'pending', 'command': None})
        store.stop(self.host.owner, before['generation'])
        with self.assertRaisesMessage(ProviderDenied, 'Repair system'):
            store.boot(self.host.owner, uuid4(), before['generation'] + 1)
        queue = self.admission_queue(self.host.path, eligible=lambda *_: True,
                                   generation=lambda _: store.inspect(self.host.owner)['generation'],
                                   fenced=lambda proof: True)
        desktop = queue.acquire(self.owner, 'desktop')
        self.assertEqual(self.service.move_base_series(self.host)['status'], 'busy')
        queue.retire(self.owner, desktop['slot'])
        queue.close()
        # In low-space mode the host defers the move and clones nothing; the move stays pending.
        backend.disk = lambda state: Path(self.temp.name) / 'disks' / 'disk.crypt'
        with patch('workspaces.volume_space.usage', return_value=(14, 100)):
            self.assertEqual(self.service.move_base_series(self.host),
                             {'status': 'deferred', 'mode': 'repair', 'reason': 'low-space'})
        self.assertEqual((len(backend.clones), system_update(store, self.host.owner)['status']), (clones, 'pending'))
        with patch('workspaces.volume_space.usage', return_value=(15, 100)):
            moved = self.service.move_base_series(self.host)
        del backend.disk
        self.assertEqual(moved['status'], 'completed')
        after = store.inspect(self.host.owner)
        self.assertEqual((after['image'], after['storage_profile']['base_series']), ('image-2604', 'ubuntu-26.04'))
        self.assertEqual(after['repair']['binding']['actor'], HOST_ACTOR)
        self.assertEqual(len(backend.clones), clones + 1)
        self.assertIsNone(self.service.move_base_series(self.host))
        self.assertEqual(system_update(store, self.host.owner), {'status': 'completed', 'command': moved['command']})

    def test_missing_audit_capacity_prevents_reset_effect(self):
        # The tree chooses the audit sink; a commercial tree keeps the service.
        with patch('workspaces.service_rpc.rpc', side_effect=ProviderDenied('Audit capacity unavailable.')):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, self.command('reset'))
        self.assertEqual(self.host.store.inspect(self.host.owner)['state'], 'running')
        self.assertFalse(self.host.backend.retired)

    def test_lost_audit_reply_after_reset_replays_without_second_retirement(self):
        command = self.command('reset')
        calls = []

        def failed_finish(_socket, operation, **_):
            if operation['action'] == 'reserve':
                return operation['event']
            calls.append(operation)
            if len(calls) == 1:
                raise ProviderDenied('Audit reply lost.')
            return True

        with patch('workspaces.service_rpc.rpc', side_effect=failed_finish):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, command)
            generation = self.host.store.inspect(self.host.owner)['disk_generation']
            self.assertEqual(self.service.execute(self.owner, self.actor, command)['status'], 'completed')
        self.assertEqual(self.host.store.inspect(self.host.owner)['disk_generation'], generation)
        self.assertEqual(len(calls), 2)

    def test_reset_an_already_stopped_workspace(self):
        current = self.host.store.inspect(self.host.owner)
        self.host.store.stop(self.host.owner, current['generation'])
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command('reset'))['status'], 'completed')
        # In the open edition a computer that cannot boot resets with no audit socket (NullAudit).
        self.host.backend.start_failure = ProviderDenied('Diagnostic guest readiness timed out.')
        with self.assertRaises(ProviderDenied):
            self.host.store.boot(self.host.owner, uuid4(), self.host.store.inspect(self.host.owner)['generation'])
        failed = self.host.store.inspect(self.host.owner)
        damaged = self.host.store.stop(self.host.owner, failed['generation'])
        self.assertEqual(damaged['state'], 'stopped')
        self.host.audit_socket = str(Path(self.temp.name) / 'no-audit.sock')
        self.tree_open.return_value = True
        with patch('workspaces.service_rpc.rpc', side_effect=AssertionError('open audit socket call')), \
                patch('workspaces.edition.declared_edition', return_value='open'):
            self.assertEqual(self.service.execute(self.owner, self.actor, self.command('reset'))['status'], 'completed')
        self.assertEqual(self.host.store.inspect(self.host.owner)['disk_generation'], damaged['disk_generation'] + 1)
        self.assertIn((self.owner['workspace'], damaged['disk_generation']), self.host.backend.retired)

    def test_reset_from_stopped_revision_allows_fresh_desktop_and_bot_admission(self):
        from scripts.desktop_runtime import GatewayBackend
        adapter = object.__new__(GatewayBackend)
        adapter.store, adapter.backend = self.host.store, self.host.backend
        state = self.host.store.inspect(self.host.owner)
        self.host.store.stop(self.host.owner, state['generation'])
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command('reset'))['status'], 'completed')
        for kind in ('desktop', 'bot'):
            with self.subTest(kind=kind), closing(self.admission_queue(
                    self.host.path, eligible=lambda *_: True,
                    generation=adapter.admission_generation, fenced=self.host.fenced)) as queue:
                if kind == 'bot':
                    context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
                    context.update(statement_version=1, session_digest='a' * 64, permission_revision=1)
                    queue.enqueue(self.owner, str(uuid4()), context)
                claim = queue.acquire(self.owner, kind)
                def boot(_claim):
                    current = self.host.store.inspect(self.host.owner)
                    return self.host.store.boot(self.host.owner, uuid4(), current['generation'])['generation']
                prepared = queue.prepare(claim, boot, previous_fenced=adapter.preparation_fenced)
                self.assertEqual(prepared['generation'], self.host.store.inspect(self.host.owner)['generation'])
                self.host.store.stop(self.host.owner, prepared['generation'])
                queue.retire(self.owner, prepared['slot'])

    def test_restart_boot_failure_fences_and_replays_failed_receipt_after_later_boot(self):
        command = self.command('restart')
        self.host.backend.start_failure = ProviderDenied('Guest mount failed.')
        result = self.service.execute(self.owner, self.actor, command)
        self.assertEqual(result['status'], 'failed')
        stopped = self.host.store.inspect(self.host.owner)
        self.assertEqual(stopped['state'], 'stopped')
        self.assertFalse(self.host.backend.live)
        self.assertEqual(next(iter(self.events.values()))['outcome'], 'failed')
        with closing(self.host.queue()) as queue:
            self.assertIsNone(queue.workspace(self.owner)['slot'])
        self.host.backend.start_failure = None
        later = self.host.store.boot(self.host.owner, uuid4(), stopped['generation'])
        self.assertEqual(self.service.execute(self.owner, self.actor, command), result)
        self.assertEqual(self.host.store.inspect(self.host.owner), later)

    def test_reset_invalid_idle_proof_retains_claim_for_exact_reconciliation(self):
        command = self.command('reset')
        complete = WorkspaceAdmission.complete_reset
        for invalid in (-1, True, 999):
            with self.subTest(invalid=invalid):
                with patch.object(WorkspaceAdmission, 'complete_reset',
                        lambda queue, claim, stopped, *, _invalid=invalid: complete(queue, claim, lambda _: _invalid)):
                    with self.assertRaises(ProviderDenied):
                        self.service.execute(self.owner, self.actor, command)
                with closing(self.host.queue()) as queue:
                    self.assertEqual(queue.workspace(self.owner)['slot'], command['command'])
        disk = self.host.store.inspect(self.host.owner)['disk_generation']
        self.assertEqual(self.service.reconcile(self.host)['status'], 'completed')
        self.assertEqual(self.host.store.inspect(self.host.owner)['disk_generation'], disk)

    def test_reset_false_audit_acknowledgment_retains_admission(self):
        command = self.command('reset')
        original = self.audit_patch.target.rpc
        def audit(socket, operation, **_):
            if operation['action'] == 'finish':
                return False
            return original(socket, operation)
        with patch('workspaces.service_rpc.rpc', side_effect=audit):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, command)
        with closing(self.host.queue()) as queue:
            self.assertEqual(queue.workspace(self.owner)['slot'], command['command'])
        self.assertEqual(self.service.reconcile(self.host)['status'], 'completed')

    def test_failed_restart_keeps_claim_until_fencing_and_audit_confirm(self):
        command = self.command('restart')
        self.host.backend.start_failure = ProviderDenied('Guest mount failed.')
        # The predecessor stop passes; failure cleanup loses its fencing reply.
        original = self.host.backend.fence
        def fence(state):
            if state['generation'] > 1:
                raise ProviderDenied('Fence reply lost.')
            original(state)
        with patch.object(self.host.backend, 'fence', side_effect=fence):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, command)
        self.assertEqual(next(iter(self.events.values()))['outcome'], None)
        with closing(self.host.queue()) as queue:
            self.assertEqual(queue.workspace(self.owner)['slot'], command['command'])
        with patch('workspaces.service_rpc.rpc', side_effect=ProviderDenied('Audit unavailable.')):
            with self.assertRaises(ProviderDenied):
                self.service.reconcile(self.host)
        self.assertEqual(self.service.reconcile(self.host)['status'], 'failed')

    def test_restart_refuses_cleanup_of_a_conflicting_boot(self):
        command = self.command('restart')
        with patch('workspaces.service_rpc.rpc', side_effect=ProviderDenied('Audit unavailable.')):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, command)
        state = self.host.store.inspect(self.host.owner)
        self.host.store.stop(self.host.owner, state['generation'])
        self.host.store.boot(self.host.owner, uuid4(), state['generation'] + 1)
        before = self.host.store.inspect(self.host.owner)
        with self.assertRaises(ProviderDenied):
            self.service.reconcile(self.host)
        self.assertEqual(self.host.store.inspect(self.host.owner), before)

    def test_reset_and_repair_before_first_boot(self):
        owner = Owner(uuid4(), uuid4(), uuid4())
        self.host.store.provision(owner, uuid4())
        self.host.owner = owner
        self.owner = owner.fields()
        events = []
        self.service = MemberVmRecovery({self.owner['workspace']: self.host})
        with patch('workspaces.firecracker._tree_contribution', side_effect=lambda event, **kw: events.append(event)):
            self.assertEqual(self.service.execute(self.owner, self.actor, self.command('repair'))['status'], 'completed')
            self.assertNotIn('computer.reset', events)
            self.assertEqual(self.service.execute(self.owner, self.actor, self.command('reset'))['status'], 'completed')
        self.assertGreater(self.host.store.inspect(owner)['generation'], 0)
        # A completed reset notifies extensions via the neutral computer.reset event.
        self.assertEqual(events.count('computer.reset'), 1)

    def test_host_reconciles_reset_after_caller_disappears(self):
        command = self.command('reset')
        with patch('workspaces.service_rpc.rpc', side_effect=ProviderDenied('Audit unavailable.')):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, command)
        self.assertEqual(self.service.reconcile(self.host)['status'], 'completed')
        # A reset that the host keeps refusing before retirement ends as failed and frees the slot.
        refused = self.command('reset')
        before = self.host.store.inspect(self.host.owner)
        with patch.object(self.host.store, 'reset', side_effect=ProviderDenied('Backend refused.')):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, refused)
            with self.assertRaises(ProviderDenied):
                self.service.reconcile(self.host)
            self.assertEqual(self.service.execute(self.owner, self.actor, self.command('reset'))['status'], 'busy')
            with patch('workspaces.member_vm_recovery.RESET_REFUSAL_LIMIT', 0):
                self.assertEqual(self.service.reconcile(self.host)['status'], 'failed')
        self.assertEqual(self.service.execute(self.owner, self.actor, refused)['status'], 'failed')
        self.assertEqual(self.host.store.inspect(self.host.owner), before)
        self.assertEqual([event['outcome'] for event in self.events.values()], ['retired', 'failed'])
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command('reset'))['status'], 'completed')
        self.assertEqual(self.host.store.inspect(self.host.owner)['state'], 'stopped')

    def test_restart_preserves_disk_and_replay_never_restarts_a_later_guest(self):
        first = self.host.store.inspect(self.host.owner)
        command = self.command('restart')
        result = self.service.execute(self.owner, self.actor, command)
        current = self.host.store.inspect(self.host.owner)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(current['state'], 'running')
        self.assertGreater(current['generation'], first['generation'])
        self.assertEqual(current['disk_generation'], first['disk_generation'])
        self.assertEqual(current['disk_identity'], first['disk_identity'])
        self.assertFalse(self.host.backend.retired)
        self.assertFalse(self.host.backend.clones)
        self.assertFalse(self.host.backend.running(first))
        self.assertTrue(self.host.backend.running(current))
        self.host.adapter.wait_prepared.assert_called_once()
        # A later lifecycle does not make an old command stop that new guest.
        self.host.store.stop(self.host.owner, current['generation'])
        stopped = self.host.store.inspect(self.host.owner)
        later = self.host.store.boot(self.host.owner, uuid4(), stopped['generation'])
        self.assertEqual(self.service.execute(self.owner, self.actor, command), result)
        self.assertEqual(self.host.store.inspect(self.host.owner), later)
        with closing(self.host.queue()) as queue:
            self.assertIsNone(queue.workspace(self.owner)['slot'])
        self.assertEqual(len(self.events), 1)
        self.assertEqual(next(iter(self.events.values()))['outcome'], 'created')

    def test_restart_from_asleep_and_before_first_boot(self):
        state = self.host.store.inspect(self.host.owner)
        self.host.store.stop(self.host.owner, state['generation'])
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command('restart'))['status'], 'completed')
        owner = Owner(uuid4(), uuid4(), uuid4())
        self.host.store.provision(owner, uuid4())
        self.host.owner, self.owner = owner, owner.fields()
        self.service = MemberVmRecovery({self.owner['workspace']: self.host})
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command('restart'))['status'], 'completed')
        self.assertEqual(self.host.store.inspect(owner)['generation'], 1)

    def test_restart_refuses_active_desktop_and_bot_without_effect(self):
        for kind in ('desktop', 'bot'):
            with self.subTest(kind=kind):
                with closing(self.host.queue()) as queue:
                    # Use real admission rows, not a mock busy response.
                    queue.eligible = lambda *_: True
                    if kind == 'desktop':
                        queue.acquire(self.owner, 'desktop')
                    else:
                        turn = str(uuid4())
                        context = {name: str(uuid4()) for name in ('conversation', 'message', 'bot_version')}
                        context.update(statement_version=1, session_digest='a' * 64, permission_revision=1)
                        queue.enqueue(self.owner, turn, context)
                        queue.acquire(self.owner, 'bot')
                before = self.host.store.inspect(self.host.owner)
                self.assertEqual(self.service.execute(self.owner, self.actor, self.command('restart'))['status'], 'busy')
                self.assertEqual(self.host.store.inspect(self.host.owner), before)
                self.assertFalse(self.events)
                # Cleanup is fixture state only; no claim of resource fencing.
                with closing(self.host.queue()) as queue:
                    self.controller_execute('DELETE FROM controller_execution.workspaces WHERE store=%s',
                                            (self.controller_store,))

    def test_restart_audit_unavailable_and_incident_hold_have_no_effect(self):
        before = self.host.store.inspect(self.host.owner)
        with patch('workspaces.service_rpc.rpc', side_effect=ProviderDenied('Audit unavailable.')):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, self.command('restart'))
        self.assertEqual(self.host.store.inspect(self.host.owner), before)
        # The retained intent is reconciled through the same command.
        self.assertEqual(self.service.reconcile(self.host)['status'], 'completed')
        state = self.host.store.inspect(self.host.owner)
        self.host.store.stop(self.host.owner, state['generation'])
        stopped = self.host.store.inspect(self.host.owner)
        # A hold that an extension stored (docs/editions.md, an internal change: the open provider only refuses under it).
        store = self.host.store
        with store.workspace_locked(self.host.owner):
            store._save(self.host.owner, {**stopped, 'hold': {
                'id': str(uuid4()), 'owner': 'synthetic-operator', 'reason': 'preserve', 'placed_at': 1,
                'generation': stopped['generation'], 'disk_generation': stopped['disk_generation']}})
        held = store.inspect(self.host.owner)
        with self.assertRaises(ProviderDenied):
            self.service.execute(self.owner, self.actor, self.command('restart'))
        self.assertEqual(self.host.store.inspect(self.host.owner), held)

    def test_restart_lost_finish_reply_reconciles_without_a_second_boot(self):
        original = self.audit_patch.target.rpc
        lost = False
        def audit(socket, operation, **_):
            nonlocal lost
            result = original(socket, operation)
            if operation['action'] == 'finish' and not lost:
                lost = True
                raise ProviderDenied('Lost reply.')
            return result
        with patch('workspaces.service_rpc.rpc', side_effect=audit):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, self.command('restart'))
        current = self.host.store.inspect(self.host.owner)
        fresh = MemberVmRecovery({self.owner['workspace']: self.host})
        self.assertEqual(fresh.reconcile(self.host)['status'], 'completed')
        self.assertEqual(self.host.store.inspect(self.host.owner), current)
        self.assertEqual(self.host.adapter.wait_prepared.call_count, 1)

    def test_restart_lost_boot_reply_checks_existing_successor(self):
        command = self.command('restart')
        boot = self.host.store.boot
        def lost(*args, **kwargs):
            boot(*args, **kwargs)
            raise ProviderDenied('Boot reply lost.')
        with patch.object(self.host.store, 'boot', side_effect=lost):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, self.actor, command)
        running = self.host.store.inspect(self.host.owner)
        self.assertEqual(self.service.execute(self.owner, self.actor, command)['status'], 'completed')
        self.assertEqual(self.host.store.inspect(self.host.owner), running)
        self.assertEqual(self.host.adapter.wait_prepared.call_count, 1)

    def test_restart_retains_exclusion_and_reserves_audit_before_boot(self):
        def starting():
            self.assertEqual(len(self.events), 1)
            self.assertIsNone(next(iter(self.events.values()))['outcome'])
            with closing(self.host.queue()) as queue:
                queue.eligible = lambda *_: True
                with self.assertRaises(ProviderDenied):
                    queue.acquire(self.owner, 'desktop')
        self.host.backend.on_start = starting
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command('restart'))['status'], 'completed')

    def test_restart_preparation_failure_retries_exact_stopped_generation(self):
        command = self.command('restart')
        self.host.adapter.wait_prepared.side_effect = ProviderDenied('Not ready.')
        with self.assertRaises(ProviderDenied):
            self.service.execute(self.owner, self.actor, command)
        state = self.host.store.inspect(self.host.owner)
        self.assertEqual(state['state'], 'stopped')
        self.host.adapter.wait_prepared.side_effect = None
        self.assertEqual(self.service.execute(self.owner, self.actor, command)['status'], 'completed')
        self.assertEqual(self.host.store.inspect(self.host.owner)['generation'], state['generation'] + 1)

    def test_restart_fencing_failure_and_conflicting_replays_fail_closed(self):
        command = self.command('restart')
        self.host.backend.fail_fence = True
        with self.assertRaises(RuntimeError):
            self.service.execute(self.owner, self.actor, command)
        self.host.adapter.wait_prepared.assert_not_called()
        self.host.backend.fail_fence = False
        self.assertEqual(self.service.execute(self.owner, self.actor, command)['status'], 'completed')
        for actor, mode in (({'kind': 'customer', 'id': str(uuid4())}, 'restart'), (self.actor, 'reset')):
            with self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, actor, self.command(mode, command['command']))
        foreign = {**self.owner, 'tenant': str(uuid4())}
        with self.assertRaises(ProviderDenied):
            self.service.execute(foreign, self.actor, command)



class PrivateRecoveryChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_closed_trusted_command_reaches_host(self):
        with TemporaryDirectory() as root:
            service = SimpleNamespace(execute=Mock(return_value={
                'status': 'completed', 'mode': 'reset', 'command': str(uuid4())}))
            gateway = SimpleNamespace(member_vm_recovery=service)
            socket = Path(root) / 'authority.sock'
            server = await publication_server(socket, gateway, os.geteuid())
            try:
                request = {'action': 'member_vm_recovery', 'owner': {
                    key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                    'actor': {'kind': 'customer', 'id': str(uuid4())},
                    'command': {'mode': 'reset', 'command': str(uuid4()), 'confirmation': 'RESET'}}
                result = await asyncio.to_thread(rpc, socket, request)
                self.assertEqual(result['status'], 'completed')
                service.execute.assert_called_once_with(request['owner'], request['actor'], request['command'])
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, socket, {**request, 'workspace': str(uuid4())})
                self.assertEqual(service.execute.call_count, 1)
            finally:
                server.close()
                await server.wait_closed()
