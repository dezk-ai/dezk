"""Full MCP approval behavior on verified-TLS PostgreSQL."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import threading
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4
import psycopg
from psycopg import sql
from django.conf import settings
from testing.postgresql_test_support import create_database
from testing.mcp_server_test_support import MCPServerFixture
from .test_mcp_write_approval import MCPWriteApprovalContract
from .mcp_approval_postgresql import PostgreSQLMCPRecords
from .mcp_write_approval import MCPWriteApprovals
from .firecracker import ProviderDenied
from testing.provider_schema_test_support import ConnectorRecordsFixture
from control_plane import dezk_env


class SharedProviderContract:
    def test_call_retention_does_not_delete_proposals_or_reuse_shared_ids(self):
        from .retention import RETENTION_SECONDS
        log=self.open_shared_call_log()
        try:
            def record():
                return log.record(owner=self.owner,dispatch='synthetic',provider='mcp',operation='read',
                                  arguments={},outcome='read',audit_event='synthetic-audit')
            self.assertEqual(record(),1)
            proposal=self.propose()
            self.assertEqual(proposal['id'],2)
            self.assertEqual(record(),3)
            self.assertEqual([row['id'] for row in log.calls(self.owner['tenant'])],[1,3])
            self.assertEqual(log.alert_rows(self.owner['tenant'],None,'mcp')['latest'],3)
            self.clock.now += RETENTION_SECONDS+1
            self.assertEqual(log.purge(),2)
            self.assertEqual(self.approvals.row(self.request_id),proposal)
            self.assertEqual(record(),4)
        finally:log.close()


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),'Requires isolated verified-TLS PostgreSQL.')
class CurrentPostgreSQLMCPTests(ConnectorRecordsFixture, SharedProviderContract, MCPWriteApprovalContract, MCPServerFixture):
    def setUp(self):
        self.bootstrap_provider()
        super().setUp()

    def open_approvals(self):
        return MCPWriteApprovals.from_records(PostgreSQLMCPRecords(self.new_provider_records()),wall=self.clock)

    def open_shared_call_log(self):
        from .connector_call_log import ConnectorCallLog
        return ConnectorCallLog.from_records(self.new_provider_records(),clock=self.clock)


    def proposal(self):
        return self.propose()

    def test_concurrent_duplicate_insertion_returns_one_exact_proposal(self):
        row=self.proposal();value=json.loads(row['value']);invocation=json.loads(row['invocation'])
        # A fresh request drives two absent-row reads before either insertion.
        value['request']=str(uuid4())
        import threading
        barrier=threading.Barrier(2)
        def propose(_):
            approvals=self.open_approvals()
            records=approvals.records;read=records.row;seen=[]
            def overlap(request):
                result=read(request)
                if not seen:seen.append(True);barrier.wait(timeout=5)
                return result
            try:
                with patch.object(records,'row',side_effect=overlap):return approvals.propose(value,invocation)
            finally:approvals.close()
        with ThreadPoolExecutor(max_workers=2) as pool:rows=list(pool.map(propose,range(2)))
        self.assertEqual(rows[0],rows[1])
        self.assertEqual(json.loads(rows[0]['value']),value)
        self.assertEqual(self.operator.execute('SELECT count(*) FROM connector_calls.provider_operations WHERE request=%s',
                                             (value['request'],)).fetchone(),(1,))

    def test_concurrent_decisions_and_execution_transitions_have_one_winner(self):
        row=self.proposal()
        def decide(approved):
            approvals=self.open_approvals()
            try:
                try:return approvals.decide(self.owner,row['nonce'],row['revision'],approved)['state']
                except ProviderDenied:return 'refused'
            finally:approvals.close()
        with ThreadPoolExecutor(max_workers=2) as pool:states=list(pool.map(decide,[True,True]))
        self.assertEqual(sorted(states),['approved','refused'])
        def transition(_):
            approvals=self.open_approvals()
            try:return approvals.transition(self.request_id,'approved','attempted')
            finally:approvals.close()
        with ThreadPoolExecutor(max_workers=2) as pool:answers=list(pool.map(transition,range(2)))
        self.assertEqual(sorted(answers),[False,True])
        # An approval that races the end of its turn: one of them wins, and a withdrawn write is never sent.
        for _ in range(4):
            row,barrier=self.propose(request=str(uuid4())),threading.Barrier(2)
            def race(end,row=row,barrier=barrier):
                approvals=self.open_approvals()
                try:
                    barrier.wait(5)
                    try:
                        if end:return approvals.withdraw(self.owner,self.dispatch,row['request'])
                        return approvals.decide(self.owner,row['nonce'],row['revision'],True)['state']=='approved'
                    except ProviderDenied:return False
                finally:approvals.close()
            with ThreadPoolExecutor(max_workers=2) as pool:ended,approved=pool.map(race,(True,False))
            self.assertEqual(ended+approved,1)
            self.assertEqual(self.approvals.row(row['request'])['state'],'refused' if ended else 'approved')
            self.assertEqual(self.approvals.transition(row['request'],'approved','attempted'),approved)
        self.assertEqual(self.tool_calls(),[])

    def test_runtime_cannot_change_exact_proposal_evidence_or_delete_it(self):
        row=self.proposal()
        for statement in ("UPDATE connector_calls.provider_operations SET value='{}'",
            "UPDATE connector_calls.provider_operations SET owner='other'",
            'UPDATE connector_calls.provider_operations SET revision=2',
            'DELETE FROM connector_calls.provider_operations','SELECT * FROM connector_calls.django_migrations'):
            with self.subTest(statement=statement),self.connect() as db:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):db.execute(statement)
        self.assertEqual(self.approvals.row(self.request_id),row)

    @contextmanager
    def lose_write_acknowledgement(self):
        records=self.approvals.records._records;connect=records.connect
        def lost_ack():
            db=connect();atomic=db.transaction;changed=[]
            @contextmanager
            def transaction(*args,**kwargs):
                with atomic(*args,**kwargs):yield
                if changed:raise psycopg.OperationalError('Synthetic lost acknowledgement')
            execute=db.execute
            def remember(query,values=None,**kwargs):
                if isinstance(query,str) and query.startswith(('UPDATE connector_calls.provider_operations',
                                                               'INSERT INTO connector_calls.provider_operations')):
                    changed.append(True)
                return execute(query,values,**kwargs)
            db.execute=remember;db.transaction=transaction
            return db
        with patch.object(records,'connect',side_effect=lost_ack):yield

    def test_lost_proposal_commit_acknowledgement_retains_the_same_pending_request(self):
        with self.lose_write_acknowledgement(),self.assertRaises(ProviderDenied):
            self.propose()
        original=self.approvals.row(self.request_id)
        self.assertEqual(original['state'],'waiting')
        self.assertEqual(self.tool_calls(),[])
        self.assertEqual(self.propose(),original)
        self.assertEqual(self.approvals.row(self.request_id),original)
        self.assertEqual(self.operator.execute('SELECT count(*) FROM connector_calls.provider_operations').fetchone(),(1,))

    def test_lost_attempt_commit_acknowledgement_does_not_send_or_retry(self):
        row=self.proposal()
        self.approvals.decide(self.owner,row['nonce'],row['revision'],True)
        with self.lose_write_acknowledgement(),self.assertRaises(ProviderDenied):
            self.approvals.transition(self.request_id,'approved','attempted')
        self.assertEqual(self.approvals.row(self.request_id)['state'],'attempted')
        # The route proxy begins only an approved proposal, so the lost attempt is never sent again.
        self.assertFalse(self.approvals.transition(self.request_id,'approved','attempted'))
        self.assertEqual(self.tool_calls(),[])

    @skipUnless(dezk_env.get('DEZK_TEST_POSTGRESQL_BIN'),'Requires isolated PostgreSQL dump/restore tools.')
    def test_inactive_restore_retains_unknown_proposals_and_the_shared_id_floor(self):
        import subprocess
        row=self.proposal()
        self.approvals.decide(self.owner,row['nonce'],row['revision'],True)
        self.approvals.transition(self.request_id,'approved','attempted')
        self.approvals.transition(self.request_id,'attempted','completed',outcome={'outcome':'unknown','reply':{'outcome':'unknown'}})
        original=self.approvals.row(self.request_id)
        copied='mcp_restore_'+uuid4().hex
        self.admin.execute(create_database(copied,owner=self.owner_role))
        try:
            with tempfile.TemporaryDirectory(prefix='mcp-approval-restore-') as directory:
                dump=Path(directory)/'provider.dump';descriptor=os.open(dump,os.O_CREAT|os.O_WRONLY|os.O_EXCL,0o600)
                binary=Path(dezk_env.require('DEZK_TEST_POSTGRESQL_BIN'))
                env=os.environ|{'PGPASSWORD':self.params['password'],'PGSSLMODE':'verify-full','PGSSLROOTCERT':self.params['sslrootcert']}
                args=['--host',self.params['host'],'--port',str(self.params['port']),'--username',self.params['user']]
                with os.fdopen(descriptor,'wb') as output:
                    subprocess.run([str(binary/'pg_dump'),*args,'--format=custom','--no-owner','--schema=connector_calls',
                        '--dbname',self.database],env=env,stdout=output,stderr=subprocess.PIPE,check=True,timeout=30)
                subprocess.run([str(binary/'pg_restore'),*args,'--exit-on-error','--no-owner','--role',self.owner_role,
                    '--dbname',copied,str(dump)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=30)
            with psycopg.connect(**self.params,dbname=copied,autocommit=True) as db:
                db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(copied)))
                db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
                db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(copied),sql.Identifier(self.role)))
            def restored_connection():
                return psycopg.connect(**(self.params|dict(user=self.role,password=self.password)),dbname=copied,autocommit=True)
            from .connector_call_postgresql import PostgreSQLCallRecords
            checked=PostgreSQLCallRecords(restored_connection,database_identity=self.identity,store=self.store,runtime_role=self.role)
            approvals=MCPWriteApprovals.from_records(PostgreSQLMCPRecords(checked),wall=self.clock)
            try:
                self.assertEqual(approvals.row(self.request_id),original)
                self.assertFalse(approvals.transition(self.request_id,'approved','attempted'))
                value=json.loads(original['value']);value['request']=str(uuid4())
                later=approvals.propose(value,json.loads(original['invocation']))
                self.assertGreater(later['id'],original['id'])
            finally:approvals.close()
        finally:self.admin.execute(sql.SQL('DROP DATABASE {} WITH(FORCE)').format(sql.Identifier(copied)))
