"""Canonical unified ``node.*`` PostgreSQL DDL and catalog fingerprints.

Defines the fixed table, constraint, index, function, and trigger DDL shared by
runtime verification and isolated tests for consolidated node stores.
"""
import re

_IDENT_RE = re.compile(r'^[a-z][a-z0-9_]{0,62}\Z')

HOST_MODEL_GATE_UNIFIED_FINGERPRINT = 'd61ae82b5c2ef73e79ad3fb05d6502a6be7bf97779387c9da4036064f14a2bb6'
NETWORK_OBSERVATION_UNIFIED_FINGERPRINT = 'bc826d8a7fac58788f857df50a3458524d4c9c650a1a0e751c852e168610abbf'
NODE_PROCESS_UNIFIED_FINGERPRINT = 'eaac59158010cfa0455634b73c2a8c768fad55c888cdc297e1decada1da12feb'


def _validate_schema(schema):
    if type(schema) is not str or not _IDENT_RE.fullmatch(schema):
        raise ValueError(f'Invalid target schema name: {schema!r}')
    return schema


def host_model_gate_ddl(target_schema='node'):
    """Return DDL statements for unified ``host_model_gate`` table, function, and trigger."""
    s = _validate_schema(target_schema)
    return (
        f'CREATE TABLE IF NOT EXISTS {s}.host_model_gate ('
        'singleton BOOLEAN NOT NULL DEFAULT TRUE, '
        'database_identity UUID NOT NULL, '
        'store UUID NOT NULL PRIMARY KEY, '
        'epoch BIGINT NOT NULL, '
        'schema_version SMALLINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'service_uid BIGINT NOT NULL, '
        'lock_device BIGINT NOT NULL, '
        'lock_inode BIGINT NOT NULL, '
        'busy BIGINT NOT NULL, '
        'CONSTRAINT node_host_model_gate_c0 CHECK (singleton), '
        'CONSTRAINT node_host_model_gate_c1 CHECK (epoch > 0), '
        'CONSTRAINT node_host_model_gate_c2 CHECK (schema_version = 2), '
        'CONSTRAINT node_host_model_gate_c3 CHECK (service_uid > 0 AND service_uid < 4294967295), '
        'CONSTRAINT node_host_model_gate_c4 CHECK (lock_device >= 0), '
        'CONSTRAINT node_host_model_gate_c5 CHECK (lock_inode > 0), '
        'CONSTRAINT node_host_model_gate_c6 CHECK (busy IN (0, 1, 2))'
        ')',
        f'CREATE OR REPLACE FUNCTION {s}.preserve_host_model_gate_binding() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.singleton, NEW.database_identity, NEW.store, NEW.epoch, NEW.schema_version, '
        'NEW.runtime_role, NEW.service_uid, NEW.lock_device, NEW.lock_inode) '
        'IS DISTINCT FROM (OLD.singleton, OLD.database_identity, OLD.store, OLD.epoch, OLD.schema_version, '
        'OLD.runtime_role, OLD.service_uid, OLD.lock_device, OLD.lock_inode) THEN '
        "RAISE EXCEPTION 'Host model gate binding is immutable' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        f'DROP TRIGGER IF EXISTS preserve_host_model_gate_binding ON {s}.host_model_gate',
        f'CREATE TRIGGER preserve_host_model_gate_binding BEFORE UPDATE ON {s}.host_model_gate '
        f'FOR EACH ROW EXECUTE FUNCTION {s}.preserve_host_model_gate_binding()',
        f'REVOKE ALL ON FUNCTION {s}.preserve_host_model_gate_binding() FROM PUBLIC',
    )


