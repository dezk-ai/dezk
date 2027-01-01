"""Canonical unified ``node.*`` DDL builders for isolated PostgreSQL tests."""
def host_model_gate_ddl():
    """Return DDL statements for unified ``node.host_model_gate`` table, function, and trigger."""
    return (
        'CREATE TABLE IF NOT EXISTS node.host_model_gate ('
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
        'CREATE OR REPLACE FUNCTION node.preserve_host_model_gate_binding() RETURNS trigger '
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
        'DROP TRIGGER IF EXISTS preserve_host_model_gate_binding ON node.host_model_gate',
        'CREATE TRIGGER preserve_host_model_gate_binding BEFORE UPDATE ON node.host_model_gate '
        'FOR EACH ROW EXECUTE FUNCTION node.preserve_host_model_gate_binding()',
        'REVOKE ALL ON FUNCTION node.preserve_host_model_gate_binding() FROM PUBLIC',
    )


def network_observation_ddl():
    """Return DDL statements for unified ``node.network_observation_*`` tables and indexes."""
    return (
        'CREATE TABLE IF NOT EXISTS node.network_observation_configuration ('
        'store UUID NOT NULL PRIMARY KEY, '
        'database_identity UUID NOT NULL, '
        'schema_version INTEGER NOT NULL, '
        'capacity BIGINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'CONSTRAINT node_netobs_cfg_c0 CHECK (schema_version = 2), '
        'CONSTRAINT node_netobs_cfg_c1 CHECK (capacity > 0)'
        ')',
        'CREATE TABLE IF NOT EXISTS node.network_observation_tenant_locks ('
        'store UUID NOT NULL, '
        'tenant TEXT NOT NULL, '
        "CONSTRAINT node_netobs_locks_c0 CHECK (tenant ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'), "
        'PRIMARY KEY (store, tenant), '
        'FOREIGN KEY (store) REFERENCES node.network_observation_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
        ')',
        'CREATE TABLE IF NOT EXISTS node.network_observation_observations ('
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
        'FOREIGN KEY (store) REFERENCES node.network_observation_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
        ')',
        'CREATE INDEX IF NOT EXISTS node_netobs_report_idx '
        'ON node.network_observation_observations (store, tenant, policy_revision, last_seen)',
        'CREATE INDEX IF NOT EXISTS node_netobs_expiry_idx '
        'ON node.network_observation_observations (store, last_seen)',
    )


def node_process_ddl():
    """Return DDL statements for unified ``node.node_process_*`` tables, functions, and triggers."""
    cfg_fk = 'FOREIGN KEY (store) REFERENCES node.node_process_configuration (store) DEFERRABLE INITIALLY DEFERRED'
    group_fk = (
        'FOREIGN KEY (store, group_role) REFERENCES node.node_process_service_groups (store, role) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    statements = [
        'CREATE TABLE IF NOT EXISTS node.node_process_configuration ('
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
        'CREATE OR REPLACE FUNCTION node.node_process_store() RETURNS UUID '
        'LANGUAGE sql STABLE SET search_path = pg_catalog AS $$ '
        'SELECT store FROM node.node_process_configuration WHERE runtime_role = current_user '
        '$$',
        'CREATE TABLE IF NOT EXISTS node.node_process_authorities ('
        'tenant UUID NOT NULL, '
        'binding TEXT NOT NULL, '
        'required_revision BIGINT NOT NULL, '
        'candidate BYTEA NULL, '
        'store UUID NOT NULL DEFAULT node.node_process_store(), '
        'CONSTRAINT node_np_authority_revision CHECK (required_revision >= 0), '
        f'PRIMARY KEY (store, tenant), {cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.node_process_service_groups ('
        'role TEXT NOT NULL, '
        'identity UUID NOT NULL, '
        'service TEXT NOT NULL, '
        'incarnation UUID NULL, '
        'drain UUID NULL, '
        'store UUID NOT NULL DEFAULT node.node_process_store(), '
        "CONSTRAINT node_np_group_role CHECK (role IN ('dispatch', 'model', 'dispatcher')), "
        'CONSTRAINT node_np_group_drain CHECK (drain IS NULL OR incarnation IS NOT NULL), '
        f'PRIMARY KEY (store, role), UNIQUE (store, identity), {cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.node_process_generation_seals ('
        'owner TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'command UUID NOT NULL, '
        'incarnation UUID NOT NULL, '
        'group_role TEXT NOT NULL, '
        'store UUID NOT NULL DEFAULT node.node_process_store(), '
        'CONSTRAINT node_np_seal_generation CHECK (generation >= 1), '
        f'PRIMARY KEY (store, group_role, owner, generation), {cfg_fk}, {group_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.node_process_activities ('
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
        'store UUID NOT NULL DEFAULT node.node_process_store(), '
        'CONSTRAINT node_np_activity_generation CHECK (generation >= 1), '
        "CONSTRAINT node_np_activity_state CHECK (state IN ('active', 'unknown', 'finished')), "
        "CONSTRAINT node_np_activity_receipt CHECK (receipt IS NULL OR state = 'unknown'), "
        "CONSTRAINT node_np_activity_repair CHECK ((repair IS NULL AND repair_state IS NULL) OR (receipt IS NOT NULL AND repair IS NOT NULL AND repair_state IN ('prepared', 'confirmed'))), "
        f'PRIMARY KEY (store, group_role, activity), {cfg_fk}, {group_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.node_process_runs ('
        'run UUID NOT NULL, '
        'owner TEXT NULL, '
        'generation BIGINT NULL, '
        'claim TEXT NOT NULL, '
        '"grant" TEXT NOT NULL, '
        'retired BOOLEAN NOT NULL, '
        'retired_at DOUBLE PRECISION NULL, '
        'store UUID NOT NULL DEFAULT node.node_process_store(), '
        "CONSTRAINT node_np_run_scope CHECK ((generation >= 1 AND generation IS NOT NULL AND owner IS NOT NULL) OR (claim = '{}' AND generation IS NULL AND \"grant\" = '{}' AND owner IS NULL AND retired)), "
        f'PRIMARY KEY (store, run), {cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_np_activity_pending_idx ON node.node_process_activities (store, group_role, state, activity)',
        'CREATE INDEX IF NOT EXISTS node_np_run_owner_generation_idx ON node.node_process_runs (store, owner, generation, run)',
        'CREATE INDEX IF NOT EXISTS node_np_run_retired_at_idx ON node.node_process_runs (store, retired_at) WHERE retired',
        'CREATE OR REPLACE FUNCTION node.node_process_preserve_node() RETURNS trigger '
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
        'CREATE OR REPLACE FUNCTION node.node_process_preserve_run_tombstone() RETURNS trigger '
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
            f'DROP TRIGGER IF EXISTS {tname} ON node.node_process_{tbl}',
            f'CREATE TRIGGER {tname} BEFORE UPDATE ON node.node_process_{tbl} '
            'FOR EACH ROW EXECUTE FUNCTION node.node_process_preserve_node()',
        ))
    statements.extend((
        'DROP TRIGGER IF EXISTS node_guard_runs_delete ON node.node_process_runs',
        'CREATE TRIGGER node_guard_runs_delete BEFORE DELETE ON node.node_process_runs '
        'FOR EACH ROW EXECUTE FUNCTION node.node_process_preserve_run_tombstone()',
        'REVOKE ALL ON FUNCTION node.node_process_store(), node.node_process_preserve_node(), '
        'node.node_process_preserve_run_tombstone() FROM PUBLIC',
    ))
    return tuple(statements)


