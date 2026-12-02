"""Keep node bindings, barriers and original evidence immutable."""
from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('node_process', '0001_initial')]
    operations = [VendorSQL(sql={
        'postgresql': '''CREATE FUNCTION node_process.preserve_node() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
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
END; $$;
CREATE TRIGGER node_guard_configuration BEFORE UPDATE ON node_process.configuration FOR EACH ROW EXECUTE FUNCTION node_process.preserve_node();
CREATE TRIGGER node_guard_authorities BEFORE UPDATE ON node_process.authorities FOR EACH ROW EXECUTE FUNCTION node_process.preserve_node();
CREATE TRIGGER node_guard_service_groups BEFORE UPDATE ON node_process.service_groups FOR EACH ROW EXECUTE FUNCTION node_process.preserve_node();
CREATE TRIGGER node_guard_generation_seals BEFORE UPDATE ON node_process.generation_seals FOR EACH ROW EXECUTE FUNCTION node_process.preserve_node();
CREATE TRIGGER node_guard_activities BEFORE UPDATE ON node_process.activities FOR EACH ROW EXECUTE FUNCTION node_process.preserve_node();
CREATE TRIGGER node_guard_runs BEFORE UPDATE ON node_process.runs FOR EACH ROW EXECUTE FUNCTION node_process.preserve_node();
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA node_process FROM PUBLIC;''',
    }, reverse_sql={
        'postgresql': '''DROP TRIGGER node_guard_configuration ON node_process.configuration;
DROP TRIGGER node_guard_authorities ON node_process.authorities;
DROP TRIGGER node_guard_service_groups ON node_process.service_groups;
DROP TRIGGER node_guard_generation_seals ON node_process.generation_seals;
DROP TRIGGER node_guard_activities ON node_process.activities;
DROP TRIGGER node_guard_runs ON node_process.runs;
DROP FUNCTION node_process.preserve_node();''',
    })]
