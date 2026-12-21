"""Reviewer reservation, provider replay and accounting on real PostgreSQL."""
from copy import deepcopy
from pathlib import Path
from unittest import skipUnless
from uuid import uuid4
import psycopg
from psycopg import sql
from django.conf import settings
from django.test import SimpleTestCase
from .firecracker import ProviderDenied
from testing.postgresql_test_support import PrivateSchemaDatabase, install_service_fixture
from .runtime_postgresql_schema import forget_verified_schemas
from .reviewer_execution import GovernedReviewerEvaluator,ReviewerExecutionLedger
from .service_schema_current import CurrentReviewerRecords
from .reviewer_transport import _digest
from .alignment import _result, _reviewed, action_proposal
from control_plane import dezk_env


class ReviewerRefusalCases:
    """An internal issue, owner decision 2026-11-17: refusal cases that run against both the in-memory copy
    (reviewer_store_memory) and PostgreSQL, so the copy cannot drift from the real store.
    A class supplies ``open``, ``new_account``, ``evaluator`` and ``result``."""
    def test_crash_marker_without_terminal_is_not_replayed(self):
        self.ledger.reserve(self.request, 2000)
        self.ledger.attempt(self.request)
        self.ledger.close()
        self.ledger = self.open()
        with self.assertRaises(ProviderDenied):
            self.evaluator().evaluate_request(self.request)
        self.assertEqual(self.calls, [])
        # The same after a transport error: the attempt is unknown, and a restart never calls again.
        self.request = deepcopy(self.request); self.request['nonce'] = str(uuid4())
        def broken(*args, **kwargs):
            self.calls.append(args)
            raise ConnectionError('synthetic transport error')
        with self.assertRaises(ConnectionError):
            self.evaluator(transport=broken).evaluate_request(self.request)
        self.ledger.close()
        self.ledger = self.open()
        with self.assertRaises(ProviderDenied):
            self.evaluator().evaluate_request(self.request)
        self.assertEqual(len(self.calls), 1)


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires isolated PostgreSQL.')
class ReviewerPostgreSQLFixture:
    schema_version = 2
    schema_file = 'reviewer_execution_v2.sql'
    records_type = CurrentReviewerRecords
    # The schema version field of a protected profile of this schema.
    profile_fields = {'schema_version': 2}
    databases={'default'}
    def result(self, decision='pass'):
        r = self.request
        return _result(r['statement']['version'], _reviewed(r['subject'], r['content'], r['operation']),
                       decision=decision, mode=r['mode'], reason='Scripted test result.')
    def evaluator(self, transport=None):
        return GovernedReviewerEvaluator(self.ledger, transport=transport or self.transport,
                                          authorize=lambda request: self.authorized)
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        private=PrivateSchemaDatabase.for_class(cls,'reviewer_execution','reviewer')
        cls.identity=str(uuid4());cls.anchor=str(uuid4())
        install_service_fixture(cls, 'reviewer_execution', cls.schema_file)
        privileges, updates = cls.runtime_grants()
        private.grant_runtime(privileges=privileges,updates=updates)
        cls.operator.execute('INSERT INTO reviewer_execution.configuration VALUES(true,%s,%s,1,%s,%s)',(cls.identity,cls.anchor,cls.schema_version,cls.role))
        cls.allocator_password=uuid4().hex+uuid4().hex
        cls.allocator_role=private.login_role('reviewer_a',cls.allocator_password)
        cls.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(cls.database),sql.Identifier(cls.allocator_role)))
        for statement in ('GRANT USAGE ON SCHEMA reviewer_execution TO {}',
                          'GRANT SELECT ON reviewer_execution.configuration TO {}',
                          'GRANT INSERT ON reviewer_execution.account TO {}'):
            cls.operator.execute(sql.SQL(statement).format(sql.Identifier(cls.allocator_role)))
    @classmethod
    def runtime_grants(cls):
        """The table privileges and column updates of the runtime role on this schema: the contract's, with the rights
        that an extension adds (runtime_rights)."""
        from . import reviewer_execution_schema_generated as generated
        from .runtime_postgresql_schema import runtime_rights
        return runtime_rights(generated)
    def insert_account(self):
        """The operator's account row of the current run."""
        from .namespace_retirement import encoded
        self.operator.execute('INSERT INTO reviewer_execution.account(store,identity,initial_budget,available,capacity,performance_enabled,lifecycle_binding) VALUES(%s,%s,%s,%s,%s,%s,%s)',
            (self.store,_digest(dict(binding=self.binding,profile=self.profile)),self.budget,self.budget,self.capacity,self.performance_enabled,encoded(self.binding)))
    def setUp(self):
        super().setUp()
        # Operator-only reset of this private test database. Runtime roles do
        # not have TRUNCATE; their evidence DELETE requires a cleanup phase.
        self.operator.execute('TRUNCATE reviewer_execution.reviews, reviewer_execution.account')
        self.store=str(uuid4());self.budget=100000;self.capacity=4;self.performance_enabled=False
        self.binding = {'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                        'generation': 3, 'run': str(uuid4()), 'policy_input_digest': 'a' * 64}
        self.profile = {'endpoint': 'https://host-selected.invalid', 'model': 'pinned-scripted',
                        'instructions': 'Evaluate the exact proposal once.', 'max_output_tokens': 256}
        statement = {'published': True, 'version': 2, 'guidance': 'Protect customer trust.'}
        self.request = {'schema': 1, 'nonce': str(uuid4()), 'binding': deepcopy(self.binding),
                        'statement': statement, 'subject': self.binding['owner']['subject'],
                        'content': action_proposal('computer-use', 'browser.click', {'x': 1, 'y': 2},
                                                  authority=deepcopy(self.binding)),
                        'operation': 'action.propose', 'mode': 'required'}
        self.ledger = self.open(initialize=True)
        self.calls = []
        self.authorized = True
    def connect(self):
        params=self.params|dict(user=self.role,password=self.password)
        if ca:=dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):params|=dict(sslmode='verify-full',sslrootcert=ca,require_auth='scram-sha-256')
        return psycopg.connect(**params,dbname=self.database,autocommit=True,connect_timeout=5)
    def records(self):
        # A new store stands for a new process; a warm process does not verify again.
        forget_verified_schemas()
        return self.records_type(self.connect,database_identity=self.identity,service_store=self.anchor,store=self.store,
            runtime_role=self.role,identity=_digest(dict(binding=self.binding,profile=self.profile)),
            budget=self.budget,capacity=self.capacity,performance_enabled=self.performance_enabled)
    def open(self,initialize=False,**kwargs):
        if initialize:
            self.insert_account()
        ledger=ReviewerExecutionLedger.from_records(self.records(),binding=self.binding,profile=self.profile,**kwargs)
        self.addCleanup(ledger.close);return ledger
    def transport(self,profile,request,**limits):
        self.calls.append((profile,request,limits))
        state,terminal,reserved=self.operator.execute('SELECT state,terminal,reserved FROM reviewer_execution.reviews WHERE store=%s AND nonce=%s',(self.store,request['nonce'])).fetchone()
        self.assertEqual((state,terminal),('unknown',0))
        self.assertEqual(self.operator.execute('SELECT available FROM reviewer_execution.account WHERE store=%s',(self.store,)).fetchone()[0],self.budget-reserved)
        return dict(request_digest=_digest(request),outcome='completed',result=self.result(),usage=dict(input_tokens=20,output_tokens=10))

    def new_account(self,*,budget=100000,capacity=4):
        self.ledger.close();self.store=str(uuid4());self.budget=budget;self.capacity=capacity
        self.performance_enabled=False
        self.ledger=self.open(initialize=True)


