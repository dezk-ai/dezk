"""Real service-anchor identity and shared model credential admission."""
import os
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from psycopg import sql
from django.conf import settings
from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .model_broker import ModelLedger
from .model_ledger_database import ModelLedgerConnectionFactory
from .network_observation_database import _BudgetedConnection
from .test_model_ledger_database import ModelProfileFixture
from testing.model_ledger_test_support import ModelLedgerPostgreSQLFixture
from control_plane import dezk_env


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires an isolated PostgreSQL test server.')
class ModelLedgerDeliveryTests(ModelLedgerPostgreSQLFixture,ModelProfileFixture,SimpleTestCase):
    # A different real database collation must retain the same schema identity.
    database_creation_options=sql.SQL(" LOCALE_PROVIDER icu ICU_LOCALE 'en-US' TEMPLATE template0")

    def setUp(self):
        super().setUp()
        ca=dezk_env.get('DEZK_TEST_POSTGRESQL_CA')
        if ca:self.ca.write_bytes(Path(ca).read_bytes())
        self.document.update(database=self.database,user=self.role,password=self.password,port=int(self.params['port']))
        self.write_document()
        self.operator.execute('INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,2,1,%s)',
            (self.store_id,self.identity,self.role))
        if not ca:
            original=_BudgetedConnection.connect
            def connect(**kwargs):
                return original(**(self.params|dict(user=kwargs['user'],password=kwargs['password'])),
                    dbname=kwargs['dbname'],autocommit=True,connect_timeout=2)
            self.enterContext(patch('workspaces.runtime_postgresql_primitives._BudgetedConnection.connect',side_effect=connect))

    def factory(self):
        result=ModelLedgerConnectionFactory(self.descriptor(),expected_uid=self.uid)
        self.addCleanup(result.close)
        return result

    def test_anchor_preflight_and_multiple_tenant_namespaces_share_admission(self):
        one,two=self.factory(),self.factory()
        one.probe()
        tenant,other_tenant=str(uuid4()),str(uuid4())
        ns,other_ns=self.namespace(tenant),self.namespace(other_tenant)
        first=ModelLedger.from_records(one.open_backend(ns),tenant,attempt_limit=10);self.addCleanup(first.close)
        second=ModelLedger.from_records(two.open_backend(other_ns),other_tenant,attempt_limit=10);self.addCleanup(second.close)
        with first.transaction():first.records.debit_budget((100,))
        self.assertEqual(tuple(first.records.budget()),(99900,9))
        self.assertEqual(tuple(second.records.budget()),(100000,10))
        with self.assertRaises(ProviderDenied):ModelLedger.from_records(one.open_backend(ns),other_tenant,attempt_limit=10)
        connections=[one(),two()]
        try:
            with self.assertRaises(ProviderDenied):one()
        finally:
            for connection in connections:connection.close()
        one().close()

    def test_existing_namespace_refuses_missing_anchor_on_next_connection(self):
        factory=self.factory();tenant=str(uuid4());namespace=self.namespace(tenant)
        backend=factory.open_backend(namespace);self.addCleanup(backend.close)
        backend.check_profile(tenant,'tokens',10)
        self.operator.execute('DELETE FROM model_ledger.configuration WHERE store=%s',(self.store_id,))
        with self.assertRaises(ProviderDenied):backend.budget()
        with self.assertRaises(ProviderDenied):factory.probe()
        with self.assertRaises(ProviderDenied):factory.open_backend(namespace)

    def test_anchor_cannot_be_used_as_a_budget_or_contain_model_data(self):
        factory=self.factory();factory.probe()
        with self.assertRaises(ProviderDenied):factory.open_backend(self.store_id)
        self.operator.execute('INSERT INTO model_ledger.budget VALUES(%s,%s,1000,%s,10,10)',(self.store_id,str(uuid4()),'tokens'))
        with self.assertRaises(ProviderDenied):factory.probe()
        with self.assertRaises(ProviderDenied):factory.open_backend(self.namespace(str(uuid4())))

    def test_anchor_identity_and_counter_are_checked_independently_of_namespace(self):
        factory=self.factory();namespace=self.namespace(str(uuid4()))
        self.operator.execute('UPDATE model_ledger.configuration SET next_round_position=1 WHERE store=%s',(self.store_id,))
        with self.assertRaises(ProviderDenied):factory.open_backend(namespace)
        with self.assertRaises(ProviderDenied):factory.probe()
        missing=str(uuid4())
        self.write_document(self.document|dict(store=missing))
        with self.assertRaises(ProviderDenied):self.factory()

    def test_bad_ca_refuses_without_retaining_a_shared_slot(self):
        if not dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
            self.skipTest('The ordinary CI server has no private TLS CA; local fixture covers this case.')
        factory=self.factory()
        self.ca.write_text('Invalid public CA fixture')
        with self.assertRaises(ProviderDenied):factory.probe()
        slots=[factory.budget.acquire(),factory.budget.acquire()]
        for fd in slots:os.close(fd)
