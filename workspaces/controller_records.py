"""Closed controller-owned records; no tenant or effect authority is granted.

Trusted host callers bind the service owner and separately authorize each exact
workspace owner. Runtime callers provide values and closed operations, never SQL.
These are application guards, not operating-system isolation.
"""
from dataclasses import dataclass
from enum import Enum, unique
from typing import ContextManager, Protocol


@unique
class AdmissionOperation(Enum):
    DIAGNOSTIC_IGNORE_INSERT = (
        'UPDATE controller_execution.turns SET diagnostic=%(p2)s WHERE store=%(store)s AND id=%(p0)s AND '
        'owner=%(p1)s AND diagnostic IS NULL')
    DIAGNOSTIC_REPLACE_INSERT = (
        'UPDATE controller_execution.turns SET diagnostic=%(p2)s WHERE store=%(store)s AND id=%(p0)s AND '
        'owner=%(p1)s')
    MEMBER_CANCELLATION_READ_SELECT = (
        'WITH member_cancellations AS (SELECT id AS turn,owner,member_cancellation_prior AS prior FROM '
        'controller_execution.turns WHERE store=%(store)s AND member_cancellation_prior IS NOT NULL) SELECT '
        'prior FROM member_cancellations WHERE turn=%(p0)s AND owner=%(p1)s')
    MEMBER_CANCELLATION_REMOVE_DELETE = (
        'UPDATE controller_execution.turns SET member_cancellation_prior=NULL WHERE store=%(store)s AND '
        'id=%(p0)s')
    ADMINISTRATOR_CANCELLATION_READ_SELECT = (
        'WITH administrator_cancellations AS (SELECT id AS turn,owner,administrator_cancellation_prior AS '
        'prior FROM controller_execution.turns WHERE store=%(store)s AND administrator_cancellation_prior IS '
        'NOT NULL) SELECT prior FROM administrator_cancellations WHERE turn=%(p0)s AND owner=%(p1)s')
    ADMINISTRATOR_CANCELLATION_REMOVE_DELETE = (
        'UPDATE controller_execution.turns SET administrator_cancellation_prior=NULL WHERE store=%(store)s '
        'AND id=%(p0)s')
    CONVERSATION_TURNS_SELECT = (
        'WITH turn_conversations AS (SELECT id AS turn,owner,conversation FROM controller_execution.turns '
        'WHERE store=%(store)s),turns AS (SELECT id,owner,context,state,position AS rowid FROM '
        'controller_execution.turns WHERE store=%(store)s) SELECT turns.id AS id,turns.state AS state FROM '
        'turn_conversations JOIN turns ON turns.id=turn_conversations.turn AND '
        'turns.owner=turn_conversations.owner WHERE turn_conversations.owner=%(p0)s AND '
        'turn_conversations.conversation=%(p1)s ORDER BY turns.rowid')
    RECORD_FAILURE_SELECT = (
        'WITH turn_diagnostics AS (SELECT id AS turn,owner,diagnostic FROM controller_execution.turns WHERE '
        'store=%(store)s AND diagnostic IS NOT NULL) SELECT diagnostic FROM turn_diagnostics WHERE '
        'turn=%(p0)s AND owner=%(p1)s')
    RECORD_FAILURE_SELECT_2 = (
        'WITH turns AS (SELECT id,owner,context,state,position AS rowid FROM controller_execution.turns '
        'WHERE store=%(store)s) SELECT 1 FROM turns WHERE id=%(p0)s AND owner=%(p1)s')
    STORED_END_SELECT = (
        'WITH turn_diagnostics AS (SELECT id AS turn,owner,diagnostic FROM controller_execution.turns WHERE '
        'store=%(store)s AND diagnostic IS NOT NULL),turns AS (SELECT id,owner,context,state,position AS '
        'rowid FROM controller_execution.turns WHERE store=%(store)s) SELECT diagnostic FROM '
        'turn_diagnostics JOIN turns ON turns.id=turn_diagnostics.turn AND '
        'turns.owner=turn_diagnostics.owner WHERE turn_diagnostics.turn=%(p0)s AND '
        'turn_diagnostics.owner=%(p1)s')
    FAILURES_SELECT = (
        'WITH turn_diagnostics AS (SELECT id AS turn,owner,diagnostic FROM controller_execution.turns WHERE '
        'store=%(store)s AND diagnostic IS NOT NULL),turns AS (SELECT id,owner,context,state,position AS '
        'rowid FROM controller_execution.turns WHERE store=%(store)s) SELECT turn_diagnostics.turn AS turn,'
        'diagnostic FROM turn_diagnostics JOIN turns ON turns.id=turn_diagnostics.turn AND '
        'turns.owner=turn_diagnostics.owner WHERE turn_diagnostics.owner=%(p0)s AND turn_diagnostics.turn IN '
        '(__wanted__)')
    TENANT_FAILURES_SELECT = (
        'WITH turn_diagnostics AS (SELECT id AS turn,owner,diagnostic FROM controller_execution.turns WHERE '
        'store=%(store)s AND diagnostic IS NOT NULL),turns AS (SELECT id,owner,context,state,position AS '
        'rowid FROM controller_execution.turns WHERE store=%(store)s) SELECT turn_diagnostics.turn AS turn, '
        'turn_diagnostics.owner AS owner, diagnostic FROM turn_diagnostics JOIN turns ON '
        'turns.id=turn_diagnostics.turn AND turns.owner=turn_diagnostics.owner WHERE turn_diagnostics.turn '
        'IN (__wanted__)')
    STATES_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,resume,position AS rowid FROM controller_execution.turns '
        'WHERE store=%(store)s) SELECT id,state,resume FROM turns WHERE owner=%(p0)s AND id '
        'IN (__wanted__)')
    WORKSPACE_SELECT = (
        'WITH workspaces AS (SELECT workspace,owner,generation,slot,kind,turn FROM '
        'controller_execution.workspaces WHERE store=%(store)s) SELECT * FROM workspaces WHERE '
        'workspace=%(p0)s')
    # ADR 0316 amendment of 2026-12-28: a queued turn that waits for its model provider has the time of its next attempt
    # in its resume record. Until then no reader of the queue sees it as work, so its computer and its host can rest.
    ACTIVE_OWNERS_SELECT = (
        'SELECT owner FROM controller_execution.workspaces WHERE store=%(store)s AND slot IS NOT NULL UNION '
        'SELECT owner FROM controller_execution.parallel_bots WHERE store=%(store)s UNION '
        "SELECT owner FROM controller_execution.turns WHERE store=%(store)s AND state='queued' AND "
        "COALESCE((resume::jsonb->>'until')::float8,0)<=%(p0)s")
    # ADR 0300 step 4: the extra bot slots beside a workspace's bot slot.
    PARALLEL_SELECT = (
        'WITH parallel_bots AS (SELECT workspace,owner,generation,slot,context,turn FROM '
        'controller_execution.parallel_bots WHERE store=%(store)s) SELECT * FROM parallel_bots WHERE '
        'workspace=%(p0)s ORDER BY slot')
    PARALLEL_INSERT = (
        'INSERT INTO controller_execution.parallel_bots (store,workspace,owner,generation,slot,context,turn) '
        'VALUES (%(store)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s, %(p4)s, %(p5)s)')
    PARALLEL_DELETE = (
        'DELETE FROM controller_execution.parallel_bots WHERE workspace=%(p0)s AND slot=%(p1)s AND '
        'store=%(store)s')
    PARALLEL_GENERATION_DELETE = (
        'DELETE FROM controller_execution.parallel_bots WHERE workspace=%(p0)s AND store=%(store)s')
    # ADR 0300 step 4: the oldest queued turn whose conversation has no admitted or canceling turn.
    # ADR 0316 section 3: a job's turn waits while 3 jobs of its agent run, as in Hermes.
    ACQUIRE_FREE_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,conversation,job,resume,position AS rowid FROM '
        'controller_execution.turns WHERE store=%(store)s), jobs AS (SELECT id,agent,state,created,limits FROM '
        'controller_execution.jobs WHERE store=%(store)s AND owner=%(p0)s) SELECT id,owner,context,state,job FROM '
        "turns WHERE owner=%(p0)s AND state='queued' AND COALESCE((resume::jsonb->>'until')::float8,0)<=%(p1)s AND "
        "conversation NOT IN (SELECT conversation FROM turns WHERE "
        "owner=%(p0)s AND state IN ('admitted','canceling') AND conversation IS NOT NULL) AND (job IS NULL OR "
        "((SELECT count(*) FROM jobs running WHERE running.state='running' AND running.agent=(SELECT agent FROM jobs "
        "own WHERE own.id=turns.job)) < 3 AND (SELECT own.created + (own.limits::jsonb->>'run_seconds')::float8 "
        "FROM jobs own WHERE own.id=turns.job) + COALESCE((resume::jsonb->>'paused')::float8,0) > %(p1)s)) ORDER BY "
        "(context::jsonb ? 'background'), rowid LIMIT 1")
    CHANNEL_SELECT = (
        'WITH coexisting_bots AS (SELECT workspace,owner,generation,slot,context,turn FROM '
        'controller_execution.coexisting_bots WHERE store=%(store)s) SELECT * FROM coexisting_bots WHERE '
        'workspace=%(p0)s')
    ENQUEUE_INSERT = (
        'INSERT INTO controller_execution.turns (store,id,owner,context,state,position,conversation,job) VALUES '
        "(%s,%s,%s,%s,'queued',%s,%s,%s)")
    ENQUEUE_INSERT_2 = 'SELECT owner,conversation FROM controller_execution.turns WHERE store=%s AND id=%s'
    ENQUEUE_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,position AS rowid FROM controller_execution.turns '
        'WHERE store=%(store)s) SELECT id,owner,context,state FROM turns WHERE id=%(p0)s')
    # A job's turn does not fill the member's queue of 8 turns (ADR 0316 section 3).
    ENQUEUE_SELECT_2 = (
        'WITH turns AS (SELECT id,owner,context,state,job,position AS rowid FROM controller_execution.turns '
        "WHERE store=%(store)s) SELECT count(*) FROM turns WHERE owner=%(p0)s AND state='queued' AND job IS NULL")
    ACQUIRE_INSERT = (
        'INSERT INTO controller_execution.workspaces (store,workspace,owner,generation,slot,kind,turn) VALUES '
        '(%(store)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s, %(p4)s, %(p5)s) ON CONFLICT(store,workspace) DO UPDATE SET '
        'generation=excluded.generation, slot=excluded.slot, kind=excluded.kind, turn=excluded.turn')
    ACQUIRE_UPDATE = (
        "UPDATE controller_execution.turns SET state='admitted' WHERE id=%(p0)s AND state='queued' AND "
        'store=%(store)s')
    ACQUIRE_INSERT_2 = (
        'INSERT INTO controller_execution.coexisting_bots (store,workspace,owner,generation,slot,context,turn) '
        'VALUES (%(store)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s, %(p4)s, %(p5)s)')
    RESERVE_REPAIR_INSERT = (
        'INSERT INTO controller_execution.repair_claims (store,workspace,command,owner,generation,context) '
        'VALUES (%(store)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s, %(p4)s)')
    RESERVE_REPAIR_SELECT = (
        'WITH repair_claims AS (SELECT workspace,command,owner,generation,context FROM '
        'controller_execution.repair_claims WHERE store=%(store)s) SELECT * FROM repair_claims WHERE '
        'workspace=%(p0)s AND command=%(p1)s')
    ADVANCE_REPAIR_AFTER_FENCE_UPDATE = (
        'UPDATE controller_execution.workspaces SET generation=%(p0)s WHERE workspace=%(p1)s AND slot=%(p2)s '
        'AND store=%(store)s')
    ADVANCE_REPAIR_AFTER_FENCE_UPDATE_2 = (
        'UPDATE controller_execution.repair_claims SET generation=%(p0)s WHERE workspace=%(p1)s AND '
        'command=%(p2)s AND store=%(store)s')
    REJECT_QUEUED_UPDATE = (
        "UPDATE controller_execution.turns SET state='canceled' WHERE id=%(p0)s AND store=%(store)s")
    REJECT_QUEUED_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,position AS rowid FROM controller_execution.turns '
        'WHERE store=%(store)s) SELECT id,owner,context,state FROM turns WHERE id=%(p0)s AND owner=%(p1)s')
    CANCEL_IN_TRANSACTION_UPDATE = (
        'UPDATE controller_execution.turns SET state=%(p0)s WHERE id=%(p1)s AND store=%(store)s')
    CANCEL_IN_TRANSACTION_INSERT = (
        'UPDATE controller_execution.turns SET administrator_cancellation_prior=%(p2)s WHERE store=%(store)s '
        'AND id=%(p0)s AND owner=%(p1)s AND administrator_cancellation_prior IS NULL')
    CANCEL_IN_TRANSACTION_INSERT_2 = (
        'UPDATE controller_execution.turns SET member_cancellation_prior=%(p2)s WHERE store=%(store)s AND '
        'id=%(p0)s AND owner=%(p1)s AND member_cancellation_prior IS NULL')
    CANCEL_IN_TRANSACTION_SELECT = (
        'WITH turn_diagnostics AS (SELECT id AS turn,owner,diagnostic FROM controller_execution.turns WHERE '
        'store=%(store)s AND diagnostic IS NOT NULL) SELECT 1 FROM turn_diagnostics WHERE turn=%(p0)s AND '
        'owner=%(p1)s')
    DISPATCH_ACTIVATION_CHECK_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,position AS rowid FROM controller_execution.turns '
        'WHERE store=%(store)s) SELECT owner,context,state FROM turns WHERE id=%(p0)s')
    PREPARE_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,position AS rowid FROM controller_execution.turns '
        'WHERE store=%(store)s) SELECT state FROM turns WHERE id=%(p0)s')
    RETIRE_UPDATE = (
        'UPDATE controller_execution.workspaces SET slot=NULL, kind=NULL, turn=NULL WHERE workspace=%(p0)s AND '
        'slot=%(p1)s AND store=%(store)s')
    RETIRE_DELETE = (
        'DELETE FROM controller_execution.coexisting_bots WHERE workspace=%(p0)s AND slot=%(p1)s AND '
        'store=%(store)s')
    RETIRE_UPDATE_2 = (
        "UPDATE controller_execution.turns SET state=%(p0)s WHERE id=%(p1)s AND state='admitted' AND "
        'store=%(store)s')
    RETIRE_SELECT = (
        'WITH coexisting_bots AS (SELECT workspace,owner,generation,slot,context,turn FROM '
        'controller_execution.coexisting_bots WHERE store=%(store)s) SELECT * FROM coexisting_bots WHERE '
        'workspace=%(p0)s AND slot=%(p1)s')
    # ADR 0316: the resume record of a turn, and its return to the queue for its next attempt.
    TURN_RESUME_SELECT = (
        'WITH turns AS (SELECT id,owner,state,resume,diagnostic,job,context FROM controller_execution.turns WHERE '
        'store=%(store)s) SELECT owner, state, resume, diagnostic, job, '
        "context::jsonb ? 'background' AS background FROM turns WHERE id=%(p0)s")
    # The turns that wait: each routine's, and each job's that waits for its member's answer.
    WAITS_SELECT = (
        "SELECT count(*) FILTER (WHERE job IS NULL) AS routines,count(*) FILTER (WHERE job IS NOT NULL AND "
        "resume::jsonb->>'reason'='member-answer') AS questions FROM controller_execution.turns WHERE store=%(store)s "
        "AND owner=%(p0)s AND state='queued' AND (resume::jsonb->>'until') IS NOT NULL")
    WAIT_END_UPDATE = (
        "UPDATE controller_execution.turns SET resume=%(p0)s WHERE id=%(p1)s AND state='queued' AND store=%(store)s")
    RESUME_UPDATE = (
        "UPDATE controller_execution.turns SET state='queued', resume=%(p0)s WHERE id=%(p1)s AND "
        "state='admitted' AND store=%(store)s")
    # ADR 0316 phase 2: the job record. A job holds no content; the owner binding scopes each read and write.
    JOB_SELECT = (
        'SELECT id,owner,agent,origin_conversation,conversation,kind,state,attempts,limits,trigger_key,created,'
        'started,ended,outcome FROM controller_execution.jobs WHERE store=%(store)s AND id=%(p0)s')
    JOB_INSERT = (
        'INSERT INTO controller_execution.jobs (store,id,owner,agent,origin_conversation,kind,state,limits,'
        "trigger_key,created) VALUES (%(store)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,'queued',%(p5)s,%(p6)s,"
        '%(p7)s) ON CONFLICT (store,id) DO NOTHING')
    JOB_STATE_UPDATE = (
        'UPDATE controller_execution.jobs SET state=%(p0)s,started=COALESCE(started,%(p1)s),ended=%(p2)s,'
        'outcome=%(p3)s WHERE '
        'store=%(store)s AND id=%(p4)s AND owner=%(p5)s AND state=%(p6)s')
    JOB_ATTEMPT_UPDATE = (
        'UPDATE controller_execution.jobs SET attempts=attempts+1 WHERE store=%(store)s AND id=%(p0)s AND '
        "owner=%(p1)s AND state IN ('queued','running','resume_pending') RETURNING attempts")
    JOB_CONVERSATION_UPDATE = (
        'UPDATE controller_execution.jobs SET conversation=%(p0)s WHERE store=%(store)s AND id=%(p1)s AND '
        "owner=%(p2)s AND conversation IS NULL AND state IN ('queued','running','resume_pending')")
    AGENT_JOBS_SELECT = (
        'SELECT id,owner,agent,origin_conversation,conversation,kind,state,attempts,limits,trigger_key,created,'
        "started,ended,outcome,(SELECT max((turns.resume::jsonb->>'until')::float8) FROM controller_execution.turns "
        "turns WHERE turns.store=jobs.store AND turns.job=jobs.id AND turns.state='queued') AS waits_until,(SELECT "
        "max(turns.resume::jsonb->>'reason') FROM controller_execution.turns turns WHERE turns.store=jobs.store AND "
        "turns.job=jobs.id AND turns.state='queued' AND (turns.resume::jsonb->>'until') IS NOT NULL) AS waits_for FROM "
        'controller_execution.jobs jobs WHERE store=%(store)s AND owner=%(p0)s AND '
        'agent=%(p1)s ORDER BY created DESC,id LIMIT %(p2)s')
    # ADR 0316 section 3: each unended job of an owner, with the latest turn that serves it, if any.
    JOB_TURNS_SELECT = (
        'SELECT jobs.id,jobs.state,jobs.limits,jobs.created,turns.id AS turn,turns.state AS turn_state,'
        'turns.diagnostic,turns.resume FROM controller_execution.jobs jobs LEFT JOIN controller_execution.turns turns ON '
        'turns.store=jobs.store AND turns.job=jobs.id WHERE jobs.store=%(store)s AND jobs.owner=%(p0)s AND '
        "jobs.state IN ('queued','running','resume_pending') ORDER BY jobs.created,jobs.id,turns.position DESC")
    JOB_LIVE_TURNS_SELECT = (
        "SELECT id FROM controller_execution.turns WHERE store=%(store)s AND job=%(p0)s AND owner=%(p1)s AND state IN "
        "('queued','admitted')")
    ACTIVE_JOBS_SELECT = (
        'SELECT count(*) FROM controller_execution.jobs WHERE store=%(store)s AND owner=%(p0)s AND '
        "agent=%(p1)s AND state IN ('running','resume_pending')")
    ENDED_JOBS_DELETE = (
        'DELETE FROM controller_execution.jobs WHERE store=%(store)s AND id IN (SELECT id FROM '
        'controller_execution.jobs WHERE store=%(store)s AND ended<%(p0)s ORDER BY ended LIMIT %(p1)s)')
    # ADR 0316: the turn whose later attempt holds this run's slot, in any workspace of the store.
    SLOT_TURN_SELECT = (
        'SELECT turn FROM controller_execution.workspaces WHERE store=%(store)s AND slot=%(p0)s AND turn IS NOT '
        'NULL UNION ALL SELECT turn FROM controller_execution.coexisting_bots WHERE store=%(store)s AND '
        'slot=%(p0)s AND turn IS NOT NULL UNION ALL SELECT turn FROM controller_execution.parallel_bots WHERE '
        'store=%(store)s AND slot=%(p0)s AND turn IS NOT NULL')
    RETIRE_TURN_UPDATE = (
        "UPDATE controller_execution.turns SET state='retired' WHERE id=%(p0)s AND store=%(store)s")
    RETIRE_TURN_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,position AS rowid FROM controller_execution.turns '
        'WHERE store=%(store)s) SELECT owner, state FROM turns WHERE id=%(p0)s')
    RETIRE_GENERATION_DELETE = (
        'DELETE FROM controller_execution.coexisting_bots WHERE workspace=%(p0)s AND store=%(store)s')
    RETIRE_GENERATION_UPDATE = (
        'UPDATE controller_execution.workspaces SET slot=NULL, kind=NULL, turn=NULL WHERE workspace=%(p0)s AND '
        'store=%(store)s')
    RELEASE_REPAIR_INSERT = (
        'INSERT INTO controller_execution.repair_releases (store,workspace,command,owner,result) VALUES '
        '(%(store)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s)')
    RELEASE_REPAIR_DELETE = (
        'DELETE FROM controller_execution.repair_claims WHERE workspace=%(p0)s AND command=%(p1)s AND '
        'store=%(store)s')
    RELEASE_REPAIR_SELECT = (
        'WITH repair_releases AS (SELECT workspace,command,owner,result FROM '
        'controller_execution.repair_releases WHERE store=%(store)s) SELECT owner, result FROM '
        'repair_releases WHERE workspace=%(p0)s AND command=%(p1)s')
    COMPLETE_STOPPED_MAINTENANCE_UPDATE = (
        'UPDATE controller_execution.workspaces SET generation=%(p0)s,slot=NULL,kind=NULL,turn=NULL WHERE '
        'workspace=%(p1)s AND slot=%(p2)s AND store=%(store)s')
    COMPLETE_STOPPED_MAINTENANCE_SELECT = (
        'WITH repair_claims AS (SELECT workspace,command,owner,generation,context FROM '
        'controller_execution.repair_claims WHERE store=%(store)s) SELECT context FROM repair_claims WHERE '
        'workspace=%(p0)s AND command=%(p1)s')
    FLEET_STATE_SELECT = (
        'WITH fleet_admission AS (SELECT 1 AS singleton,identity::text AS identity,incarnation::text AS '
        'incarnation,drain::text AS drain FROM controller_execution.fleet_admission WHERE store=%(store)s) '
        'SELECT singleton,identity,incarnation,drain FROM fleet_admission')
    FIRST_QUEUED_TURN_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,resume,position AS rowid FROM controller_execution.turns '
        "WHERE store=%(store)s) SELECT id,context FROM turns WHERE owner=%(p0)s AND state='queued' AND "
        "COALESCE((resume::jsonb->>'until')::float8,0)<=%(p1)s ORDER BY "
        "(context::jsonb ? 'background'), rowid LIMIT 1")
    HAS_QUEUED_TURN_SELECT = (
        'WITH turns AS (SELECT id,owner,context,state,resume,position AS rowid FROM controller_execution.turns '
        "WHERE store=%(store)s) SELECT 1 FROM turns WHERE owner=%(p0)s AND state='queued' AND "
        "COALESCE((resume::jsonb->>'until')::float8,0)<=%(p1)s LIMIT 1")
    # Root connector admission RPC: exact slot returns owner/generation/slot/kind.
    # This read never authorizes a provider effect by itself.
    # A bot run beside the member's open desktop (ADR 0047) is a dispatch too; its connector reads were refused.
    CONNECTOR_DISPATCH_SELECT = (
        'SELECT owner,generation,slot,kind FROM controller_execution.workspaces WHERE store=%(store)s AND '
        "slot=%(p0)s UNION ALL SELECT owner,generation,slot,'bot' AS kind FROM "
        'controller_execution.coexisting_bots WHERE store=%(store)s AND slot=%(p0)s UNION ALL SELECT '
        "owner,generation,slot,'bot' AS kind FROM controller_execution.parallel_bots WHERE store=%(store)s "
        'AND slot=%(p0)s LIMIT 1')


