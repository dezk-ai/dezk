"""ADR 0316 phase 1: let an unbooted resumed turn return its workspace row to the host generation.

Migration 0007 lets the row generation decrease by two when the same transaction releases the bot slot and
retires or requeues the turn whose id is the slot. A later attempt of a resumed turn holds a slot of its own
run, and the row names its turn in ``turn``. The check now reads that turn, and the slot when no turn is named.
Without it, an unbooted later attempt kept the slot, and every later turn of the workspace waited behind it.
This database check does not prove that no guest booted: the host's unbooted receipt does that.
"""
from django.db import migrations
from schema_authority.operations import PostgreSQLSQL

RESUMED_TURN = '''CREATE OR REPLACE FUNCTION controller_execution.preserve_workspaces() RETURNS trigger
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
            AND (r.result::jsonb->>'status') IN ('completed','failed'))) AND NOT (
        OLD.kind='bot' AND NEW.slot IS NULL AND NEW.kind IS NULL
        AND NEW.generation=OLD.generation-2
        AND EXISTS (SELECT 1 FROM controller_execution.turns t
            WHERE t.store=OLD.store AND t.id=COALESCE(OLD.turn, OLD.slot) AND t.owner=OLD.owner
            AND t.xmin=pg_current_xact_id()::xid
            AND t.state IN ('queued','retired'))) THEN
        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
'''

UNBOOTED_TURN = '''CREATE OR REPLACE FUNCTION controller_execution.preserve_workspaces() RETURNS trigger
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
            AND (r.result::jsonb->>'status') IN ('completed','failed'))) AND NOT (
        OLD.kind='bot' AND NEW.slot IS NULL AND NEW.kind IS NULL
        AND NEW.generation=OLD.generation-2
        AND EXISTS (SELECT 1 FROM controller_execution.turns t
            WHERE t.store=OLD.store AND t.id=OLD.slot AND t.owner=OLD.owner
            AND t.xmin=pg_current_xact_id()::xid
            AND t.state IN ('queued','retired'))) THEN
        RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
'''


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0017_turn_resume')]
    operations = [PostgreSQLSQL(RESUMED_TURN, reverse_sql=UNBOOTED_TURN)]