def browser_execution_ddl():
    """Return DDL statements for unified ``node.browser_execution_*`` tables, functions, and triggers."""
    return (
        'CREATE TABLE IF NOT EXISTS node.browser_execution_configuration ('
        'store UUID NOT NULL PRIMARY KEY, '
        'database_identity UUID NOT NULL, '
        'schema_version SMALLINT NOT NULL, '
        'epoch BIGINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'singleton BOOLEAN NOT NULL DEFAULT TRUE, '
        'CONSTRAINT node_browser_cfg_singleton CHECK (singleton), '
        'CONSTRAINT node_browser_cfg_version CHECK (schema_version = 1), '
        'CONSTRAINT node_browser_cfg_epoch CHECK (epoch > 0)'
        ')',
        'CREATE OR REPLACE FUNCTION node.browser_execution_store() RETURNS UUID '
        'LANGUAGE sql STABLE SET search_path = pg_catalog AS $$ '
        'SELECT store FROM node.browser_execution_configuration WHERE runtime_role = current_user '
        '$$',
        'CREATE TABLE IF NOT EXISTS node.browser_execution_namespaces ('
        'namespace UUID NOT NULL, '
        'epoch BIGINT NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'run TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'statement TEXT NOT NULL, '
        'review_capacity BIGINT NOT NULL, '
        'policy_capacity BIGINT NOT NULL, '
        'closed_at DOUBLE PRECISION NULL, '
        'retired_at DOUBLE PRECISION NULL, '
        'cleanup_page BIGINT NOT NULL DEFAULT 0, '
        'cleanup_result TEXT NULL, '
        'cleanup_acknowledged BOOLEAN NOT NULL DEFAULT TRUE, '
        'store UUID NOT NULL DEFAULT node.browser_execution_store(), '
        'CONSTRAINT node_browser_namespace_capacities CHECK (policy_capacity = 128 AND review_capacity = 4096), '
        'CONSTRAINT node_browser_namespace_epoch CHECK (epoch > 0), '
        'CONSTRAINT node_browser_namespace_generation CHECK (generation >= 0), '
        'CONSTRAINT node_browser_namespace_page CHECK (cleanup_page >= 0), '
        'CONSTRAINT node_browser_retired_closed CHECK (retired_at IS NULL OR closed_at IS NOT NULL), '
        'CONSTRAINT node_browser_namespace_owner UNIQUE (store, tenant, subject, workspace, run, generation), '
        'PRIMARY KEY (store, namespace), '
        'FOREIGN KEY (store) REFERENCES node.browser_execution_configuration (store) DEFERRABLE INITIALLY DEFERRED'
        ')',
        'CREATE TABLE IF NOT EXISTS node.browser_execution_policy_decisions ('
        'request TEXT NOT NULL, '
        'policy_input TEXT NOT NULL, '
        'policy_input_digest TEXT NOT NULL, '
        'decision TEXT NULL, '
        'result_digest TEXT NULL, '
        'state TEXT NOT NULL, '
        'outcome TEXT NULL, '
        'recorded_at DOUBLE PRECISION NOT NULL, '
        'abandoned BOOLEAN NOT NULL DEFAULT FALSE, '
        'namespace UUID NOT NULL, '
        'store UUID NOT NULL DEFAULT node.browser_execution_store(), '
        "CONSTRAINT node_browser_policy_state CHECK (state IN ('reserved', 'decided', 'finished')), "
        'PRIMARY KEY (store, namespace, request), '
        'FOREIGN KEY (store, namespace) REFERENCES node.browser_execution_namespaces (store, namespace) DEFERRABLE INITIALLY DEFERRED'
        ')',
        'CREATE INDEX IF NOT EXISTS node_browser_policy_retention '
        'ON node.browser_execution_policy_decisions (store, namespace, recorded_at, request)',
        'CREATE TABLE IF NOT EXISTS node.browser_execution_reviews ('
        'request TEXT NOT NULL, '
        'binding_digest TEXT NOT NULL, '
        'proposal TEXT NOT NULL, '
        'proposal_digest TEXT NOT NULL, '
        'result TEXT NOT NULL, '
        'result_digest TEXT NOT NULL, '
        "state TEXT NOT NULL DEFAULT 'reviewed', "
        'response TEXT NULL, '
        'recorded_at DOUBLE PRECISION NOT NULL, '
        'audit_prepared TEXT NULL, '
        'audit_acknowledgement TEXT NULL, '
        'namespace UUID NOT NULL, '
        'store UUID NOT NULL DEFAULT node.browser_execution_store(), '
        "CONSTRAINT node_browser_review_state CHECK (state IN ('reviewed', 'attempted', 'created', 'denied', 'unknown', 'abandoned')), "
        'PRIMARY KEY (store, namespace, request), '
        'FOREIGN KEY (store, namespace) REFERENCES node.browser_execution_namespaces (store, namespace) DEFERRABLE INITIALLY DEFERRED'
        ')',
        'CREATE INDEX IF NOT EXISTS node_browser_review_retention '
        'ON node.browser_execution_reviews (store, namespace, recorded_at, request)',
        'CREATE OR REPLACE FUNCTION node.browser_execution_preserve_configuration() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NEW IS DISTINCT FROM OLD THEN '
        "RAISE EXCEPTION 'Browser configuration binding is immutable' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.browser_execution_preserve_namespaces() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF ROW(NEW.store, NEW.namespace, NEW.epoch, NEW.tenant, NEW.subject, NEW.workspace, '
        'NEW.run, NEW.generation, NEW.statement, NEW.review_capacity, NEW.policy_capacity) '
        'IS DISTINCT FROM ROW(OLD.store, OLD.namespace, OLD.epoch, OLD.tenant, OLD.subject, OLD.workspace, '
        'OLD.run, OLD.generation, OLD.statement, OLD.review_capacity, OLD.policy_capacity) '
        'OR (OLD.closed_at IS NOT NULL AND NEW.closed_at IS DISTINCT FROM OLD.closed_at) '
        'OR (OLD.retired_at IS NOT NULL AND NEW.retired_at IS DISTINCT FROM OLD.retired_at) '
        'OR NEW.cleanup_page < OLD.cleanup_page THEN '
        "RAISE EXCEPTION 'Browser evidence identity changed' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.browser_execution_preserve_policy_decisions() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF ROW(NEW.store, NEW.namespace, NEW.request, NEW.policy_input, NEW.policy_input_digest, NEW.recorded_at) '
        'IS DISTINCT FROM ROW(OLD.store, OLD.namespace, OLD.request, OLD.policy_input, OLD.policy_input_digest, OLD.recorded_at) THEN '
        "RAISE EXCEPTION 'Browser evidence identity changed' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.browser_execution_preserve_reviews() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF ROW(NEW.store, NEW.namespace, NEW.request, NEW.binding_digest, NEW.proposal, '
        'NEW.proposal_digest, NEW.result, NEW.result_digest, NEW.recorded_at) '
        'IS DISTINCT FROM ROW(OLD.store, OLD.namespace, OLD.request, OLD.binding_digest, OLD.proposal, '
        'OLD.proposal_digest, OLD.result, OLD.result_digest, OLD.recorded_at) '
        'OR (OLD.audit_prepared IS NOT NULL AND NEW.audit_prepared IS DISTINCT FROM OLD.audit_prepared) '
        'OR (OLD.audit_acknowledgement IS NOT NULL AND NEW.audit_acknowledgement IS DISTINCT FROM OLD.audit_acknowledgement) THEN '
        "RAISE EXCEPTION 'Browser evidence identity changed' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.browser_execution_require_delete_phase() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NOT EXISTS (SELECT 1 FROM node.browser_execution_namespaces AS parent '
        'WHERE parent.store = OLD.store AND parent.namespace = OLD.namespace '
        'AND parent.closed_at IS NOT NULL AND parent.cleanup_page > 0 '
        "AND NOT parent.cleanup_acknowledged AND parent.cleanup_result::jsonb->>'phase' = 'prepared') THEN "
        "RAISE EXCEPTION 'Namespace evidence delete phase refused' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN OLD; '
        'END; $$',
        'DROP TRIGGER IF EXISTS node_browser_configuration ON node.browser_execution_configuration',
        'CREATE TRIGGER node_browser_configuration BEFORE UPDATE ON node.browser_execution_configuration '
        'FOR EACH ROW EXECUTE FUNCTION node.browser_execution_preserve_configuration()',
        'DROP TRIGGER IF EXISTS node_browser_namespaces ON node.browser_execution_namespaces',
        'CREATE TRIGGER node_browser_namespaces BEFORE UPDATE ON node.browser_execution_namespaces '
        'FOR EACH ROW EXECUTE FUNCTION node.browser_execution_preserve_namespaces()',
        'DROP TRIGGER IF EXISTS node_browser_policy_decisions ON node.browser_execution_policy_decisions',
        'CREATE TRIGGER node_browser_policy_decisions BEFORE UPDATE ON node.browser_execution_policy_decisions '
        'FOR EACH ROW EXECUTE FUNCTION node.browser_execution_preserve_policy_decisions()',
        'DROP TRIGGER IF EXISTS node_browser_policy_delete_phase ON node.browser_execution_policy_decisions',
        'CREATE TRIGGER node_browser_policy_delete_phase BEFORE DELETE ON node.browser_execution_policy_decisions '
        'FOR EACH ROW EXECUTE FUNCTION node.browser_execution_require_delete_phase()',
        'DROP TRIGGER IF EXISTS node_browser_reviews ON node.browser_execution_reviews',
        'CREATE TRIGGER node_browser_reviews BEFORE UPDATE ON node.browser_execution_reviews '
        'FOR EACH ROW EXECUTE FUNCTION node.browser_execution_preserve_reviews()',
        'DROP TRIGGER IF EXISTS node_browser_review_delete_phase ON node.browser_execution_reviews',
        'CREATE TRIGGER node_browser_review_delete_phase BEFORE DELETE ON node.browser_execution_reviews '
        'FOR EACH ROW EXECUTE FUNCTION node.browser_execution_require_delete_phase()',
        'REVOKE ALL ON FUNCTION node.browser_execution_store(), node.browser_execution_preserve_configuration(), '
        'node.browser_execution_preserve_namespaces(), node.browser_execution_preserve_policy_decisions(), '
        'node.browser_execution_preserve_reviews(), node.browser_execution_require_delete_phase() FROM PUBLIC',
    )


