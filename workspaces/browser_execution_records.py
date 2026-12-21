"""Closed browser source records under one checked owning transaction.

This module imports no operator models. Every source write takes the namespace
row lock and checks closure in READ COMMITTED before changing evidence.
"""
from contextlib import contextmanager
from functools import cache
import hashlib
import json
import re
from uuid import UUID, uuid5

from . import browser_execution_schema_generated as _schema_manifest
from .browser_execution_contract import BrowserNamespace
from .namespace_retirement_contract import CleanupResult
from .conversations import identifier
from .desktop_authority import canonical_bytes
from .admission_owner import owner_checked
from .errors import ProviderDenied
from .runtime_postgresql_records import CheckedServiceRecords
from .runtime_postgresql_schema import (
    UnifiedServiceSchemaSpec,
    detect_unified_service_schema,
    unified_rls_policies,
    verify_unified_service_schema_once,
)
from .browser_execution_schema import REFUSAL, SCHEMA_POLICY

_BROWSER_TABLE_PATTERN = re.compile(
    r"('(?:''|[^'])*')|\bbrowser_execution\.(configuration|namespaces|policy_decisions|reviews)\b"
)

_UNIFIED_BROWSER_EXECUTION_SPEC = UnifiedServiceSchemaSpec(
    target_schema='node',
    legacy_schema='browser_execution',
    columns={
        'browser_execution_configuration': _schema_manifest.COLUMNS['configuration'],
        'browser_execution_namespaces': _schema_manifest.COLUMNS['namespaces'] + (('store', 'uuid', True),),
        'browser_execution_policy_decisions': _schema_manifest.COLUMNS['policy_decisions'] + (('store', 'uuid', True),),
        'browser_execution_reviews': _schema_manifest.COLUMNS['reviews'] + (('store', 'uuid', True),),
    },
    table_privileges={
        f'browser_execution_{table}': SCHEMA_POLICY.table_privileges[table]
        for table in ('configuration', 'namespaces', 'policy_decisions', 'reviews')
    },
    updates={
        f'browser_execution_{table}': SCHEMA_POLICY.updates[table]
        for table in ('configuration', 'namespaces', 'policy_decisions', 'reviews')
    },
    policies=unified_rls_policies(
        'browser_execution_configuration',
        ('browser_execution_namespaces', 'browser_execution_policy_decisions', 'browser_execution_reviews'),
    ),
    checked_functions=(
        'browser_execution_store',
        'browser_execution_preserve_configuration',
        'browser_execution_preserve_namespaces',
        'browser_execution_preserve_policy_decisions',
        'browser_execution_preserve_reviews',
        'browser_execution_require_delete_phase',
    ),
    executable_functions=('node.browser_execution_store()',),
    triggers=(
        ('browser_execution_configuration', 'O', 'browser_execution_preserve_configuration', False),
        ('browser_execution_namespaces', 'O', 'browser_execution_preserve_namespaces', False),
        ('browser_execution_policy_decisions', 'O', 'browser_execution_preserve_policy_decisions', False),
        ('browser_execution_policy_decisions', 'O', 'browser_execution_require_delete_phase', False),
        ('browser_execution_reviews', 'O', 'browser_execution_require_delete_phase', False),
        ('browser_execution_reviews', 'O', 'browser_execution_preserve_reviews', False),
    ),
    catalog_fingerprint='469db197b91219720782f581031be848aee6c34a8c2afc8084a5a1bd73a494b2',
    refusal=REFUSAL,
)


@cache
def _rewrite_browser_execution_sql(statement):
    """Rewrite legacy ``browser_execution.<table>`` SQL to store-scoped ``node.browser_execution_*``."""
    return _BROWSER_TABLE_PATTERN.sub(
        lambda match: match.group(1) if match.group(1) is not None else 'node.browser_execution_' + match.group(2),
        statement,
    )


def _browser_execution_is_unified(connect):
    return detect_unified_service_schema(
        connect,
        target_schema='node',
        target_table='browser_execution_configuration',
        legacy_schema='browser_execution',
        legacy_table='configuration',
        refusal=REFUSAL,
    )


