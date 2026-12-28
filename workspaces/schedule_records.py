"""Closed schedule record operations for the current content schema."""
from enum import Enum, unique
from .errors import ProviderDenied


class ScheduleConflict(ProviderDenied):
    """A schedule record conflicts with a current unique or parent record."""


@unique
class ScheduleOperation(Enum):
    PENDING_ONE = "SELECT * FROM schedules WHERE id=%s AND state='pending' AND paused_at IS NULL"
    PROPOSE_INSERT = (
        'INSERT INTO schedules (id, tenant, subject, workspace, conversation, session_digest,\n              '
        '  permission_revision, proposer_run, prompt, due, every, until, state, created, bot, timezone, '
        'calendar, preload_tools,\n                name)\n                VALUES '
        "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending',%s,%s,%s,%s,%s,%s)")
    PROPOSE_SELECT = (
        'SELECT\n                SUM(CASE WHEN conversation=%s THEN 1 ELSE 0 END), COUNT(*) FROM schedules\n '
        "               WHERE tenant=%s AND subject=%s AND state='pending' ")
    PROPOSE_SELECT_2 = 'SELECT * FROM schedules WHERE id=%s'
    LIST_SELECT = (
        'SELECT * FROM schedules WHERE tenant=%s AND subject=%s AND conversation=%s\n            AND '
        "state='pending' ORDER BY due")
    RECALL_SELECT = (
        'SELECT * FROM schedules WHERE tenant=%s AND subject=%s AND conversation=%s\n            AND '
        "state!='pending' AND ended_at>%s ORDER BY ended_at DESC")
    PENDING_SELECT = "SELECT * FROM schedules WHERE state='pending'"
    REPAIR_SELECT = (
        "SELECT * FROM schedules s WHERE s.state='pending' AND NOT EXISTS (SELECT 1 FROM "
        'active_conversations a WHERE a.tenant=s.tenant AND a.subject=s.subject AND '
        'a.conversation=s.conversation AND (s.bot IS NULL OR a.bot=s.bot))')
    NEXT_DUE_SELECT = (
        'SELECT subject, bot, MIN(due) AS due FROM schedules\n            WHERE tenant=%s AND '
        "state='pending' AND paused_at IS NULL AND due BETWEEN %s AND %s\n            GROUP BY subject, bot")
    REBIND_UPDATE = (
        'UPDATE schedules SET conversation=%s, authority_digest=NULL\n                WHERE id=%s AND '
        "tenant=%s AND subject=%s AND workspace=%s AND conversation=%s AND state='pending' ")
    CANCEL_UPDATE = (
        "UPDATE schedules SET state='canceled', reason=%s, ended_at=%s WHERE id=%s AND tenant=%s\n           "
        "     AND subject=%s AND conversation=%s AND state='pending' ")
    CANCEL_SELECT = (
        'SELECT fired_message FROM schedules WHERE id=%s AND tenant=%s AND subject=%s\n                    '
        "AND conversation=%s AND state='pending' ")
    STANDING_SELECT = (
        "SELECT * FROM schedules WHERE session_digest<>'' AND\n            (state='pending' OR "
        "(state='fired' AND fired_at > %s)) ORDER BY created")
    AGENT_MESSAGE_STANDING_SELECT = (
        "SELECT * FROM agent_messages WHERE state IN ('pending','running','answered','replying')")
    AGENT_MESSAGE_ROW_SELECT = 'SELECT * FROM agent_messages WHERE id=%s'
    # ADR 0316 section 3: background jobs. A job's row stands until it ends; the host copies its state here.
    AGENT_JOB_STANDING_SELECT = (
        "SELECT * FROM agent_jobs WHERE state IN ('pending','queued','running','resume_pending') ORDER BY created")
    AGENT_JOB_ROW_SELECT = 'SELECT * FROM agent_jobs WHERE id=%s'
    AGENT_JOB_TURN_SELECT = 'SELECT * FROM agent_jobs WHERE job_turn=%s'
    # An event's job (section 5) runs in the member's own conversation, which is not a job's hidden one.
    AGENT_JOB_CONVERSATION_SELECT = (
        'SELECT tenant,subject FROM agent_jobs WHERE job_conversation=%s AND subscription IS NULL')
    AGENT_JOB_BIND_UPDATE = (
        "UPDATE agent_jobs SET authority_digest=%s WHERE id=%s AND (state IN ('pending','queued','running',"
        "'resume_pending') OR report='pending')")
    # A copy of a state that does not end the job keeps a stop request in its outcome.
    AGENT_JOB_PROGRESS_UPDATE = (
        "UPDATE agent_jobs SET state=%s WHERE id=%s AND state IN ('pending','queued','running','resume_pending')")
    # ADR 0316 section 4: the end of a job makes its report pending. A goal's run reports only when its goal needs
    # the member (section 8). An event's job answers in the conversation itself, so it has no report (section 5).
    AGENT_JOB_STATE_UPDATE = (
        "UPDATE agent_jobs SET state=%s,ended=%s,outcome=%s,report=CASE WHEN goal IS NULL AND subscription IS NULL "
        "THEN 'pending' END WHERE id=%s AND state IN ('pending','queued','running','resume_pending')")
    # The reports to send; a job keeps its authority until its report goes, within its standing time.
    AGENT_JOB_REPORT_STANDING_SELECT = "SELECT * FROM agent_jobs WHERE report='pending' ORDER BY ended, id"
    AGENT_JOB_REPORTS_SELECT = (
        "SELECT * FROM agent_jobs WHERE tenant=%s AND subject=%s AND conversation=%s AND report='pending' "
        'ORDER BY ended, id')
    AGENT_JOB_REPORT_TURN_UPDATE = (
        "UPDATE agent_jobs SET report_turn=%s WHERE id=%s AND report='pending' AND report_turn IS NULL")
    AGENT_JOB_REPORT_END_UPDATE = "UPDATE agent_jobs SET report=%s WHERE id=%s AND report='pending'"
    AGENT_JOB_REPORTED_UPDATE = "UPDATE agent_jobs SET report='delivered' WHERE report_turn=%s AND report='pending'"
    AGENT_JOB_WOKEN_UPDATE = (
        "UPDATE agent_jobs SET job_conversation=%s,job_turn=%s WHERE id=%s AND state='pending' AND job_turn IS NULL "
        'AND outcome IS NULL')
    AGENT_JOB_ERASE_DELETE = 'DELETE FROM agent_jobs WHERE tenant=%s AND subject=%s'
    # ADR 0316 retention: the ended jobs past their 7 days or of a deleted agent, and the ended jobs of one agent.
    AGENT_JOB_ENDED_SELECT = (
        'SELECT * FROM agent_jobs j WHERE ended IS NOT NULL AND (ended<%s OR EXISTS (SELECT 1 FROM bots b WHERE '
        'b.id=j.agent AND b.tenant=j.tenant AND b.deleted IS NOT NULL)) ORDER BY ended LIMIT %s')
    AGENT_JOB_AGENT_ENDED_SELECT = (
        'SELECT * FROM agent_jobs WHERE tenant=%s AND subject=%s AND agent=%s AND ended IS NOT NULL')
    # The jobs that one agent started for one owner: the unended ones first, then the newest.
    AGENT_JOBS_OF_SELECT = (
        'SELECT * FROM agent_jobs WHERE tenant=%s AND subject=%s AND agent=%s '
        'ORDER BY ended IS NOT NULL, created DESC, id LIMIT %s')
    # ADR 0316 section 8: the goals. An active goal has its own standing authority.
    AGENT_GOAL_STANDING_SELECT = "SELECT * FROM agent_goals WHERE state='active' ORDER BY created, id"
    # The goals that a job pass looks at: an active one, and one whose last run is not counted yet.
    AGENT_GOAL_OPEN_SELECT = "SELECT * FROM agent_goals WHERE state='active' OR NOT settled ORDER BY created, id"
    AGENT_GOAL_ROW_SELECT = 'SELECT * FROM agent_goals WHERE id=%s'
    # What a goal's run says of itself while it has not ended: its result, and its cost at the end of its turn.
    AGENT_GOAL_RUN_NOTE_UPDATE = (
        'UPDATE agent_jobs SET goal_result=COALESCE(CAST(%s AS text),goal_result),'
        'cost_micros=COALESCE(CAST(%s AS bigint),cost_micros) WHERE tenant=%s AND subject=%s AND agent=%s '
        'AND job_turn=%s AND goal IS NOT NULL AND ended IS NULL')
    AGENT_GOAL_AUTHORITY_SELECT = 'SELECT id FROM agent_goals WHERE COALESCE(authority,id)=%s'
    AGENT_GOAL_BIND_UPDATE = (
        "UPDATE agent_goals SET authority_digest=%s WHERE COALESCE(authority,id)=%s AND state='active'")
    # The goal that the panel shows: the one that has not ended, or else the newest one.
    AGENT_GOAL_OF_SELECT = (
        'SELECT * FROM agent_goals WHERE tenant=%s AND subject=%s AND agent=%s '
        'ORDER BY ended IS NOT NULL, created DESC, id LIMIT 1')
    # A resume names a new authority, because one that ended never stands again.
    AGENT_GOAL_RESUME_UPDATE = (
        "UPDATE agent_goals SET state='active',reason=NULL,idle=0,limits=%s,next_run=%s,authority=%s,"
        'authority_digest=NULL,waiting_since=NULL WHERE id=%s AND tenant=%s AND subject=%s AND state=%s AND runs=%s AND spent_micros=%s')
    AGENT_GOAL_CLEAR_UPDATE = (
        "UPDATE agent_goals SET state='cleared',reason='cleared-by-member',next_run=NULL,ended=%s "
        'WHERE id=%s AND tenant=%s AND subject=%s AND ended IS NULL')
    # A decline from a page that is out of date never ends a goal that started.
    AGENT_GOAL_DECLINE_UPDATE = AGENT_GOAL_CLEAR_UPDATE + " AND state='proposed'"
    # The stop request of a cleared goal's run; the owner's host ends the job.
    AGENT_GOAL_RUN_STOP_UPDATE = (
        "UPDATE agent_jobs SET outcome='canceled-by-member' WHERE goal=%s AND tenant=%s AND subject=%s "
        'AND ended IS NULL AND outcome IS NULL')
    # Only a goal that the member did not confirm yet can be confirmed; its first run is due at once.
    AGENT_GOAL_CONFIRM_UPDATE = (
        "UPDATE agent_goals SET state='active',next_run=%s WHERE id=%s AND tenant=%s AND subject=%s "
        "AND state='proposed'")
    # The end of one run is counted once: the run and the state that the decision read must still stand.
    AGENT_GOAL_SETTLE_UPDATE = (
        'UPDATE agent_goals SET settled=true,state=%s,reason=%s,idle=%s,spent_micros=%s,next_run=%s,runs=%s,'
        'waiting_since=%s,ended=%s WHERE id=%s AND job=%s AND NOT settled AND state=%s')
    AGENT_GOAL_REPORT_UPDATE = (
        "UPDATE agent_jobs SET report='pending' WHERE id=%s AND ended IS NOT NULL AND report IS NULL")
    AGENT_GOAL_END_UPDATE = (
        "UPDATE agent_goals SET state=%s,reason=%s,next_run=NULL,ended=%s WHERE id=%s AND state='active'")
    AGENT_GOAL_BOT_UPDATE = (
        "UPDATE agent_goals SET state='paused',reason='agent-unavailable',next_run=NULL WHERE tenant=%s "
        "AND subject=%s AND agent=%s AND state='active'")
    AGENT_GOAL_ERASE_DELETE = 'DELETE FROM agent_goals WHERE tenant=%s AND subject=%s'
    AGENT_GOAL_ENDED_DELETE = (
        "DELETE FROM agent_goals g WHERE settled AND (ended<%s OR EXISTS (SELECT 1 FROM bots b WHERE "
        "b.tenant=g.tenant AND b.id=g.agent AND b.deleted IS NOT NULL))")
    AGENT_JOB_ENDED_DELETE = 'DELETE FROM agent_jobs WHERE id=%s AND ended IS NOT NULL'
    # The stop request of a suspended or deleted agent; the owner's host ends the job (ADR 0316 section 3).
    AGENT_JOB_BOT_UPDATE = (
        "UPDATE agent_jobs SET outcome='agent-unavailable' WHERE tenant=%s AND subject=%s AND agent=%s "
        "AND state IN ('pending','queued','running','resume_pending') AND outcome IS NULL")
    # ADR 0316 section 5: the event triggers. An active trigger has its own standing authority.
    EVENT_TRIGGER_STANDING_SELECT = "SELECT * FROM event_subscriptions WHERE state='active' ORDER BY created, id"
    EVENT_TRIGGER_ROW_SELECT = 'SELECT * FROM event_subscriptions WHERE id=%s'
    EVENT_TRIGGER_AUTHORITY_SELECT = "SELECT id FROM event_subscriptions WHERE authority=%s AND state='active'"
    EVENT_TRIGGER_BIND_UPDATE = (
        "UPDATE event_subscriptions SET authority_digest=%s WHERE authority=%s AND state='active'")
    EVENT_TRIGGERS_OF_SELECT = (
        'SELECT s.*,l.received AS last_received,l.state AS last_state,l.joined AS last_joined,'
        'l.job_state AS last_job_state,l.outcome AS last_outcome,l.job_turn AS last_job_turn '
        'FROM event_subscriptions s LEFT JOIN LATERAL ('
        'SELECT d.received,d.state,d.joined,j.state AS job_state,j.outcome,j.job_turn '
        'FROM event_deliveries d LEFT JOIN agent_jobs j ON j.tenant=d.tenant AND j.id=d.job '
        "WHERE d.tenant=s.tenant AND d.subscription=s.id AND d.state<>'joined' "
        'ORDER BY d.received DESC, d.delivery LIMIT 1) l ON true '
        'WHERE s.tenant=%s AND s.subject=%s AND s.agent=%s ORDER BY s.created, s.id')
    # A resume is a new approval by the member, under a new authority.
    EVENT_TRIGGER_RESUME_UPDATE = (
        "UPDATE event_subscriptions SET state='active',reason=NULL,approved=%s,authority=%s,authority_digest=NULL,"
        'conversation=%s,session_digest=%s,permission_revision=%s WHERE id=%s AND tenant=%s AND subject=%s '
        "AND state='paused'")
    EVENT_TRIGGER_PAUSE_UPDATE = (
        "UPDATE event_subscriptions SET state='paused',reason=%s WHERE id=%s AND state='active'")
    EVENT_TRIGGER_DELETE = 'DELETE FROM event_subscriptions WHERE id=%s AND tenant=%s AND subject=%s'
    EVENT_TRIGGERS_APPROVED_SELECT = (
        "SELECT id FROM event_subscriptions WHERE state='active' AND approved<%s ORDER BY approved")
    EVENT_TRIGGERS_AGENT_SELECT = (
        "SELECT id FROM event_subscriptions WHERE tenant=%s AND subject=%s AND agent=%s AND state='active'")
    EVENT_TRIGGERS_DELETED_AGENT_SELECT = (
        'SELECT s.id,s.tenant,s.subject FROM event_subscriptions s JOIN bots b ON b.tenant=s.tenant AND b.id=s.agent '
        'WHERE b.deleted IS NOT NULL')
    # The stop request of a paused or a deleted trigger's jobs; the owner's host ends each one.
    EVENT_JOBS_STOP_UPDATE = (
        'UPDATE agent_jobs SET outcome=%s WHERE subscription=%s AND ended IS NULL AND outcome IS NULL')
    EVENT_WAITING_DROP_UPDATE = (
        "UPDATE event_deliveries SET state='dropped',nonce=NULL,ciphertext=NULL WHERE subscription=%s "
        "AND state='waiting'")
    # A burst is due after its quiet time, or at the latest a fixed time after its first event.
    EVENT_DUE_SELECT = (
        "SELECT * FROM event_deliveries WHERE state='waiting' AND (received<=%s OR first<=%s) ORDER BY first")
    EVENT_END_UPDATE = (
        'UPDATE event_deliveries SET state=%s,nonce=NULL,ciphertext=NULL WHERE subscription=%s AND delivery=%s '
        "AND state='waiting'")
    EVENT_KEPT_DELETE = "DELETE FROM event_deliveries WHERE received<%s AND state<>'waiting'"
    EVENT_DELIVERIES_DELETE = 'DELETE FROM event_deliveries WHERE subscription=%s'
    EVENT_DELIVERIES_ERASE_DELETE = 'DELETE FROM event_deliveries WHERE tenant=%s AND subject=%s'
    EVENT_TRIGGERS_ERASE_DELETE = 'DELETE FROM event_subscriptions WHERE tenant=%s AND subject=%s'
    AGENT_MESSAGE_TURN_SELECT = 'SELECT * FROM agent_messages WHERE target_turn=%s OR reply_turn=%s'
    AGENT_MESSAGE_BIND_UPDATE = (
        'UPDATE agent_messages SET authority_digest=%s WHERE id=%s AND state IN '
        "('pending','running','answered','replying')")
    AGENT_MESSAGE_CANCEL_UPDATE = (
        "UPDATE agent_messages SET state='canceled' WHERE message=%s AND state='pending'")
    AGENT_MESSAGE_STATE_UPDATE = 'UPDATE agent_messages SET state=%s WHERE id=%s AND state=%s'
    AGENT_MESSAGE_WOKEN_UPDATE = (
        "UPDATE agent_messages SET state='running',target_conversation=%s,target_turn=%s WHERE id=%s AND "
        "state='pending'")
    AGENT_MESSAGE_REPLY_WOKEN_UPDATE = (
        "UPDATE agent_messages SET state='replying',reply_turn=%s WHERE id=%s AND state='answered'")
    BIND_UPDATE = (
        'UPDATE schedules SET authority_digest=%s WHERE id=%s AND conversation=%s\n                AND state '
        "IN ('pending', 'fired')")
    DUE_UPDATE = (
        "UPDATE schedules SET state='expired', reason='ended-while-paused', ended_at=%s,\n                "
        "paused_at=NULL WHERE state='pending' AND paused_at IS NOT NULL AND until IS NOT NULL AND until<%s")
    DUE_SELECT = (
        "SELECT * FROM schedules WHERE state='pending' AND paused_at IS NULL AND due<=%s ORDER BY due")
    FIRED_UPDATE = (
        "UPDATE schedules SET state='fired', fired_at=%s, fired_message=%s,\n                "
        'fired_count=fired_count+1, ended_at=%s WHERE id=%s')
    FIRED_INSERT = (
        'INSERT INTO schedule_turns (message, schedule, origin, sequence, started) VALUES (%s,%s,%s,0,%s) ON '
        'CONFLICT(message) DO NOTHING')
    FIRED_SELECT = "SELECT * FROM schedules WHERE id=%s AND state='pending'"
    FIRED_UPDATE_2 = (
        'UPDATE schedules SET due=%s, fired_at=%s, fired_message=%s,\n                        '
        'fired_count=fired_count+1 WHERE id=%s')
    PAUSE_UPDATE = 'UPDATE schedules SET paused_at=%s WHERE id=%s'
    PAUSE_SELECT = (
        'SELECT * FROM schedules WHERE id=%s AND tenant=%s AND subject=%s AND conversation=%s\n              '
        "  AND state='pending' ")
    PAUSE_UPDATE_2 = (
        "UPDATE schedules SET state='expired', reason='ended-while-paused', ended_at=%s,\n                   "
        '     paused_at=NULL WHERE id=%s')
    PAUSE_UPDATE_3 = 'UPDATE schedules SET due=%s, paused_at=NULL WHERE id=%s'
    OWNED_SELECT = (
        'SELECT * FROM schedules WHERE id=%s AND tenant=%s AND subject=%s AND conversation=%s AND '
        "state='pending'")
    EDIT_UPDATE = (
        'UPDATE schedules SET prompt=%s, name=%s, due=%s, every=%s, until=%s, calendar=%s, timezone=%s, '
        'revision=revision+1 WHERE id=%s')
    SKIP_UPDATE = "UPDATE schedules SET state='expired', reason='room-not-approved', ended_at=%s WHERE id=%s"
    SKIP_UPDATE_2 = 'UPDATE schedules SET due=%s WHERE id=%s'
    PROPOSED_BY_SELECT = (
        'SELECT id FROM schedules WHERE tenant=%s AND subject=%s AND conversation=%s AND proposer_run=%s')
    CHAIN_SELECT = 'SELECT * FROM schedule_turns WHERE message=%s'
    BACK_OFF_UPDATE = (
        "UPDATE schedules SET due=%s, stopped_reason=%s, stopped_at=%s WHERE id=%s AND state='pending'")
    STOPPED_UPDATE = (
        'UPDATE schedules SET stopped_reason=%s, stopped_at=%s WHERE id=(\n                SELECT schedule '
        'FROM schedule_turns WHERE message=%s)')
    EXPIRE_BOT_UPDATE = (
        "UPDATE schedules SET state='expired', reason=%s, ended_at=%s WHERE tenant=%s AND subject=%s\n       "
        "         AND bot=%s AND state='pending' ")
    FINISHED_SELECT = 'SELECT state, reason, fired_at FROM schedules WHERE id=%s'
    EXPIRE_UPDATE = (
        "UPDATE schedules SET state='expired', reason=%s, ended_at=%s WHERE id=%s AND state='pending'")
    EXPIRED_SCHEDULES_PAGE_SELECT = (
        'SELECT subject, conversation, id, coalesce(ended_at, fired_at, created) FROM schedules WHERE '
        "tenant=%s AND state!='pending'\n            AND coalesce(ended_at, fired_at, created)<%s AND "
        '(coalesce(ended_at, fired_at, created)>%s OR (coalesce(ended_at, fired_at, created)=%s AND id>%s)) '
        'ORDER BY coalesce(ended_at, fired_at, created), id LIMIT %s')
    EXPIRE_SCHEDULE_DELETE = 'DELETE FROM schedule_turns WHERE schedule=%s'
    EXPIRE_SCHEDULE_DELETE_2 = 'DELETE FROM schedules WHERE id=%s'
    EXPIRE_SCHEDULE_SELECT = (
        'SELECT state, coalesce(ended_at, fired_at, created) AS ended FROM schedules WHERE id=%s AND '
        'tenant=%s')
    ERASE_MEMBER_TURNS_DELETE = (
        'DELETE FROM schedule_turns WHERE schedule IN (SELECT id FROM schedules WHERE tenant=%s AND '
        'subject=%s)')
    ERASE_MEMBER_DELETE = 'DELETE FROM schedules WHERE tenant=%s AND subject=%s'
    LINK_ROWS_SELECT = (
        'SELECT s.id, t.started, s.state FROM schedule_turns t JOIN schedules s ON s.id=t.schedule WHERE '
        's.tenant=%s AND s.subject=%s AND s.conversation=%s AND t.message=%s LIMIT 2')
    LINK_ROWS_SELECT_2 = (
        'SELECT id, fired_at, state FROM schedules WHERE tenant=%s AND subject=%s AND conversation=%s AND '
        'fired_message=%s LIMIT 2')
    FORGET_SCHEDULE_LINK_UPDATE = 'UPDATE schedules SET fired_message=NULL WHERE id=%s'
    FORGET_SCHEDULE_LINK_DELETE = 'DELETE FROM schedule_turns WHERE message=%s AND schedule=%s'
    EXPIRED_LINKS_CHAIN_FIRST = (
        'SELECT s.subject,s.conversation,t.message,t.started FROM schedule_turns t JOIN schedules s ON '
        's.id=t.schedule WHERE s.tenant=%s AND t.message IS NOT NULL AND t.started<%s ORDER BY '
        't.started,t.message LIMIT %s')
    EXPIRED_LINKS_CHAIN_AFTER = (
        'SELECT s.subject,s.conversation,t.message,t.started FROM schedule_turns t JOIN schedules s ON '
        's.id=t.schedule WHERE s.tenant=%s AND t.message IS NOT NULL AND t.started<%s AND (t.started>%s OR '
        '(t.started=%s AND t.message>%s)) ORDER BY t.started,t.message LIMIT %s')
    EXPIRED_LINKS_FIRED_FIRST = (
        'SELECT s.subject,s.conversation,s.fired_message,s.fired_at FROM schedules s WHERE s.tenant=%s AND '
        's.fired_message IS NOT NULL AND s.fired_at<%s ORDER BY s.fired_at,s.fired_message LIMIT %s')
    EXPIRED_LINKS_FIRED_AFTER = (
        'SELECT s.subject,s.conversation,s.fired_message,s.fired_at FROM schedules s WHERE s.tenant=%s AND '
        's.fired_message IS NOT NULL AND s.fired_at<%s AND (s.fired_at>%s OR (s.fired_at=%s AND '
        's.fired_message>%s)) ORDER BY s.fired_at,s.fired_message LIMIT %s')
