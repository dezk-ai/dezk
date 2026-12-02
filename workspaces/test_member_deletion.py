"""ADR 0150 slice 2: freeing a deleted member's computer. Application tests, not microVM qualification."""

import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import uuid4

from django.test import SimpleTestCase

from .service_rpc import rpc
from .desktop_gateway import publication_server
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied
from .member_deletion import MemberDeletion
from .test_member_vm_recovery import RecoveryHost


class MemberDeletionTests(SimpleTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.backend = RecoveryHost()
        self.backend.root = root
        self.subject = Owner(uuid4(), uuid4(), uuid4())
        self.store = LocalWorkspaceStore(root, self.backend)
        self.store.provision(self.subject, uuid4())
        self.store.boot(self.subject, uuid4(), 0)
        self.owner = self.subject.fields()
        self.actor = {'kind': 'customer', 'id': str(uuid4())}
        self.hosts = {}
        self.service = MemberDeletion(self.store, self.hosts)

    def command(self, identifier=None, confirmation='DELETE'):
        return {'command': str(identifier or uuid4()), 'confirmation': confirmation}

    def stop(self):
        state = self.store.inspect(self.subject)
        self.store.stop(self.subject, state['generation'])

    def test_a_running_computer_is_busy_and_a_stopped_one_is_deleted_once(self):
        command = self.command()
        self.assertEqual(self.service.execute(self.owner, self.actor, command)['status'], 'busy')
        self.assertFalse(self.backend.retired)
        self.stop()
        self.assertEqual(self.service.execute(self.owner, self.actor, command),
                         {'status': 'completed', 'command': command['command']})
        self.assertEqual(self.store.inspect(self.subject)['state'], 'deleted')
        self.assertIn((self.owner['workspace'], 1), self.backend.retired)
        retired = set(self.backend.retired)
        # A replay, or a second command after the first freed it, retires nothing more.
        self.assertEqual(self.service.execute(self.owner, self.actor, command)['status'], 'completed')
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command())['status'], 'completed')
        self.assertEqual(self.backend.retired, retired)


    def test_a_never_provisioned_computer_has_nothing_to_free(self):
        other = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.assertEqual(self.service.execute(other, self.actor, self.command())['status'], 'absent')

    def test_a_chat_host_is_locked_and_retired_and_must_match_the_owner(self):
        host = SimpleNamespace(owner=self.subject, lock=RLock(), retired=False)
        self.hosts[self.owner['workspace']] = host
        with self.assertRaises(ProviderDenied):
            self.service.execute({**self.owner, 'subject': str(uuid4())}, self.actor, self.command())
        self.stop()
        self.assertEqual(self.service.execute(self.owner, self.actor, self.command())['status'], 'completed')
        self.assertTrue(host.retired)

    def test_the_directory_may_free_a_computer_after_its_wait(self):
        self.stop()
        result = self.service.execute(self.owner, {'kind': 'system', 'id': 'directory'}, self.command())
        self.assertEqual(result['status'], 'completed')
        with self.assertRaises(ProviderDenied):
            self.service.execute(self.owner, {'kind': 'system', 'id': 'operator'}, self.command())

    def test_commands_and_actors_are_closed(self):
        self.stop()
        for actor, command in ((self.actor, self.command(confirmation='RESET')),
                               (self.actor, {'command': 'nope', 'confirmation': 'DELETE'}),
                               (self.actor, {**self.command(), 'extra': 1}),
                               ({'kind': 'operator', 'id': str(uuid4())}, self.command()),
                               ({'kind': 'customer', 'id': 'nobody'}, self.command())):
            with self.subTest(actor=actor, command=command), self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, actor, command)
        self.assertFalse(self.backend.retired)
        # An operator retires a stopped computer: only an operator actor and a closed mode are accepted.
        operator = {'kind': 'operator', 'id': 'operator:ops.admin'}
        for actor, mode in ((self.actor, 'reset'), (operator, 'erase'), ({'kind': 'operator', 'id': 'a b'}, 'delete')):
            with self.subTest(actor=actor, mode=mode), self.assertRaises(ProviderDenied):
                self.service.execute(self.owner, actor, self.command(), mode)
        self.assertFalse(self.backend.retired)
        # Reset retires the old disk key and leaves a stopped computer with a new disk; delete then frees it,
        # and a deleted computer has no disk to renew.
        before = self.store.inspect(self.subject)
        reset = self.command()
        self.assertEqual(self.service.inspect(self.owner, operator, reset, 'reset')['status'], 'ready')
        self.assertEqual(self.service.execute(self.owner, operator, reset, 'reset')['status'], 'completed')
        after = self.store.inspect(self.subject)
        self.assertEqual((after['state'], after['disk_generation']), ('stopped', before['disk_generation'] + 1))
        self.assertIn((self.owner['workspace'], before['disk_generation']), self.backend.retired)
        self.assertEqual(self.service.inspect(self.owner, operator, reset, 'reset')['status'], 'completed')
        self.assertEqual(self.service.execute(self.owner, operator, self.command(), 'delete')['status'], 'completed')
        self.assertEqual(self.store.inspect(self.subject)['state'], 'deleted')
        self.assertEqual(self.service.execute(self.owner, operator, self.command(), 'reset')['status'], 'busy')

    def test_inspection_never_deletes_and_completed_original_requires_no_backend_call(self):
        from unittest.mock import patch
        command = self.command()
        self.assertEqual(self.service.inspect(self.owner, self.actor, command)['status'], 'busy')
        self.stop()
        path = self.store._path(self.subject)
        before = path.read_bytes()
        with patch.object(self.store.backend, 'retire_disk', side_effect=AssertionError('Inspection performed an effect')):
            self.assertEqual(self.service.inspect(self.owner, self.actor, command)['status'], 'ready')
        self.assertEqual(path.read_bytes(), before)
        self.service.execute(self.owner, self.actor, command)
        before = path.read_bytes()
        with patch.object(self.store.backend, 'retire_disk', side_effect=AssertionError('Inspection repeated retirement')):
            self.assertEqual(self.service.inspect(self.owner, self.actor, command),
                             {'status': 'completed', 'command': command['command']})
            self.assertEqual(self.service.inspect(self.owner, self.actor, self.command())['status'], 'busy')
        self.assertEqual(path.read_bytes(), before)


    def test_inspection_of_absent_owner_and_invalid_or_conflicting_bindings(self):
        other = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.assertEqual(self.service.inspect(other, self.actor, self.command())['status'], 'absent')
        with self.assertRaises(ProviderDenied):
            self.service.inspect(self.owner, self.actor, self.command(confirmation='RESET'))
        with self.assertRaises(ProviderDenied):
            self.service.inspect({**self.owner, 'tenant': str(uuid4())}, self.actor, self.command())


class PrivateDeletionChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_closed_command_reaches_the_host(self):
        with TemporaryDirectory() as root:
            service = SimpleNamespace(execute=Mock(return_value={'status': 'completed', 'command': str(uuid4())}),
                                      inspect=Mock(return_value={'status': 'busy', 'command': str(uuid4())}))
            gateway = SimpleNamespace(member_deletion=service)
            socket = Path(root) / 'authority.sock'
            server = await publication_server(socket, gateway, os.geteuid())
            try:
                request = {'action': 'member_delete', 'owner': {
                    key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                    'actor': {'kind': 'customer', 'id': str(uuid4())},
                    'command': {'command': str(uuid4()), 'confirmation': 'DELETE'}}
                result = await asyncio.to_thread(rpc, socket, request)
                self.assertEqual(result['status'], 'completed')
                inspected = await asyncio.to_thread(rpc, socket, {**request, 'action': 'member_delete_inspect'})
                self.assertEqual(inspected['status'], 'busy')
                service.inspect.assert_called_once_with(request['owner'], request['actor'], request['command'])
                service.execute.assert_called_once_with(request['owner'], request['actor'], request['command'])
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, socket, {**request, 'workspace': str(uuid4())})
                self.assertEqual(service.execute.call_count, 1)
                # An operator's retirement carries its mode; without it the request is refused.
                retire = {**request, 'action': 'computer_retire', 'actor': {'kind': 'operator', 'id': 'ops'},
                          'mode': 'reset'}
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, socket, {key: value for key, value in retire.items() if key != 'mode'})
                await asyncio.to_thread(rpc, socket, retire)
                service.execute.assert_called_with(retire['owner'], retire['actor'], retire['command'], 'reset')
                await asyncio.to_thread(rpc, socket, {**retire, 'action': 'computer_retire_inspect'})
                service.inspect.assert_called_with(retire['owner'], retire['actor'], retire['command'], 'reset')
            finally:
                server.close()
                await server.wait_closed()
