"""Closed conversation operations; callers supply values, not SQL."""
from enum import Enum, unique

from .errors import ProviderDenied


class ConversationConflict(ProviderDenied):
    """An immutable conversation record conflicts with an existing record."""


class ConversationNamespaceMissing(ProviderDenied):
    """The checked current database has no registered tenant namespace."""


# ADR 0229 amendment of 2026-11-03: a reader sees a packed turn as the content
# rows it replaced, with the same columns, and never the former rows its directory
# names. The rows that stay after a pack (conversation, title, feedback, skill drafts, remembered facts),
# and a row written to the turn after its pack, stay visible.
KEPT_KINDS = "('conversation','title','summary','feedback','skill-draft','remembered')"
KEPT_KIND_SET = frozenset(('conversation', 'title', 'summary', 'feedback', 'skill-draft', 'remembered'))
PACKED_CONTENT = ("(SELECT c0.tenant,c0.id,c0.conversation,c0.subject,c0.message,c0.kind,c0.sequence,"
    "c0.nonce,c0.ciphertext FROM content c0 WHERE c0.kind IN " + KEPT_KINDS + " OR NOT EXISTS "
    "(SELECT 1 FROM packed_turns p0 WHERE p0.tenant=c0.tenant AND p0.subject=c0.subject "
    "AND p0.conversation=c0.conversation AND p0.message=c0.message "
    "AND p0.directory::jsonb @> jsonb_build_array(jsonb_build_array(c0.id))) "
    "UNION ALL SELECT p1.tenant,(e.value->>0)::bigint,p1.conversation,p1.subject,p1.message,e.value->>1,"
    "(e.value->>2)::bigint,decode(e.value->>3,'hex'),"
    "substring(p1.frame FROM (e.value->>4)::int+1 FOR (e.value->>5)::int) "
    "FROM packed_turns p1 CROSS JOIN LATERAL jsonb_array_elements(p1.directory::jsonb) e)")


