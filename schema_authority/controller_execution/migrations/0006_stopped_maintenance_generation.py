"""Let stopped maintenance completion store its lower fenced generation (ADR 0113).

The workspaces row generation may decrease in one case only.
The same transaction releases the exact repair slot, deletes its claim and
inserts its terminal stopped-maintenance receipt with that generation.
Every other decrease still refuses.
SQLite controller admission is removed, so this changes PostgreSQL only.
"""
from django.db import migrations
from schema_authority.operations import PostgreSQLSQL

STOPPED_MAINTENANCE = '''CREATE OR REPLACE FUNCTION controller_execution.preserve_workspaces() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) OR (NEW.owner IS DISTINCT FROM OLD.owner) THEN
        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';
    END IF;
    IF NEW.generation<OLD.generation AND NOT (
        OLD.kind='repair' AND NEW.slot IS NULL AND NEW.kind IS NULL
        AND NOT EXISTS (SELECT 1 FROM controller_execution.repair_claims c
            WHERE c.store=OLD.store AND c.workspace=OLD.workspace AND c.command=OLD.slot)
        AND EXISTS (SELECT 1 FROM controller_execution.repair_releases r
            WHERE r.store=OLD.store AND r.workspace=OLD.workspace AND r.command=OLD.slot
            AND r.owner=OLD.owner AND r.xmin=pg_current_xact_id()::xid
            AND (r.result::jsonb->>'generation')=NEW.generation::text
            AND (r.result::jsonb->>'status') IN ('completed','failed'))) THEN
        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
'''

MONOTONIC = '''CREATE OR REPLACE FUNCTION controller_execution.preserve_workspaces() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) OR (NEW.owner IS DISTINCT FROM OLD.owner) OR (NEW.generation<OLD.generation) THEN
        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
'''


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0005_generic_measurement_names')]
    operations = [PostgreSQLSQL(STOPPED_MAINTENANCE, reverse_sql=MONOTONIC)]
