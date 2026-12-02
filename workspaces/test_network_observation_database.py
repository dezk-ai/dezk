"""Observation credential and shared-admission behavior, without live storage."""
from contextlib import contextmanager
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import time
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase
import psycopg

from .firecracker import ProviderDenied
from .network_observation_database import (
    ObservationConnectionBudget, ObservationConnectionFactory, REFUSAL,
    _BudgetedConnection, read_observation_profile,
    observation_descriptor_for_service,
)


@contextmanager
def synthetic_root_metadata(root):
    """Emulate only fixture ownership; retain real modes, types, links and locks.

    This fixture does not qualify descriptor custody as an OS boundary.
    """
    original_fstat, original_lstat = os.fstat, Path.lstat

    def owned(info):
        fields = list(info)
        fields[4] = 0
        return os.stat_result(fields)

    def fstat(descriptor):
        info = original_fstat(descriptor)
        try:
            path = Path(os.readlink(f'/proc/self/fd/{descriptor}'))
            return owned(info) if path.is_relative_to(root) else info
        except OSError:
            return info

    def lstat(path, *args, **kwargs):
        info = original_lstat(path, *args, **kwargs)
        return owned(info) if path.is_relative_to(root) else info

    with patch('os.fstat', side_effect=fstat), patch.object(Path, 'lstat', lstat):
        yield


