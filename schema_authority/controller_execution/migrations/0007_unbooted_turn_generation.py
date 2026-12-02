"""Let an unbooted deferred turn return its workspace row to the host generation (ADR 0243).

A deferred turn claims the generation that its first guest call would boot.
If that boot never occurs, the claimed generation is two above the last fenced generation.
Admission compares the row with the last fenced generation, so a row left at the claim refuses every later turn.
The row generation may decrease in this second case only.
The same transaction releases the exact bot slot and retires or requeues its turn.
The decrease is exactly two.
This database check does not prove that no guest booted: the host's unbooted receipt does that.
"""
from django.db import migrations
from schema_authority.operations import PostgreSQLSQL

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


class Migration(migrations.Migration):
    dependencies = [('controller_execution', '0006_stopped_maintenance_generation')]
    operations = [PostgreSQLSQL(UNBOOTED_TURN, reverse_sql=STOPPED_MAINTENANCE)]