def reviewer_execution_ddl():
    """Return DDL statements for unified ``node.reviewer_execution_*`` tables, functions, and triggers."""
    return (
        'CREATE TABLE IF NOT EXISTS node.reviewer_execution_configuration ('
        'singleton BOOLEAN NOT NULL DEFAULT TRUE, '
        'database_identity UUID NOT NULL, '
        'service_store UUID NOT NULL PRIMARY KEY, '
        'epoch BIGINT NOT NULL, '
        'schema_version SMALLINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'operator_role TEXT NOT NULL, '
        'CONSTRAINT node_reviewer_cfg_singleton CHECK (singleton), '
        'CONSTRAINT node_reviewer_cfg_epoch CHECK (epoch > 0), '
        'CONSTRAINT node_reviewer_cfg_version CHECK (schema_version = 2)'
        ')',
        'CREATE OR REPLACE FUNCTION node.reviewer_execution_service_store() RETURNS UUID '
        'LANGUAGE sql STABLE SET search_path = pg_catalog AS $$ '
        'SELECT service_store FROM node.reviewer_execution_configuration WHERE CURRENT_USER IN (runtime_role, operator_role) '
        '$$',
        'CREATE TABLE IF NOT EXISTS node.reviewer_execution_account ('
        'store UUID NOT NULL, '
        'identity TEXT NOT NULL, '
        'initial_budget BIGINT NOT NULL, '
        'available BIGINT NOT NULL, '
        'capacity BIGINT NOT NULL, '
        'performance_enabled BOOLEAN NOT NULL, '
        'cleanup_acknowledged BOOLEAN NOT NULL DEFAULT TRUE, '
        'cleanup_page BIGINT NOT NULL DEFAULT 0, '
        'cleanup_result TEXT NULL, '
        'closed_at DOUBLE PRECISION NULL, '
        'lifecycle_binding TEXT NULL, '
        'retired_at DOUBLE PRECISION NULL, '
        'execution_provenance TEXT NULL, '
        'service_store UUID NOT NULL DEFAULT node.reviewer_execution_service_store(), '
        "CONSTRAINT node_reviewer_account_c0 CHECK (identity ~ '^[0-9a-f]{64}$'), "
        'CONSTRAINT node_reviewer_account_c1 CHECK (initial_budget >= 0), '
        'CONSTRAINT node_reviewer_account_c2 CHECK (available >= 0 AND available <= initial_budget), '
        'CONSTRAINT node_reviewer_account_c3 CHECK (capacity >= 0), '
        'CONSTRAINT node_reviewer_cleanup_page CHECK (cleanup_page >= 0), '
        'CONSTRAINT node_reviewer_lifecycle_time CHECK ((closed_at IS NULL AND retired_at IS NULL) '
        'OR (closed_at >= 0.0 AND retired_at IS NULL) OR (closed_at >= 0.0 AND retired_at >= closed_at)), '
        'PRIMARY KEY (service_store, store), '
        'FOREIGN KEY (service_store) REFERENCES node.reviewer_execution_configuration (service_store) DEFERRABLE INITIALLY DEFERRED'
        ')',
        'CREATE TABLE IF NOT EXISTS node.reviewer_execution_reviews ('
        'store UUID NOT NULL, '
        'nonce TEXT NOT NULL, '
        'digest TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'reserved BIGINT NOT NULL, '
        'charged BIGINT NOT NULL, '
        'result TEXT NULL, '
        'usage TEXT NULL, '
        'terminal BIGINT NOT NULL, '
        'performance TEXT NULL, '
        'performance_bound BIGINT NOT NULL DEFAULT 0, '
        'audit_acknowledgement TEXT NULL, '
        'service_store UUID NOT NULL DEFAULT node.reviewer_execution_service_store(), '
        "CONSTRAINT node_reviewer_reviews_c0 CHECK (state IN ('reserved', 'unknown', 'completed', 'denied', 'failed')), "
        'CONSTRAINT node_reviewer_reviews_c1 CHECK (reserved >= 0), '
        'CONSTRAINT node_reviewer_reviews_c2 CHECK (charged >= 0 AND charged <= reserved), '
        'CONSTRAINT node_reviewer_reviews_c3 CHECK (terminal IN (0, 1)), '
        'CONSTRAINT node_reviewer_reviews_c4 CHECK (performance_bound IN (0, 1)), '
        'PRIMARY KEY (service_store, store, nonce), '
        'FOREIGN KEY (service_store, store) REFERENCES node.reviewer_execution_account (service_store, store) DEFERRABLE INITIALLY DEFERRED'
        ')',
        'CREATE OR REPLACE FUNCTION node.reviewer_execution_preserve_service_binding() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NEW IS DISTINCT FROM OLD THEN '
        "RAISE EXCEPTION 'Reviewer service binding is immutable'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.reviewer_execution_preserve_account_binding() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.service_store, NEW.store, NEW.identity, NEW.initial_budget, NEW.capacity, NEW.performance_enabled) '
        'IS DISTINCT FROM (OLD.service_store, OLD.store, OLD.identity, OLD.initial_budget, OLD.capacity, OLD.performance_enabled) THEN '
        "RAISE EXCEPTION 'Reviewer account binding is immutable'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.reviewer_execution_preserve_execution_provenance() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NEW.execution_provenance IS DISTINCT FROM OLD.execution_provenance THEN '
        "RAISE EXCEPTION 'Reviewer execution provenance changed' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.reviewer_execution_preserve_namespace_lifecycle() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (OLD.closed_at IS NOT NULL AND NEW.closed_at IS DISTINCT FROM OLD.closed_at) '
        'OR (OLD.retired_at IS NOT NULL AND NEW.retired_at IS DISTINCT FROM OLD.retired_at) '
        'OR NEW.cleanup_page < OLD.cleanup_page '
        'OR NEW.lifecycle_binding IS DISTINCT FROM OLD.lifecycle_binding THEN '
        "RAISE EXCEPTION 'Namespace lifecycle is monotonic' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.reviewer_execution_preserve_audit_acknowledgement() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF OLD.audit_acknowledgement IS NOT NULL AND NEW.audit_acknowledgement IS DISTINCT FROM OLD.audit_acknowledgement THEN '
        "RAISE EXCEPTION 'Audit acknowledgement is immutable' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION node.reviewer_execution_require_delete_phase() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NOT EXISTS (SELECT 1 FROM node.reviewer_execution_account AS parent '
        'WHERE parent.service_store = OLD.service_store AND parent.store = OLD.store '
        'AND parent.closed_at IS NOT NULL AND parent.cleanup_page > 0 '
        "AND NOT parent.cleanup_acknowledged AND parent.cleanup_result::jsonb->>'state' = 'prepared') THEN "
        "RAISE EXCEPTION 'Namespace evidence delete phase refused' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN OLD; '
        'END; $$',
        'DROP TRIGGER IF EXISTS node_reviewer_preserve_service_binding ON node.reviewer_execution_configuration',
        'CREATE TRIGGER node_reviewer_preserve_service_binding BEFORE UPDATE ON node.reviewer_execution_configuration '
        'FOR EACH ROW EXECUTE FUNCTION node.reviewer_execution_preserve_service_binding()',
        'DROP TRIGGER IF EXISTS node_reviewer_preserve_account_binding ON node.reviewer_execution_account',
        'CREATE TRIGGER node_reviewer_preserve_account_binding BEFORE UPDATE ON node.reviewer_execution_account '
        'FOR EACH ROW EXECUTE FUNCTION node.reviewer_execution_preserve_account_binding()',
        'DROP TRIGGER IF EXISTS node_reviewer_preserve_execution_provenance ON node.reviewer_execution_account',
        'CREATE TRIGGER node_reviewer_preserve_execution_provenance BEFORE UPDATE ON node.reviewer_execution_account '
        'FOR EACH ROW EXECUTE FUNCTION node.reviewer_execution_preserve_execution_provenance()',
        'DROP TRIGGER IF EXISTS node_reviewer_preserve_namespace_lifecycle ON node.reviewer_execution_account',
        'CREATE TRIGGER node_reviewer_preserve_namespace_lifecycle BEFORE UPDATE ON node.reviewer_execution_account '
        'FOR EACH ROW EXECUTE FUNCTION node.reviewer_execution_preserve_namespace_lifecycle()',
        'DROP TRIGGER IF EXISTS node_reviewer_preserve_audit_acknowledgement ON node.reviewer_execution_reviews',
        'CREATE TRIGGER node_reviewer_preserve_audit_acknowledgement BEFORE UPDATE ON node.reviewer_execution_reviews '
        'FOR EACH ROW EXECUTE FUNCTION node.reviewer_execution_preserve_audit_acknowledgement()',
        'DROP TRIGGER IF EXISTS node_reviewer_require_delete_phase ON node.reviewer_execution_reviews',
        'CREATE TRIGGER node_reviewer_require_delete_phase BEFORE DELETE ON node.reviewer_execution_reviews '
        'FOR EACH ROW EXECUTE FUNCTION node.reviewer_execution_require_delete_phase()',
        'REVOKE ALL ON FUNCTION node.reviewer_execution_service_store(), node.reviewer_execution_preserve_service_binding(), '
        'node.reviewer_execution_preserve_account_binding(), node.reviewer_execution_preserve_execution_provenance(), '
        'node.reviewer_execution_preserve_namespace_lifecycle(), node.reviewer_execution_preserve_audit_acknowledgement(), '
        'node.reviewer_execution_require_delete_phase() FROM PUBLIC',
    )


