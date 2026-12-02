"""Private notifier credentials and explicit service-owned connection budgets."""
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase
import psycopg

from .alert_database import AlertConnectionFactory, read_alert_profile, alert_descriptor_for_service, REFUSAL
from .firecracker import ProviderDenied
from .network_observation_database import ObservationConnectionBudget
from .test_network_observation_database import synthetic_root_metadata


class AlertProfileFixture:
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory(prefix='alert-profile-')
        self.addCleanup(directory.cleanup); self.root = Path(directory.name)
        self.private = self.root / 'operator'; self.private.mkdir(mode=0o700)
        self.uid = os.geteuid()
        self.identity, self.store_id = str(uuid4()), str(uuid4())
        self.ca = self.private / 'ca.pem'; self.ca.write_text('synthetic CA'); self.ca.chmod(0o644)
        self.budget_path = self.root / f'{self.identity}-{self.store_id}-1'; self.budget_path.mkdir(mode=0o700)
        for i in range(2): (self.budget_path / str(i)).touch(mode=0o600)
        self.document = dict(schema=1, service='alert-notifier', database='alerts', user='alert_runtime',
            password=uuid4().hex+uuid4().hex, host='127.0.0.1', port=5432, sslrootcert=str(self.ca),
            database_identity=self.identity, store=self.store_id, epoch=1, budget_directory=str(self.budget_path),
            schema_version=2)
        self.profile_path = self.private / 'profile.json'; self.write_document()
        # Only profile and CA ownership are emulated. Budget ownership is real.
        self.enterContext(synthetic_root_metadata(self.private))

    def write_document(self, value=None):
        self.profile_path.write_text(json.dumps(self.document if value is None else value)); self.profile_path.chmod(0o600)

    def descriptor(self, flags=os.O_RDONLY):
        fd = os.open(self.profile_path, flags | os.O_CLOEXEC); self.addCleanup(os.close, fd); return fd


class AlertDatabaseTests(AlertProfileFixture, SimpleTestCase):
    def test_profile_is_closed_root_owned_and_bound_to_explicit_service_uid(self):
        self.assertNotIn(self.document['password'], repr(read_alert_profile(self.descriptor(), expected_uid=self.uid)))
        for change in ({'service':'attachment-status'}, {'epoch':True}, {'runtime_uid':self.uid},
                       {'host':'localhost'}, {'budget_directory':str(self.root)}, {'password':'short'}):
            self.write_document(self.document | change)
            with self.subTest(change=change), self.assertRaisesMessage(ProviderDenied, REFUSAL):
                read_alert_profile(self.descriptor(), expected_uid=self.uid)
        self.write_document()
        for uid in (0, True, self.uid+1):
            with self.subTest(uid=uid), self.assertRaises(ProviderDenied):
                read_alert_profile(self.descriptor(), expected_uid=uid)
        with self.assertRaises(ProviderDenied):
            read_alert_profile(self.descriptor(os.O_RDWR), expected_uid=self.uid)
        self.profile_path.write_text('{"schema":1,"schema":1}')
        with self.assertRaises(ProviderDenied): read_alert_profile(self.descriptor(), expected_uid=self.uid)

    def test_real_service_budget_is_bounded_and_default_root_check_is_preserved(self):
        with self.assertRaises(ProviderDenied): ObservationConnectionBudget(str(self.budget_path))
        budget = ObservationConnectionBudget(str(self.budget_path), owner_uid=self.uid); self.addCleanup(budget.close)
        slots = [budget.acquire(), budget.acquire()]
        try:
            with self.assertRaises(ProviderDenied): budget.acquire()
        finally:
            for fd in slots: os.close(fd)
        (self.budget_path / '0').rename(self.budget_path / 'retired-slot'); (self.budget_path / '0').touch(mode=0o600)
        with self.assertRaises(ProviderDenied): budget.acquire()

    def test_failure_does_not_leak_password_or_hold_admission(self):
        factory = AlertConnectionFactory(self.descriptor(), expected_uid=self.uid); self.addCleanup(factory.close)
        with patch('workspaces.runtime_postgresql_primitives._BudgetedConnection.connect', side_effect=psycopg.OperationalError(self.document['password'])) as connect:
            with self.assertRaisesMessage(ProviderDenied, REFUSAL) as error: factory()
            self.assertNotIn(self.document['password'], str(error.exception))
            self.assertEqual((connect.call_args.kwargs['sslmode'], connect.call_args.kwargs['require_auth']),
                             ('verify-full','scram-sha-256'))
        slots=[factory.budget.acquire(),factory.budget.acquire()]
        for slot in slots: os.close(slot)
        with patch.dict(os.environ, {'PGHOST':'unexpected'}), self.assertRaises(ProviderDenied): factory()
        factory.close()
        with self.assertRaises(ProviderDenied): factory()

    def test_launcher_capability_closes_in_unrelated_fork(self):
        with patch('os.geteuid', return_value=0):
            fd = alert_descriptor_for_service(self.profile_path, expected_uid=self.uid)
        self.addCleanup(os.close, fd); identity = os.fstat(fd); ctx = multiprocessing.get_context('fork')
        parent, child = ctx.Pipe(); self.addCleanup(parent.close)
        def inspect():
            parent.close()
            try:
                info = os.fstat(fd); inherited = (info.st_dev,info.st_ino)==(identity.st_dev,identity.st_ino)
            except OSError: inherited = False
            child.send(inherited); child.close()
        process = ctx.Process(target=inspect); process.start(); child.close()
        try:
            self.assertTrue(parent.poll(5)); self.assertFalse(parent.recv()); process.join(5)
            self.assertEqual(process.exitcode, 0)
        finally:
            if process.is_alive(): process.kill(); process.join()