class ObservationProfileFixture:
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory(prefix='observation-profile-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.identity, self.store = str(uuid4()), str(uuid4())
        self.ca = self.root / 'ca.pem'
        self.ca.write_text('synthetic CA')
        self.ca.chmod(0o644)
        self.budget_path = self.root / (self.identity + '-' + self.store)
        self.budget_path.mkdir(mode=0o700)
        for index in range(2):
            slot = self.budget_path / str(index)
            slot.touch(mode=0o600)
        self.document = {'schema': 1, 'service': 'network-observation', 'database': 'observations',
            'user': 'observation_runtime', 'password': uuid4().hex + uuid4().hex,
            'host': '127.0.0.1', 'port': 5432, 'sslrootcert': str(self.ca),
            'database_identity': self.identity, 'store': self.store,
            'capacity': 4096, 'budget_directory': str(self.budget_path), 'schema_version': 2}
        self.profile_path = self.root / 'profile.json'
        self.write_document()
        self.enterContext(synthetic_root_metadata(self.root))

    def write_document(self, document=None):
        self.profile_path.write_text(json.dumps(self.document if document is None else document))
        self.profile_path.chmod(0o600)

    def descriptor(self, flags=os.O_RDONLY):
        descriptor = os.open(self.profile_path, flags | os.O_CLOEXEC)
        self.addCleanup(os.close, descriptor)
        return descriptor

    def factory(self):
        factory = ObservationConnectionFactory(self.descriptor())
        self.addCleanup(factory.close)
        return factory


class ObservationDatabaseTests(ObservationProfileFixture, SimpleTestCase):
    def test_launcher_descriptor_does_not_survive_an_unrelated_python_fork(self):
        with patch('os.geteuid',return_value=0):
            descriptor = observation_descriptor_for_service(self.profile_path)
        self.addCleanup(os.close,descriptor)
        context = multiprocessing.get_context('fork')
        parent,child = context.Pipe()
        identity = os.fstat(descriptor)
        def inspect_child():
            parent.close()
            try:
                current = os.fstat(descriptor)
            except OSError:
                child.send('closed')
            else:
                # Multiprocessing can reuse the now-free number for its pipe.
                child.send('inherited' if (current.st_dev,current.st_ino) ==
                           (identity.st_dev,identity.st_ino) else 'closed')
        process = context.Process(target=inspect_child)
        process.start(); child.close()
        try:
            self.assertTrue(parent.poll(5))
            self.assertEqual(parent.recv(),'closed')
        finally:
            process.join(5)
            if process.is_alive():
                process.terminate(); process.join(5)
            parent.close()
        self.assertEqual(process.exitcode,0)
        self.assertEqual(read_observation_profile(descriptor).store,self.store)

    def test_read_only_descriptor_is_reusable_and_secret_is_not_in_representation(self):
        descriptor = self.descriptor()
        os.lseek(descriptor, 10, os.SEEK_SET)
        profile = read_observation_profile(descriptor)
        self.assertEqual(read_observation_profile(descriptor), profile)
        self.assertEqual(os.lseek(descriptor, 0, os.SEEK_CUR), 10)
        self.assertEqual((profile.database_identity, profile.store), (self.identity, self.store))
        self.assertNotIn(self.document['password'], repr(profile))

    def test_closed_shape_and_types_refuse_with_fixed_diagnostic(self):
        changes = [{'schema': True}, {'service': 'control-plane'}, {'database': 'postgres://private'},
            {'user': 'root;private'}, {'host': 'localhost'}, {'port': True}, {'port': 0},
            {'capacity': True}, {'capacity': 0}, {'capacity': 2**31}, {'password': 'short'},
            {'password': 'x' * 32 + '\n'}, {'database_identity': 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'},
            {'store': 'bad'}, {'extra': self.document['password']}, {'sslrootcert': '/missing/ca'},
            {'budget_directory': str(self.root)}, {'budget_directory': 'relative'}]
        for change in changes:
            with self.subTest(change=list(change)):
                self.write_document(self.document | change)
                with self.assertRaises(ProviderDenied) as caught:
                    read_observation_profile(self.descriptor())
                self.assertEqual(str(caught.exception), REFUSAL)
                self.assertNotIn(self.document['password'], str(caught.exception))
        self.write_document({key: value for key, value in self.document.items() if key != 'service'})
        with self.assertRaises(ProviderDenied):
            read_observation_profile(self.descriptor())

    def test_duplicate_oversized_and_non_json_profiles_refuse(self):
        for content in ('{"schema":1,"schema":1}', 'x' * 16385, '[1]', '\xff'):
            self.profile_path.write_text(content)
            with self.subTest(size=len(content)), self.assertRaises(ProviderDenied):
                read_observation_profile(self.descriptor())

    def test_descriptor_custody_and_ca_permissions_refuse(self):
        for descriptor in (True, -1, 0, 2, self.descriptor(os.O_RDWR)):
            with self.subTest(descriptor=descriptor), self.assertRaises(ProviderDenied):
                read_observation_profile(descriptor)
        for mode in (0o644, 0o400, 0o660):
            self.profile_path.chmod(mode)
            with self.assertRaises(ProviderDenied):
                read_observation_profile(self.descriptor())
        self.profile_path.chmod(0o600)
        linked = self.root / 'link'
        os.link(self.profile_path, linked)
        with self.assertRaises(ProviderDenied):
            read_observation_profile(self.descriptor())
        linked.unlink()
        self.ca.chmod(0o666)
        with self.assertRaises(ProviderDenied):
            read_observation_profile(self.descriptor())
        self.ca.chmod(0o644)
        alias = self.root / 'alias.pem'
        alias.symlink_to(self.ca)
        self.write_document(self.document | {'sslrootcert': str(alias)})
        with self.assertRaises(ProviderDenied):
            read_observation_profile(self.descriptor())
        self.write_document()
        # A service-owned credential is not a launcher capability.
        original = os.fstat
        def foreign(fd):
            fields = list(original(fd)); fields[4] = 1234
            return os.stat_result(fields)
        with patch('os.fstat', side_effect=foreign), self.assertRaises(ProviderDenied):
            read_observation_profile(self.descriptor())

    def test_budget_refuses_mutable_or_incomplete_slot_layout(self):
        for mode in (0o755, 0o770):
            self.budget_path.chmod(mode)
            with self.assertRaises(ProviderDenied):
                ObservationConnectionBudget(str(self.budget_path))
        self.budget_path.chmod(0o700)
        slot = self.budget_path / '1'
        slot.chmod(0o644)
        with self.assertRaises(ProviderDenied):
            ObservationConnectionBudget(str(self.budget_path))
        slot.unlink()
        slot.symlink_to(self.budget_path / '0')
        with self.assertRaises(ProviderDenied):
            ObservationConnectionBudget(str(self.budget_path))
        slot.unlink()
        with self.assertRaises(ProviderDenied):
            ObservationConnectionBudget(str(self.budget_path))
        # A budget without a fixed count takes it from its files, from 2 to its maximum, with no gap.
        for name in ('1', '2', '3'):
            (self.budget_path / name).touch(mode=0o600)
        budget = ObservationConnectionBudget(str(self.budget_path), slots=None, max_slots=4)
        self.addCleanup(budget.close)
        flock = fcntl.flock
        def unlocked_flock(descriptor, operation):
            # Threads look for a free slot in parallel; only the open is serialized.
            self.assertFalse(budget.lock.locked())
            return flock(descriptor, operation)
        with patch('fcntl.flock', unlocked_flock):
            held = [budget.acquire() for _ in range(4)]
        self.addCleanup(lambda: [os.close(descriptor) for descriptor in held])
        self.assertEqual(budget.slots, 4)
        for values in ({'slots': None, 'max_slots': 3}, {'slots': 2}, {'slots': 4}, {'slots': None},
                       {'slots': 2, 'max_slots': 4}, {'slots': None, 'max_slots': 33}):
            with self.subTest(values=values), self.assertRaises(ProviderDenied):
                ObservationConnectionBudget(str(self.budget_path), **values)
        (self.budget_path / '2').unlink()
        with self.assertRaises(ProviderDenied):
            ObservationConnectionBudget(str(self.budget_path), slots=None, max_slots=4)

    def test_two_independent_clients_share_two_slots_and_refuse_exhaustion(self):
        first, second = self.factory(), self.factory()
        slots = [first.budget.acquire(), second.budget.acquire()]
        try:
            started = time.monotonic()
            with self.assertRaisesRegex(ProviderDenied, REFUSAL):
                second.budget.acquire()
            self.assertLess(time.monotonic() - started, 2.5)
            os.close(slots.pop())
            slots.append(first.budget.acquire())
        finally:
            for descriptor in slots:
                os.close(descriptor)
        first.close()
        with self.assertRaises(ProviderDenied):
            first.budget.acquire()

    def test_slot_replacement_is_refused(self):
        budget = self.factory().budget
        slot = self.budget_path / '0'
        slot.rename(self.budget_path / 'retained')
        slot.touch(mode=0o600)
        with self.assertRaises(ProviderDenied):
            budget.acquire()

    def test_fresh_processes_contend_and_process_death_releases_its_slot(self):
        # Fork inherits the ownership fixture, but opens its own file descriptions.
        context = multiprocessing.get_context('fork')
        parent, child = context.Pipe()
        def hold():
            parent.close()
            budget = ObservationConnectionBudget(str(self.budget_path))
            slots = [budget.acquire(), budget.acquire()]
            child.send('held')
            child.recv()
            for descriptor in slots:
                os.close(descriptor)
        process = context.Process(target=hold)
        process.start(); child.close()
        try:
            self.assertTrue(parent.poll(5))
            self.assertEqual(parent.recv(), 'held')
            with self.assertRaises(ProviderDenied):
                self.factory().budget.acquire()
        finally:
            process.terminate(); process.join(5); parent.close()
        self.assertFalse(process.is_alive())
        budget = self.factory().budget
        slots = [budget.acquire(), budget.acquire()]
        for descriptor in slots:
            os.close(descriptor)

    def test_connect_failure_and_environment_conflict_release_admission(self):
        # The root-owned budget directory admits only a root service.
        self.enterContext(patch('os.geteuid', return_value=0))
        factory = self.factory()
        with patch.dict(os.environ, {}, clear=True), patch.object(_BudgetedConnection, 'connect',
                side_effect=psycopg.OperationalError(self.document['password'])) as connect:
            for _ in range(3):
                with self.assertRaises(ProviderDenied) as caught:
                    factory()
                self.assertEqual(str(caught.exception), REFUSAL)
            self.assertEqual(connect.call_count, 3)
            params = connect.call_args.kwargs
            self.assertEqual((params['sslmode'], params['hostaddr'], params['connect_timeout'],
                              params['autocommit']), ('verify-full', '127.0.0.1', 5, True))
            self.assertEqual((params['gssencmode'], params['sslcertmode'], params['require_auth']),
                             ('disable', 'disable', 'scram-sha-256'))
        with patch.dict(os.environ, {'PGSERVICE': 'private'}), patch.object(_BudgetedConnection, 'connect') as connect:
            with self.assertRaises(ProviderDenied):
                factory()
            connect.assert_not_called()
        slots = [factory.budget.acquire(), factory.budget.acquire()]
        for descriptor in slots:
            os.close(descriptor)

    def test_context_exit_and_repeated_close_release_even_after_commit_failure(self):
        budget = self.factory().budget
        db = _BudgetedConnection.__new__(_BudgetedConnection)
        db.lock = threading.Lock()
        slot = budget.acquire()
        db.attach_slot(slot)
        with patch.object(psycopg.Connection, 'close'), patch.object(psycopg.Connection, '__exit__',
                side_effect=psycopg.OperationalError('commit uncertain')):
            with self.assertRaises(psycopg.OperationalError):
                db.__exit__(None, None, None)
            db.close()
        with self.assertRaises(OSError):
            os.fstat(slot)
        slots = [budget.acquire(), budget.acquire()]
        for descriptor in slots:
            os.close(descriptor)
