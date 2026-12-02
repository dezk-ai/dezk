"""Model-ledger run namespaces and the checked operator target transaction.

These came from the removed SQLite model-ledger copy module.
The namespace address and the operator transaction are application guards, not boundaries.
This module does not drain a service, select a backend or authorize a model call.
"""
from contextlib import contextmanager
from uuid import UUID,uuid5

import psycopg
from psycopg.pq import TransactionStatus

from .admission_owner import owner_checked
from .model_ledger_schema_generated import COLUMNS
from .operator_records import canonical,identifier
from .transfer_operator_login import checked_operator_login

TABLES={table:tuple(name for name,_,_ in columns if name not in ('store','position')) for table,columns in COLUMNS.items() if table in ('budget','calls','round_turns','rounds','round_tool_reviews','browser_call_attempts','performance_outbox')}


def namespace_for_run(anchor,owner,run):
    identifier(anchor);identifier(run);owner_checked(owner)
    return str(uuid5(UUID(anchor),canonical(dict(service='model-ledger',owner=owner,run=run)).decode('ascii')))


def check_shape(db,*,schema_version=2):
    if type(schema_version) is not int or schema_version != 2:raise ValueError
    from .service_schema_current import CurrentModelLedgerRecords
    from .runtime_postgresql_schema import schema_fingerprint
    policy=CurrentModelLedgerRecords.schema_policy
    if schema_fingerprint(db,policy.queries)!=policy.fingerprint:raise ValueError
    columns=policy.columns
    rows=db.execute("SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull "
        "FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='model_ledger' AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum").fetchall()
    # The current recorder is private operator state, not a run namespace.
    rows=[row for row in rows if row[0]!='django_migrations']
    expected=[(table,*column) for table,fields in sorted(columns.items()) for column in fields]
    if rows!=expected:raise ValueError


@contextmanager
def target(operator,binding,*,schema_version=2):
    if (not isinstance(operator,psycopg.Connection) or not operator.autocommit
            or operator.info.transaction_status!=TransactionStatus.IDLE):raise ValueError
    with operator.transaction():
        operator.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        operator.execute("SET LOCAL search_path=pg_catalog,model_ledger")
        operator.execute("SET LOCAL lock_timeout='1s'")
        operator.execute("SET LOCAL statement_timeout='5s'")
        operator.execute("SET LOCAL transaction_timeout='30s'")
        operator.execute("SET LOCAL synchronous_commit='on'")
        checked_operator_login(operator,database=binding['database'],runtime_role=binding['user'])
        check_shape(operator,schema_version=schema_version)
        anchor=operator.execute('SELECT database_identity,schema_version,epoch,runtime_role,next_review_position,next_outbox_position,next_round_position '
            'FROM configuration WHERE store=%s FOR UPDATE',(binding['store'],)).fetchall()
        if anchor!=[(UUID(binding['database_identity']),schema_version,binding['epoch'],binding['user'],0,0,0)]:raise ValueError
        for table in set(COLUMNS)-{'configuration'}:
            if operator.execute(f'SELECT 1 FROM model_ledger.{table} WHERE store=%s LIMIT 1',(binding['store'],)).fetchone():raise ValueError
        yield operator