def encoded(value):
    return canonical_bytes(value).decode('ascii')


def namespace_id(store, binding):
    owner_checked(binding.owner)
    identifier(binding.run)
    if (type(binding.generation) is not int or not 0 <= binding.generation < 2**63
            or binding.review_capacity != 4096 or binding.policy_capacity != 128):
        raise ProviderDenied(REFUSAL)
    return str(uuid5(UUID(store), encoded(dict(owner=binding.owner, run=binding.run,
                                              generation=binding.generation))))


class PostgreSQLBrowserBackend(CheckedServiceRecords):
    schema_version = 1
    schema_policy = SCHEMA_POLICY
    configuration = 'browser_execution.configuration'
    refusal = REFUSAL
    _namespace_conflict = '(namespace)'

    def current_time(self):
        return float(self._execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())').fetchone()[0])


class UnifiedBrowserBackend(PostgreSQLBrowserBackend):
    """Unified ``node.browser_execution_*`` adapter scoped by store RLS."""

    _namespace_conflict = '(store,namespace)'

    def _connection_schema(self):
        return 'node'

    def _verify_schema(self, connection):
        verify_unified_service_schema_once(
            connection,
            self.role,
            _UNIFIED_BROWSER_EXECUTION_SPEC,
            (self.identity, self.store, self.epoch),
        )

    def _check_binding(self, connection):
        actual = connection.execute(
            'SELECT database_identity,store,epoch,schema_version,runtime_role '
            'FROM node.browser_execution_configuration WHERE store=%s',
            (self.store,),
        ).fetchall()
        if actual != [(self.identity, self.store, self.epoch, self.schema_version, self.role)]:
            raise ProviderDenied(self.refusal)

    def _prepare_query(self, query):
        return _rewrite_browser_execution_sql(query)