@unique
class ConversationOperation(Enum):
    RECORD_ACTIVITY_INSERT = (
        'INSERT INTO tenant_activity (tenant,recorded_at,subject,operation,outcome,conversation,message,'
        'target) VALUES (%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s) RETURNING id')
    EXPIRED_TERMINAL_TURNS_SELECT = (
        'SELECT a.subject, a.conversation, a.message, a.recorded_at FROM tenant_activity a JOIN ' + PACKED_CONTENT +
        ' c ON c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='terminal' AND c.sequence=0 WHERE a.tenant=%(tenant)s AND "
        "a.operation='turn.finished' AND a.recorded_at<%(p0)s ORDER BY a.recorded_at, a.id LIMIT %(p1)s")
    CONVERSATIONS_WITH_TURNS_SELECT = (
        'SELECT DISTINCT conversation FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND '
        'expired_at IS NULL AND conversation IN (SELECT value FROM json_array_elements_text(CAST(%(p0)s AS '
        'json)) AS items(value))')
    EXPIRE_TERMINAL_TURN_SELECT = (
        'SELECT a.recorded_at FROM tenant_activity a JOIN ' + PACKED_CONTENT +
        ' c ON c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='terminal' AND c.sequence=0 WHERE a.tenant=%(tenant)s AND "
        "a.subject=%(p0)s AND a.conversation=%(p1)s AND a.message=%(p2)s AND a.operation='turn.finished' AND "
        'a.recorded_at<%(p3)s')
    EXPIRE_UNFINISHED_TURN_SELECT = (
        'SELECT a.recorded_at FROM tenant_activity a JOIN ' + PACKED_CONTENT +
        ' c ON c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='user' AND c.sequence=0 WHERE a.tenant=%(tenant)s AND "
        "a.subject=%(p0)s AND a.conversation=%(p1)s AND a.message=%(p2)s AND a.operation='turn.submitted' "
        'AND a.recorded_at<%(p3)s')
    EXPIRE_UNFINISHED_TURN_SELECT_2 = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='terminal' LIMIT 1")
    EXPIRE_UNFINISHED_TURN_SELECT_3 = (
        'SELECT 1 FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND subject=%(p0)s AND '
        "conversation=%(p1)s AND message=%(p2)s AND operation='turn.finished' LIMIT 1")
    TURN_CURSOR_SELECT = (
        'SELECT cursor FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND subject=%(p0)s AND conversation=%(p1)s AND message=%(p2)s')
    EARLIER_TURN_SELECT = (
        'SELECT message FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND subject=%(p0)s AND conversation=%(p1)s AND cursor<%(p2)s ORDER BY cursor DESC LIMIT 1')
    LATER_TURN_SELECT = (
        'SELECT message FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND subject=%(p0)s AND conversation=%(p1)s AND cursor>%(p2)s ORDER BY cursor LIMIT 1')
    EXPIRE_TURN_CONTENT_INSERT = (
        'UPDATE conversation_turns SET expired_at=%(p4)s WHERE tenant=%(tenant)s AND conversation=%(p0)s AND '
        'subject=%(p1)s AND message=%(p2)s AND cursor=%(p3)s AND expired_at IS NULL')
    EXPIRE_TURN_CONTENT_DELETE = (
        'UPDATE tenant_activity SET alert_text=NULL,alert_markdown=NULL,alert_severity=NULL WHERE '
        'tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND message=%(p2)s')
    EXPIRE_TURN_CONTENT_DELETE_2 = (
        'DELETE FROM answer_feedback WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s')
    EXPIRE_TURN_CONTENT_DELETE_3 = (
        'DELETE FROM requests WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s')
    EXPIRE_TURN_CONTENT_DELETE_5 = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s')
    EXPIRE_TURN_CONTENT_SELECT_2 = (
        'SELECT 1 FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS NULL '
        'AND subject=%(p0)s AND conversation=%(p1)s LIMIT 1')
    EXPIRE_TURN_CONTENT_DELETE_6 = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='title'")
    EXPIRE_TURN_ATTACHMENTS_SELECT = (
        'SELECT attachment FROM attachment_messages WHERE attachment_messages.tenant=%(tenant)s AND '
        'subject=%(p0)s AND conversation=%(p1)s AND message=%(p2)s ORDER BY attachment')
    EXPIRE_TURN_ATTACHMENTS_DELETE = (
        'DELETE FROM attachment_messages WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s '
        'AND message=%(p2)s')
    EXPIRE_TURN_ATTACHMENTS_SELECT_3 = (
        'SELECT 1 FROM attachment_messages WHERE attachment_messages.tenant=%(tenant)s AND attachment=%(p0)s '
        'LIMIT 1')
    EXPIRE_TURN_ATTACHMENTS_DELETE_2 = (
        'DELETE FROM attachment_keys WHERE tenant=%(tenant)s AND attachment=%(p0)s AND subject=%(p1)s')
    EXPIRE_TURN_ATTACHMENTS_INSERT = (
        'INSERT INTO expired_attachments (tenant,attachment,subject,conversation,message,expired_at) VALUES '
        '(%(tenant)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s, %(p4)s) ON CONFLICT DO NOTHING')
    EXPIRED_ATTACHMENT_FILES_SELECT = (
        'SELECT subject,attachment FROM expired_attachments e WHERE e.tenant=%(tenant)s AND (CAST(%(p0)s AS '
        'text) IS NULL OR attachment>%(p1)s) AND NOT EXISTS(SELECT 1 FROM expired_attachment_files_removed r '
        'WHERE r.tenant=e.tenant AND r.attachment=e.attachment) ORDER BY attachment LIMIT %(p2)s')
    MARK_ATTACHMENT_FILES_REMOVED_INSERT = (
        'INSERT INTO expired_attachment_files_removed (tenant,attachment,removed_at) VALUES (%(tenant)s,'
        '%(p0)s, %(p1)s) ON CONFLICT DO NOTHING')
    ACTIVITY_WINDOW_SELECT = (
        'SELECT subject, conversation, operation, outcome, recorded_at, message FROM tenant_activity WHERE '
        "tenant_activity.tenant=%(tenant)s AND operation IN ('turn.started', 'turn.finished') AND "
        'recorded_at >= %(p0)s ORDER BY recorded_at DESC, id DESC LIMIT %(p1)s')
    ACKNOWLEDGE_FAILURE_SELECT = (
        'SELECT conversation FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND subject=%(p0)s '
        "AND operation='turn.finished' AND outcome='failed' AND recorded_at=%(p1)s AND recorded_at>=%(p2)s")
    ACKNOWLEDGE_FAILURE_DELETE = 'DELETE FROM activity_ack WHERE tenant=%(tenant)s AND failed_at<%(p0)s'
    ACKNOWLEDGE_FAILURE_INSERT = (
        'INSERT INTO activity_ack (tenant,subject,bot,failed_at,acknowledged_at) VALUES (%(tenant)s,%(p0)s,'
        '%(p1)s,%(p2)s,%(p3)s) ON CONFLICT DO NOTHING')
    ACKNOWLEDGED_SELECT = (
        'SELECT subject, bot, failed_at FROM activity_ack WHERE activity_ack.tenant=%(tenant)s AND failed_at '
        '>= %(p0)s')
    ALERT_ROWS_SELECT = (
        'SELECT COALESCE(MAX(id), 0) FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s')
    ALERT_ROWS_DELETE = (
        'UPDATE tenant_activity SET alert_text=NULL,alert_markdown=NULL,alert_severity=NULL WHERE '
        'tenant=%(tenant)s AND recorded_at<%(p0)s AND alert_text IS NOT NULL')
    ALERT_ROWS_SELECT_2 = (
        'SELECT id,subject,operation,outcome,conversation,EXISTS(SELECT 1 FROM tenant_activity asked WHERE '
        "asked.tenant=tenant_activity.tenant AND asked.operation IN ('turn.clarification','bot.alert',"
        "'turn.paused') AND asked.message=tenant_activity.message),alert_text,alert_markdown,alert_severity,message "
        'FROM tenant_activity WHERE tenant=%(tenant)s AND id>%(p0)s ORDER BY id LIMIT %(p1)s')
    # ADR 0316 amendment of 2026-12-28: whether the latest question of a background turn is asked or closed.
    QUESTION_ACTIVITY_SELECT = (
        'SELECT outcome FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND subject=%(p0)s AND '
        "message=%(p1)s AND operation='turn.question' ORDER BY id DESC LIMIT 1")
    REQUEST_BOT_ALERT_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='user' LIMIT 1")
    REQUEST_BOT_ALERT_SELECT_2 = (
        'SELECT 1 FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND subject=%(p0)s AND '
        "conversation=%(p1)s AND message=%(p2)s AND operation='bot.alert' LIMIT 1")
    REQUEST_BOT_ALERT_INSERT = (
        'UPDATE tenant_activity SET alert_text=%(p1)s,alert_markdown=%(p2)s,alert_severity=%(p3)s WHERE '
        'tenant=%(tenant)s AND id=%(p0)s')
    ROUTINE_PROBLEM_SELECT = (
        'SELECT id, outcome, target FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND '
        "subject=%(p0)s AND conversation=%(p1)s AND message=%(p2)s AND operation='routine.problem' ORDER BY id")
    QUIET_ROUTINE_RUNS_SELECT = (
        'SELECT message FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND '
        "subject=%(p0)s AND conversation=%(p1)s AND operation='routine.quiet' AND message IN (SELECT value "
        'FROM json_array_elements_text(CAST(%(p2)s AS json)) AS items(value))')
    ROUTINE_PROBLEMS_FOR_MESSAGES = (
        'SELECT message, outcome, recorded_at FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND '
        "subject=%(p0)s AND conversation=%(p1)s AND operation='routine.problem' AND message IN (SELECT value "
        'FROM json_array_elements_text(CAST(%(p2)s AS json)) AS items(value)) ORDER BY id')
    RECORD_PAUSED_ALERT_SELECT = (
        'SELECT 1 FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND subject=%(p0)s AND '
        "conversation=%(p1)s AND message=%(p2)s AND operation='turn.paused' AND outcome IN (SELECT value "
        'FROM json_array_elements_text(CAST(%(p3)s AS json)) AS items(value)) LIMIT 1')
    RECORD_PAUSED_ALERT_INSERT = (
        'UPDATE tenant_activity SET alert_text=%(p1)s,alert_severity=%(p2)s WHERE tenant=%(tenant)s AND '
        'id=%(p0)s')
    ALLOCATE_CURSOR_UPSERT = (
        'INSERT INTO conversation_cursors (tenant,conversation,subject,last_cursor) VALUES (%(tenant)s,'
        '%(p0)s,%(p1)s,1) ON CONFLICT (tenant,conversation,subject) DO UPDATE SET '
        'last_cursor=conversation_cursors.last_cursor+1 RETURNING last_cursor')
    ALLOCATE_CURSOR_INSERT_2 = (
        'INSERT INTO conversation_turns(tenant,conversation,subject,message,cursor,position) SELECT '
        '%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,id FROM ' + PACKED_CONTENT +
        ' content WHERE tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND message=%(p2)s AND '
        "kind='user' AND sequence=0")
    WRITE_INSERT = (
        'INSERT INTO content (tenant,conversation,subject,message,kind,sequence,nonce,ciphertext) VALUES '
        '(%(tenant)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s, %(p4)s, %(p5)s, %(p6)s)')
    READ_SELECT = (
        'SELECT nonce, ciphertext FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        'message=%(p2)s AND kind=%(p3)s AND sequence=%(p4)s')
    READ_KEPT_SELECT = (
        'SELECT nonce, ciphertext FROM content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND '
        'subject=%(p1)s AND message=%(p2)s AND kind=%(p3)s AND sequence=%(p4)s')
    SUBJECT_CONVERSATIONS_SELECT = (
        'SELECT max(position) FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND '
        'expired_at IS NULL AND subject=%(p0)s AND conversation=%(p1)s')
    ACTIVE_ROWS_SELECT = (
        'SELECT bot, conversation, created_id FROM active_conversations WHERE '
        'active_conversations.tenant=%(tenant)s AND subject=%(p0)s')
    CONVERSATION_LIST_SELECT = (
        'SELECT count(*) FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at '
        'IS NULL AND subject=%(p0)s AND conversation=%(p1)s')
    CONVERSATION_LIST_META_SELECT = (
        'SELECT conversation, count(*), (array_agg(message ORDER BY cursor))[1] FROM conversation_turns '
        'WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS NULL AND subject=%(p0)s AND '
        'conversation = ANY(%(p1)s) GROUP BY conversation')
    CONVERSATION_LIST_ACTIVITY_SELECT = (
        'SELECT conversation, max(recorded_at) FROM tenant_activity WHERE '
        'tenant_activity.tenant=%(tenant)s AND subject=%(p0)s AND conversation = ANY(%(p1)s) '
        'GROUP BY conversation')
    CONVERSATION_LIST_HEADERS_SELECT = (
        'SELECT conversation, kind, nonce, ciphertext FROM content WHERE content.tenant=%(tenant)s AND '
        'subject=%(p0)s AND conversation = ANY(%(p1)s) AND message = conversation AND '
        "kind IN ('conversation','title') AND sequence=0")
    CONVERSATION_LIST_FIRST_USERS_SELECT = (
        'SELECT p1.conversation, p1.message, TRUE, convert_to(p1.directory, \'UTF8\'), p1.frame '
        'FROM packed_turns p1 '
        'JOIN unnest(%(p1)s::text[], %(p2)s::text[]) AS pairs(conversation, message) '
        'ON p1.conversation=pairs.conversation AND p1.message=pairs.message '
        'WHERE p1.tenant=%(tenant)s AND p1.subject=%(p0)s '
        'UNION ALL '
        'SELECT c0.conversation, c0.message, FALSE, c0.nonce, c0.ciphertext '
        'FROM content c0 '
        'JOIN unnest(%(p1)s::text[], %(p2)s::text[]) AS pairs(conversation, message) '
        'ON c0.conversation=pairs.conversation AND c0.message=pairs.message '
        "WHERE c0.tenant=%(tenant)s AND c0.subject=%(p0)s AND c0.kind='user' AND c0.sequence=0 "
        'AND NOT EXISTS (SELECT 1 FROM packed_turns p0 WHERE p0.tenant=c0.tenant '
        'AND p0.conversation=c0.conversation AND p0.subject=c0.subject AND p0.message=c0.message '
        'AND EXISTS (SELECT 1 FROM jsonb_array_elements(p0.directory::jsonb) AS e '
        'WHERE (e.value->>0)::bigint = c0.id))')
    LAST_ACTIVITY_SELECT = (
        'SELECT max(recorded_at) FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND '
        'subject=%(p0)s AND conversation=%(p1)s')
    FIRST_MESSAGE_TITLE_SELECT = (
        'SELECT message FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND subject=%(p0)s AND conversation=%(p1)s ORDER BY cursor LIMIT 1')
    CHOSEN_TITLE_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='title' AND sequence=0")
    RENAME_DELETE = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='title' AND sequence=0")
    SUMMARY_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='summary' AND sequence=0")
    SUMMARY_DELETE = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='summary' AND sequence=0")
    # dezk-ai/dezk#363: the conversation's kept plan, one row for the conversation (its message is the conversation).
    PLAN_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='plan' AND sequence=0")
    PLAN_DELETE = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='plan' AND sequence=0")
    SUMMARY_TURN_MARK_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='compacted' AND sequence=0")
    REMEMBERED_DELETE = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='remembered' AND sequence=0")
    SKILL_DRAFT_ROWS_SELECT = (
        'SELECT message, sequence FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "kind='skill-draft' ORDER BY id")
    SKILL_DRAFT_ROWS_DELETE = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='skill-draft' AND sequence=%(p3)s")
    ADD_SKILL_DRAFT_SELECT = (
        'SELECT sequence FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='skill-draft'")
    OWNED_SELECT = (
        'SELECT 1 FROM content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND '
        "subject=%(p1)s AND kind='conversation' LIMIT 1")
    CREATE_INSERT = (
        'INSERT INTO conversation_bots (tenant,conversation,subject,bot) VALUES (%(tenant)s,%(p0)s, %(p1)s, '
        '%(p2)s)')
    CREATE_SELECT = (
        'SELECT id FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "kind='conversation'")
    CREATE_INSERT_2 = (
        'INSERT INTO active_conversations (tenant,subject, bot, conversation, created_id) VALUES (%(tenant)s,'
        '%(p0)s,%(p1)s,%(p2)s,%(p3)s) ON CONFLICT(tenant,subject, bot) DO UPDATE SET '
        'conversation=excluded.conversation, created_id=excluded.created_id')
    # The owner's conversations, newest first, and a pointer the owner moves back.
    PAST_SELECT = (
        'SELECT content.conversation, conversation_bots.bot, content.id FROM ' + PACKED_CONTENT +
        ' content LEFT JOIN conversation_bots ON conversation_bots.tenant=content.tenant AND '
        'conversation_bots.conversation=content.conversation AND conversation_bots.subject=content.subject '
        "WHERE content.tenant=%(tenant)s AND content.subject=%(p0)s AND content.kind='conversation' AND "
        'content.id<%(p1)s ORDER BY content.id DESC LIMIT %(p2)s')
    ACTIVE_DELETE = (
        'DELETE FROM active_conversations WHERE active_conversations.tenant=%(tenant)s AND subject=%(p0)s '
        'AND bot=%(p1)s')
    BOT_OF_SELECT = (
        'SELECT bot FROM conversation_bots WHERE conversation_bots.tenant=%(tenant)s AND conversation=%(p0)s '
        'AND subject=%(p1)s')
    SUBMIT_SELECT = (
        'SELECT conversation, message FROM requests WHERE requests.tenant=%(tenant)s AND subject=%(p0)s AND '
        'request=%(p1)s')
    SUBMIT_INSERT = (
        'INSERT INTO attachment_messages (tenant,attachment,subject,conversation,message) VALUES (%(tenant)s,'
        '%(p0)s, %(p1)s, %(p2)s, %(p3)s) ON CONFLICT DO NOTHING')
    SUBMIT_INSERT_2 = (
        'INSERT INTO requests (tenant,subject,request,conversation,message) VALUES (%(tenant)s,%(p0)s, '
        '%(p1)s, %(p2)s, %(p3)s)')
    WRAP_ATTACHMENT_KEY_INSERT = (
        'INSERT INTO attachment_keys (tenant,attachment,subject,size,sha256,nonce,wrapped,created) VALUES '
        '(%(tenant)s,%(p0)s, %(p1)s, %(p2)s, %(p3)s, %(p4)s, %(p5)s, %(p6)s)')
    ATTACHMENT_KEY_SELECT = (
        'SELECT size, sha256, nonce, wrapped FROM attachment_keys WHERE attachment_keys.tenant=%(tenant)s '
        'AND attachment=%(p0)s AND subject=%(p1)s')
    RECORD_SHOWN_FILE_SELECT = (
        'SELECT COUNT(*) FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='shown'")
    SHOWN_META_SELECT = (
        'SELECT sequence FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='shown' ORDER BY sequence")
    SHOWN_VERSIONS_SELECT = (
        'SELECT message, sequence FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "kind='shown' ORDER BY id")
    CONVERSATION_FILES_SELECT = (
        'SELECT message FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND subject=%(p0)s AND conversation=%(p1)s ORDER BY cursor DESC LIMIT %(p2)s')
    AGENT_TURN_EXISTS_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='agent-turn' AND sequence=0")
    CHUNK_COUNT_SELECT = (
        'SELECT sequence, octet_length(ciphertext) FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='answer' ORDER BY sequence")
    BEGIN_AGENT_TURN_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='agent-turn' AND sequence=0")
    BEGIN_AGENT_TURN_SELECT_2 = (
        'SELECT cursor FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND conversation=%(p0)s AND subject=%(p1)s AND message=%(p2)s')
    # The turn table alone names a conversation's turns. A turn row is written with its user row,
    # and a user row leaves only with the turn's expiry or into a pack, so a join to content adds nothing.
    # Through the packed-content view that join cost the square of the conversation's turns.
    BEGIN_AGENT_TURN_SELECT_3 = (
        'SELECT message FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND conversation=%(p0)s AND subject=%(p1)s AND cursor<%(p2)s ORDER BY cursor')
    AGENT_RECORDS_SELECT = (
        'SELECT sequence FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='agent-record' ORDER BY sequence")
    OBSERVE_DELIVERY_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s AND kind=%(p3)s AND sequence=%(p4)s')
    RECORD_ALIGNMENT_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='alignment' AND sequence=%(p3)s")
    RECORD_SOURCE_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='source' AND sequence=%(p3)s")
    SOURCES_SELECT = (
        'SELECT sequence FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='source' ORDER BY sequence")
    STEER_SELECT = (
        'SELECT sequence FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='steer' ORDER BY sequence")
    CITATIONS_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='citations' AND sequence=0")
    PLUGINS_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='plugins' AND sequence=0")
    PLUGIN_LOADS_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='plugin-loads' AND sequence=0")
    ALIGNMENT_SELECT = (
        'SELECT max(sequence) FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='alignment'")
    TOOL_SOURCE_SNAPSHOT_SELECT_2 = (
        'SELECT message FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS '
        'NULL AND subject=%(p0)s AND conversation=%(p1)s AND cursor<=%(p2)s ORDER BY cursor')
    TERMINAL_EXISTS_SELECT = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='terminal'")
    FINISH_INSERT = 'UPDATE tenant_activity SET alert_text=%(p1)s WHERE tenant=%(tenant)s AND id=%(p0)s'
    FEEDBACK_SELECT = (
        'SELECT rating FROM answer_feedback WHERE answer_feedback.tenant=%(tenant)s AND conversation=%(p0)s '
        'AND subject=%(p1)s AND message=%(p2)s')
    FEEDBACK_PAGE_SELECT = (
        'SELECT message, rating FROM answer_feedback WHERE answer_feedback.tenant=%(tenant)s AND '
        'conversation=%(p0)s AND subject=%(p1)s AND message = ANY(%(p2)s)')
    RECORD_FEEDBACK_DELETE = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND '
        "message=%(p2)s AND kind='feedback' AND sequence=0")
    RECORD_FEEDBACK_INSERT = (
        'INSERT INTO answer_feedback (tenant,conversation,subject,message,rating,updated_at) VALUES '
        '(%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s) ON CONFLICT(tenant,conversation,subject,message) DO '
        'UPDATE SET rating=excluded.rating,updated_at=excluded.updated_at')
    # docs/editions.md decision 2g: the open per-turn usage record. A repeated model call event keeps its first row.
    TURN_USAGE_INSERT = (
        'INSERT INTO turn_usage (tenant,event,subject,conversation,message,run,model,recorded_at,input_tokens,'
        'output_tokens,cache_read_tokens,cache_write_tokens,cost_micro_usd) VALUES (%(tenant)s,%(p0)s,%(p1)s,'
        '%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s,%(p7)s,%(p8)s,%(p9)s,%(p10)s,%(p11)s) ON CONFLICT DO NOTHING')
    RUN_USAGE_SELECT = (
        'SELECT run,COUNT(*),SUM(input_tokens),SUM(output_tokens),SUM(cache_read_tokens),SUM(cache_write_tokens),'
        'COUNT(cache_read_tokens),MAX(input_tokens),SUM(cost_micro_usd),COUNT(cost_micro_usd),'
        'array_agg(DISTINCT model ORDER BY model) FROM turn_usage WHERE turn_usage.tenant=%(tenant)s AND '
        'subject=%(p0)s AND run IN (SELECT value FROM json_array_elements_text(CAST(%(p1)s AS json)) AS '
        'items(value)) GROUP BY run')
    EXPIRE_TURN_USAGE_DELETE = (
        'DELETE FROM turn_usage WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s')
    FEEDBACK_SUMMARY_SELECT = (
        'SELECT rating,COUNT(*) FROM answer_feedback WHERE answer_feedback.tenant=%(tenant)s GROUP BY rating')
    FEEDBACK_SUMMARY_SELECT_2 = (
        'SELECT COUNT(DISTINCT subject) FROM answer_feedback WHERE answer_feedback.tenant=%(tenant)s')
    HISTORY_SELECT = (
        'SELECT 1 FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND expired_at IS NULL '
        'AND subject=%(p0)s AND conversation=%(p1)s AND cursor=%(p2)s')
    HISTORY_TURN_READ_SELECT = (
        'SELECT kind FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind IN ('stopped','set_aside','working','failure','citation_details',"
        "'next_steps','correction','compacted','context_fill','steer','clarification','work','remembered','question') "
        'AND sequence=0')
    HISTORY_TURN_READ_SELECT_2 = (
        'SELECT 1 FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind='verification' AND sequence=0")
    RETENTION_TERMINAL_PAGE = (
        'SELECT a.subject,a.conversation,a.message,a.recorded_at,a.id FROM tenant_activity a JOIN ' + PACKED_CONTENT +
        ' c ON c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='terminal' AND c.sequence=0 WHERE a.tenant=%(tenant)s AND "
        "a.operation='turn.finished' AND a.recorded_at<%(p0)s AND (%(p1)s=1 OR a.recorded_at>%(p2)s OR "
        '(a.recorded_at=%(p3)s AND a.id>%(p4)s)) ORDER BY a.recorded_at,a.id LIMIT %(p5)s')
    RETENTION_UNFINISHED_PAGE = (
        'SELECT a.subject,a.conversation,a.message,a.recorded_at,a.id FROM tenant_activity a JOIN ' + PACKED_CONTENT +
        ' c ON c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='user' AND c.sequence=0 WHERE a.tenant=%(tenant)s AND "
        "a.operation='turn.submitted' AND a.recorded_at<%(p0)s AND NOT EXISTS (SELECT 1 FROM " + PACKED_CONTENT +
        ' terminal WHERE terminal.tenant=a.tenant AND terminal.subject=a.subject AND '
        "terminal.conversation=a.conversation AND terminal.message=a.message AND terminal.kind='terminal') "
        'AND NOT EXISTS (SELECT 1 FROM tenant_activity finished WHERE finished.tenant=a.tenant AND '
        'finished.subject=a.subject AND finished.conversation=a.conversation AND finished.message=a.message '
        "AND finished.operation='turn.finished') AND (%(p1)s=1 OR a.recorded_at>%(p2)s OR "
        '(a.recorded_at=%(p3)s AND a.id>%(p4)s)) ORDER BY a.recorded_at,a.id LIMIT %(p5)s')
    RETENTION_MEMBER_PAGE = (
        'SELECT a.conversation,a.message,a.recorded_at,a.id,EXISTS (SELECT 1 FROM ' + PACKED_CONTENT +
        ' t WHERE t.tenant=a.tenant AND t.subject=a.subject AND t.conversation=a.conversation AND '
        "t.message=a.message AND t.kind='terminal') FROM tenant_activity a WHERE a.tenant=%(tenant)s AND "
        "a.subject=%(p0)s AND a.operation='turn.submitted' AND a.id>%(p1)s ORDER BY a.id LIMIT %(p2)s")
    EXPIRE_ACTIVITY_ROWS = (
        'DELETE FROM tenant_activity WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s AND operation IN (SELECT value FROM json_array_elements_text(CAST(%(p3)s AS json)) '
        'AS items(value))')
    TURN_TIMES = (
        'SELECT message,max(recorded_at) FROM tenant_activity WHERE tenant_activity.tenant=%(tenant)s AND '
        'subject=%(p0)s AND conversation=%(p1)s AND message IN (SELECT value FROM '
        'json_array_elements_text(CAST(%(p2)s AS json)) AS items(value)) AND operation=%(p3)s GROUP BY '
        'message')
    TURN_TIMES_PAIR = (
        'SELECT message,operation,max(recorded_at) FROM tenant_activity WHERE '
        'tenant_activity.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message = ANY(%(p2)s) AND operation IN ('turn.started','turn.finished') "
        'GROUP BY message,operation')
    SUBJECT_CONVERSATIONS = (
        'SELECT o.conversation,count(*) FROM conversation_turns o LEFT JOIN conversation_bots bound ON '
        'bound.tenant=o.tenant AND bound.conversation=o.conversation AND bound.subject=o.subject WHERE '
        'o.tenant=%(tenant)s AND o.expired_at IS NULL AND o.subject=%(p0)s AND (%(p1)s=1 OR bound.bot=%(p2)s '
        'OR (bound.bot IS NULL AND %(p3)s=1)) AND o.conversation NOT IN (SELECT value FROM '
        'json_array_elements_text(CAST(%(p4)s AS json)) AS items(value)) GROUP BY o.conversation HAVING '
        '(%(p5)s=1 OR max(o.position)<%(p6)s) ORDER BY max(o.position) DESC LIMIT %(p7)s')
    TURN_PAGE_SELECT = (
        'SELECT message,cursor FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND '
        'expired_at IS NULL AND subject=%(p0)s AND conversation=%(p1)s AND (%(p2)s=1 OR cursor<%(p3)s) ORDER '
        'BY cursor DESC LIMIT %(p4)s')
    SEARCH_TEXTS = (
        'SELECT message,kind,sequence,nonce,ciphertext FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND conversation=%(p0)s AND subject=%(p1)s AND message IN '
        '(SELECT value FROM json_array_elements_text(CAST(%(p2)s AS json)) AS items(value)) AND kind IN '
        "('user','answer','next_steps') ORDER BY message,kind,sequence")
    BOTS_OF = (
        'SELECT subject,conversation,bot FROM conversation_bots WHERE conversation_bots.tenant=%(tenant)s '
        'AND conversation IN (SELECT value FROM json_array_elements_text(CAST(%(p0)s AS json)) AS '
        'items(value))')
    HISTORY_MESSAGES = (
        'SELECT message,cursor FROM conversation_turns WHERE conversation_turns.tenant=%(tenant)s AND '
        'expired_at IS NULL AND subject=%(p0)s AND conversation=%(p1)s AND (%(p2)s=1 OR cursor<=%(p3)s) '
        'ORDER BY cursor')
    RETENTION_TERMINAL_PAGE_SCOPED = (
        'SELECT a.subject,a.conversation,a.message,a.recorded_at,a.id FROM '
        'json_array_elements_text(CAST(%(p0)s AS json)) AS requested(value) CROSS JOIN conversation_bots b '
        'CROSS JOIN tenant_activity a JOIN ' + PACKED_CONTENT +
        ' c ON c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='terminal' AND c.sequence=0 WHERE a.tenant=%(tenant)s AND "
        "a.operation='turn.finished' AND a.recorded_at<%(p1)s AND b.tenant=a.tenant AND "
        'b.bot=requested.value AND b.subject=a.subject AND b.conversation=a.conversation AND NOT EXISTS '
        '(SELECT 1 FROM tenant_activity changed WHERE changed.tenant=b.tenant AND changed.subject=b.subject '
        'AND changed.conversation=b.conversation AND changed.operation IN (SELECT value FROM '
        'json_array_elements_text(CAST(%(p2)s AS json)) AS items(value)) AND changed.recorded_at>=%(p3)s) '
        'AND (%(p4)s=1 OR a.recorded_at>%(p5)s OR (a.recorded_at=%(p6)s AND a.id>%(p7)s)) ORDER BY '
        'a.recorded_at,a.id LIMIT %(p8)s')
    RETENTION_UNFINISHED_PAGE_SCOPED = (
        'SELECT a.subject,a.conversation,a.message,a.recorded_at,a.id FROM '
        'json_array_elements_text(CAST(%(p0)s AS json)) AS requested(value) CROSS JOIN conversation_bots b '
        'CROSS JOIN tenant_activity a JOIN ' + PACKED_CONTENT +
        ' c ON c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='user' AND c.sequence=0 WHERE a.tenant=%(tenant)s AND "
        "a.operation='turn.submitted' AND a.recorded_at<%(p1)s AND b.tenant=a.tenant AND "
        'b.bot=requested.value AND b.subject=a.subject AND b.conversation=a.conversation AND NOT EXISTS '
        '(SELECT 1 FROM tenant_activity changed WHERE changed.tenant=b.tenant AND changed.subject=b.subject '
        'AND changed.conversation=b.conversation AND changed.operation IN (SELECT value FROM '
        'json_array_elements_text(CAST(%(p2)s AS json)) AS items(value)) AND changed.recorded_at>=%(p3)s) '
        'AND NOT EXISTS (SELECT 1 FROM ' + PACKED_CONTENT +
        ' terminal WHERE terminal.tenant=a.tenant AND terminal.subject=a.subject AND '
        "terminal.conversation=a.conversation AND terminal.message=a.message AND terminal.kind='terminal') "
        'AND NOT EXISTS (SELECT 1 FROM tenant_activity finished WHERE finished.tenant=a.tenant AND '
        'finished.subject=a.subject AND finished.conversation=a.conversation AND finished.message=a.message '
        "AND finished.operation='turn.finished') AND (%(p4)s=1 OR a.recorded_at>%(p5)s OR "
        '(a.recorded_at=%(p6)s AND a.id>%(p7)s)) ORDER BY a.recorded_at,a.id LIMIT %(p8)s')
    # ADR 0229 amendment of 2026-11-03: packed turns, moved without a key.
    PACK_WATERMARK_SELECT = (
        'SELECT finished_at, activity FROM packed_turns WHERE packed_turns.tenant=%(tenant)s ORDER BY '
        'finished_at DESC, activity DESC LIMIT 1')
    PACK_CANDIDATES_SELECT = (
        'SELECT a.subject,a.conversation,a.message,a.recorded_at,a.id FROM tenant_activity a WHERE '
        "a.tenant=%(tenant)s AND a.operation='turn.finished' AND a.recorded_at<%(p0)s AND (%(p1)s=1 OR "
        'a.recorded_at>%(p2)s OR (a.recorded_at=%(p3)s AND a.id>%(p4)s)) AND EXISTS (SELECT 1 FROM content c '
        'WHERE c.tenant=a.tenant AND c.subject=a.subject AND c.conversation=a.conversation AND '
        "c.message=a.message AND c.kind='terminal' AND c.sequence=0) AND NOT EXISTS (SELECT 1 FROM "
        'packed_turns p WHERE p.tenant=a.tenant AND p.subject=a.subject AND p.conversation=a.conversation '
        'AND p.message=a.message) ORDER BY a.recorded_at,a.id LIMIT %(p5)s')
    PACK_ROWS_SELECT = (
        'SELECT id,kind,sequence,nonce,ciphertext FROM content WHERE content.tenant=%(tenant)s AND '
        "subject=%(p0)s AND conversation=%(p1)s AND message=%(p2)s AND kind NOT IN ('conversation','title',"
        "'summary','feedback','skill-draft','remembered') ORDER BY id")
    PACK_INSERT = (
        'INSERT INTO packed_turns (tenant,conversation,subject,message,finished_at,activity,packed_at,pieces,'
        'directory,frame) VALUES (%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s,%(p7)s,%(p8)s) '
        'ON CONFLICT DO NOTHING')
    AGENT_MESSAGE_SELECT = (
        'SELECT subject,message,target_bot,state FROM agent_messages WHERE tenant=%(tenant)s AND id=%(p0)s')
    AGENT_MESSAGE_COUNTS = (
        'SELECT count(*) FILTER (WHERE message=%(p1)s),count(*) FILTER (WHERE created>=%(p2)s),count(*) '
        "FILTER (WHERE state='pending'),count(*) FILTER (WHERE message=%(p1)s AND target_bot=%(p3)s) "
        'FROM agent_messages WHERE tenant=%(tenant)s AND subject=%(p0)s')
    AGENT_MESSAGE_INSERT = (
        'INSERT INTO agent_messages (tenant,id,subject,sender_bot,sender_version,target_bot,conversation,'
        'message,state,created,nonce,ciphertext,workspace,run,session_digest,permission_revision,sender_name,'
        "target_name) VALUES (%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s,'pending',%(p7)s,"
        '%(p8)s,%(p9)s,%(p10)s,%(p11)s,%(p12)s,%(p13)s,%(p14)s,%(p15)s)')
    # ADR 0316 section 3: the jobs of one delegate_task call, and the unended jobs of one agent.
    AGENT_JOB_CALL_SELECT = (
        'SELECT id,task_index FROM agent_jobs WHERE tenant=%(tenant)s AND subject=%(p0)s AND message=%(p1)s AND '
        'call=%(p2)s ORDER BY task_index')
    AGENT_JOB_ACTIVE_COUNT = (
        "SELECT count(*) FROM agent_jobs WHERE tenant=%(tenant)s AND subject=%(p0)s AND agent=%(p1)s AND state IN "
        "('pending','queued','running','resume_pending')")
    AGENT_JOB_STOP_UPDATE = (
        'UPDATE agent_jobs SET outcome=%(p3)s WHERE tenant=%(tenant)s AND subject=%(p0)s AND agent=%(p1)s AND '
        "id=%(p2)s AND state IN ('pending','queued','running','resume_pending') AND outcome IS NULL")
    AGENT_JOB_INSERT = (
        'INSERT INTO agent_jobs (tenant,id,subject,workspace,agent,conversation,message,call,task_index,nonce,'
        'ciphertext,limits,state,run,session_digest,permission_revision,created,goal) VALUES '
        "(%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s,%(p7)s,%(p8)s,%(p9)s,%(p10)s,'pending',"
        '%(p11)s,%(p12)s,%(p13)s,%(p14)s,%(p15)s)')
    # ADR 0316 section 8: a new proposal takes the place of one that the member did not confirm.
    AGENT_GOAL_PROPOSED_DELETE = (
        "DELETE FROM agent_goals WHERE tenant=%(tenant)s AND subject=%(p0)s AND agent=%(p1)s AND state='proposed'")
    AGENT_GOAL_SELECT = 'SELECT id FROM agent_goals WHERE tenant=%(tenant)s AND subject=%(p0)s AND id=%(p1)s'
    AGENT_GOAL_INSERT = (
        'INSERT INTO agent_goals (tenant,id,subject,workspace,agent,conversation,nonce,ciphertext,limits,state,run,'
        "session_digest,permission_revision,created) VALUES (%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,"
        "%(p6)s,%(p7)s,'proposed',%(p8)s,%(p9)s,%(p10)s,%(p11)s) ON CONFLICT DO NOTHING")
    # A run starts once: the count of runs that the caller read must still stand.
    AGENT_GOAL_RUN_UPDATE = (
        'UPDATE agent_goals SET job=%(p0)s,runs=runs+1,settled=false,next_run=NULL WHERE tenant=%(tenant)s '
        "AND id=%(p1)s AND runs=%(p2)s AND settled AND state='active'")
    # ADR 0316 section 5: the event triggers. The advisory lock orders concurrent creates of one member across
    # conversations; the hold changes nothing and takes the row of an active trigger, so two deliveries, or a
    # delivery and a pause, of one trigger come one after the other.
    EVENT_TRIGGER_LOCK = 'SELECT pg_advisory_xact_lock(%(p0)s)'
    EVENT_TRIGGER_COUNTS = (
        'SELECT count(*) FILTER (WHERE agent=%(p1)s),count(*) FROM event_subscriptions WHERE tenant=%(tenant)s '
        'AND subject=%(p0)s')
    EVENT_TRIGGER_INSERT = (
        'INSERT INTO event_subscriptions (tenant,id,subject,workspace,agent,conversation,nonce,ciphertext,limits,'
        'state,session_digest,permission_revision,created,approved,authority) VALUES (%(tenant)s,%(p0)s,%(p1)s,'
        "%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s,%(p7)s,'active',%(p8)s,%(p9)s,%(p10)s,%(p10)s,%(p11)s)")
    EVENT_TRIGGER_HOLD_UPDATE = (
        "UPDATE event_subscriptions SET state='active' WHERE tenant=%(tenant)s AND id=%(p0)s AND authority=%(p1)s "
        "AND state='active'")
    EVENT_DELIVERY_SELECT = (
        'SELECT 1 FROM event_deliveries WHERE tenant=%(tenant)s AND subscription=%(p0)s AND delivery=%(p1)s')
    EVENT_HOUR_COUNTS = (
        'SELECT count(*) FILTER (WHERE received>%(p1)s),count(*) FILTER (WHERE started>%(p1)s) '
        'FROM event_deliveries WHERE tenant=%(tenant)s AND subscription=%(p0)s')
    EVENT_WAITING_SELECT = (
        'SELECT delivery,first,joined,nonce,ciphertext FROM event_deliveries WHERE tenant=%(tenant)s '
        "AND subscription=%(p0)s AND state='waiting'")
    EVENT_JOINED_UPDATE = (
        "UPDATE event_deliveries SET state='joined',nonce=NULL,ciphertext=NULL WHERE tenant=%(tenant)s "
        "AND subscription=%(p0)s AND delivery=%(p1)s AND state='waiting'")
    EVENT_DELIVERY_INSERT = (
        'INSERT INTO event_deliveries (tenant,subscription,delivery,subject,received,first,joined,state,nonce,'
        'ciphertext) VALUES (%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s,%(p7)s,%(p8)s)')
    EVENT_STARTED_UPDATE = (
        "UPDATE event_deliveries SET state='started',started=%(p2)s,job=%(p3)s,nonce=NULL,ciphertext=NULL "
        "WHERE tenant=%(tenant)s AND subscription=%(p0)s AND delivery=%(p1)s AND state='waiting'")
    EVENT_JOB_INSERT = (
        'INSERT INTO agent_jobs (tenant,id,subject,workspace,agent,conversation,message,call,task_index,nonce,'
        'ciphertext,limits,state,run,session_digest,permission_revision,created,subscription) VALUES '
        "(%(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,'event',0,%(p6)s,%(p7)s,%(p8)s,'pending',"
        '%(p5)s,%(p9)s,%(p10)s,%(p11)s,%(p5)s)')
    # ADR 0275: an entry is stored in the transaction of its write, within the turn budget.
    DELIVERY_TURN_ENTRY_INSERT = (
        'INSERT INTO delivery_turn_entries (tenant,entry,turn,operation,round,position,digest,result_digest,'
        'outcome) SELECT %(tenant)s,%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s,%(p6)s,%(p7)s WHERE (SELECT '
        'count(*) FROM delivery_turn_entries WHERE tenant=%(tenant)s AND turn=%(p1)s)<%(p8)s ON CONFLICT '
        '(entry) DO NOTHING')
    DELIVERY_TURN_ENTRY_SELECT = (
        'SELECT digest,result_digest,outcome FROM delivery_turn_entries WHERE tenant=%(tenant)s AND '
        'entry=%(p0)s')
    DELIVERY_TURN_ENTRY_LIST = (
        'SELECT operation,round,position,digest,result_digest,outcome FROM delivery_turn_entries WHERE '
        'tenant=%(tenant)s AND turn=%(p0)s ORDER BY entry')
    AGENT_MESSAGE_ANSWERED = (
        "UPDATE agent_messages SET state='answered',reply_nonce=%(p0)s,reply_ciphertext=%(p1)s WHERE "
        "tenant=%(tenant)s AND id=%(p2)s AND state='running'")
    NOTE_SELECT = (
        'SELECT nonce,ciphertext FROM workspace_notes WHERE tenant=%(tenant)s AND subject=%(p0)s AND '
        'scope=%(p1)s AND bot=%(p2)s')
    NOTE_LIST = (
        'SELECT scope,bot,updated FROM workspace_notes WHERE tenant=%(tenant)s AND subject=%(p0)s ORDER BY '
        'scope,bot')
    NOTE_UPSERT = (
        'INSERT INTO workspace_notes (tenant,subject,scope,bot,nonce,ciphertext,updated) VALUES (%(tenant)s,'
        '%(p0)s,%(p1)s,%(p2)s,%(p3)s,%(p4)s,%(p5)s) ON CONFLICT (tenant,subject,scope,bot) DO UPDATE SET '
        'nonce=excluded.nonce,ciphertext=excluded.ciphertext,updated=excluded.updated')
    NOTE_DELETE_ALL = 'DELETE FROM workspace_notes WHERE tenant=%(tenant)s AND subject=%(p0)s'
    NOTE_DELETE = (
        'DELETE FROM workspace_notes WHERE tenant=%(tenant)s AND subject=%(p0)s AND '
        'scope=%(p1)s AND bot=%(p2)s')
    NOTE_IMPORT_SELECT = (
        'SELECT imported FROM workspace_note_imports WHERE tenant=%(tenant)s AND subject=%(p0)s')
    NOTE_IMPORT_INSERT = (
        'INSERT INTO workspace_note_imports (tenant,subject,imported) VALUES (%(tenant)s,%(p0)s,%(p1)s) ON '
        'CONFLICT (tenant,subject) DO NOTHING')
    NOTE_IMPORT_DELETE = 'DELETE FROM workspace_note_imports WHERE tenant=%(tenant)s AND subject=%(p0)s'
    PACK_DELETE = (
        'DELETE FROM packed_turns WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s')
    PACK_CLEAN_SELECT = (
        'SELECT subject,conversation,message FROM packed_turns WHERE packed_turns.tenant=%(tenant)s AND '
        'rows_removed_at IS NULL AND packed_at<%(p0)s ORDER BY packed_at LIMIT %(p1)s')
    PACK_CLEAN_DELETE = (
        'DELETE FROM content WHERE tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s AND id IN (SELECT (e.value->>0)::bigint FROM packed_turns p CROSS JOIN LATERAL '
        'jsonb_array_elements(p.directory::jsonb) e WHERE p.tenant=%(tenant)s AND p.subject=%(p0)s AND '
        'p.conversation=%(p1)s AND p.message=%(p2)s)')
    PACK_CLEAN_MARK = (
        'UPDATE packed_turns SET rows_removed_at=%(p3)s WHERE tenant=%(tenant)s AND subject=%(p0)s AND '
        'conversation=%(p1)s AND message=%(p2)s')
    # Every content row of a history page's turns, read once for the page.
    # Packed turns return their raw directory and frame via packed_turns_pkey and are
    # unpacked in Python, avoiding SQL lateral JSON expansion across the full table.
    HISTORY_CONTENT_SELECT = (
        'SELECT p1.message, NULL::text AS kind, NULL::bigint AS sequence, '
        "convert_to(p1.directory, 'UTF8') AS nonce, p1.frame AS ciphertext "
        'FROM packed_turns p1 '
        'WHERE p1.tenant=%(tenant)s AND p1.conversation=%(p1)s AND p1.subject=%(p0)s AND p1.message = ANY(%(p2)s) '
        'UNION ALL '
        'SELECT c0.message, c0.kind, c0.sequence, c0.nonce, c0.ciphertext '
        'FROM content c0 '
        'WHERE c0.tenant=%(tenant)s AND c0.conversation=%(p1)s AND c0.subject=%(p0)s AND c0.message = ANY(%(p2)s) '
        'AND (c0.kind IN ' + KEPT_KINDS + ' OR NOT EXISTS ('
        'SELECT 1 FROM packed_turns p0 WHERE p0.tenant=c0.tenant AND p0.conversation=c0.conversation '
        'AND p0.subject=c0.subject AND p0.message=c0.message '
        'AND EXISTS (SELECT 1 FROM jsonb_array_elements(p0.directory::jsonb) AS e '
        'WHERE (e.value->>0)::bigint = c0.id)))')
    MESSAGE_CONTENT_SELECT = (
        'SELECT message, kind, sequence, nonce, ciphertext FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s AND kind = ANY(%(p3)s)')
    # An append's user message, answer chunk sizes and terminal check, in one statement.
    APPEND_STATE_SELECT = (
        "SELECT kind, sequence, octet_length(ciphertext), CASE WHEN kind='user' THEN nonce END, CASE WHEN "
        "kind='user' THEN ciphertext END FROM " + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind IN ('user','answer','terminal')")
    # The nonces of a running turn's start row and record rows, for the append check state:
    # one digest of them for each append, and each one when the state is made from a whole read.
    TRANSCRIPT_ROWS_SELECT = (
        'SELECT kind, sequence, nonce FROM ' + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind IN ('agent-turn','agent-record')")
    TRANSCRIPT_TOKEN_SELECT = (
        "SELECT count(*), bool_and(octet_length(nonce)=12), sha256(string_agg(nonce, ''::bytea ORDER BY "
        "(kind='agent-record'), sequence)) FROM " + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        "message=%(p2)s AND kind IN ('agent-turn','agent-record')")
    # An agent record's insert that takes place only while the turn's rows are those that the
    # append check state holds; the check and the insert in one statement.
    AGENT_RECORD_CHECKED_INSERT = (
        'INSERT INTO content (tenant,conversation,subject,message,kind,sequence,nonce,ciphertext) SELECT '
        "%(tenant)s, %(p0)s, %(p1)s, %(p2)s, 'agent-record', %(p3)s, %(p4)s, %(p5)s WHERE (%(p6)s, true, "
        "%(p7)s) = (SELECT count(*), bool_and(octet_length(nonce)=12), sha256(string_agg(nonce, ''::bytea "
        "ORDER BY (kind='agent-record'), sequence)) FROM " + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p1)s AND conversation=%(p0)s AND '
        "message=%(p2)s AND kind IN ('agent-turn','agent-record'))")
    # A running turn's rows with the ciphertext of only the records from a start; a round read
    # sends only those, and the sequence of every record is still checked.
    MESSAGE_CONTENT_FROM_SELECT = (
        "SELECT message, kind, sequence, CASE WHEN kind <> 'agent-record' OR sequence >= %(p4)s THEN nonce "
        "END, CASE WHEN kind <> 'agent-record' OR sequence >= %(p4)s THEN ciphertext END FROM " + PACKED_CONTENT +
        ' content WHERE content.tenant=%(tenant)s AND subject=%(p0)s AND conversation=%(p1)s AND '
        'message=%(p2)s AND kind = ANY(%(p3)s)')