def network_observation_ddl(target_schema='node'):
    """Return DDL statements for unified ``network_observation_*`` tables and indexes."""
    s = _validate_schema(target_schema)
    return (
        f'CREATE TABLE IF NOT EXISTS {s}.network_observation_configuration ('
        'store UUID NOT NULL PRIMARY KEY, '
        'database_identity UUID NOT NULL, '
        'schema_version INTEGER NOT NULL, '
        'capacity BIGINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'CONSTRAINT node_netobs_cfg_c0 CHECK (schema_version = 2), '
        'CONSTRAINT node_netobs_cfg_c1 CHECK (capacity > 0)'
        ')',
        f'CREATE TABLE IF NOT EXISTS {s}.network_observation_tenant_locks ('
        'store UUID NOT NULL, '
        'tenant TEXT NOT NULL, '
        "CONSTRAINT node_netobs_locks_c0 CHECK (tenant ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'), "
        'PRIMARY KEY (store, tenant), '
        f'FOREIGN KEY (store) REFERENCES {s}.network_observation_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
        ')',
        f'CREATE TABLE IF NOT EXISTS {s}.network_observation_observations ('
        'store UUID NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'policy_revision BIGINT NOT NULL, '
        'policy_digest TEXT NOT NULL, '
        'kind TEXT NOT NULL, '
        'destination TEXT NOT NULL, '
        'reason TEXT NOT NULL, '
        'count BIGINT NOT NULL, '
        'first_seen BIGINT NOT NULL, '
        'last_seen BIGINT NOT NULL, '
        "CONSTRAINT node_netobs_obs_c0 CHECK (tenant ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'), "
        'CONSTRAINT node_netobs_obs_c1 CHECK (policy_revision > 0), '
        "CONSTRAINT node_netobs_obs_c2 CHECK (policy_digest ~ '^[0-9a-f]{64}$'), "
        'CONSTRAINT node_netobs_obs_c3 CHECK (count > 0), '
        'CONSTRAINT node_netobs_obs_c4 CHECK (first_seen >= 0 AND first_seen < 1099511627776), '
        'CONSTRAINT node_netobs_obs_c5 CHECK (last_seen >= first_seen AND last_seen < 1099511627776), '
        "CONSTRAINT node_netobs_obs_c6 CHECK ((destination = '' AND kind = 'overflow' AND reason = '' AND subject = '') "
        'OR (LENGTH(destination) >= 1 AND LENGTH(destination) <= 260 '
        "AND destination ~ '^[a-z0-9.:*-]+$' AND kind IN ('hostname', 'address') "
        "AND reason ~ '^[a-z][a-z-]{0,31}$' "
        "AND subject ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')), "
        'PRIMARY KEY (store, tenant, subject, policy_revision, policy_digest, kind, destination, reason), '
        f'FOREIGN KEY (store) REFERENCES {s}.network_observation_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
        ')',
        f'CREATE INDEX IF NOT EXISTS node_netobs_report_idx '
        f'ON {s}.network_observation_observations (store, tenant, policy_revision, last_seen)',
        f'CREATE INDEX IF NOT EXISTS node_netobs_expiry_idx '
        f'ON {s}.network_observation_observations (store, last_seen)',
    )


def node_process_runs_delete_trigger_ddl(target_schema='node'):
    """Return DDL statements installing ``node_guard_runs_delete`` on ``node_process_runs``."""
    s = _validate_schema(target_schema)
    return (
        f'DROP TRIGGER IF EXISTS node_guard_runs_delete ON {s}.node_process_runs',
        f'CREATE TRIGGER node_guard_runs_delete BEFORE DELETE ON {s}.node_process_runs '
        f'FOR EACH ROW EXECUTE FUNCTION {s}.node_process_preserve_run_tombstone()',
    )