class BrowserExecutionRecords:
    def __init__(self, backend, binding):
        if not isinstance(binding, BrowserNamespace):
            raise ProviderDenied(REFUSAL)
        self.backend, self.binding = backend, binding
        self.namespace = namespace_id(str(backend.store), binding)
        self.active = False
        self.writing = False
        self.closed = False

    def _execute(self, query, values=()):
        return self.backend._execute(query, values)

    def _expected(self):
        b = self.binding
        return (b.owner['tenant'], b.owner['subject'], b.owner['workspace'], b.run,
                b.generation, encoded(b.statement), b.review_capacity, b.policy_capacity, self.backend.epoch)

    def _namespace(self, *, lock=False):
        row = self._execute('SELECT tenant,subject,workspace,run,generation,statement,review_capacity,policy_capacity,epoch,closed_at,retired_at FROM browser_execution.namespaces WHERE namespace=%s' + (' FOR UPDATE' if lock else ''), (self.namespace,)).fetchone()
        if row is None or tuple(row[:9]) != self._expected():
            raise ProviderDenied(REFUSAL)
        return row

    @contextmanager
    def operation(self, *, write=False, lifecycle=False):
        if self.closed:
            raise ProviderDenied(REFUSAL)
        if self.active:
            if write and not self.writing:
                raise ProviderDenied(REFUSAL)
            yield
            return
        with self.backend.transaction(readonly=not write):
            row = self._namespace(lock=write)
            if write and not lifecycle and row[9] is not None:
                raise ProviderDenied('Browser namespace is closed.')
            self.active, self.writing = True, write
            try:
                yield
            finally:
                self.active = self.writing = False

    def enroll(self):
        with self.backend.transaction():
            conflict = getattr(self.backend, '_namespace_conflict', '(namespace)')
            self._execute(
                f'INSERT INTO browser_execution.namespaces(namespace,tenant,subject,workspace,run,generation,statement,review_capacity,policy_capacity,epoch) '
                f'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT{conflict} DO NOTHING',
                (self.namespace, *self._expected()),
            )
            if self._namespace(lock=True)[9] is not None:
                raise ProviderDenied('Browser namespace cannot reopen.')

    def close(self):
        self.closed = True
        self.backend.close()

    def close_namespace(self):
        with self.operation(write=True, lifecycle=True):
            # No prepared frame means this command never reached the audit
            # sink, so it could not have reached attempt/relay.
            self._execute("UPDATE browser_execution.reviews SET state='abandoned' WHERE namespace=%s AND state='reviewed' AND audit_prepared IS NULL", (self.namespace,))
            self._execute('UPDATE browser_execution.policy_decisions AS p SET abandoned=true WHERE namespace=%s AND NOT EXISTS (SELECT 1 FROM browser_execution.reviews r WHERE r.namespace=p.namespace AND r.request=p.request AND (r.state<>\'abandoned\' OR r.audit_prepared IS NOT NULL))', (self.namespace,))
            self._execute('UPDATE browser_execution.namespaces SET closed_at=COALESCE(closed_at,%s) WHERE namespace=%s', (self.backend.current_time(), self.namespace))
            return self.status()

    def status(self):
        with self.operation():
            row = self._namespace()
            blockers = []
            if row[9] is None:
                blockers.append('live')
            cursor = self._execute('SELECT request,state,outcome,abandoned,policy_input_digest,result_digest,decision FROM browser_execution.policy_decisions WHERE namespace=%s', (self.namespace,))
            names = [column.name if hasattr(column,'name') else column[0] for column in cursor.description]
            policies = {values[0]:dict(zip(names,values,strict=True)) for values in cursor.fetchall()}
            cursor = self._execute('SELECT * FROM browser_execution.reviews WHERE namespace=%s', (self.namespace,))
            names = [column.name if hasattr(column,'name') else column[0] for column in cursor.description]
            for values in cursor.fetchall():
                review = dict(zip(names,values,strict=True))
                if review['state'] not in ('created','denied','abandoned'):
                    blockers.append('unresolved')
                elif review['state'] == 'abandoned':
                    if review['audit_prepared'] is not None or review['audit_acknowledgement'] is not None:
                        blockers.append('audit')
                else:
                    try:
                        if not self._acknowledged(review,policies.get(review['request'])):
                            blockers.append('audit')
                    except (TypeError,ValueError,KeyError,ProviderDenied):
                        blockers.append('audit')
            for policy in policies.values():
                if not policy['abandoned'] and (policy['state'] != 'finished' or json.loads(policy['outcome'] or '{}').get('state') not in ('confirmed','denied','failed')):
                    blockers.append('pending')
            return dict(state='retired' if row[10] is not None else 'closed' if row[9] is not None else 'open', blockers=sorted(set(blockers)), closed_at=row[9])

    def prepare_audit(self, *, request, metadata):
        identifier(request)
        if metadata.get('request') != request or metadata.get('owner') != self.binding.owner or metadata.get('generation') != self.binding.generation or metadata.get('run') != self.binding.run:
            raise ProviderDenied(REFUSAL)
        with self.operation(write=True):
            row = self._review(request)
            if row is None:
                raise ProviderDenied(REFUSAL)
            policy = self._policy(request)
            if (policy is None or policy['decision'] is None
                    or metadata.get('review_proposal_digest') != row['proposal_digest']
                    or metadata.get('review_result_digest') != row['result_digest']
                    or metadata.get('policy_input_digest') != policy['policy_input_digest']
                    or metadata.get('policy_result_digest') != json.loads(policy['decision'])['result_digest']):
                raise ProviderDenied(REFUSAL)
            frame = encoded(dict(event=request, metadata=metadata, namespace=self.namespace, epoch=self.backend.epoch))
            if row['audit_prepared'] is not None and row['audit_prepared'] != frame:
                raise ProviderDenied(REFUSAL)
            self._execute('UPDATE browser_execution.reviews SET audit_prepared=%s WHERE namespace=%s AND request=%s', (frame,self.namespace,request))

    def acknowledged(self, request, *, outcome=None, metadata=None):
        """Read an exact previously authenticated acknowledgement for replay.

        It is written only after an accepted finish (edition.audit_accepted). It is
        never a lookup of terminal state in another ledger or permission to repeat
        an uncertain effect.
        """
        with self.operation():
            return self._acknowledged(self._review(request),self._policy(request),outcome=outcome,metadata=metadata)

    def _acknowledged(self, row, policy, *, outcome=None, metadata=None):
        # Both serving and bulk eligibility use this same pure frame check.
        if row is None or row['audit_acknowledgement'] is None:
            return False
        try:
            saved = json.loads(row['audit_acknowledgement'])
            expected = self._ack_frame(row,saved['policy_outcome'])
            if encoded(expected) != row['audit_acknowledgement']:
                raise ProviderDenied(REFUSAL)
            prepared = saved['prepared']['metadata']
            if policy is not None and (policy['state'] != 'finished'
                    or policy['outcome'] != saved['policy_outcome']
                    or policy['policy_input_digest'] != prepared['policy_input_digest']
                    or policy['result_digest'] != prepared['policy_result_digest']
                    or json.loads(policy['decision'])['result_digest'] != prepared['policy_result_digest']):
                raise ProviderDenied(REFUSAL)
            if outcome is not None and saved['outcome'] != outcome:
                raise ProviderDenied(REFUSAL)
            if metadata is not None and prepared != metadata:
                raise ProviderDenied(REFUSAL)
        except (ValueError,TypeError,KeyError):
            raise ProviderDenied(REFUSAL) from None
        return True

    def acknowledge(self, *, request, event, outcome):
        with self.operation(write=True):
            row = self._review(request)
            policy = self._policy(request)
            if row is not None and row['state'] == 'unknown':
                return False
            if (row is None or policy is None or row['audit_prepared'] is None
                    or event != request or row['state'] not in ('created','denied')
                    or outcome != row['state'] or policy['state'] != 'finished'
                    or json.loads(policy['outcome'])['state'] != {'created':'confirmed','denied':'denied'}[outcome]):
                raise ProviderDenied(REFUSAL)
            frame = encoded(self._ack_frame(row,policy['outcome']))
            if row['audit_acknowledgement'] is not None and row['audit_acknowledgement'] != frame:
                raise ProviderDenied(REFUSAL)
            self._execute('UPDATE browser_execution.reviews SET audit_acknowledgement=%s WHERE namespace=%s AND request=%s', (frame,self.namespace,request))

    def _ack_frame(self, row, policy_outcome):
        prepared = json.loads(row['audit_prepared'])
        metadata = prepared['metadata']
        expected = dict(request=row['request'],owner=self.binding.owner,run=self.binding.run,
            generation=self.binding.generation,review_proposal_digest=row['proposal_digest'],
            review_result_digest=row['result_digest'])
        if (prepared['event'] != row['request'] or prepared['namespace'] != self.namespace
                or prepared['epoch'] != self.backend.epoch
                or any(metadata.get(key) != value for key,value in expected.items())
                or json.loads(policy_outcome)['state'] != {'created':'confirmed','denied':'denied'}[row['state']]):
            raise ProviderDenied(REFUSAL)
        return dict(prepared=prepared,event=row['request'],request=row['request'],outcome=row['state'],
            owner=self.binding.owner,run=self.binding.run,generation=self.binding.generation,
            namespace=self.namespace,epoch=self.backend.epoch,binding=row['binding_digest'],
            proposal_digest=row['proposal_digest'],result_digest=row['result_digest'],
            response_digest=hashlib.sha256((row['response'] or 'null').encode()).hexdigest(),
            policy_outcome=policy_outcome)

    def receipt(self, page):
        with self.operation():
            row = self._execute('SELECT cleanup_page,cleanup_result,cleanup_acknowledged FROM browser_execution.namespaces WHERE namespace=%s', (self.namespace,)).fetchone()
            if row[0] != page or row[1] is None:
                raise ProviderDenied(REFUSAL)
            return dict(page=page, result=json.loads(row[1]), acknowledged=row[2])

    def cleanup(self, authority, *, page, limit):
        from .namespace_retirement_contract import NamespaceScope
        from .retention import RETENTION_SECONDS
        if type(page) is not int or page < 1 or type(limit) is not int or not 1 <= limit <= 128:
            raise ProviderDenied(REFUSAL)
        b = self.binding
        scope = NamespaceScope('browser-execution', str(self.backend.identity), str(self.backend.store),
            self.backend.epoch, self.namespace, b.owner['tenant'], b.owner['subject'], b.owner['workspace'], b.run)
        request = str(uuid5(UUID(self.namespace), encoded(dict(epoch=self.backend.epoch,page=page,limit=limit))))
        with authority.maintenance(scope):
            with self.operation(write=True, lifecycle=True):
                row = self._execute('SELECT cleanup_page,cleanup_result,cleanup_acknowledged,retired_at FROM browser_execution.namespaces WHERE namespace=%s', (self.namespace,)).fetchone()
                if page == row[0] and row[1] is not None:
                    result = json.loads(row[1])
                    if result['limit'] != limit:
                        raise ProviderDenied(REFUSAL)
                    if row[2]:
                        return CleanupResult(result['removed'],result['retired'])
                elif page == row[0]+1 and row[2] and row[3] is not None:
                    return CleanupResult(0,True)
                elif page == row[0] + 1 and row[2] and row[3] is None:
                    state = self.status()
                    cutoff = self.backend.current_time() - RETENTION_SECONDS
                    if state['state'] != 'closed' or state['blockers'] or state['closed_at'] is None or state['closed_at']>cutoff:
                        raise ProviderDenied('Browser namespace is not eligible for retention.')
                    result = dict(limit=limit,phase='prepared')
                    self._execute('UPDATE browser_execution.namespaces SET cleanup_page=%s,cleanup_result=%s,cleanup_acknowledged=false WHERE namespace=%s', (page,encoded(result),self.namespace))
                else:
                    raise ProviderDenied(REFUSAL)
            if result['phase'] == 'prepared':
                authority.reserve(scope,request,page,limit)
                with self.operation(write=True, lifecycle=True):
                    current = self.receipt(page)
                    if current['result'] != result or current['acknowledged']:
                        raise ProviderDenied(REFUSAL)
                    if self.status()['blockers']:
                        raise ProviderDenied(REFUSAL)
                    removed = 0
                    # Keep the acknowledgement-bearing review until its policy
                    # row has gone, so each remaining source page retains proof.
                    for table in ('policy_decisions','reviews'):
                        keys = self._execute('SELECT request FROM browser_execution.'+table+' WHERE namespace=%s ORDER BY request LIMIT %s', (self.namespace,limit-removed)).fetchall()
                        for (key,) in keys:
                            self._execute('DELETE FROM browser_execution.'+table+' WHERE namespace=%s AND request=%s', (self.namespace,key))
                        removed += len(keys)
                    remaining = self._execute('SELECT EXISTS(SELECT 1 FROM browser_execution.reviews WHERE namespace=%s) OR EXISTS(SELECT 1 FROM browser_execution.policy_decisions WHERE namespace=%s)', (self.namespace,self.namespace)).fetchone()[0]
                    result = dict(limit=limit,phase='committed',removed=removed,retired=not remaining)
                    self._execute('UPDATE browser_execution.namespaces SET cleanup_result=%s WHERE namespace=%s', (encoded(result),self.namespace))
            authority.finish(scope,request,page,limit,result)
            with self.operation(write=True, lifecycle=True):
                if self.receipt(page)['result'] != result:
                    raise ProviderDenied(REFUSAL)
                self._execute('UPDATE browser_execution.namespaces SET cleanup_acknowledged=true,retired_at=CASE WHEN %s THEN COALESCE(retired_at,%s) ELSE retired_at END WHERE namespace=%s', (result['retired'],self.backend.current_time(),self.namespace))
            return CleanupResult(result['removed'],result['retired'])

    def _row(self, table, request):
        cursor = self._execute('SELECT * FROM browser_execution.' + table + ' WHERE namespace=%s AND request=%s', (self.namespace,request))
        row = cursor.fetchone()
        return None if row is None else dict(
            zip((column.name if hasattr(column, 'name') else column[0] for column in cursor.description),
                row, strict=True))

    def _review(self, request):
        return self._row('reviews',request)

    def _policy(self, request):
        return self._row('policy_decisions',request)


