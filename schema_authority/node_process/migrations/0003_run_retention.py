"""Give a retired run its time, and let the runtime delete one 32 days later (ADR 0281, decision G)."""
from django.db import migrations, models
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('node_process', '0002_node_guards')]
    # The delete guard keeps a retired run for 2764800 seconds: 32 days, longer than the longest login,
    # which is the 31 days of a routine's standing authority.
    operations = [
        migrations.AddField(model_name='runs', name='retired_at', field=models.FloatField(null=True)),
        migrations.AddIndex(model_name='runs', index=models.Index(
            condition=models.Q(('retired', True)), fields=['retired_at'], name='node_run_retired_at')),
        VendorSQL(sql={
            'postgresql': '''CREATE OR REPLACE FUNCTION node_process.preserve_node() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
IF TG_TABLE_NAME='configuration' THEN
 IF (ROW(NEW.store,NEW.database_identity,NEW.schema_version,NEW.epoch,NEW.runtime_role,NEW.node,NEW.launch_binding) IS DISTINCT FROM ROW(OLD.store,OLD.database_identity,OLD.schema_version,OLD.epoch,OLD.runtime_role,OLD.node,OLD.launch_binding)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='authorities' THEN
 IF (ROW(NEW.tenant,NEW.store,NEW.binding) IS DISTINCT FROM ROW(OLD.tenant,OLD.store,OLD.binding) OR (NEW.required_revision < OLD.required_revision)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='service_groups' THEN
 IF (ROW(NEW.role,NEW.store,NEW.identity,NEW.service) IS DISTINCT FROM ROW(OLD.role,OLD.store,OLD.identity,OLD.service) OR (OLD.incarnation IS NOT NULL AND NEW.incarnation IS DISTINCT FROM OLD.incarnation) OR (OLD.drain IS NOT NULL AND NEW.drain IS DISTINCT FROM OLD.drain)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='generation_seals' THEN
 IF (ROW(NEW.group_role,NEW.owner,NEW.generation,NEW.command,NEW.incarnation) IS DISTINCT FROM ROW(OLD.group_role,OLD.owner,OLD.generation,OLD.command,OLD.incarnation)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='activities' THEN
 IF (ROW(NEW.group_role,NEW.activity,NEW.owner,NEW.generation,NEW.run,NEW.action) IS DISTINCT FROM ROW(OLD.group_role,OLD.activity,OLD.owner,OLD.generation,OLD.run,OLD.action) OR (OLD.state <> 'active' AND NEW.state <> OLD.state) OR (OLD.receipt IS NOT NULL AND NEW.receipt IS DISTINCT FROM OLD.receipt) OR (OLD.repair IS NOT NULL AND NEW.repair IS DISTINCT FROM OLD.repair) OR (OLD.repair_state='confirmed' AND NEW.repair_state IS DISTINCT FROM OLD.repair_state) OR (OLD.repair IS NULL AND NEW.repair IS NOT NULL AND NEW.repair_state <> 'prepared')) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='runs' THEN
 IF (NEW.run IS DISTINCT FROM OLD.run OR (OLD.retired AND NOT NEW.retired) OR (NOT (NEW.retired AND NEW.owner IS NULL AND NEW.generation IS NULL AND NEW.claim='{}' AND NEW.grant='{}') AND ((NEW.owner,NEW.generation,NEW.claim) IS DISTINCT FROM (OLD.owner,OLD.generation,OLD.claim) OR (OLD.retired AND NEW.grant IS DISTINCT FROM OLD.grant))) OR (OLD.retired_at IS NOT NULL AND NEW.retired_at IS DISTINCT FROM OLD.retired_at) OR (NEW.retired_at IS NOT NULL AND NOT NEW.retired)) THEN RAISE EXCEPTION 'Node run scope changed' USING ERRCODE='23514'; END IF;
END IF;
RETURN NEW;
END; $$;
CREATE FUNCTION node_process.preserve_run_tombstone() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
IF (NOT OLD.retired OR OLD.retired_at IS NULL OR OLD.retired_at > extract(epoch FROM clock_timestamp()) - 2764800) THEN RAISE EXCEPTION 'Node run tombstone retained' USING ERRCODE='23514'; END IF;
RETURN OLD;
END; $$;
CREATE TRIGGER node_guard_runs_delete BEFORE DELETE ON node_process.runs FOR EACH ROW EXECUTE FUNCTION node_process.preserve_run_tombstone();
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA node_process FROM PUBLIC;''',
        }, reverse_sql={
            'postgresql': '''DROP TRIGGER node_guard_runs_delete ON node_process.runs;
DROP FUNCTION node_process.preserve_run_tombstone();
CREATE OR REPLACE FUNCTION node_process.preserve_node() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
IF TG_TABLE_NAME='configuration' THEN
 IF (ROW(NEW.store,NEW.database_identity,NEW.schema_version,NEW.epoch,NEW.runtime_role,NEW.node,NEW.launch_binding) IS DISTINCT FROM ROW(OLD.store,OLD.database_identity,OLD.schema_version,OLD.epoch,OLD.runtime_role,OLD.node,OLD.launch_binding)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='authorities' THEN
 IF (ROW(NEW.tenant,NEW.store,NEW.binding) IS DISTINCT FROM ROW(OLD.tenant,OLD.store,OLD.binding) OR (NEW.required_revision < OLD.required_revision)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='service_groups' THEN
 IF (ROW(NEW.role,NEW.store,NEW.identity,NEW.service) IS DISTINCT FROM ROW(OLD.role,OLD.store,OLD.identity,OLD.service) OR (OLD.incarnation IS NOT NULL AND NEW.incarnation IS DISTINCT FROM OLD.incarnation) OR (OLD.drain IS NOT NULL AND NEW.drain IS DISTINCT FROM OLD.drain)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='generation_seals' THEN
 IF (ROW(NEW.group_role,NEW.owner,NEW.generation,NEW.command,NEW.incarnation) IS DISTINCT FROM ROW(OLD.group_role,OLD.owner,OLD.generation,OLD.command,OLD.incarnation)) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='activities' THEN
 IF (ROW(NEW.group_role,NEW.activity,NEW.owner,NEW.generation,NEW.run,NEW.action) IS DISTINCT FROM ROW(OLD.group_role,OLD.activity,OLD.owner,OLD.generation,OLD.run,OLD.action) OR (OLD.state <> 'active' AND NEW.state <> OLD.state) OR (OLD.receipt IS NOT NULL AND NEW.receipt IS DISTINCT FROM OLD.receipt) OR (OLD.repair IS NOT NULL AND NEW.repair IS DISTINCT FROM OLD.repair) OR (OLD.repair_state='confirmed' AND NEW.repair_state IS DISTINCT FROM OLD.repair_state) OR (OLD.repair IS NULL AND NEW.repair IS NOT NULL AND NEW.repair_state <> 'prepared')) THEN RAISE EXCEPTION 'Node retained state changed' USING ERRCODE='23514'; END IF;
ELSIF TG_TABLE_NAME='runs' THEN
 IF (NEW.run IS DISTINCT FROM OLD.run OR (OLD.retired AND NOT NEW.retired) OR (NOT (NEW.retired AND NEW.owner IS NULL AND NEW.generation IS NULL AND NEW.claim='{}' AND NEW.grant='{}') AND ((NEW.owner,NEW.generation,NEW.claim) IS DISTINCT FROM (OLD.owner,OLD.generation,OLD.claim) OR (OLD.retired AND NEW.grant IS DISTINCT FROM OLD.grant)))) THEN RAISE EXCEPTION 'Node run scope changed' USING ERRCODE='23514'; END IF;
END IF;
RETURN NEW;
END; $$;''',
        })]
