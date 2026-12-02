"""Closed batched catalog proof shapes, including failures that must refuse."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import psycopg

from .firecracker import ProviderDenied
from .runtime_postgresql_privileges import read_relation_access
from control_plane import dezk_env

RELATIONS = [(10, 'service', 'records', 'r', False), (20, 'public', 'counter', 'S', False)]
TABLE = [(10, [True, False, False, False, False, False, False, False], [False] * 8)]
SEQUENCE = [(20, [False] * 3, [False] * 3)]
COLUMNS = [(10, 1, 'owner', 'uuid', True, [True, False, False, False], [False] * 4)]


class Catalog:
    def __init__(self, tables=None, sequences=None, columns=None):
        self.tables = deepcopy(TABLE if tables is None else tables)
        self.sequences = deepcopy(SEQUENCE if sequences is None else sequences)
        self.columns = deepcopy(COLUMNS if columns is None else columns)
        self.calls = []

    def execute(self, statement, parameters):
        self.calls.append((statement, parameters))
        self.rows = (self.columns if 'has_column_privilege' in statement else
                     self.sequences if 'has_sequence_privilege' in statement else self.tables)
        return self

    def fetchall(self):
        return self.rows


class RelationAccessTests(TestCase):


    def test_missing_duplicate_or_unexpected_relation_proof_refuses(self):
        for rows in ([], TABLE + TABLE, [(99, TABLE[0][1], TABLE[0][2])]):
            with self.subTest(rows=rows), self.assertRaisesRegex(ProviderDenied, 'closed catalog'):
                read_relation_access(Catalog(tables=rows), RELATIONS, refusal='closed catalog')

    def test_missing_or_non_boolean_privilege_cells_refuse(self):
        for actual, grantable in (([True], [False] * 8), ([None] * 8, [False] * 8),
                                   ([1] * 8, [False] * 8), ([False] * 8, [None] * 8)):
            with self.subTest(actual=actual), self.assertRaisesRegex(ProviderDenied, 'closed catalog'):
                read_relation_access(Catalog(tables=[(10, actual, grantable)]), RELATIONS,
                                     refusal='closed catalog')

    def test_duplicate_column_or_malformed_row_refuses_without_a_driver_dump(self):
        for columns in (COLUMNS + COLUMNS, [(10, 1, 'owner')],
                        [(20, 1, 'owner', 'uuid', True, [True] * 4, [False] * 4)]):
            with self.subTest(columns=columns), self.assertRaisesRegex(ProviderDenied, 'closed catalog'):
                read_relation_access(Catalog(columns=columns), RELATIONS, refusal='closed catalog')

    def test_empty_catalog_does_not_issue_queries_or_invent_proof(self):
        catalog = Catalog()
        self.assertEqual(read_relation_access(catalog, [], refusal='closed catalog'), {})
        self.assertEqual(catalog.calls, [])


    def test_unexpected_programming_errors_are_not_hidden_as_catalog_refusals(self):
        catalog = Catalog()
        with patch.object(catalog, 'execute', side_effect=ValueError('synthetic coding error')):
            with self.assertRaisesRegex(ValueError, 'synthetic coding error'):
                read_relation_access(catalog, RELATIONS, refusal='closed catalog')


def assert_direct_column_equivalence(case):
    """Compare real effective grants with independent, named-column probes."""
    import os
    from psycopg import sql
    from .runtime_postgresql_privileges import COLUMN_RIGHTS

    operator=case.operator
    role=sql.Identifier(case.role)
    operator.execute('CREATE SCHEMA privilege_probe')
    try:
        for name in ('absent','columns','whole'):
            operator.execute(sql.SQL('CREATE TABLE privilege_probe.{} (first integer NOT NULL, removed text, "Odd Name" text, last bigint)').format(sql.Identifier(name)))
            operator.execute(sql.SQL('ALTER TABLE privilege_probe.{} DROP COLUMN removed').format(sql.Identifier(name)))
        operator.execute('CREATE TABLE privilege_probe.empty ()')
        operator.execute('CREATE VIEW privilege_probe.projected AS SELECT first FROM privilege_probe.absent')
        relations=operator.execute("""SELECT c.oid,n.nspname,c.relname,c.relkind,false
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='privilege_probe' ORDER BY c.oid""").fetchall()
        params=case.params|dict(user=case.role,password=case.password)
        if ca:=dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
            params|=dict(sslmode='verify-full',sslrootcert=ca,require_auth='scram-sha-256')
        with psycopg.connect(**params,dbname=case.database,autocommit=True,connect_timeout=5) as runtime:
            baseline=case.backend()
            baseline.close()
            for phase in ('absent','mixed','revoked'):
                if phase=='mixed':
                    operator.execute(sql.SQL('GRANT SELECT(first),INSERT("Odd Name") ON privilege_probe.columns TO {}').format(role))
                    operator.execute(sql.SQL('GRANT UPDATE(last),REFERENCES(first) ON privilege_probe.columns TO {} WITH GRANT OPTION').format(role))
                    operator.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,REFERENCES ON privilege_probe.whole TO {}').format(role))
                    operator.execute(sql.SQL('GRANT SELECT ON privilege_probe.whole TO {} WITH GRANT OPTION').format(role))
                elif phase=='revoked':
                    operator.execute(sql.SQL('REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA privilege_probe FROM {}').format(role))
                    operator.execute(sql.SQL('REVOKE ALL PRIVILEGES(first,"Odd Name",last) ON privilege_probe.columns FROM {}').format(role))
                with case.subTest(phase=phase):
                    facts=read_relation_access(runtime,relations,refusal='synthetic privilege probe')
                    for oid,_,_,_,_ in relations:
                        columns=runtime.execute("""SELECT attname,pg_catalog.format_type(atttypid,atttypmod),attnotnull
                            FROM pg_catalog.pg_attribute WHERE attrelid=%s AND attnum>0 AND NOT attisdropped
                            ORDER BY attnum""",(oid,)).fetchall()
                        case.assertEqual(facts[oid].columns,tuple(columns))
                        for name,_,_ in columns:
                            for right in COLUMN_RIGHTS:
                                expected=runtime.execute('SELECT has_column_privilege(%s,%s,%s),has_column_privilege(%s,%s,%s)',
                                    (oid,name,right,oid,name,right+' WITH GRANT OPTION')).fetchone()
                                case.assertEqual(facts[oid].column_privileges[name,right],expected)
                    if phase=='mixed':
                        # Even without USAGE on this foreign schema, a column-only
                        # grant must remain visible to the checked runtime guard.
                        case.assertFalse(runtime.execute("SELECT has_schema_privilege('privilege_probe','USAGE')").fetchone()[0])
                        with case.assertRaises(ProviderDenied):
                            case.backend()
    finally:
        operator.execute('DROP SCHEMA privilege_probe CASCADE')