class ReviewerPostgreSQLTests(ReviewerPostgreSQLFixture, ReviewerRefusalCases, SimpleTestCase):
    def test_runtime_transaction_arms_its_bound(self):
        from .test_runtime_postgresql_startup import assert_armed_runtime_bound
        records = self.records()
        self.addCleanup(records.close)
        with records.transaction(readonly=True):
            assert_armed_runtime_bound(self, records._db)

    def test_reserves_before_effect_and_replays_exact_completed_result_after_restart(self):
        result = self.evaluator().evaluate_request(self.request)
        self.assertEqual(result, self.result())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], self.profile)
        self.assertEqual(self.operator.execute('SELECT state,charged,terminal FROM reviewer_execution.reviews').fetchone(),
                         ('completed', 30, 1))
        self.ledger.close()
        self.ledger = self.open()
        self.assertEqual(self.evaluator().evaluate_request(self.request), result)
        self.assertEqual(len(self.calls), 1)

    def test_unknown_attempt_is_nonreplayable_and_keeps_full_charge_after_restart(self):
        def lost(*args, **kwargs):
            self.calls.append(True)
            raise ConnectionError('private provider details')
        with self.assertRaises(ConnectionError):
            self.evaluator(lost).evaluate_request(self.request)
        state, reserved, charged = self.operator.execute('SELECT state,reserved,charged FROM reviewer_execution.reviews').fetchone()
        self.assertEqual((state, charged), ('unknown', reserved))
        self.ledger.close()
        self.ledger = self.open()
        with self.assertRaises(ProviderDenied):
            self.evaluator(lost).evaluate_request(self.request)
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(ProviderDenied):
            self.ledger.finish(self.request, 'completed', result=self.result(),
                               usage={'input_tokens': 1, 'output_tokens': 1})

    def test_foreign_request_changed_nonce_content_and_host_profile_are_bound(self):
        self.evaluator().evaluate_request(self.request)
        changed = deepcopy(self.request)
        changed['statement']['guidance'] = 'Changed'
        with self.assertRaises(ProviderDenied):
            self.evaluator().evaluate_request(changed)
        changed = deepcopy(self.request)
        changed['binding']['owner']['subject'] = str(uuid4())
        with self.assertRaises(ValueError):
            self.evaluator().evaluate_request(changed)
        with self.assertRaises(ProviderDenied):
            ReviewerExecutionLedger.from_records(self.records(), binding=self.binding,
                                    profile={**self.profile, 'model': 'different'})
        self.assertEqual(len(self.calls), 1)

    def test_malformed_or_substituted_provider_result_is_unknown(self):
        def forged(profile, request, **kwargs):
            reply = self.transport(profile, request, **kwargs)
            reply['request_digest'] = 'b' * 64
            return reply
        with self.assertRaises(ValueError):
            self.evaluator(forged).evaluate_request(self.request)
        self.assertEqual(self.operator.execute('SELECT state FROM reviewer_execution.reviews').fetchone()[0], 'unknown')

    def test_explicit_provider_failure_is_recorded_without_pass(self):
        def failed(profile, request, **kwargs):
            return {'request_digest': _digest(request), 'outcome': 'failed', 'result': None,
                    'usage': {'input_tokens': 3, 'output_tokens': 0}}
        with self.assertRaises(ProviderDenied):
            self.evaluator(failed).evaluate_request(self.request)
        self.assertEqual(self.operator.execute('SELECT state,charged FROM reviewer_execution.reviews').fetchone(), ('failed', 3))

    def test_recursion_is_denied_and_lost_authority_prevents_result_delivery(self):
        evaluator = None
        def nested(profile, request, **kwargs):
            with self.assertRaises(ProviderDenied):
                evaluator.evaluate_request(request)
            reply = self.transport(profile, request, **kwargs)
            self.authorized = False
            return reply
        evaluator = self.evaluator(nested)
        with self.assertRaises(ProviderDenied):
            evaluator.evaluate_request(self.request)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.operator.execute('SELECT state FROM reviewer_execution.reviews').fetchone()[0], 'completed')

    def test_reviewer_hold_records_denied_with_real_usage(self):
        def held(profile, request, **kwargs):
            reply = self.transport(profile, request, **kwargs)
            reply['result'] = self.result('hold')
            return reply
        result = self.evaluator(held).evaluate_request(self.request)
        self.assertEqual(result['decision'], 'hold')
        self.assertEqual(self.operator.execute('SELECT state,charged FROM reviewer_execution.reviews').fetchone(), ('denied', 30))

    def test_authority_ends_after_reservation_records_denied_without_provider(self):
        checks = iter((True, False))
        evaluator = GovernedReviewerEvaluator(self.ledger, transport=self.transport,
                                               authorize=lambda request: next(checks))
        with self.assertRaises(ProviderDenied):
            evaluator.evaluate_request(self.request)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.operator.execute('SELECT state,charged FROM reviewer_execution.reviews').fetchone(), ('denied', 0))
        self.assertEqual(self.operator.execute('SELECT available FROM reviewer_execution.account').fetchone()[0], 100000)

    def test_connection_handler_passes_exact_nonce_envelope_to_governed_evaluator(self):
        import os
        import socket
        import time
        from .reviewer_transport import ReviewerConnectionHandler, _send, _receive, REQUEST_LIMIT, RESPONSE_LIMIT
        handler = ReviewerConnectionHandler(client_uid=os.geteuid(), binding=self.binding,
            statement=self.request['statement'], evaluator=self.evaluator())
        client, server = socket.socketpair()
        with client, server:
            _send(client, self.request, REQUEST_LIMIT, time.monotonic()+2)
            handler.handle(server)
            response = _receive(client, RESPONSE_LIMIT, time.monotonic()+2)
        self.assertEqual(response['request_digest'], _digest(self.request))
        self.assertEqual(self.calls[0][1], self.request)

    def test_capacity_and_budget_fail_before_provider(self):
        for budget,capacity in ((0,0),(100000,0)):
            self.new_account(budget=budget,capacity=capacity)
            with self.assertRaises(ProviderDenied):self.evaluator().evaluate_request(self.request)
            self.assertEqual(self.calls,[])
            self.assertEqual(self.ledger.review_usage()['reviews'],0)
        self.new_account(budget=0)
        result=self.evaluator().evaluate_request(self.request)
        self.assertEqual((result['decision'],result['mode']),('hold','required'))
        self.assertEqual(self.calls,[])
        self.assertEqual(self.evaluator().evaluate_request(self.request),result)
        self.assertEqual(self.ledger.review_usage(),dict(reviews=1,input_tokens=0,output_tokens=0,charged=0,remaining=0))

    def test_database_reservation_failure_prevents_provider_effect(self):
        from unittest.mock import patch
        def readonly():
            db=self.connect();db.execute('SET default_transaction_read_only=on');return db
        with patch.object(self.ledger.records,'connect',readonly):
            with self.assertRaises(ProviderDenied):self.evaluator().evaluate_request(self.request)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.ledger.review_usage()['reviews'],0)
        self.assertEqual(self.ledger.review_usage()['remaining'],100000)

    def test_namespace_capacity_race_cannot_duplicate_a_reservation(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        self.new_account(capacity=1)
        barrier=threading.Barrier(2)
        requests=[deepcopy(self.request),deepcopy(self.request)]
        requests[1]['nonce']=str(uuid4())
        def reserve(request):
            ledger=self.open()
            try:
                barrier.wait(timeout=10)
                try:ledger.reserve(request,2000);return True
                except ProviderDenied:return False
            finally:ledger.close()
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(reserve,requests))
        self.assertEqual(sorted(results),[False,True])
        self.assertEqual(self.ledger.review_usage(),dict(reviews=1,input_tokens=0,output_tokens=0,charged=2000,remaining=98000))

    def test_namespace_identity_and_rows_do_not_cross_between_accounts(self):
        self.ledger.reserve(self.request,2000);self.ledger.attempt(self.request)
        old=self.ledger;old_store=self.store
        self.store=str(uuid4());self.ledger=self.open(initialize=True)
        self.assertEqual(self.ledger.review_usage()['reviews'],0)
        self.assertEqual(self.ledger.review_usage()['remaining'],100000)
        self.assertEqual(old.review_usage()['remaining'],98000)
        self.store=old_store
        with self.assertRaises(ProviderDenied):
            ReviewerExecutionLedger.from_records(self.records(),binding={**self.binding,'run':str(uuid4())},profile=self.profile)

    def test_missing_or_replaced_account_cannot_initialize_a_fresh_budget(self):
        self.ledger.reserve(self.request,2000)
        self.ledger.close()
        # Operator corruption fixture removes the whole private database state.
        self.operator.execute('TRUNCATE reviewer_execution.reviews, reviewer_execution.account')
        with self.assertRaises(ProviderDenied):self.open()
        self.assertEqual(self.operator.execute('SELECT count(*) FROM reviewer_execution.account').fetchone(),(0,))

    def test_runtime_cannot_change_account_identity_capacity_or_schema(self):
        for statement in (
            'UPDATE reviewer_execution.account SET capacity=capacity+1',
            'UPDATE reviewer_execution.account SET initial_budget=initial_budget+1',
            "UPDATE reviewer_execution.account SET identity=repeat('f',64)",
            'DELETE FROM reviewer_execution.account',
            'CREATE TABLE reviewer_execution.untrusted(id integer)',
        ):
            with self.subTest(statement=statement),self.connect() as db:
                with self.assertRaises(psycopg.Error):db.execute(statement)
        self.assertEqual(self.ledger.review_usage()['remaining'],100000)

    def test_lost_terminal_commit_reply_reopens_exact_result_without_another_provider_call(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from .reviewer_store_contract import ReviewOperation as Op
        records=self.ledger.records;transaction=records.transaction;execute=records.execute
        terminal=[False]
        def observe(operation,parameters=()):
            result=execute(operation,parameters)
            if operation==Op.FINISH:terminal[0]=True
            return result
        @contextmanager
        def lost_reply(*,readonly=False):
            with transaction(readonly=readonly):yield
            if terminal[0]:
                terminal[0]=False
                raise OSError('synthetic lost durable terminal acknowledgement')
        with patch.object(records,'transaction',lost_reply),patch.object(records,'execute',observe):
            with self.assertRaises(OSError):self.evaluator().evaluate_request(self.request)
        self.ledger.close();self.ledger=self.open()
        self.assertEqual(self.evaluator().evaluate_request(self.request),self.result())
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.ledger.review_usage()['remaining'],99970)

    def test_lost_reservation_commit_reply_never_admits_provider_or_recreates_budget(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        transaction=self.ledger.records.transaction
        @contextmanager
        def lost_reply(*,readonly=False):
            with transaction(readonly=readonly):yield
            if not readonly:raise OSError('synthetic lost durable reservation acknowledgement')
        with patch.object(self.ledger.records,'transaction',lost_reply):
            with self.assertRaises(OSError):self.evaluator().evaluate_request(self.request)
        self.ledger.close();self.ledger=self.open()
        with self.assertRaises(ProviderDenied):self.evaluator().evaluate_request(self.request)
        self.assertEqual(self.calls,[])
        usage=self.ledger.review_usage()
        self.assertEqual(usage['reviews'],1)
        self.assertEqual(usage['remaining'],100000-usage['charged'])
        self.assertGreater(usage['charged'],0)

    @skipUnless(dezk_env.get('DEZK_NATIVE_REVIEWER_PROFILE')=='1','Separate root profile qualification.')
    def test_root_profile_opens_only_the_trusted_namespace_without_sqlite(self):
        import json,subprocess
        from .reviewer_database import reviewer_namespace
        self.store=reviewer_namespace(self.anchor,_digest(dict(binding=self.binding,profile=self.profile)))
        self.insert_account()
        payload=dict(database=self.database,user=self.role,password=self.password,port=int(self.params['port']),
            database_identity=self.identity,store=self.anchor,certificate=Path(dezk_env.require('DEZK_TEST_POSTGRESQL_CA')).read_text(),
            root=str(Path(__file__).resolve().parents[1]),binding=self.binding,model_profile=self.profile,profile_fields=self.profile_fields,
            request=self.request,result=self.result(),operator_user=self.allocator_role,operator_password=self.allocator_password)
        program=r'''import json,os,sys,tempfile
from pathlib import Path
from unittest.mock import patch
value=json.load(sys.stdin);sys.path.insert(0,value.pop('root'))
from workspaces.reviewer_database import ReviewerConnectionFactory,read_reviewer_profile
from workspaces.reviewer_execution import ReviewerExecutionLedger
from workspaces.firecracker import ProviderDenied
assert os.geteuid()==0
binding=value.pop('binding');model=value.pop('model_profile');request=value.pop('request');result=value.pop('result')
operator_user=value.pop('operator_user');operator_password=value.pop('operator_password')
fields=value.pop('profile_fields')
with tempfile.TemporaryDirectory(prefix='reviewer-native-profile-') as directory:
 root=Path(directory);root.chmod(0o700)
 ca=root/'ca.crt';ca.write_text(value.pop('certificate'));ca.chmod(0o644)
 budget=root/(value['database_identity']+'-'+value['store']+'-1');budget.mkdir(mode=0o700)
 for n in ('0','1'):(budget/n).touch(mode=0o600)
 profile=value|dict(schema=1,service='reviewer-execution',host='127.0.0.1',sslrootcert=str(ca),epoch=1,budget_directory=str(budget))|fields
 path=root/'runtime.json';path.write_text(json.dumps(profile));path.chmod(0o600)
 fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
 try:
  factory=ReviewerConnectionFactory(fd)
  try:
   first=factory();second=factory()
   try:
    try:factory()
    except ProviderDenied:pass
    else:raise AssertionError('Connection budget exceeded')
   finally:first.close();second.close()
   with patch('sqlite3.connect',side_effect=AssertionError('PostgreSQL reviewer opened SQLite')):
    records=factory.open_backend(binding=binding,model_profile=model,budget=100000,capacity=4,performance_enabled=False)
    ledger=ReviewerExecutionLedger.from_records(records,binding=binding,profile=model)
    try:
     ledger.reserve(request,2000);ledger.attempt(request)
     ledger.finish(request,'completed',result=result,usage=dict(input_tokens=20,output_tokens=10))
     assert ledger.review_usage()['remaining']==99970
    finally:ledger.close()
   from scripts.reusable_reviewer import ReusableReviewer
   from scripts.reviewer_database_launcher import configured_reviewer_database_launcher
   from workspaces.runtime_postgresql_profile import service_profile_binding
   from workspaces.operator_records import canonical,digest
   import hashlib,time,psycopg
   from uuid import uuid4
   from workspaces.bot_dispatch import ROLES
   operator_path=root/'operator.json'
   operator_path.write_text(json.dumps(profile|dict(user=operator_user,password=operator_password)));operator_path.chmod(0o600)
   state=root/'state';state.mkdir(mode=0o700);(state/'pins').mkdir(mode=0o700)
   pin=dict(schema=1,service='reviewer-execution',runtime_profile=str(path),operator_profile=str(operator_path),
     profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),binding=service_profile_binding(factory),operator='operator:fixture')
   launch_path=state/'pins/reviewer-execution-database.json'
   launch_path.write_bytes(canonical(pin));launch_path.chmod(0o600)
   try:configured_reviewer_database_launcher(state,runtime=Path.cwd(),python=sys.executable)
   except ProviderDenied:pass
   else:raise AssertionError('Partial reviewer selection accepted')
   required=state/'reviewer-execution.postgresql-required.json'
   required.write_bytes(canonical(dict(schema=1,service='reviewer-execution',launch_sha256=digest(pin))));required.chmod(0o600)
   launcher=configured_reviewer_database_launcher(state,runtime=Path.cwd(),python=sys.executable)
   now=time.time()
   # #255: the reviewer session needs node dispatch; no node call happens before a review.
   node=dict(node=str(uuid4()),tenant=binding['owner']['tenant'],tenant_epoch=str(uuid4()))
   grant=dict(kind='bot-dispatch',schema=2,owner=binding['owner'],consumers={r:dict(id=r,incarnation=str(uuid4())) for r in ROLES},
     session_digest='a'*64,issued_at=now,expires_at=now+25,run_deadline=now+100,node_binding=node,node_revision=1,ceiling=['bot:dispatch'])
   grant.update({k:str(uuid4()) for k in ('run','bot_version','conversation','message')})
   grant.update({k:1 for k in ('generation','session_epoch','sequence','permission_revision','statement_version')})
   config=dict(binding=grant,targets={r:dict(id=r,socket=r,uid=0) for r in ROLES},model_protocol_version=2,
     node_dispatch=dict(socket=str(root/'node-dispatch.sock'),binding=node,server_uid=0),
     node_policy=dict(socket=str(root/'node-policy.sock'),binding=node,server_uid=0,ceiling=['model:respond']),
     company_statement=dict(published=True,version=1,guidance='Protect trust.'),uid=0,gid=0,reviewer_action_class='shell')
   reviewer=ReusableReviewer(directory=root/'reviewer',runtime=Path.cwd(),python=sys.executable,database_launcher=launcher)
   try:
    with reviewer.turn(config):
     assert not list((root/'reviewer').rglob('*.db'))
    try:
     with reviewer.turn(config):pass
    except ProviderDenied:pass
    else:raise AssertionError('Repeated reviewer allocation reset an account')
    grant['run']=str(uuid4());grant['generation']+=1
    with reviewer.turn(config):
     assert not list((root/'reviewer').rglob('*.db'))
   finally:reviewer.close()
   path.chmod(0o644)
   try:read_reviewer_profile(fd)
   except ProviderDenied:pass
   else:raise AssertionError('Public profile accepted')
  finally:factory.close()
 finally:os.close(fd)
print('Protected reviewer profile, verified TLS, two slots, and no SQLite: passed')
'''
        from testing.postgresql_test_support import root_python_command
        command, child_env = root_python_command('-I', '-c', program)
        result=subprocess.run(command,input=json.dumps(payload),text=True,capture_output=True,timeout=30,
            env=child_env)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('passed',result.stdout)

    def test_startup_refuses_broader_grants_without_resetting_reserved_budget(self):
        self.ledger.reserve(self.request,2000)
        changes=[
            ('GRANT USAGE ON SCHEMA reviewer_execution TO PUBLIC','REVOKE USAGE ON SCHEMA reviewer_execution FROM PUBLIC'),
            (sql.SQL('GRANT UPDATE(initial_budget) ON reviewer_execution.account TO {}').format(sql.Identifier(self.role)),
             sql.SQL('REVOKE UPDATE(initial_budget) ON reviewer_execution.account FROM {}').format(sql.Identifier(self.role))),
        ]
        for grant,revoke in changes:
            self.operator.execute(grant)
            try:
                with self.assertRaises(ProviderDenied):self.records()
                with self.assertRaises(ProviderDenied):self.ledger.review_usage()
            finally:self.operator.execute(revoke)
        self.assertEqual(self.ledger.review_usage()['remaining'],98000)
        self.assertEqual(self.ledger.review_usage()['reviews'],1)

        # Unified node.reviewer_execution_* schema detection, store RLS isolation, operator allocation, and fail-closed verification.
        import json, subprocess
        from scripts.published_reviewer_fixture import reviewer_budget, reviewer_profile
        from scripts.reviewer_database_allocate import insert_account
        from scripts.reviewer_database_launcher import check_service
        from .reviewer_database import ReviewerConnectionFactory, ReviewerDatabaseProfile, reviewer_namespace
        from .reviewer_transport import _digest
        from .service_schema_current import UnifiedReviewerRecords, _rewrite_reviewer_execution_sql
        self.assertEqual(
            _rewrite_reviewer_execution_sql("SELECT count(*) AS reviews FROM reviews WHERE note='account'"),
            "SELECT count(*) AS reviews FROM node.reviewer_execution_reviews WHERE note='account'",
        )
        from .runtime_postgresql_schema import detect_unified_service_schema
        from testing.postgresql_test_support import create_database, root_python_command
        from testing.unified_node_schema_test_support import reviewer_execution_ddl

        self.assertFalse(detect_unified_service_schema(
            self.connect, target_schema='node', target_table='reviewer_execution_configuration',
            legacy_schema='reviewer_execution', legacy_table='configuration', refusal=CurrentReviewerRecords.schema_policy.refusal,
        ))
        u_db = 'u_rev_' + uuid4().hex
        u_role_1 = 'u_rev_' + uuid4().hex[:16]
        u_role_2 = 'u_rev_' + uuid4().hex[:16]
        u_op_1 = 'u_rop_' + uuid4().hex[:16]
        u_op_2 = 'u_rop_' + uuid4().hex[:16]
        u_anchor_1 = str(uuid4())
        u_anchor_2 = str(uuid4())
        self.admin.execute(create_database(u_db))
        for role in (u_role_1, u_role_2, u_op_1, u_op_2):
            self.admin.execute(
                sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION').format(
                    sql.Identifier(role), sql.Literal(self.password),
                )
            )

        def _cleanup_unified_reviewer():
            self.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(u_db)))
            for role in (u_role_1, u_role_2, u_op_1, u_op_2):
                self.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))

        self.addCleanup(_cleanup_unified_reviewer)

        def _u_connect(role):
            params = self.params | dict(user=role, password=self.password, dbname=u_db, autocommit=True, connect_timeout=5)
            return psycopg.connect(**params)

        with psycopg.connect(**(self.params | dict(dbname=u_db, autocommit=True))) as setup_db:
            setup_db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(u_db)))
            setup_db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            setup_db.execute('CREATE SCHEMA node')
            setup_db.execute('REVOKE ALL ON SCHEMA node FROM PUBLIC')
            for stmt in reviewer_execution_ddl():
                setup_db.execute(stmt)
            for tbl in ('reviewer_execution_configuration', 'reviewer_execution_account', 'reviewer_execution_reviews'):
                setup_db.execute(f'ALTER TABLE node.{tbl} ENABLE ROW LEVEL SECURITY')
                setup_db.execute(f'ALTER TABLE node.{tbl} FORCE ROW LEVEL SECURITY')
            setup_db.execute(
                'CREATE POLICY reviewer_execution_configuration_role_isolation ON node.reviewer_execution_configuration '
                'AS PERMISSIVE FOR ALL USING (runtime_role = current_user OR operator_role = current_user) '
                'WITH CHECK (runtime_role = current_user OR operator_role = current_user)'
            )
            setup_db.execute(
                'CREATE POLICY reviewer_execution_account_role_isolation ON node.reviewer_execution_account '
                'AS PERMISSIVE FOR ALL '
                'USING (EXISTS (SELECT 1 FROM node.reviewer_execution_configuration cfg '
                'WHERE (current_user = cfg.runtime_role OR current_user = cfg.operator_role) '
                'AND cfg.service_store = node.reviewer_execution_account.service_store)) '
                'WITH CHECK (EXISTS (SELECT 1 FROM node.reviewer_execution_configuration cfg '
                'WHERE (current_user = cfg.runtime_role OR current_user = cfg.operator_role) '
                'AND cfg.service_store = node.reviewer_execution_account.service_store))'
            )
            setup_db.execute(
                'CREATE POLICY reviewer_execution_reviews_role_isolation ON node.reviewer_execution_reviews '
                'AS PERMISSIVE FOR ALL '
                'USING (EXISTS (SELECT 1 FROM node.reviewer_execution_configuration cfg '
                'WHERE cfg.runtime_role = current_user AND cfg.service_store = node.reviewer_execution_reviews.service_store)) '
                'WITH CHECK (EXISTS (SELECT 1 FROM node.reviewer_execution_configuration cfg '
                'WHERE cfg.runtime_role = current_user AND cfg.service_store = node.reviewer_execution_reviews.service_store))'
            )
            for role in (u_role_1, u_role_2):
                setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(role)))
                setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(sql.Identifier(role)))
                setup_db.execute(sql.SQL('GRANT EXECUTE ON FUNCTION node.reviewer_execution_service_store() TO {}').format(sql.Identifier(role)))
                for tbl in ('configuration', 'account', 'reviews'):
                    rights = sorted(CurrentReviewerRecords.schema_policy.table_privileges[tbl])
                    if rights:
                        setup_db.execute(sql.SQL(f'GRANT {", ".join(rights)} ON node.reviewer_execution_{tbl} TO {{}}').format(sql.Identifier(role)))
                    updates = sorted(CurrentReviewerRecords.schema_policy.updates[tbl])
                    if updates:
                        setup_db.execute(sql.SQL(f'GRANT UPDATE ({", ".join(updates)}) ON node.reviewer_execution_{tbl} TO {{}}').format(sql.Identifier(role)))
            for op_role in (u_op_1, u_op_2):
                setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(op_role)))
                setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(sql.Identifier(op_role)))
                setup_db.execute(sql.SQL('GRANT SELECT ON node.reviewer_execution_configuration TO {}').format(sql.Identifier(op_role)))
                setup_db.execute(sql.SQL('GRANT INSERT ON node.reviewer_execution_account TO {}').format(sql.Identifier(op_role)))
                setup_db.execute(sql.SQL('GRANT EXECUTE ON FUNCTION node.reviewer_execution_service_store() TO {}').format(sql.Identifier(op_role)))
            for anchor, role, op_role in ((u_anchor_1, u_role_1, u_op_1), (u_anchor_2, u_role_2, u_op_2)):
                setup_db.execute(
                    'INSERT INTO node.reviewer_execution_configuration VALUES(true,%s,%s,1,2,%s,%s)',
                    (self.identity, anchor, role, op_role),
                )

            u_conn_1 = lambda: _u_connect(u_role_1)
            self.assertTrue(detect_unified_service_schema(
                u_conn_1, target_schema='node', target_table='reviewer_execution_configuration',
                legacy_schema='reviewer_execution', legacy_table='configuration', refusal=CurrentReviewerRecords.schema_policy.refusal,
            ))

            # Seed one account per service_store and verify UnifiedReviewerRecords + cross-store RLS isolation.
            from scripts.reviewer_execution_provenance import execution_provenance
            from .namespace_retirement import encoded
            budget_value = reviewer_budget(dict(review_token_budget=100000))
            exec_cfg_1 = dict(binding=self.binding, review_model=None, review_token_budget=budget_value)
            u_profile_1 = reviewer_profile(exec_cfg_1)
            acct_identity_1 = _digest(dict(binding=self.binding, profile=u_profile_1))
            u_store_1 = reviewer_namespace(u_anchor_1, acct_identity_1)
            binding_2 = deepcopy(self.binding)
            binding_2['run'] = str(uuid4())
            exec_cfg_2 = dict(binding=binding_2, review_model=None, review_token_budget=budget_value)
            acct_identity_2 = _digest(dict(binding=binding_2, profile=reviewer_profile(exec_cfg_2)))
            u_store_2 = reviewer_namespace(u_anchor_2, acct_identity_2)
            prov_1 = execution_provenance(exec_cfg_1)
            prov_2 = execution_provenance(exec_cfg_2)
            setup_db.execute(
                'INSERT INTO node.reviewer_execution_account(service_store,store,identity,initial_budget,available,capacity,performance_enabled,lifecycle_binding,execution_provenance) '
                'VALUES(%s,%s,%s,100000,100000,4,false,%s,%s)',
                (u_anchor_1, u_store_1, acct_identity_1, encoded(self.binding), encoded(prov_1)),
            )
            setup_db.execute(
                'INSERT INTO node.reviewer_execution_account(service_store,store,identity,initial_budget,available,capacity,performance_enabled,lifecycle_binding,execution_provenance) '
                'VALUES(%s,%s,%s,100000,100000,4,false,%s,%s)',
                (u_anchor_2, u_store_2, acct_identity_2, encoded(binding_2), encoded(prov_2)),
            )
            forget_verified_schemas()
            u_rec = UnifiedReviewerRecords(
                u_conn_1, database_identity=self.identity, service_store=u_anchor_1,
                store=u_store_1, runtime_role=u_role_1, identity=acct_identity_1,
                budget=100000, capacity=4, performance_enabled=False,
            )
            u_ledger = ReviewerExecutionLedger.from_records(u_rec, binding=self.binding, profile=u_profile_1)
            try:
                u_rec.check_execution_provenance(lambda: prov_1)
                u_ledger.reserve(self.request, 2000)
                u_ledger.attempt(self.request)
                u_ledger.finish(self.request, 'completed', result=self.result(), usage=dict(input_tokens=20, output_tokens=10))
                self.assertEqual(u_ledger.review_usage()['remaining'], 99970)
                with _u_connect(u_role_1) as db1:
                    self.assertEqual(db1.execute('SELECT count(*) FROM node.reviewer_execution_configuration').fetchone()[0], 1)
                    self.assertEqual(db1.execute('SELECT count(*) FROM node.reviewer_execution_account').fetchone()[0], 1)
                with _u_connect(u_role_2) as db2:
                    self.assertEqual(db2.execute('SELECT count(*) FROM node.reviewer_execution_configuration').fetchone()[0], 1)
                    self.assertEqual(db2.execute('SELECT count(*) FROM node.reviewer_execution_account').fetchone()[0], 1)
            finally:
                u_ledger.close()
            u_rec_lc = UnifiedReviewerRecords(
                u_conn_1, database_identity=self.identity, service_store=u_anchor_1,
                store=u_store_1, runtime_role=u_role_1, identity=acct_identity_1,
                budget=100000, capacity=4, performance_enabled=False,
            )
            try:
                lifecycle = u_rec_lc.lifecycle(binding=self.binding)
                self.assertEqual(lifecycle.status().state.value, 'open')
                self.assertEqual(lifecycle.close_namespace().state.value, 'closed')
            finally:
                u_rec_lc.close()

            # Non-root in-process factory + check_service + insert_account verification (always runs in CI).
            class _LocalReviewerFactory(ReviewerConnectionFactory):
                def __init__(self, profile, connect):
                    self.profile = profile
                    self._connect = connect
                    self._unified = None
                    self._closed = False

                def __call__(self):
                    return self._connect()

                def release(self, connection):
                    connection.close()

            binding_4 = deepcopy(self.binding)
            binding_4['run'] = str(uuid4())
            exec_cfg_4 = dict(binding=binding_4, review_model=None, review_token_budget=budget_value)
            u_profile_4 = reviewer_profile(exec_cfg_4)
            acct_id_4 = _digest(dict(binding=binding_4, profile=u_profile_4))
            ns_4 = reviewer_namespace(u_anchor_2, acct_id_4)
            rev_prof = ReviewerDatabaseProfile(
                database=u_db, user=u_role_2, password=self.password, host=self.params['host'],
                port=int(self.params['port']), sslrootcert=str(dezk_env.get('DEZK_TEST_POSTGRESQL_CA') or ''),
                database_identity=self.identity, store=u_anchor_2, epoch=1, budget_directory='/unused', schema_version=2,
            )
            u_factory = _LocalReviewerFactory(rev_prof, lambda: _u_connect(u_role_2))
            self.assertTrue(u_factory.is_unified())
            self.assertIs(u_factory.records_type(), UnifiedReviewerRecords)
            check_service(u_factory)
            with _u_connect(u_op_2) as op_conn:
                insert_account(
                    op_conn, u_factory.profile,
                    'INSERT INTO node.reviewer_execution_account(service_store,store,identity,initial_budget,available,capacity,performance_enabled,lifecycle_binding,execution_provenance) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (u_anchor_2, ns_4, acct_id_4, budget_value, budget_value, 4, False, encoded(binding_4), encoded(execution_provenance(exec_cfg_4))),
                    unified=True,
                )
            forget_verified_schemas()
            opened_4 = u_factory.open_backend(
                binding=binding_4, model_profile=u_profile_4, budget=budget_value, capacity=4, performance_enabled=False,
            )
            try:
                self.assertIsInstance(opened_4, UnifiedReviewerRecords)
            finally:
                opened_4.close()

            # Root ReviewerConnectionFactory + check_service + allocate_account on unified schema when root qualification is enabled.
            if dezk_env.get('DEZK_NATIVE_REVIEWER_PROFILE') == '1':
                binding_3 = deepcopy(self.binding)
                binding_3['run'] = str(uuid4())
                exec_cfg_3 = dict(binding=binding_3, review_model=None, review_token_budget=budget_value)
                alloc_req = CurrentReviewerRecords.allocation_request(
                    dict(binding=binding_3, profile=reviewer_profile(exec_cfg_3), budget=100000, capacity=4, performance_enabled=False),
                    lambda: exec_cfg_3,
                )
                root_payload = dict(
                    database=u_db, user=u_role_2, password=self.password, port=int(self.params['port']),
                    database_identity=self.identity, store=u_anchor_2,
                    certificate=Path(dezk_env.require('DEZK_TEST_POSTGRESQL_CA')).read_text(),
                    root=str(Path(__file__).resolve().parents[1]),
                    operator_user=u_op_2, operator_password=self.password,
                    alloc_request=alloc_req, profile_fields=self.profile_fields,
                )
                root_program = r'''import json, os, sys, tempfile
from pathlib import Path
value = json.load(sys.stdin); sys.path.insert(0, value.pop('root'))
from workspaces.reviewer_database import ReviewerConnectionFactory, read_reviewer_profile
from workspaces.service_schema_current import UnifiedReviewerRecords
from scripts.model_ledger_allocate import connect
from scripts.reviewer_database_launcher import check_service
from scripts.reviewer_database_allocate import allocate_account
assert os.geteuid() == 0
op_user = value.pop('operator_user'); op_pass = value.pop('operator_password')
alloc_req = value.pop('alloc_request'); fields = value.pop('profile_fields')
with tempfile.TemporaryDirectory(prefix='unified-reviewer-') as d:
 root = Path(d); root.chmod(0o711)
 ca = root / 'ca.crt'; ca.write_text(value.pop('certificate')); ca.chmod(0o644)
 budget = root / (value['database_identity'] + '-' + value['store'] + '-1'); budget.mkdir(mode=0o700)
 for n in ('0', '1'): (budget / n).touch(mode=0o600)
 prof = value | dict(schema=1, service='reviewer-execution', host='127.0.0.1', sslrootcert=str(ca), epoch=1, budget_directory=str(budget)) | fields
 rpath = root / 'runtime.json'; rpath.write_text(json.dumps(prof)); rpath.chmod(0o600)
 opath = root / 'operator.json'; opath.write_text(json.dumps(prof | dict(user=op_user, password=op_pass))); opath.chmod(0o600)
 alloc_dir = root / 'alloc'; alloc_dir.mkdir(mode=0o711); (alloc_dir / 'private').mkdir(mode=0o700)
 fd = os.open(rpath, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
 ofd = os.open(opath, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
 try:
  factory = ReviewerConnectionFactory(fd)
  operator = read_reviewer_profile(ofd)
  try:
   assert factory.is_unified()
   assert factory.records_type() is UnifiedReviewerRecords
   check_service(factory)
   with connect(operator) as db:
    allocate_account(db, factory, alloc_req, directory=alloc_dir)
  finally:
   factory.close()
 finally:
  os.close(fd); os.close(ofd)
print('unified-reviewer-root-ok')
'''
                cmd, c_env = root_python_command('-I', '-c', root_program)
                res = subprocess.run(cmd, input=json.dumps(root_payload), text=True, capture_output=True, timeout=30, env=c_env)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn('unified-reviewer-root-ok', res.stdout)

            # Tampering with unified policy, constraint, or function fails closed.
            setup_db.execute('CREATE POLICY evil_rev_allow ON node.reviewer_execution_reviews FOR SELECT USING (true)')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedReviewerRecords(
                    u_conn_1, database_identity=self.identity, service_store=u_anchor_1,
                    store=u_store_1, runtime_role=u_role_1, identity=acct_identity_1,
                    budget=100000, capacity=4, performance_enabled=False,
                )
            setup_db.execute('DROP POLICY evil_rev_allow ON node.reviewer_execution_reviews')
            setup_db.execute('ALTER TABLE node.reviewer_execution_reviews DROP CONSTRAINT node_reviewer_reviews_c3')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedReviewerRecords(
                    u_conn_1, database_identity=self.identity, service_store=u_anchor_1,
                    store=u_store_1, runtime_role=u_role_1, identity=acct_identity_1,
                    budget=100000, capacity=4, performance_enabled=False,
                )
            setup_db.execute('ALTER TABLE node.reviewer_execution_reviews ADD CONSTRAINT node_reviewer_reviews_c3 CHECK (terminal IN (0, 1))')
            setup_db.execute('CREATE OR REPLACE FUNCTION node.reviewer_execution_service_store() RETURNS UUID LANGUAGE sql STABLE SET search_path = pg_catalog AS $$ SELECT NULL::uuid $$')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedReviewerRecords(
                    u_conn_1, database_identity=self.identity, service_store=u_anchor_1,
                    store=u_store_1, runtime_role=u_role_1, identity=acct_identity_1,
                    budget=100000, capacity=4, performance_enabled=False,
                )


