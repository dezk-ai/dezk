"""Batched effective privilege probes for checked PostgreSQL service connections.

Inputs are existing server catalog rows, not caller-supplied object selectors.
This module changes no grants and caches no authority.
"""
from dataclasses import dataclass

from .errors import ProviderDenied

TABLE_RIGHTS = ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER', 'MAINTAIN')
SEQUENCE_RIGHTS = ('USAGE', 'SELECT', 'UPDATE')
COLUMN_RIGHTS = ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES')


@dataclass(frozen=True)
class RelationAccess:
    privileges: dict
    columns: tuple
    column_privileges: dict


def _pairs(actual, grantable, rights, refusal):
    if (not isinstance(actual, (list, tuple)) or not isinstance(grantable, (list, tuple))
            or len(actual) != len(rights) or len(grantable) != len(rights)
            or any(type(value) is not bool for value in (*actual, *grantable))):
        raise ProviderDenied(refusal)
    return dict(zip(rights, zip(actual, grantable, strict=True), strict=True))


def _rows(cursor, width, refusal):
    rows = cursor.fetchall()
    if not isinstance(rows, (tuple, list)):
        raise ProviderDenied(refusal)
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != width:
            raise ProviderDenied(refusal)
    return rows


def read_relation_access(db, relations, *, refusal):
    if not isinstance(relations, (tuple, list)):
        raise ProviderDenied(refusal)
    kinds = {}
    for row in relations:
        if not isinstance(row, (tuple, list)) or len(row) != 5:
            raise ProviderDenied(refusal)
        oid, namespace, name, kind, owned = row
        if type(namespace) is not str or type(name) is not str or type(kind) is not str or type(owned) is not bool:
            raise ProviderDenied(refusal)
        if type(oid) is not int or oid <= 0 or oid in kinds or kind not in ('r', 'p', 'v', 'm', 'f', 'S'):
            raise ProviderDenied(refusal)
        kinds[oid] = kind
    privileges = {}
    columns = {oid: [] for oid in kinds}
    column_privileges = {oid: {} for oid in kinds}
    tables = [oid for oid, kind in kinds.items() if kind != 'S']
    sequences = [oid for oid, kind in kinds.items() if kind == 'S']
    for oids, rights, function in ((tables, TABLE_RIGHTS, 'has_table_privilege'),
                                   (sequences, SEQUENCE_RIGHTS, 'has_sequence_privilege')):
        if not oids:
            continue
        # The function names are the two fixed choices above, never input SQL.
        rows = _rows(db.execute(f'''SELECT c.oid,
            ARRAY(SELECT pg_catalog.{function}(c.oid, privilege) FROM pg_catalog.unnest(%s::text[]) WITH ORDINALITY AS rights(privilege, position) ORDER BY position),
            ARRAY(SELECT pg_catalog.{function}(c.oid, privilege || ' WITH GRANT OPTION')
                  FROM pg_catalog.unnest(%s::text[]) WITH ORDINALITY AS rights(privilege, position) ORDER BY position)
            FROM pg_catalog.pg_class c WHERE c.oid=ANY(%s::oid[]) ORDER BY c.oid''',
            (list(rights), list(rights), oids)), 3, refusal)
        seen = set()
        requested = set(oids)
        for oid, actual, grantable in rows:
            if type(oid) is not int or oid not in requested or oid in seen:
                raise ProviderDenied(refusal)
            seen.add(oid)
            privileges[oid] = _pairs(actual, grantable, rights, refusal)
        if seen != requested:
            raise ProviderDenied(refusal)
    if tables:
        # A false aggregate proves absence for every column in this relation.
        # NULL retains the individual probes and their existing refusal checks.
        rows = _rows(db.execute('''WITH access AS MATERIALIZED (
            SELECT c.oid,
                pg_catalog.has_any_column_privilege(c.oid,%s::text) AS actual,
                pg_catalog.has_any_column_privilege(c.oid,%s::text) AS grantable
            FROM pg_catalog.pg_class c WHERE c.oid=ANY(%s::oid[]))
            SELECT a.attrelid, a.attnum, a.attname,
            pg_catalog.format_type(a.atttypid,a.atttypmod), a.attnotnull,
            CASE WHEN access.actual IS FALSE THEN %s::boolean[] ELSE
                ARRAY(SELECT pg_catalog.has_column_privilege(a.attrelid,a.attnum,privilege)
                      FROM pg_catalog.unnest(%s::text[]) WITH ORDINALITY AS rights(privilege, position) ORDER BY position) END,
            CASE WHEN access.grantable IS FALSE THEN %s::boolean[] ELSE
                ARRAY(SELECT pg_catalog.has_column_privilege(a.attrelid,a.attnum,privilege || ' WITH GRANT OPTION')
                      FROM pg_catalog.unnest(%s::text[]) WITH ORDINALITY AS rights(privilege, position) ORDER BY position) END
            FROM pg_catalog.pg_attribute a JOIN access ON access.oid=a.attrelid
            WHERE a.attnum>0 AND NOT a.attisdropped ORDER BY a.attrelid,a.attnum''',
            (','.join(COLUMN_RIGHTS), ','.join(right+' WITH GRANT OPTION' for right in COLUMN_RIGHTS),
             tables, [False]*len(COLUMN_RIGHTS), list(COLUMN_RIGHTS),
             [False]*len(COLUMN_RIGHTS), list(COLUMN_RIGHTS))), 7, refusal)
        positions = {oid: 0 for oid in tables}
        names = {oid: set() for oid in tables}
        for oid, position, name, sql_type, not_null, actual, grantable in rows:
            if (type(oid) is not int or oid not in positions or type(position) is not int or position <= positions[oid]
                    or type(name) is not str or type(sql_type) is not str or type(not_null) is not bool
                    or name in names[oid]):
                raise ProviderDenied(refusal)
            positions[oid] = position
            names[oid].add(name)
            columns[oid].append((name, sql_type, not_null))
            for right, pair in _pairs(actual, grantable, COLUMN_RIGHTS, refusal).items():
                column_privileges[oid][name, right] = pair
    return {oid: RelationAccess(privileges[oid], tuple(columns[oid]), column_privileges[oid]) for oid in kinds}
