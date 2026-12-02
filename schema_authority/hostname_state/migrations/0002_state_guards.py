"""Closed hostname binding and retained-state guards."""
from django.db import migrations
from schema_authority.operations import VendorSQL


class Migration(migrations.Migration):
    dependencies = [('hostname_state', '0001_initial')]
    operations = [VendorSQL(sql={
        'postgresql': """
CREATE FUNCTION hostname_state.preserve_configuration() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF ROW(NEW.singleton,NEW.database_identity,NEW.store,NEW.epoch,NEW.schema_version,NEW.runtime_role) IS DISTINCT FROM ROW(OLD.singleton,OLD.database_identity,OLD.store,OLD.epoch,OLD.schema_version,OLD.runtime_role)  THEN RAISE EXCEPTION 'Hostname configuration changed' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END; $$;
CREATE TRIGGER preserve_configuration BEFORE UPDATE ON hostname_state.configuration FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_configuration();
CREATE FUNCTION hostname_state.preserve_store_configuration() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF ROW(NEW.identity,NEW.namespace,NEW.kind,NEW.capacity,NEW.ipv4_network,NEW.ipv6_network,NEW.allocator_context_digest) IS DISTINCT FROM ROW(OLD.identity,OLD.namespace,OLD.kind,OLD.capacity,OLD.ipv4_network,OLD.ipv6_network,OLD.allocator_context_digest) OR NEW.next_position<OLD.next_position THEN RAISE EXCEPTION 'Hostname store binding or floor changed' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END; $$;
CREATE TRIGGER preserve_store_configuration BEFORE UPDATE ON hostname_state.store_configuration FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_store_configuration();
CREATE FUNCTION hostname_state.require_store_kind() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM hostname_state.store_configuration WHERE identity=NEW.configuration AND kind=NEW.kind)
 THEN RAISE EXCEPTION 'Hostname store kind conflicts' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END; $$;
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.mapping_workspaces FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.routes FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.mappings FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.gateway_events FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.gateway_attempts FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.dial_attempts FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.connection_workspaces FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.connections FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.allocations FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE TRIGGER require_store_kind BEFORE INSERT OR UPDATE ON hostname_state.address_attempts FOR EACH ROW EXECUTE FUNCTION hostname_state.require_store_kind();
CREATE FUNCTION hostname_state.preserve_binding_workspaces_floor() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN IF NEW.generation_hwm<OLD.generation_hwm THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;
CREATE TRIGGER preserve_floor BEFORE UPDATE ON hostname_state.binding_workspaces FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_binding_workspaces_floor();
CREATE FUNCTION hostname_state.preserve_mapping_workspaces_floor() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN IF NEW.generation_hwm<OLD.generation_hwm THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;
CREATE TRIGGER preserve_floor BEFORE UPDATE ON hostname_state.mapping_workspaces FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_mapping_workspaces_floor();
CREATE FUNCTION hostname_state.preserve_connection_workspaces_floor() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN IF NEW.generation_hwm<OLD.generation_hwm THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;
CREATE TRIGGER preserve_floor BEFORE UPDATE ON hostname_state.connection_workspaces FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_connection_workspaces_floor();
CREATE FUNCTION hostname_state.preserve_pruned_generations_floor() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN IF NEW.generation<OLD.generation THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;
CREATE TRIGGER preserve_floor BEFORE UPDATE ON hostname_state.pruned_generations FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_pruned_generations_floor();
CREATE FUNCTION hostname_state.preserve_node_network_denials_floor() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN IF NEW.revision<OLD.revision THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE='23514'; END IF; RETURN NEW; END; $$;
CREATE TRIGGER preserve_floor BEFORE UPDATE ON hostname_state.node_network_denials FOR EACH ROW EXECUTE FUNCTION hostname_state.preserve_node_network_denials_floor();
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA hostname_state FROM PUBLIC;
""",
    })]