class MemoryReviewerRefusalTests(ReviewerRefusalCases, SimpleTestCase):
    """The shared refusal cases against the in-memory reviewer records."""
    def setUp(self):
        super().setUp()
        self.binding = {'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                        'generation': 3, 'run': str(uuid4()), 'policy_input_digest': 'a' * 64}
        self.profile = {'endpoint': 'https://host-selected.invalid', 'model': 'pinned-scripted',
                        'instructions': 'Evaluate the exact proposal once.', 'max_output_tokens': 256}
        self.request = {'schema': 1, 'nonce': str(uuid4()), 'binding': deepcopy(self.binding),
                        'statement': {'published': True, 'version': 2, 'guidance': 'Protect customer trust.'},
                        'subject': self.binding['owner']['subject'],
                        'content': action_proposal('computer-use', 'browser.click', {'x': 1, 'y': 2},
                                                  authority=deepcopy(self.binding)),
                        'operation': 'action.propose', 'mode': 'required'}
        self.calls, self.authorized = [], True
        self.new_account()

    def result(self, decision='pass'):
        r = self.request
        return _result(r['statement']['version'], _reviewed(r['subject'], r['content'], r['operation']),
                       decision=decision, mode=r['mode'], reason='Scripted test result.')

    def evaluator(self, transport=None):
        return GovernedReviewerEvaluator(self.ledger, transport=transport or self.transport,
                                         authorize=lambda request: self.authorized)

    def transport(self, profile, request, **limits):
        self.calls.append((profile, request, limits))
        row = self.account.reviews[request['nonce']]
        self.assertEqual((row['state'], row['terminal']), ('unknown', 0))
        return dict(request_digest=_digest(request), outcome='completed', result=self.result(),
                    usage=dict(input_tokens=20, output_tokens=10))

    def new_account(self, *, budget=100000, capacity=4):
        from .reviewer_store_memory import MemoryReviewerAccount
        self.account = MemoryReviewerAccount(self.binding, self.profile, budget=budget, capacity=capacity)
        self.ledger = self.open()

    def open(self):
        ledger = ReviewerExecutionLedger.from_records(self.account.records(), binding=self.binding,
                                                      profile=self.profile)
        self.addCleanup(ledger.close)
        return ledger