@dataclass(frozen=True)
class ControllerBinding:
    service: str
    database_identity: str
    store: str
    epoch: int
    runtime_role: str
    schema_fingerprint: str
    fleet_identity: str
    policy_capacity: int


class ControllerAdmissionRecords(Protocol):
    """Only the checked root controller factory constructs this capability.

    Mutation locks the enrolled fleet row before reading or changing admission: FOR SHARE, or FOR UPDATE
    for an ``exclusive`` write that changes the row (the enqueue, and each statement that an extension marks
    exclusive).
    Ordered turn insertion and its retained position floor commit together.
    A failed or lost commit never authorizes another dispatch or repair effect.
    Owner-scoped calls compare the complete stored tenant/subject/workspace
    binding. The global inventory of all hosts uses the trusted controller service owner.
    """
    binding: ControllerBinding
    def transaction(self, *, readonly: bool = False, exclusive: bool = False) -> ContextManager: ...
    def operation(self, operation: AdmissionOperation, values: tuple): ...
    def notify(self, key: str) -> None: ...
    def announce(self, keys: list[str]) -> None: ...
    def close(self) -> None: ...


class ControllerPolicyRecords(Protocol):
    """Existing PolicyRecords shape under the controller credential only.

    Its write unit locks configuration separately from the admission fleet row.
    Policy reservation commits before an effect, and exact replay is unchanged.
    """
    def transaction(self) -> ContextManager: ...
    def policy_capacity(self) -> int: ...
    def policy_count(self) -> int: ...
    def policy_row(self, request: str): ...
    def policy_insert(self, values: tuple) -> None: ...
    # The three updates store the given values unchanged and return the number of rows they
    # changed; PolicyDecisionStore answers from the row it read and these values, and refuses another count.
    def policy_decide(self, values: tuple) -> int: ...
    def policy_outcome(self, values: tuple) -> int: ...
    def policy_finish(self, values: tuple) -> int: ...
    def policy_purge(self, cutoff: float) -> int: ...
    def close(self) -> None: ...