def node_process_ddl(target_schema='node'):
    """Return DDL statements for unified ``node_process_*`` tables, functions, and triggers."""
    s = _validate_schema(target_schema)
    cfg_fk = f'FOREIGN KEY (store) REFERENCES {s}.node_process_configuration (store) DEFERRABLE INITIALLY DEFERRED'
    group_fk = (
        f'FOREIGN KEY (store, group_role) REFERENCES {s}.node_process_service_groups (store, role) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    statements = [
        f'CREATE TABLE IF NOT EXISTS {s}.node_process_configuration ('
        'store UUID NOT NULL PRIMARY KEY, '
        'database_identity UUID NOT NULL, '
        'schema_version INTEGER NOT NULL, '
        'epoch BIGINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'node UUID NOT NULL, '
        'launch_binding TEXT NOT NULL, '
        'CONSTRAINT node_np_version CHECK (schema_version = 2), '
        'CONSTRAINT node_np_epoch CHECK (epoch > 0)'
        ')',
        f'CREATE OR REPLACE FUNCTION {s}.node_process_store() RETURNS UUID '
        'LANGUAGE sql STABLE SET search_path = pg_catalog AS $$ '
        f'SELECT store FROM {s}.node_process_configuration WHERE runtime_role = current_user '
        '$$',
        f'CREATE TABLE IF NOT EXISTS {s}.node_process_authorities ('
        'tenant UUID NOT NULL, '
        'binding TEXT NOT NULL, '
        'required_revision BIGINT NOT NULL, '
        'candidate BYTEA NULL, '
        f'store UUID NOT NULL DEFAULT {s}.node_process_store(), '
        'CONSTRAINT node_np_authority_revision CHECK (required_revision >= 0), '
        f'PRIMARY KEY (store, tenant), {cfg_fk}'
        ')',
        f'CREATE TABLE IF NOT EXISTS {s}.node_process_service_groups ('
        'role TEXT NOT NULL, '
        'identity UUID NOT NULL, '
        'service TEXT NOT NULL, '
        'incarnation UUID NULL, '
        'drain UUID NULL, '
        f'store UUID NOT NULL DEFAULT {s}.node_process_store(), '
        "CONSTRAINT node_np_group_role CHECK (role IN ('dispatch', 'model', 'dispatcher')), "
        'CONSTRAINT node_np_group_drain CHECK (drain IS NULL OR incarnation IS NOT NULL), '
        f'PRIMARY KEY (store, role), UNIQUE (store, identity), {cfg_fk}'
        ')',
        f'CREATE TABLE IF NOT EXISTS {s}.node_process_generation_seals ('
        'owner TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'command UUID NOT NULL, '
        'incarnation UUID NOT NULL, '
        'group_role TEXT NOT NULL, '
        f'store UUID NOT NULL DEFAULT {s}.node_process_store(), '
        'CONSTRAINT node_np_seal_generation CHECK (generation >= 1), '
        f'PRIMARY KEY (store, group_role, owner, generation), {cfg_fk}, {group_fk}'
        ')',
        f'CREATE TABLE IF NOT EXISTS {s}.node_process_activities ('
        'activity UUID NOT NULL, '
        'owner TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'run UUID NOT NULL, '
        'action TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'receipt TEXT NULL, '
        'repair TEXT NULL, '
        'repair_state TEXT NULL, '
        'group_role TEXT NOT NULL, '
        f'store UUID NOT NULL DEFAULT {s}.node_process_store(), '
        'CONSTRAINT node_np_activity_generation CHECK (generation >= 1), '
        "CONSTRAINT node_np_activity_state CHECK (state IN ('active', 'unknown', 'finished')), "
        "CONSTRAINT node_np_activity_receipt CHECK (receipt IS NULL OR state = 'unknown'), "
        "CONSTRAINT node_np_activity_repair CHECK ((repair IS NULL AND repair_state IS NULL) OR (receipt IS NOT NULL AND repair IS NOT NULL AND repair_state IN ('prepared', 'confirmed'))), "
        f'PRIMARY KEY (store, group_role, activity), {cfg_fk}, {group_fk}'
        ')',
        f'CREATE TABLE IF NOT EXISTS {s}.node_process_runs ('
        'run UUID NOT NULL, '
        'owner TEXT NULL, '
        'generation BIGINT NULL, '
        'claim TEXT NOT NULL, '
        '"grant" TEXT NOT NULL, '
        'retired BOOLEAN NOT NULL, '
        'retired_at DOUBLE PRECISION NULL, '
        f'store UUID NOT NULL DEFAULT {s}.node_process_store(), '
        "CONSTRAINT node_np_run_scope CHECK ((generation >= 1 AND generation IS NOT NULL AND owner IS NOT NULL) OR (claim = '{}' AND generation IS NULL AND \"grant\" = '{}' AND owner IS NULL AND retired)), "
        f'PRIMARY KEY (store, run), {cfg_fk}'
        ')',
        f'CREATE INDEX IF NOT EXISTS node_np_activity_pending_idx ON {s}.node_process_activities (store, group_role, state, activity)',
        f'CREATE INDEX IF NOT EXISTS node_np_run_owner_generation_idx ON {s}.node_process_runs (store, owner, generation, run)',
        f'CREATE INDEX IF NOT EXISTS node_np_run_retired_at_idx ON {s}.node_process_runs (store, retired_at) WHERE retired',
        f'CREATE OR REPLACE FUNCTION {s}.node_process_preserve_node() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        "IF TG_TABLE_NAME = 'node_process_configuration' THEN "
        '  IF ROW(NEW.store, NEW.database_identity, NEW.schema_version, NEW.epoch, NEW.runtime_role, NEW.node, NEW.launch_binding) '
        '     IS DISTINCT FROM ROW(OLD.store, OLD.database_identity, OLD.schema_version, OLD.epoch, OLD.runtime_role, OLD.node, OLD.launch_binding) THEN '
        "    RAISE EXCEPTION 'Node retained state changed' USING ERRCODE = '23514'; "
        '  END IF; '
        "ELSIF TG_TABLE_NAME = 'node_process_authorities' THEN "
        '  IF ROW(NEW.tenant, NEW.store, NEW.binding) IS DISTINCT FROM ROW(OLD.tenant, OLD.store, OLD.binding) '
        '     OR NEW.required_revision < OLD.required_revision THEN '
        "    RAISE EXCEPTION 'Node retained state changed' USING ERRCODE = '23514'; "
        '  END IF; '
        "ELSIF TG_TABLE_NAME = 'node_process_service_groups' THEN "
        '  IF ROW(NEW.role, NEW.store, NEW.identity, NEW.service) IS DISTINCT FROM ROW(OLD.role, OLD.store, OLD.identity, OLD.service) '
        '     OR (OLD.incarnation IS NOT NULL AND NEW.incarnation IS DISTINCT FROM OLD.incarnation) '
        '     OR (OLD.drain IS NOT NULL AND NEW.drain IS DISTINCT FROM OLD.drain) THEN '
        "    RAISE EXCEPTION 'Node retained state changed' USING ERRCODE = '23514'; "
        '  END IF; '
        "ELSIF TG_TABLE_NAME = 'node_process_generation_seals' THEN "
        '  IF NEW.store IS DISTINCT FROM OLD.store '
        '     OR ROW(NEW.group_role, NEW.owner, NEW.generation, NEW.command, NEW.incarnation) '
        '        IS DISTINCT FROM ROW(OLD.group_role, OLD.owner, OLD.generation, OLD.command, OLD.incarnation) THEN '
        "    RAISE EXCEPTION 'Node retained state changed' USING ERRCODE = '23514'; "
        '  END IF; '
        "ELSIF TG_TABLE_NAME = 'node_process_activities' THEN "
        '  IF NEW.store IS DISTINCT FROM OLD.store '
        '     OR ROW(NEW.group_role, NEW.activity, NEW.owner, NEW.generation, NEW.run, NEW.action) '
        '        IS DISTINCT FROM ROW(OLD.group_role, OLD.activity, OLD.owner, OLD.generation, OLD.run, OLD.action) '
        "     OR (OLD.state <> 'active' AND NEW.state <> OLD.state) "
        '     OR (OLD.receipt IS NOT NULL AND NEW.receipt IS DISTINCT FROM OLD.receipt) '
        '     OR (OLD.repair IS NOT NULL AND NEW.repair IS DISTINCT FROM OLD.repair) '
        "     OR (OLD.repair_state = 'confirmed' AND NEW.repair_state IS DISTINCT FROM OLD.repair_state) "
        "     OR (OLD.repair IS NULL AND NEW.repair IS NOT NULL AND NEW.repair_state <> 'prepared') THEN "
        "    RAISE EXCEPTION 'Node retained state changed' USING ERRCODE = '23514'; "
        '  END IF; '
        "ELSIF TG_TABLE_NAME = 'node_process_runs' THEN "
        '  IF NEW.store IS DISTINCT FROM OLD.store '
        '     OR NEW.run IS DISTINCT FROM OLD.run '
        '     OR (OLD.retired AND NOT NEW.retired) '
        "     OR (NOT (NEW.retired AND NEW.owner IS NULL AND NEW.generation IS NULL AND NEW.claim = '{}' AND NEW.\"grant\" = '{}') "
        '         AND ((NEW.owner, NEW.generation, NEW.claim) IS DISTINCT FROM (OLD.owner, OLD.generation, OLD.claim) '
        '              OR (OLD.retired AND NEW."grant" IS DISTINCT FROM OLD."grant"))) '
        '     OR (OLD.retired_at IS NOT NULL AND NEW.retired_at IS DISTINCT FROM OLD.retired_at) '
        '     OR (NEW.retired_at IS NOT NULL AND NOT NEW.retired) THEN '
        "    RAISE EXCEPTION 'Node run scope changed' USING ERRCODE = '23514'; "
        '  END IF; '
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        f'CREATE OR REPLACE FUNCTION {s}.node_process_preserve_run_tombstone() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NOT OLD.retired OR OLD.retired_at IS NULL '
        '    OR OLD.retired_at > extract(epoch FROM clock_timestamp()) - 3600) THEN '
        "  RAISE EXCEPTION 'Node run tombstone retained' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN OLD; '
        'END; $$',
    ]
    for tbl, tname in (
        ('configuration', 'node_guard_configuration'),
        ('authorities', 'node_guard_authorities'),
        ('service_groups', 'node_guard_service_groups'),
        ('generation_seals', 'node_guard_generation_seals'),
        ('activities', 'node_guard_activities'),
        ('runs', 'node_guard_runs'),
    ):
        statements.extend((
            f'DROP TRIGGER IF EXISTS {tname} ON {s}.node_process_{tbl}',
            f'CREATE TRIGGER {tname} BEFORE UPDATE ON {s}.node_process_{tbl} '
            f'FOR EACH ROW EXECUTE FUNCTION {s}.node_process_preserve_node()',
        ))
    statements.extend(node_process_runs_delete_trigger_ddl(s))
    statements.append(
        f'REVOKE ALL ON FUNCTION {s}.node_process_store(), {s}.node_process_preserve_node(), '
        f'{s}.node_process_preserve_run_tombstone() FROM PUBLIC'
    )
    return tuple(statements)