class BrowserReviewRecords:
    def __init__(self, records):
        self.records = records

    def close(self):
        pass  # The service owns the shared records and protected factory.

    def transaction(self):
        return self.records.operation(write=True)

    def review_configuration(self):
        with self.records.operation():
            return self.records.binding.review_capacity, encoded(self.records.binding.statement)

    def review_row(self, request):
        with self.records.operation():
            return self.records._review(request)

    def review_count(self):
        with self.records.operation():
            return self.records._execute('SELECT count(*) FROM browser_execution.reviews WHERE namespace=%s',(self.records.namespace,)).fetchone()[0]

    def review_insert(self, values):
        request,binding,proposal,proposal_digest,result,result_digest = values
        authority = json.loads(proposal)['authority']
        scope = self.records.binding
        if any(authority.get(k) != v for k,v in dict(owner=scope.owner,run=scope.run,generation=scope.generation,request=request).items()):
            raise ProviderDenied(REFUSAL)
        with self.records.operation(write=True):
            self.records._execute('INSERT INTO browser_execution.reviews(namespace,request,binding_digest,proposal,proposal_digest,result,result_digest,recorded_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(self.records.namespace,*values,self.records.backend.current_time()))

    def review_attempt(self, request, binding):
        with self.records.operation(write=True):
            row = self.records._review(request)
            if row is None or row['binding_digest'] != binding or row['audit_prepared'] is None:
                raise ProviderDenied(REFUSAL)
            self.records._execute("UPDATE browser_execution.reviews SET state='attempted' WHERE namespace=%s AND request=%s",(self.records.namespace,request))

    def review_finish(self, request, binding, state, response):
        with self.records.operation(write=True):
            self.records._execute('UPDATE browser_execution.reviews SET state=%s,response=%s WHERE namespace=%s AND request=%s AND binding_digest=%s',(state,response,self.records.namespace,request,binding))


class BrowserPolicyRecords:
    def __init__(self, records):
        self.records = records

    def close(self):
        pass

    def transaction(self):
        return self.records.operation(write=True)

    def policy_capacity(self):
        with self.records.operation():
            return self.records.binding.policy_capacity

    def policy_count(self):
        with self.records.operation():
            return self.records._execute('SELECT count(*) FROM browser_execution.policy_decisions WHERE namespace=%s',(self.records.namespace,)).fetchone()[0]

    def policy_row(self, request):
        with self.records.operation():
            return self.records._policy(request)

    def policy_insert(self, values):
        scope = self.records.binding
        value = json.loads(values[1])
        if any(value.get(k) != v for k,v in dict(owner=scope.owner,run=scope.run,generation=scope.generation,request=values[0]).items()):
            raise ProviderDenied(REFUSAL)
        with self.records.operation(write=True):
            self.records._execute("INSERT INTO browser_execution.policy_decisions(namespace,request,policy_input,policy_input_digest,recorded_at,state) VALUES(%s,%s,%s,%s,%s,'reserved')",(self.records.namespace,*values[:-1],self.records.backend.current_time()))

    def policy_decide(self, values):
        return self._update("decision=%s,result_digest=%s,state='decided'",values)

    def policy_outcome(self, values):
        return self._update('outcome=%s',values)

    def policy_finish(self, values):
        return self._update("outcome=%s,state='finished'",values)

    def _update(self, statement, values):
        with self.records.operation(write=True):
            return self.records._execute('UPDATE browser_execution.policy_decisions SET '+statement+' WHERE namespace=%s AND request=%s',(*values[:-1],self.records.namespace,values[-1])).rowcount

    def policy_purge(self, cutoff):
        # This store purges nothing; no row retires on write.
        return 0