def model_ledger_ddl():
    """Return DDL statements for unified ``broker.model_ledger_*`` tables, indexes, functions, and triggers."""
    cfg_fk = (
        'FOREIGN KEY (store) REFERENCES broker.model_ledger_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    wrk_fk = (
        'FOREIGN KEY (store) REFERENCES broker.model_ledger_worker_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    statements = [
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_configuration ('
        'store UUID NOT NULL PRIMARY KEY, '
        'database_identity UUID NOT NULL, '
        'schema_version SMALLINT NOT NULL, '
        'epoch BIGINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'next_review_position BIGINT NOT NULL DEFAULT 0, '
        'next_outbox_position BIGINT NOT NULL DEFAULT 0, '
        'next_round_position BIGINT NOT NULL DEFAULT 0, '
        'cleanup_acknowledged BOOLEAN NOT NULL DEFAULT TRUE, '
        'cleanup_page BIGINT NOT NULL DEFAULT 0, '
        'cleanup_result TEXT NULL, '
        'closed_at DOUBLE PRECISION NULL, '
        'retired_at DOUBLE PRECISION NULL, '
        'operator_role TEXT NOT NULL DEFAULT current_user, '
        'CONSTRAINT broker_ml_cfg_version CHECK (schema_version = 2), '
        'CONSTRAINT broker_ml_cfg_epoch CHECK (epoch > 0), '
        'CONSTRAINT broker_ml_cfg_rev CHECK (next_review_position >= 0), '
        'CONSTRAINT broker_ml_cfg_outbox CHECK (next_outbox_position >= 0), '
        'CONSTRAINT broker_ml_cfg_round CHECK (next_round_position >= 0), '
        'CONSTRAINT broker_ml_cfg_page CHECK (cleanup_page >= 0), '
        'CONSTRAINT broker_ml_cfg_lifecycle CHECK ((closed_at IS NULL AND retired_at IS NULL) '
        'OR (closed_at >= 0.0 AND retired_at IS NULL) OR (closed_at >= 0.0 AND retired_at >= closed_at))'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_budget ('
        'store UUID NOT NULL, '
        'tenant TEXT NOT NULL, '
        'available BIGINT NOT NULL, '
        'units TEXT NOT NULL, '
        'remaining BIGINT NULL, '
        'limit_value BIGINT NULL, '
        'CONSTRAINT broker_ml_budget_u0 UNIQUE (store), '
        'CONSTRAINT broker_ml_budget_c0 CHECK (available >= 0), '
        'CONSTRAINT broker_ml_budget_c1 CHECK (remaining >= 0 AND remaining <= limit_value), '
        "CONSTRAINT broker_ml_budget_c2 CHECK (units = 'tokens'), "
        'PRIMARY KEY (store, tenant), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_calls ('
        'store UUID NOT NULL, '
        'subject TEXT NOT NULL, '
        'message TEXT NOT NULL, '
        'binding TEXT NOT NULL, '
        'request TEXT NOT NULL, '
        'profile TEXT NOT NULL, '
        'context_digest TEXT NOT NULL, '
        'reserved BIGINT NOT NULL, '
        'state TEXT NOT NULL, '
        'audit_event TEXT NOT NULL, '
        'usage TEXT NULL, '
        'charged BIGINT NULL, '
        'audit_acknowledgement TEXT NULL, '
        'PRIMARY KEY (store, subject, message), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_round_turns ('
        'store UUID NOT NULL, '
        'subject TEXT NOT NULL, '
        'message TEXT NOT NULL, '
        'binding TEXT NOT NULL, '
        'profile TEXT NOT NULL, '
        'expected_round BIGINT NOT NULL, '
        'state TEXT NOT NULL, '
        'base_cursor BIGINT NULL, '
        'round_limit BIGINT NOT NULL DEFAULT 8, '
        'wrapup_round BIGINT NULL, '
        'final_round BIGINT NULL, '
        'correction_limit BIGINT NOT NULL DEFAULT 1, '
        "previous_bindings TEXT NOT NULL DEFAULT '[]', "
        'PRIMARY KEY (store, subject, message), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_round_declarations ('
        'declarations_digest TEXT NOT NULL, '
        'declarations TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, declarations_digest), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_rounds ('
        'store UUID NOT NULL, '
        'subject TEXT NOT NULL, '
        'message TEXT NOT NULL, '
        'round_number BIGINT NOT NULL, '
        'binding TEXT NOT NULL, '
        'request TEXT NOT NULL, '
        'request_digest TEXT NOT NULL, '
        'profile TEXT NOT NULL, '
        'payload_digest TEXT NOT NULL, '
        'reserved BIGINT NOT NULL, '
        'state TEXT NOT NULL, '
        'audit_event TEXT NOT NULL, '
        'usage TEXT NULL, '
        'charged BIGINT NULL, '
        'base_cursor BIGINT NULL, '
        'transcript_start BIGINT NULL, '
        'transcript_end BIGINT NULL, '
        'declarations_digest TEXT NULL, '
        'observed_calls TEXT NULL, '
        'observed_call_count BIGINT NULL, '
        'input_receipts TEXT NULL, '
        'observation_start BIGINT NULL, '
        'observation_end BIGINT NULL, '
        'observation_receipts TEXT NULL, '
        'receipt_digests TEXT NULL, '
        'performance_schema BIGINT NOT NULL DEFAULT 1, '
        'performance_deployment TEXT NULL, '
        'terminal_diagnostic TEXT NULL, '
        'timings TEXT NULL, '
        'kind TEXT NULL, '
        'position BIGINT NOT NULL, '
        'audit_acknowledgement TEXT NULL, '
        'time_sample TEXT NULL, '
        'CONSTRAINT broker_ml_rounds_u0 UNIQUE (store, audit_event), '
        'CONSTRAINT broker_ml_rounds_u1 UNIQUE (store, position), '
        'CONSTRAINT broker_ml_rounds_u2 UNIQUE (store, subject, message, request), '
        'CONSTRAINT broker_ml_rounds_c0 CHECK (position > 0), '
        'CONSTRAINT broker_ml_rounds_decl_fk FOREIGN KEY (store, declarations_digest) '
        'REFERENCES broker.model_ledger_round_declarations (store, declarations_digest) DEFERRABLE INITIALLY DEFERRED, '
        'PRIMARY KEY (store, subject, message, round_number), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_performance_outbox ('
        'store UUID NOT NULL, '
        'call TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'message TEXT NOT NULL, '
        'event TEXT NOT NULL, '
        'observation TEXT NOT NULL, '
        'started_at DOUBLE PRECISION NOT NULL, '
        'position BIGINT NOT NULL, '
        'CONSTRAINT broker_ml_outbox_u0 UNIQUE (store, position), '
        'CONSTRAINT broker_ml_outbox_c0 CHECK (position > 0), '
        'PRIMARY KEY (store, call), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS broker_ml_outbox_owner '
        'ON broker.model_ledger_performance_outbox (store, subject, position)',
        'CREATE INDEX IF NOT EXISTS broker_ml_outbox_expiry '
        'ON broker.model_ledger_performance_outbox (store, started_at)',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_round_tool_reviews ('
        'store UUID NOT NULL, '
        'subject TEXT NOT NULL, '
        'message TEXT NOT NULL, '
        'round_number BIGINT NOT NULL, '
        'call_id TEXT NOT NULL, '
        'call_record_digest TEXT NOT NULL, '
        'proposal_digest TEXT NOT NULL, '
        'review_request_digest TEXT NOT NULL, '
        'checker_version BIGINT NOT NULL, '
        'statement_version BIGINT NOT NULL, '
        'decision TEXT NOT NULL, '
        'mode TEXT NOT NULL, '
        'result_digest TEXT NOT NULL, '
        'audit_projected BIGINT NOT NULL DEFAULT 0, '
        'position BIGINT NOT NULL, '
        'CONSTRAINT broker_ml_reviews_u0 UNIQUE (store, position), '
        'CONSTRAINT broker_ml_reviews_c0 CHECK (position > 0), '
        'PRIMARY KEY (store, subject, message, round_number, call_id), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_browser_call_attempts ('
        'store UUID NOT NULL, '
        'subject TEXT NOT NULL, '
        'message TEXT NOT NULL, '
        'call_id TEXT NOT NULL, '
        'binding TEXT NOT NULL, '
        'round_number BIGINT NOT NULL, '
        'request TEXT NOT NULL, '
        'call_digest TEXT NOT NULL, '
        'outcome TEXT NOT NULL, '
        'reason TEXT NOT NULL, '
        'PRIMARY KEY (store, subject, message, call_id), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_worker_configuration ('
        'store UUID NOT NULL PRIMARY KEY, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'run TEXT NOT NULL, '
        'policy_capacity BIGINT NOT NULL, '
        'next_gap_id BIGINT NOT NULL DEFAULT 0, '
        'CONSTRAINT broker_ml_worker_c0 CHECK (policy_capacity > 0), '
        'CONSTRAINT broker_ml_worker_c1 CHECK (next_gap_id >= 0), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_policy_decisions ('
        'store UUID NOT NULL, '
        'request TEXT NOT NULL, '
        'policy_input TEXT NOT NULL, '
        'policy_input_digest TEXT NOT NULL, '
        'decision TEXT NULL, '
        'result_digest TEXT NULL, '
        'state TEXT NOT NULL, '
        'outcome TEXT NULL, '
        'recorded_at DOUBLE PRECISION NULL, '
        'PRIMARY KEY (store, request), '
        f'{wrk_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_observation_generations ('
        'store UUID NOT NULL, '
        'generation BIGINT NOT NULL, '
        'run TEXT NOT NULL, '
        'booted_at DOUBLE PRECISION NOT NULL, '
        'readiness_budget DOUBLE PRECISION NOT NULL, '
        'fenced BIGINT NOT NULL DEFAULT 0, '
        'sensor_expected BIGINT NOT NULL DEFAULT 1, '
        'PRIMARY KEY (store, generation), '
        f'{wrk_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_observation_batches ('
        'store UUID NOT NULL, '
        'generation BIGINT NOT NULL, '
        'sequence BIGINT NOT NULL, '
        'round_number BIGINT NOT NULL, '
        'sensor_started_at DOUBLE PRECISION NOT NULL, '
        'observations TEXT NOT NULL, '
        'received_at DOUBLE PRECISION NOT NULL, '
        'late BIGINT NOT NULL DEFAULT 0, '
        'PRIMARY KEY (store, generation, sequence), '
        f'{wrk_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS broker.model_ledger_observation_gaps ('
        'store UUID NOT NULL, '
        'id BIGINT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'kind TEXT NOT NULL, '
        'detail TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'recorded_at DOUBLE PRECISION NOT NULL, '
        'reviewer TEXT NULL, '
        'resolved_at DOUBLE PRECISION NULL, '
        'CONSTRAINT broker_ml_gaps_c0 CHECK (id > 0), '
        'PRIMARY KEY (store, id), '
        f'{wrk_fk}'
        ')',
        'CREATE OR REPLACE FUNCTION broker.model_ledger_preserve_binding() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store, NEW.database_identity, NEW.schema_version, NEW.epoch, NEW.runtime_role, NEW.operator_role) '
        'IS DISTINCT FROM (OLD.store, OLD.database_identity, OLD.schema_version, OLD.epoch, OLD.runtime_role, OLD.operator_role) '
        'OR NEW.next_review_position < OLD.next_review_position '
        'OR NEW.next_outbox_position < OLD.next_outbox_position '
        'OR NEW.next_round_position < OLD.next_round_position THEN '
        "RAISE EXCEPTION 'Model ledger binding or history floor changed' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION broker.model_ledger_preserve_worker_binding() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF ROW(NEW.store, NEW.tenant, NEW.subject, NEW.workspace, NEW.run, NEW.policy_capacity) '
        'IS DISTINCT FROM ROW(OLD.store, OLD.tenant, OLD.subject, OLD.workspace, OLD.run, OLD.policy_capacity) '
        'OR NEW.next_gap_id < OLD.next_gap_id THEN '
        "RAISE EXCEPTION 'Model worker binding or gap floor changed' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION broker.model_ledger_preserve_namespace_lifecycle() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (OLD.closed_at IS NOT NULL AND NEW.closed_at IS DISTINCT FROM OLD.closed_at) '
        'OR (OLD.retired_at IS NOT NULL AND NEW.retired_at IS DISTINCT FROM OLD.retired_at) '
        'OR NEW.cleanup_page < OLD.cleanup_page THEN '
        "RAISE EXCEPTION 'Namespace lifecycle is monotonic' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION broker.model_ledger_preserve_audit_acknowledgement() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF OLD.audit_acknowledgement IS NOT NULL AND NEW.audit_acknowledgement IS DISTINCT FROM OLD.audit_acknowledgement THEN '
        "RAISE EXCEPTION 'Audit acknowledgement is immutable' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN NEW; '
        'END; $$',
        'CREATE OR REPLACE FUNCTION broker.model_ledger_require_delete_phase() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NOT EXISTS (SELECT 1 FROM broker.model_ledger_configuration AS parent '
        'WHERE parent.store = OLD.store AND parent.closed_at IS NOT NULL '
        'AND parent.cleanup_page > 0 AND NOT parent.cleanup_acknowledged '
        "AND parent.cleanup_result::jsonb->>'state' = 'prepared') THEN "
        "RAISE EXCEPTION 'Namespace evidence delete phase refused' USING ERRCODE = '23514'; "
        'END IF; '
        'RETURN OLD; '
        'END; $$',
        'DROP TRIGGER IF EXISTS broker_ml_preserve_binding ON broker.model_ledger_configuration',
        'CREATE TRIGGER broker_ml_preserve_binding BEFORE UPDATE ON broker.model_ledger_configuration '
        'FOR EACH ROW EXECUTE FUNCTION broker.model_ledger_preserve_binding()',
        'DROP TRIGGER IF EXISTS broker_ml_preserve_namespace_lifecycle ON broker.model_ledger_configuration',
        'CREATE TRIGGER broker_ml_preserve_namespace_lifecycle BEFORE UPDATE ON broker.model_ledger_configuration '
        'FOR EACH ROW EXECUTE FUNCTION broker.model_ledger_preserve_namespace_lifecycle()',
        'DROP TRIGGER IF EXISTS broker_ml_preserve_worker_binding ON broker.model_ledger_worker_configuration',
        'CREATE TRIGGER broker_ml_preserve_worker_binding BEFORE UPDATE ON broker.model_ledger_worker_configuration '
        'FOR EACH ROW EXECUTE FUNCTION broker.model_ledger_preserve_worker_binding()',
        'DROP TRIGGER IF EXISTS broker_ml_preserve_audit_acknowledgement ON broker.model_ledger_calls',
        'CREATE TRIGGER broker_ml_preserve_audit_acknowledgement BEFORE UPDATE ON broker.model_ledger_calls '
        'FOR EACH ROW EXECUTE FUNCTION broker.model_ledger_preserve_audit_acknowledgement()',
        'DROP TRIGGER IF EXISTS broker_ml_preserve_audit_acknowledgement ON broker.model_ledger_rounds',
        'CREATE TRIGGER broker_ml_preserve_audit_acknowledgement BEFORE UPDATE ON broker.model_ledger_rounds '
        'FOR EACH ROW EXECUTE FUNCTION broker.model_ledger_preserve_audit_acknowledgement()',
    ]
    for tbl in (
        'browser_call_attempts',
        'calls',
        'observation_batches',
        'observation_gaps',
        'observation_generations',
        'round_declarations',
        'round_tool_reviews',
        'round_turns',
        'rounds',
    ):
        statements.extend((
            f'DROP TRIGGER IF EXISTS broker_ml_require_delete_phase ON broker.model_ledger_{tbl}',
            f'CREATE TRIGGER broker_ml_require_delete_phase BEFORE DELETE ON broker.model_ledger_{tbl} '
            'FOR EACH ROW EXECUTE FUNCTION broker.model_ledger_require_delete_phase()',
        ))
    statements.append(
        'REVOKE ALL ON FUNCTION broker.model_ledger_preserve_binding(), '
        'broker.model_ledger_preserve_worker_binding(), '
        'broker.model_ledger_preserve_namespace_lifecycle(), '
        'broker.model_ledger_preserve_audit_acknowledgement(), '
        'broker.model_ledger_require_delete_phase() FROM PUBLIC'
    )
    return tuple(statements)


def controller_execution_ddl():
    """Return DDL statements for unified ``node.controller_execution_*`` tables, indexes, functions, and triggers."""
    cfg_fk = (
        'FOREIGN KEY (store) REFERENCES node.controller_execution_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    return (
        'CREATE TABLE IF NOT EXISTS node.controller_execution_configuration ('
        'store UUID NOT NULL PRIMARY KEY, '
        'database_identity UUID NOT NULL, '
        'singleton BOOLEAN NOT NULL DEFAULT TRUE, '
        'schema_version SMALLINT NOT NULL, '
        'epoch BIGINT NOT NULL, '
        'runtime_role TEXT NOT NULL, '
        'policy_capacity BIGINT NOT NULL DEFAULT 2097152, '
        'repair_capacity BIGINT NOT NULL DEFAULT 1024, '
        'CONSTRAINT controller_configuration_c0 CHECK ((epoch > 0 AND policy_capacity >= 65536 '
        'AND repair_capacity = 1024 AND schema_version = 2 AND singleton))'
        ')',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_coexisting_bots ('
        'workspace TEXT NOT NULL, '
        'owner TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'slot TEXT NOT NULL, '
        'context TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'turn TEXT NULL, '
        'CONSTRAINT controller_coexisting_bots_c0 CHECK (generation >= 1), '
        'CONSTRAINT controller_coexisting_bots_u0 UNIQUE (store, slot), '
        'PRIMARY KEY (store, workspace), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_fleet_admission ('
        'store UUID NOT NULL PRIMARY KEY, '
        'identity UUID NOT NULL, '
        'incarnation UUID NULL, '
        'drain UUID NULL, '
        'next_turn_position BIGINT NOT NULL DEFAULT 0, '
        'CONSTRAINT controller_fleet_admission_c0 CHECK (next_turn_position >= 0), '
        'CONSTRAINT controller_fleet_admission_c1 CHECK (drain IS NULL OR incarnation IS NOT NULL), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_jobs ('
        'id TEXT NOT NULL, '
        'owner TEXT NOT NULL, '
        'agent TEXT NOT NULL, '
        'origin_conversation TEXT NOT NULL, '
        'conversation TEXT NULL, '
        'kind TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'attempts BIGINT NOT NULL DEFAULT 0, '
        'limits TEXT NOT NULL, '
        'trigger_key TEXT NULL, '
        'created DOUBLE PRECISION NOT NULL, '
        'started DOUBLE PRECISION NULL, '
        'ended DOUBLE PRECISION NULL, '
        'outcome TEXT NULL, '
        'store UUID NOT NULL, '
        "CONSTRAINT controller_jobs_c0 CHECK (kind IN ('turn', 'background', 'event', 'goal')), "
        "CONSTRAINT controller_jobs_c1 CHECK (state IN ('queued', 'running', 'resume_pending', "
        "'finished', 'failed', 'stopped', 'expired')), "
        'CONSTRAINT controller_jobs_c2 CHECK ((attempts >= 0 AND created > 0.0)), '
        "CONSTRAINT controller_jobs_c3 CHECK (((ended IS NOT NULL AND state IN ('finished', 'failed', "
        "'stopped', 'expired')) OR (ended IS NULL AND state IN ('queued', 'running', 'resume_pending')))), "
        'PRIMARY KEY (store, id), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS controller_jobs_agent '
        'ON node.controller_execution_jobs (store, owner, agent, state)',
        'CREATE INDEX IF NOT EXISTS controller_jobs_retention '
        'ON node.controller_execution_jobs (store, ended)',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_link_egress_records ('
        'kind TEXT NOT NULL, '
        'host TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'item TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'body TEXT NOT NULL, '
        'batch TEXT NOT NULL, '
        'received_at BIGINT NOT NULL, '
        'dns_used BIGINT NOT NULL DEFAULT 0, '
        'connection_used BIGINT NOT NULL DEFAULT 0, '
        'store UUID NOT NULL, '
        "CONSTRAINT controller_link_egress_records_c0 CHECK (kind IN ('gateway', 'address', 'succession', 'total')), "
        'CONSTRAINT controller_link_egress_records_c1 CHECK ((connection_used >= 0 AND dns_used >= 0 '
        'AND generation >= 0 AND received_at > 0)), '
        'PRIMARY KEY (store, kind, host, workspace, item), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS controller_link_egress_owner '
        'ON node.controller_execution_link_egress_records (store, workspace, generation)',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_link_hosts ('
        'host TEXT NOT NULL, '
        'install TEXT NOT NULL, '
        'join_digest TEXT NULL, '
        'join_expires_at BIGINT NULL, '
        'join_used BOOLEAN NOT NULL, '
        'incarnation TEXT NULL, '
        'store UUID NOT NULL, '
        'budget_mib BIGINT NOT NULL DEFAULT 0, '
        "CONSTRAINT controller_link_hosts_c0 CHECK (((join_digest IS NULL AND join_expires_at IS NULL) "
        "OR (join_digest ~ '^[0-9a-f]{64}$' AND join_expires_at > 0))), "
        'CONSTRAINT controller_link_hosts_c1 CHECK (budget_mib >= 0), '
        'PRIMARY KEY (store, host), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_link_placements ('
        'workspace TEXT NOT NULL, '
        'host TEXT NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'size TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'store UUID NOT NULL, '
        'CONSTRAINT controller_link_placements_c0 CHECK (generation >= 0), '
        "CONSTRAINT controller_link_placements_c1 CHECK (size IN ('small', 'medium', 'large')), "
        'PRIMARY KEY (store, workspace), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS controller_link_placement_host '
        'ON node.controller_execution_link_placements (store, host)',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_link_replays ('
        'request TEXT NOT NULL, '
        'digest TEXT NOT NULL, '
        'expires_at BIGINT NOT NULL, '
        'reply TEXT NULL, '
        'store UUID NOT NULL, '
        'CONSTRAINT controller_link_replays_c0 CHECK (expires_at > 0), '
        'PRIMARY KEY (store, request), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS controller_link_replay_expiry '
        'ON node.controller_execution_link_replays (store, expires_at)',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_parallel_bots ('
        'workspace TEXT NOT NULL, '
        'owner TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'slot TEXT NOT NULL, '
        'context TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'turn TEXT NULL, '
        'CONSTRAINT controller_parallel_bots_c0 CHECK (generation >= 1), '
        'PRIMARY KEY (store, slot), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS controller_parallel_bots_ws '
        'ON node.controller_execution_parallel_bots (store, workspace)',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_policy_decisions ('
        'request TEXT NOT NULL, '
        'policy_input TEXT NOT NULL, '
        'policy_input_digest TEXT NOT NULL, '
        'decision TEXT NULL, '
        'result_digest TEXT NULL, '
        'state TEXT NOT NULL, '
        'outcome TEXT NULL, '
        'recorded_at DOUBLE PRECISION NOT NULL, '
        'store UUID NOT NULL, '
        "CONSTRAINT controller_policy_decisions_c0 CHECK ((recorded_at >= 0.0 AND state IN ('reserved', 'decided', 'finished'))), "
        'PRIMARY KEY (store, request), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS controller_policy_retention '
        'ON node.controller_execution_policy_decisions (store, state, recorded_at)',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_repair_audit_events ('
        'event TEXT NOT NULL, '
        'request TEXT NOT NULL, '
        'binding TEXT NOT NULL, '
        'binding_digest TEXT NOT NULL, '
        'status TEXT NOT NULL, '
        'reason TEXT NULL, '
        'store UUID NOT NULL, '
        'CONSTRAINT controller_repair_audit_request UNIQUE (store, request), '
        "CONSTRAINT controller_repair_audit_outcome CHECK (((reason IS NULL AND status = 'reserved') "
        "OR (reason = 'completed' AND status = 'completed') "
        "OR (reason = 'unknown' AND status = 'unresolved') "
        "OR (reason IN ('invalid_request', 'revision_conflict', 'missing_authority', 'active_lease', "
        "'audit_unavailable', 'incompatible_home', 'replacement_failed', 'readiness_failed', 'fenced') "
        "AND status = 'failed')) AND (status = 'reserved' OR reason IS NOT NULL)), "
        'PRIMARY KEY (store, event), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_repair_claims ('
        'workspace TEXT NOT NULL, '
        'command TEXT NOT NULL, '
        'owner TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'context TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'CONSTRAINT controller_repair_claims_c0 CHECK (generation >= 0), '
        'PRIMARY KEY (store, workspace, command), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_repair_releases ('
        'workspace TEXT NOT NULL, '
        'command TEXT NOT NULL, '
        'owner TEXT NOT NULL, '
        'result TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, workspace, command), '
        f'{cfg_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_turns ('
        'id TEXT NOT NULL, '
        'owner TEXT NOT NULL, '
        'context TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'position BIGINT NOT NULL, '
        'conversation TEXT NULL, '
        'diagnostic TEXT NULL, '
        'member_cancellation_prior BIGINT NULL, '
        'administrator_cancellation_prior BIGINT NULL, '
        'store UUID NOT NULL, '
        'resume TEXT NULL, '
        'job TEXT NULL, '
        'CONSTRAINT controller_turns_c0 CHECK (position > 0), '
        "CONSTRAINT controller_turns_c1 CHECK (state IN ('queued', 'admitted', 'canceling', 'canceled', 'retired')), "
        'CONSTRAINT controller_turns_c2 CHECK ((member_cancellation_prior IS NULL OR member_cancellation_prior IN (0, 1))), '
        'CONSTRAINT controller_turns_c3 CHECK ((administrator_cancellation_prior IS NULL OR administrator_cancellation_prior IN (0, 1))), '
        'CONSTRAINT controller_turns_u0 UNIQUE (store, position), '
        'PRIMARY KEY (store, id), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS controller_turns_conversation '
        'ON node.controller_execution_turns (store, owner, conversation, position)',
        'CREATE INDEX IF NOT EXISTS controller_turns_queue '
        'ON node.controller_execution_turns (store, owner, state, position)',
        'CREATE TABLE IF NOT EXISTS node.controller_execution_workspaces ('
        'workspace TEXT NOT NULL, '
        'owner TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'slot TEXT NULL, '
        'kind TEXT NULL, '
        'store UUID NOT NULL, '
        'turn TEXT NULL, '
        'CONSTRAINT controller_workspaces_c0 CHECK (generation >= 0), '
        "CONSTRAINT controller_workspaces_c1 CHECK (((kind IS NULL AND slot IS NULL) "
        "OR (kind IN ('desktop', 'bot', 'repair') AND slot IS NOT NULL))), "
        'PRIMARY KEY (store, workspace), '
        f'{cfg_fk}'
        ')',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_coexisting_bots() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) '
        'OR (NEW.owner IS DISTINCT FROM OLD.owner) OR (NEW.generation IS DISTINCT FROM OLD.generation) '
        'OR (NEW.slot IS DISTINCT FROM OLD.slot) OR (NEW.context IS DISTINCT FROM OLD.context) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_configuration() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.database_identity IS DISTINCT FROM OLD.database_identity) '
        'OR (NEW.singleton IS DISTINCT FROM OLD.singleton) OR (NEW.schema_version IS DISTINCT FROM OLD.schema_version) '
        'OR (NEW.epoch IS DISTINCT FROM OLD.epoch) OR (NEW.runtime_role IS DISTINCT FROM OLD.runtime_role) '
        'OR (NEW.policy_capacity < OLD.policy_capacity) '
        'OR (NEW.policy_capacity <> OLD.policy_capacity AND current_user::text = OLD.runtime_role) '
        'OR (NEW.repair_capacity IS DISTINCT FROM OLD.repair_capacity) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_fleet_admission() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.identity IS DISTINCT FROM OLD.identity) '
        'OR (NEW.next_turn_position < OLD.next_turn_position) '
        'OR (OLD.incarnation IS NOT NULL AND NEW.incarnation IS DISTINCT FROM OLD.incarnation) '
        'OR (OLD.drain IS NOT NULL AND NEW.drain IS DISTINCT FROM OLD.drain) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_jobs() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.id IS DISTINCT FROM OLD.id) '
        'OR (NEW.owner IS DISTINCT FROM OLD.owner) OR (NEW.agent IS DISTINCT FROM OLD.agent) '
        'OR (NEW.origin_conversation IS DISTINCT FROM OLD.origin_conversation) OR (NEW.kind IS DISTINCT FROM OLD.kind) '
        'OR (NEW.limits IS DISTINCT FROM OLD.limits) OR (NEW.trigger_key IS DISTINCT FROM OLD.trigger_key) '
        'OR (NEW.created IS DISTINCT FROM OLD.created) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; '
        "IF OLD.state IN ('finished', 'failed', 'stopped', 'expired') THEN "
        "RAISE EXCEPTION 'Controller ended job changed' USING ERRCODE = '23514'; "
        'END IF; '
        'IF NEW.attempts < OLD.attempts THEN '
        "RAISE EXCEPTION 'Controller job attempts decreased' USING ERRCODE = '23514'; "
        'END IF; '
        'IF (OLD.conversation IS NOT NULL AND NEW.conversation IS DISTINCT FROM OLD.conversation) '
        'OR (OLD.started IS NOT NULL AND NEW.started IS DISTINCT FROM OLD.started) THEN '
        "RAISE EXCEPTION 'Controller job binding changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_link_hosts() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.host IS DISTINCT FROM OLD.host) '
        'OR (NEW.install IS DISTINCT FROM OLD.install) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_link_placements() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) '
        'OR (NEW.tenant IS DISTINCT FROM OLD.tenant) OR (NEW.subject IS DISTINCT FROM OLD.subject) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_link_replays() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.request IS DISTINCT FROM OLD.request) '
        'OR (NEW.digest IS DISTINCT FROM OLD.digest) OR (NEW.expires_at IS DISTINCT FROM OLD.expires_at) '
        'OR (OLD.reply IS NOT NULL AND NEW.reply IS DISTINCT FROM OLD.reply) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_parallel_bots() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) '
        'OR (NEW.owner IS DISTINCT FROM OLD.owner) OR (NEW.generation IS DISTINCT FROM OLD.generation) '
        'OR (NEW.slot IS DISTINCT FROM OLD.slot) OR (NEW.context IS DISTINCT FROM OLD.context) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_policy_decisions() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.request IS DISTINCT FROM OLD.request) '
        'OR (NEW.policy_input IS DISTINCT FROM OLD.policy_input) '
        'OR (NEW.policy_input_digest IS DISTINCT FROM OLD.policy_input_digest) '
        'OR (NEW.recorded_at IS DISTINCT FROM OLD.recorded_at) '
        'OR (OLD.decision IS NOT NULL AND NEW.decision IS DISTINCT FROM OLD.decision) '
        'OR (OLD.result_digest IS NOT NULL AND NEW.result_digest IS DISTINCT FROM OLD.result_digest) '
        'OR (OLD.outcome IS NOT NULL AND NEW.outcome IS DISTINCT FROM OLD.outcome '
        "AND NOT COALESCE((OLD.outcome::jsonb->>'state') = 'unknown' "
        "AND (NEW.outcome::jsonb->>'state') IN ('confirmed', 'failed'), false)) "
        "OR ((CASE NEW.state WHEN 'reserved' THEN 0 WHEN 'decided' THEN 1 WHEN 'finished' THEN 2 ELSE -1 END) "
        "< (CASE OLD.state WHEN 'reserved' THEN 0 WHEN 'decided' THEN 1 WHEN 'finished' THEN 2 ELSE -1 END)) THEN "
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_repair_audit_events() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        "IF TG_OP = 'DELETE' THEN "
        "RAISE EXCEPTION 'Retained repair event deletion refused' USING ERRCODE = '23514'; "
        'END IF; '
        'IF NEW.store IS DISTINCT FROM OLD.store OR NEW.event IS DISTINCT FROM OLD.event '
        'OR NEW.request IS DISTINCT FROM OLD.request OR NEW.binding IS DISTINCT FROM OLD.binding '
        'OR NEW.binding_digest IS DISTINCT FROM OLD.binding_digest '
        "OR (OLD.status IN ('completed', 'failed') AND "
        '(NEW.status IS DISTINCT FROM OLD.status OR NEW.reason IS DISTINCT FROM OLD.reason)) '
        "OR (OLD.status = 'unresolved' AND NEW.status = 'reserved') THEN "
        "RAISE EXCEPTION 'Repair event binding or outcome changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_repair_claims() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) '
        'OR (NEW.command IS DISTINCT FROM OLD.command) OR (NEW.owner IS DISTINCT FROM OLD.owner) '
        'OR (NEW.context IS DISTINCT FROM OLD.context) OR (NEW.generation < OLD.generation) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_repair_releases() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) '
        'OR (NEW.command IS DISTINCT FROM OLD.command) OR (NEW.owner IS DISTINCT FROM OLD.owner) '
        'OR (NEW.result IS DISTINCT FROM OLD.result) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_turns() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.id IS DISTINCT FROM OLD.id) '
        'OR (NEW.owner IS DISTINCT FROM OLD.owner) OR (NEW.context IS DISTINCT FROM OLD.context) '
        'OR (NEW.position IS DISTINCT FROM OLD.position) '
        'OR (NEW.conversation IS DISTINCT FROM OLD.conversation) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_preserve_workspaces() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF (NEW.store IS DISTINCT FROM OLD.store) OR (NEW.workspace IS DISTINCT FROM OLD.workspace) '
        'OR (NEW.owner IS DISTINCT FROM OLD.owner) THEN '
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; '
        'IF NEW.generation < OLD.generation AND NOT ('
        "OLD.kind = 'repair' AND NEW.slot IS NULL AND NEW.kind IS NULL "
        'AND NOT EXISTS (SELECT 1 FROM node.controller_execution_repair_claims c '
        'WHERE c.store = OLD.store AND c.workspace = OLD.workspace AND c.command = OLD.slot) '
        'AND EXISTS (SELECT 1 FROM node.controller_execution_repair_releases r '
        'WHERE r.store = OLD.store AND r.workspace = OLD.workspace AND r.command = OLD.slot '
        'AND r.owner = OLD.owner AND r.xmin = pg_current_xact_id()::xid '
        "AND (r.result::jsonb->>'generation') = NEW.generation::text "
        "AND (r.result::jsonb->>'status') IN ('completed', 'failed'))) AND NOT ("
        "OLD.kind = 'bot' AND NEW.slot IS NULL AND NEW.kind IS NULL "
        'AND NEW.generation = OLD.generation - 2 '
        'AND EXISTS (SELECT 1 FROM node.controller_execution_turns t '
        'WHERE t.store = OLD.store AND t.id = COALESCE(OLD.turn, OLD.slot) AND t.owner = OLD.owner '
        'AND t.xmin = pg_current_xact_id()::xid '
        "AND t.state IN ('queued', 'retired'))) THEN "
        "RAISE EXCEPTION 'Controller identity or retained fact changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_require_finished_policy() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        "IF OLD.state <> 'finished' THEN "
        "RAISE EXCEPTION 'Pending controller policy deletion refused' USING ERRCODE = '23514'; "
        'END IF; RETURN OLD; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_require_repair_capacity() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'DECLARE capacity bigint; '
        'BEGIN '
        'SELECT repair_capacity INTO capacity FROM node.controller_execution_configuration '
        'WHERE store = NEW.store FOR UPDATE; '
        'IF capacity IS NULL OR (SELECT count(*) FROM node.controller_execution_repair_audit_events '
        'WHERE store = NEW.store) >= capacity THEN '
        "RAISE EXCEPTION 'Repair audit capacity unavailable' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.controller_execution_require_turn_position() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NOT EXISTS (SELECT 1 FROM node.controller_execution_fleet_admission '
        'WHERE store = NEW.store AND next_turn_position >= NEW.position) THEN '
        "RAISE EXCEPTION 'Controller turn position floor unavailable' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'DROP TRIGGER IF EXISTS node_ce_preserve_coexisting_bots ON node.controller_execution_coexisting_bots',
        'CREATE TRIGGER node_ce_preserve_coexisting_bots BEFORE UPDATE ON node.controller_execution_coexisting_bots '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_coexisting_bots()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_configuration ON node.controller_execution_configuration',
        'CREATE TRIGGER node_ce_preserve_configuration BEFORE UPDATE ON node.controller_execution_configuration '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_configuration()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_fleet_admission ON node.controller_execution_fleet_admission',
        'CREATE TRIGGER node_ce_preserve_fleet_admission BEFORE UPDATE ON node.controller_execution_fleet_admission '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_fleet_admission()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_jobs ON node.controller_execution_jobs',
        'CREATE TRIGGER node_ce_preserve_jobs BEFORE UPDATE ON node.controller_execution_jobs '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_jobs()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_link_hosts ON node.controller_execution_link_hosts',
        'CREATE TRIGGER node_ce_preserve_link_hosts BEFORE UPDATE ON node.controller_execution_link_hosts '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_link_hosts()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_link_placements ON node.controller_execution_link_placements',
        'CREATE TRIGGER node_ce_preserve_link_placements BEFORE UPDATE ON node.controller_execution_link_placements '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_link_placements()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_link_replays ON node.controller_execution_link_replays',
        'CREATE TRIGGER node_ce_preserve_link_replays BEFORE UPDATE ON node.controller_execution_link_replays '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_link_replays()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_parallel_bots ON node.controller_execution_parallel_bots',
        'CREATE TRIGGER node_ce_preserve_parallel_bots BEFORE UPDATE ON node.controller_execution_parallel_bots '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_parallel_bots()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_policy_decisions ON node.controller_execution_policy_decisions',
        'CREATE TRIGGER node_ce_preserve_policy_decisions BEFORE UPDATE ON node.controller_execution_policy_decisions '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_policy_decisions()',
        'DROP TRIGGER IF EXISTS node_ce_require_finished_policy ON node.controller_execution_policy_decisions',
        'CREATE TRIGGER node_ce_require_finished_policy BEFORE DELETE ON node.controller_execution_policy_decisions '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_require_finished_policy()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_repair_audit_events ON node.controller_execution_repair_audit_events',
        'CREATE TRIGGER node_ce_preserve_repair_audit_events BEFORE DELETE OR UPDATE '
        'ON node.controller_execution_repair_audit_events '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_repair_audit_events()',
        'DROP TRIGGER IF EXISTS node_ce_require_repair_capacity ON node.controller_execution_repair_audit_events',
        'CREATE TRIGGER node_ce_require_repair_capacity BEFORE INSERT ON node.controller_execution_repair_audit_events '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_require_repair_capacity()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_repair_claims ON node.controller_execution_repair_claims',
        'CREATE TRIGGER node_ce_preserve_repair_claims BEFORE UPDATE ON node.controller_execution_repair_claims '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_repair_claims()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_repair_releases ON node.controller_execution_repair_releases',
        'CREATE TRIGGER node_ce_preserve_repair_releases BEFORE UPDATE ON node.controller_execution_repair_releases '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_repair_releases()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_turns ON node.controller_execution_turns',
        'CREATE TRIGGER node_ce_preserve_turns BEFORE UPDATE ON node.controller_execution_turns '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_turns()',
        'DROP TRIGGER IF EXISTS node_ce_require_turn_position ON node.controller_execution_turns',
        'CREATE TRIGGER node_ce_require_turn_position BEFORE INSERT ON node.controller_execution_turns '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_require_turn_position()',
        'DROP TRIGGER IF EXISTS node_ce_preserve_workspaces ON node.controller_execution_workspaces',
        'CREATE TRIGGER node_ce_preserve_workspaces BEFORE UPDATE ON node.controller_execution_workspaces '
        'FOR EACH ROW EXECUTE FUNCTION node.controller_execution_preserve_workspaces()',
        'REVOKE ALL ON FUNCTION '
        'node.controller_execution_preserve_coexisting_bots(), '
        'node.controller_execution_preserve_configuration(), '
        'node.controller_execution_preserve_fleet_admission(), '
        'node.controller_execution_preserve_jobs(), '
        'node.controller_execution_preserve_link_hosts(), '
        'node.controller_execution_preserve_link_placements(), '
        'node.controller_execution_preserve_link_replays(), '
        'node.controller_execution_preserve_parallel_bots(), '
        'node.controller_execution_preserve_policy_decisions(), '
        'node.controller_execution_preserve_repair_audit_events(), '
        'node.controller_execution_preserve_repair_claims(), '
        'node.controller_execution_preserve_repair_releases(), '
        'node.controller_execution_preserve_turns(), '
        'node.controller_execution_preserve_workspaces(), '
        'node.controller_execution_require_finished_policy(), '
        'node.controller_execution_require_repair_capacity(), '
        'node.controller_execution_require_turn_position() FROM PUBLIC',
    )


def hostname_state_ddl():
    """Return DDL statements for unified ``node.hostname_state_*`` tables, functions, and triggers."""
    cfg_fk = (
        'FOREIGN KEY (store) REFERENCES node.hostname_state_configuration (store) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    sup_fk = (
        'FOREIGN KEY (namespace) REFERENCES node.hostname_state_supervisor (namespace) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    sc_fk = (
        'FOREIGN KEY (configuration) REFERENCES node.hostname_state_store_configuration (identity) '
        'DEFERRABLE INITIALLY DEFERRED'
    )
    statements = [
        'CREATE TABLE IF NOT EXISTS node.hostname_state_configuration ('
        'singleton BOOLEAN NOT NULL DEFAULT TRUE, '
        'database_identity UUID NOT NULL, '
        'store UUID NOT NULL PRIMARY KEY, '
        'epoch BIGINT NOT NULL, '
        'schema_version SMALLINT NOT NULL DEFAULT 2, '
        'runtime_role TEXT NOT NULL, '
        'CONSTRAINT hs_singleton CHECK (singleton), '
        'CONSTRAINT hs_epoch CHECK (epoch >= 1), '
        'CONSTRAINT hs_version CHECK (schema_version = 2)'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_binding_workspaces ('
        'workspace TEXT NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'generation_hwm BIGINT NOT NULL, '
        'binding TEXT NULL, '
        'state TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, workspace), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_binding_workspaces_store '
        'ON node.hostname_state_binding_workspaces (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_binding_windows ('
        '"window" TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'binding_digest TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, "window"), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_binding_windows_store '
        'ON node.hostname_state_binding_windows (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_generations ('
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'context_digest TEXT NOT NULL, '
        'context TEXT NOT NULL, '
        'policy_digest TEXT NOT NULL, '
        'policy TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, workspace, generation), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_generations_store '
        'ON node.hostname_state_generations (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_node_network_denials ('
        'tenant TEXT NOT NULL, '
        'revision BIGINT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, tenant), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_node_network_denials_store '
        'ON node.hostname_state_node_network_denials (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_pruned_generations ('
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, workspace), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_pruned_generations_store '
        'ON node.hostname_state_pruned_generations (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_superseded_policies ('
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'policy_digest TEXT NOT NULL, '
        'policy TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, workspace, generation, policy_digest), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_superseded_policies_store '
        'ON node.hostname_state_superseded_policies (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_superseded_windows ('
        '"window" TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'binding TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'PRIMARY KEY (store, "window"), '
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_superseded_windows_store '
        'ON node.hostname_state_superseded_windows (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_supervisor ('
        'namespace TEXT NOT NULL PRIMARY KEY, '
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'context TEXT NOT NULL, '
        'digest TEXT NOT NULL, '
        'enrollment_digest TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'store UUID NOT NULL, '
        'enrollment_ack TEXT NULL, '
        'CONSTRAINT hs_generation_namespace UNIQUE (store, workspace, generation), '
        'CONSTRAINT hs_generation_positive CHECK (generation >= 1), '
        "CONSTRAINT hs_supervisor_state CHECK (state IN ('new', 'absent', 'starting', 'ready', 'recovering')), "
        f'{cfg_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_supervisor_store '
        'ON node.hostname_state_supervisor (store)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_store_configuration ('
        'identity TEXT NOT NULL PRIMARY KEY, '
        'kind TEXT NOT NULL, '
        'capacity BIGINT NOT NULL, '
        'ipv4_network TEXT NULL, '
        'ipv6_network TEXT NULL, '
        'allocator_context_digest TEXT NULL, '
        'next_position BIGINT NULL, '
        'namespace TEXT NOT NULL, '
        'CONSTRAINT hs_namespace_kind UNIQUE (namespace, kind), '
        "CONSTRAINT hs_capacity CHECK ((capacity >= 1 AND (kind = 'mapping' OR (capacity <= 65536 AND kind IN "
        "('allocator', 'address-audit')) OR (capacity <= 1000000 AND kind IN ('connections', 'gateway', "
        "'gateway-audit', 'passthrough-dialer'))))), "
        "CONSTRAINT hs_position_kind CHECK (((kind = 'address-audit' AND next_position >= 1 AND next_position "
        "IS NOT NULL) OR (NOT (kind = 'address-audit') AND next_position IS NULL))), "
        "CONSTRAINT hs_kind_fields CHECK (((allocator_context_digest IS NULL AND ipv4_network IS NOT NULL AND "
        "ipv6_network IS NOT NULL AND kind = 'mapping') OR (allocator_context_digest IS NOT NULL AND "
        "ipv4_network IS NOT NULL AND ipv6_network IS NOT NULL AND kind = 'allocator') OR "
        "(allocator_context_digest IS NULL AND ipv4_network IS NULL AND ipv6_network IS NULL AND kind IN "
        "('connections', 'gateway', 'gateway-audit', 'passthrough-dialer', 'address-audit')))), "
        f'{sup_fk}'
        ')',
        'CREATE INDEX IF NOT EXISTS node_hs_store_configuration_ns '
        'ON node.hostname_state_store_configuration (namespace)',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_mapping_workspaces ('
        "kind TEXT NOT NULL DEFAULT 'mapping', "
        'workspace TEXT NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'generation_hwm BIGINT NOT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_mapping_workspaces_kind CHECK (kind = 'mapping'), "
        'PRIMARY KEY (configuration, workspace), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_routes ('
        "kind TEXT NOT NULL DEFAULT 'mapping', "
        'route TEXT NOT NULL, '
        'mapping_digest TEXT NOT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_routes_kind CHECK (kind = 'mapping'), "
        'PRIMARY KEY (configuration, route), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_mappings ('
        "kind TEXT NOT NULL DEFAULT 'mapping', "
        'mapping_digest TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'route TEXT NOT NULL, '
        'synthetic_ipv4 TEXT NULL, '
        'synthetic_ipv6 TEXT NULL, '
        'body TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_mappings_kind CHECK (kind = 'mapping'), "
        'CONSTRAINT hs_mappings_synthetic_ipv4 UNIQUE (configuration, synthetic_ipv4), '
        'CONSTRAINT hs_mappings_synthetic_ipv6 UNIQUE (configuration, synthetic_ipv6), '
        'PRIMARY KEY (configuration, mapping_digest), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_gateway_events ('
        "kind TEXT NOT NULL DEFAULT 'gateway-audit', "
        'attempt_id TEXT NOT NULL, '
        'connection_id TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'reservation TEXT NOT NULL, '
        'reservation_digest TEXT NOT NULL, '
        'binding TEXT NULL, '
        'binding_digest TEXT NULL, '
        'state TEXT NOT NULL, '
        'terminal TEXT NULL, '
        'terminal_digest TEXT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_gateway_events_kind CHECK (kind = 'gateway-audit'), "
        'CONSTRAINT hs_gateway_events_connection_id UNIQUE (configuration, connection_id), '
        'PRIMARY KEY (configuration, attempt_id), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_gateway_attempts ('
        "kind TEXT NOT NULL DEFAULT 'gateway', "
        'attempt_id TEXT NOT NULL, '
        'connection_id TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'body TEXT NULL, '
        'state TEXT NOT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_gateway_attempts_kind CHECK (kind = 'gateway'), "
        'CONSTRAINT hs_gateway_attempts_connection_id UNIQUE (configuration, connection_id), '
        "CONSTRAINT hs_gateway_body CHECK (((body IS NULL AND state = 'reserved') "
        "OR (body IS NOT NULL AND NOT (state = 'reserved')))), "
        'PRIMARY KEY (configuration, attempt_id), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_dial_attempts ('
        "kind TEXT NOT NULL DEFAULT 'passthrough-dialer', "
        'idempotency_key TEXT NOT NULL, '
        'request TEXT NOT NULL, '
        'request_digest TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'receipt TEXT NULL, '
        'close_receipt TEXT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_dial_attempts_kind CHECK (kind = 'passthrough-dialer'), "
        'PRIMARY KEY (configuration, idempotency_key), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_connection_workspaces ('
        "kind TEXT NOT NULL DEFAULT 'connections', "
        'workspace TEXT NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'generation_hwm BIGINT NOT NULL, '
        'state TEXT NOT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_connection_workspaces_kind CHECK (kind = 'connections'), "
        'PRIMARY KEY (configuration, workspace), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_connections ('
        "kind TEXT NOT NULL DEFAULT 'connections', "
        'connection_id TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'body TEXT NOT NULL, '
        'state TEXT NOT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_connections_kind CHECK (kind = 'connections'), "
        'PRIMARY KEY (configuration, connection_id), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_allocations ('
        "kind TEXT NOT NULL DEFAULT 'allocator', "
        'route TEXT NOT NULL, '
        'ordinal BIGINT NOT NULL, '
        'ipv4 TEXT NOT NULL, '
        'ipv6 TEXT NOT NULL, '
        'configuration TEXT NOT NULL, '
        "CONSTRAINT hs_allocations_kind CHECK (kind = 'allocator'), "
        'CONSTRAINT hs_allocations_ordinal UNIQUE (configuration, ordinal), '
        'CONSTRAINT hs_allocations_ipv4 UNIQUE (configuration, ipv4), '
        'CONSTRAINT hs_allocations_ipv6 UNIQUE (configuration, ipv6), '
        'PRIMARY KEY (configuration, route), '
        f'{sc_fk}'
        ')',
        'CREATE TABLE IF NOT EXISTS node.hostname_state_address_attempts ('
        "kind TEXT NOT NULL DEFAULT 'address-audit', "
        'attempt TEXT NOT NULL, '
        'position BIGINT NOT NULL, '
        'tenant TEXT NOT NULL, '
        'subject TEXT NOT NULL, '
        'workspace TEXT NOT NULL, '
        'generation BIGINT NOT NULL, '
        'policy_digest TEXT NOT NULL, '
        'address TEXT NOT NULL, '
        'address_class TEXT NOT NULL, '
        'protocol TEXT NOT NULL, '
        'port BIGINT NOT NULL, '
        'rule TEXT NULL, '
        'decision TEXT NOT NULL, '
        'reason TEXT NOT NULL, '
        'started_at BIGINT NOT NULL, '
        'outcome TEXT NULL, '
        'bytes BIGINT NULL, '
        'configuration TEXT NOT NULL, '
        'CONSTRAINT hs_address_position UNIQUE (configuration, position), '
        'CONSTRAINT hs_address_positive CHECK (position >= 1), '
        "CONSTRAINT hs_address_attempts_kind CHECK (kind = 'address-audit'), "
        'PRIMARY KEY (configuration, attempt), '
        f'{sc_fk}'
        ')',
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_configuration() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF ROW(NEW.singleton, NEW.database_identity, NEW.store, NEW.epoch, NEW.schema_version, NEW.runtime_role) '
        'IS DISTINCT FROM ROW(OLD.singleton, OLD.database_identity, OLD.store, OLD.epoch, OLD.schema_version, OLD.runtime_role) THEN '
        "RAISE EXCEPTION 'Hostname configuration changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_store_configuration() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF ROW(NEW.identity, NEW.namespace, NEW.kind, NEW.capacity, NEW.ipv4_network, NEW.ipv6_network, NEW.allocator_context_digest) '
        'IS DISTINCT FROM ROW(OLD.identity, OLD.namespace, OLD.kind, OLD.capacity, OLD.ipv4_network, OLD.ipv6_network, OLD.allocator_context_digest) '
        'OR NEW.next_position < OLD.next_position THEN '
        "RAISE EXCEPTION 'Hostname store binding or floor changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.hostname_state_require_store_kind() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF NOT EXISTS (SELECT 1 FROM node.hostname_state_store_configuration WHERE identity = NEW.configuration AND kind = NEW.kind) THEN '
        "RAISE EXCEPTION 'Hostname store kind conflicts' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_binding_workspaces_floor() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        "BEGIN IF NEW.generation_hwm < OLD.generation_hwm THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE = '23514'; END IF; RETURN NEW; END; $$",
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_mapping_workspaces_floor() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        "BEGIN IF NEW.generation_hwm < OLD.generation_hwm THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE = '23514'; END IF; RETURN NEW; END; $$",
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_connection_workspaces_floor() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        "BEGIN IF NEW.generation_hwm < OLD.generation_hwm THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE = '23514'; END IF; RETURN NEW; END; $$",
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_pruned_generations_floor() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        "BEGIN IF NEW.generation < OLD.generation THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE = '23514'; END IF; RETURN NEW; END; $$",
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_node_network_denials_floor() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        "BEGIN IF NEW.revision < OLD.revision THEN RAISE EXCEPTION 'Hostname floor decreased' USING ERRCODE = '23514'; END IF; RETURN NEW; END; $$",
        'CREATE OR REPLACE FUNCTION node.hostname_state_preserve_enrollment() RETURNS trigger '
        'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ '
        'BEGIN '
        'IF OLD.enrollment_ack IS NOT NULL AND NEW.enrollment_ack IS DISTINCT FROM OLD.enrollment_ack THEN '
        "RAISE EXCEPTION 'Hostname enrollment acknowledgement changed' USING ERRCODE = '23514'; "
        'END IF; RETURN NEW; END; $$',
        'DROP TRIGGER IF EXISTS node_hs_preserve_configuration ON node.hostname_state_configuration',
        'CREATE TRIGGER node_hs_preserve_configuration BEFORE UPDATE ON node.hostname_state_configuration '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_configuration()',
        'DROP TRIGGER IF EXISTS node_hs_preserve_store_configuration ON node.hostname_state_store_configuration',
        'CREATE TRIGGER node_hs_preserve_store_configuration BEFORE UPDATE ON node.hostname_state_store_configuration '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_store_configuration()',
        'DROP TRIGGER IF EXISTS node_hs_preserve_floor ON node.hostname_state_binding_workspaces',
        'CREATE TRIGGER node_hs_preserve_floor BEFORE UPDATE ON node.hostname_state_binding_workspaces '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_binding_workspaces_floor()',
        'DROP TRIGGER IF EXISTS node_hs_preserve_floor ON node.hostname_state_mapping_workspaces',
        'CREATE TRIGGER node_hs_preserve_floor BEFORE UPDATE ON node.hostname_state_mapping_workspaces '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_mapping_workspaces_floor()',
        'DROP TRIGGER IF EXISTS node_hs_preserve_floor ON node.hostname_state_connection_workspaces',
        'CREATE TRIGGER node_hs_preserve_floor BEFORE UPDATE ON node.hostname_state_connection_workspaces '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_connection_workspaces_floor()',
        'DROP TRIGGER IF EXISTS node_hs_preserve_floor ON node.hostname_state_pruned_generations',
        'CREATE TRIGGER node_hs_preserve_floor BEFORE UPDATE ON node.hostname_state_pruned_generations '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_pruned_generations_floor()',
        'DROP TRIGGER IF EXISTS node_hs_preserve_floor ON node.hostname_state_node_network_denials',
        'CREATE TRIGGER node_hs_preserve_floor BEFORE UPDATE ON node.hostname_state_node_network_denials '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_node_network_denials_floor()',
        'DROP TRIGGER IF EXISTS node_hs_preserve_enrollment ON node.hostname_state_supervisor',
        'CREATE TRIGGER node_hs_preserve_enrollment BEFORE UPDATE ON node.hostname_state_supervisor '
        'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_preserve_enrollment()',
    ]
    for tbl in (
        'address_attempts',
        'allocations',
        'connection_workspaces',
        'connections',
        'dial_attempts',
        'gateway_attempts',
        'gateway_events',
        'mapping_workspaces',
        'mappings',
        'routes',
    ):
        statements.extend((
            f'DROP TRIGGER IF EXISTS node_hs_require_store_kind ON node.hostname_state_{tbl}',
            f'CREATE TRIGGER node_hs_require_store_kind BEFORE INSERT OR UPDATE ON node.hostname_state_{tbl} '
            'FOR EACH ROW EXECUTE FUNCTION node.hostname_state_require_store_kind()',
        ))
    statements.append(
        'REVOKE ALL ON FUNCTION '
        'node.hostname_state_preserve_binding_workspaces_floor(), '
        'node.hostname_state_preserve_configuration(), '
        'node.hostname_state_preserve_connection_workspaces_floor(), '
        'node.hostname_state_preserve_enrollment(), '
        'node.hostname_state_preserve_mapping_workspaces_floor(), '
        'node.hostname_state_preserve_node_network_denials_floor(), '
        'node.hostname_state_preserve_pruned_generations_floor(), '
        'node.hostname_state_preserve_store_configuration(), '
        'node.hostname_state_require_store_kind() FROM PUBLIC'
    )
    return tuple(statements)
