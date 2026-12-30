"""Closed bot record operations for the content service (ADR 0210).

Owner checks and row provenance stay in BotStore.
No caller supplies SQL, a table name or a storage principal.
"""
from enum import Enum, unique
from .errors import ProviderDenied

ASSISTANT_MARK_BATCH_LIMIT = 128


class BotConflict(ProviderDenied):
    """A bot record conflicts with a current immutable or unique record."""


@unique
class BotOperation(Enum):
    # The current version's name rides on the bot row, so one read gives a bot's facts and its name.
    BOT_SELECT = ('SELECT b.*, v.name AS name FROM bots b LEFT JOIN bot_versions v ON v.id = b.current_version '
                  'WHERE b.id=%s AND b.tenant=%s')
    BOT_SELECT_2 = 'SELECT 1 FROM bot_shares WHERE bot=%s AND subject=%s AND revoked IS NULL'
    ASSISTANT_KINDS_SELECT = 'SELECT id, kind FROM bots WHERE tenant=%s AND kind IS NOT NULL'
    ENSURE_ASSISTANTS_SELECT = (
        'SELECT id FROM bots WHERE tenant=%s AND subject=%s AND kind=%s AND deleted IS NULL')
    ENSURE_ASSISTANTS_INSERT = (
        'INSERT INTO bot_versions (id, bot, name, instructions, tools, model, created) VALUES '
        '(%s,%s,%s,%s,%s,NULL,%s)')
    ENSURE_ASSISTANTS_INSERT_2 = (
        'INSERT INTO bots (id, tenant, subject, workspace, current_version, is_default, created, kind) '
        'VALUES (%s,%s,%s,%s,%s,0,%s,%s)')
    NAME_OF_SELECT = (
        'SELECT v.name FROM bots b JOIN bot_versions v ON v.id = b.current_version WHERE b.id=%s AND '
        'b.tenant=%s')
    ACTIVITY_LABELS_SELECT = (
        'SELECT b.id, v.name, v.model, b.icon FROM bots b JOIN bot_versions v ON v.id = b.current_version '
        'WHERE b.tenant=%s AND b.id IN (SELECT value FROM json_array_elements_text(%s::json) AS items(value))')
    VERSION_SELECT = 'SELECT * FROM bot_versions WHERE id=%s'
    MIGRATION_INVENTORY_SELECT = (
        'SELECT DISTINCT b.id, b.subject FROM bots b\n            LEFT JOIN bot_shares s ON s.bot=b.id AND '
        's.subject=%s AND s.revoked IS NULL\n            WHERE b.tenant=%s AND b.deleted IS NULL AND '
        '(b.subject=%s OR s.subject IS NOT NULL)\n            ORDER BY b.id LIMIT 257')
    LIST_SELECT = (
        'SELECT b.id, b.subject, b.is_default, b.suspended, b.current_version, v.name, v.instructions, '
        'v.tools, v.catalog_skills,\n                   0 AS shared, b.created AS created, b.icon AS icon, '
        'b.kind AS kind, b.own_browser AS own_browser, b.job_spend_micros AS job_spend_micros\n            FROM bots b JOIN bot_versions v ON v.id = b.current_version\n           '
        ' WHERE b.tenant=%s AND b.subject=%s AND b.deleted IS NULL\n            UNION ALL\n            '
        'SELECT b.id, b.subject, b.is_default, b.suspended, b.current_version, v.name, v.instructions, '
        'v.tools, v.catalog_skills, 1 AS shared, b.created AS created, b.icon AS icon, b.kind AS kind, '
        'b.own_browser AS own_browser, b.job_spend_micros AS job_spend_micros\n      '
        '      FROM bot_shares s JOIN bots b ON b.id = s.bot JOIN bot_versions v ON v.id = '
        'b.current_version\n            WHERE s.subject=%s AND s.revoked IS NULL AND b.tenant=%s AND '
        'b.deleted IS NULL AND b.kind IS NULL\n            ORDER BY shared, is_default DESC, created')
    LIST_SELECT_2 = 'SELECT subject FROM bot_shares WHERE bot=%s AND revoked IS NULL ORDER BY created'
    DEFAULT_INSERT = (
        'INSERT INTO bot_versions (id, bot, name, instructions, tools, model, created) VALUES '
        '(%s,%s,%s,%s,NULL,NULL,%s)')
    DEFAULT_INSERT_2 = (
        'INSERT INTO bots (id, tenant, subject, workspace, current_version, is_default, created) VALUES '
        '(%s,%s,%s,%s,%s,1,%s)')
    DEFAULT_SELECT = 'SELECT id FROM bots WHERE tenant=%s AND subject=%s AND is_default=1 AND deleted IS NULL'
    DEFAULT_SELECT_2 = 'SELECT 1 FROM bot_versions WHERE id=%s'
    CREATE_INSERT = (
        'INSERT INTO bot_versions (id, bot, name, instructions, tools, model, created, catalog_skills) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)')
    CREATE_INSERT_2 = (
        'INSERT INTO bots (id, tenant, subject, workspace, current_version, is_default, created, icon) '
        'VALUES (%s,%s,%s,%s,%s,0,%s,%s)')
    UPDATE_UPDATE = 'UPDATE bots SET icon=%s WHERE id=%s'
    UPDATE_UPDATE_2 = 'UPDATE bots SET current_version=%s WHERE id=%s'
    OWN_BROWSER_UPDATE = 'UPDATE bots SET own_browser=%s WHERE id=%s'
    JOB_SPEND_UPDATE = 'UPDATE bots SET job_spend_micros=%s WHERE id=%s'
    PROPOSE_INSTRUCTIONS_UPDATE = (
        "UPDATE bot_instruction_proposals SET state='superseded', decided=%s\n                WHERE bot=%s "
        "AND state='pending' AND LEFT(instructions, 1) != %s ")
    PROPOSE_CREATE_COUNT_SELECT = (
        "SELECT COUNT(*) AS count FROM bot_instruction_proposals\n                WHERE tenant=%s AND "
        "subject=%s AND state='pending' AND LEFT(instructions, 1) = %s AND created > %s")
    PROPOSE_INSTRUCTIONS_INSERT = (
        'INSERT INTO bot_instruction_proposals (id, bot, tenant, subject, base_version,\n                '
        "instructions, reason, conversation, state, created) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending',%s)")
    PROPOSAL_SELECT = 'SELECT * FROM bot_instruction_proposals WHERE id=%s AND tenant=%s AND subject=%s'
    INSTRUCTION_PROPOSAL_SELECT = 'SELECT current_version, deleted FROM bots WHERE id=%s'
    DECIDE_INSTRUCTION_PROPOSAL_UPDATE = (
        'UPDATE bot_instruction_proposals SET state=%s, decided=%s, applied_version=%s\n                '
        "WHERE id=%s AND state='pending' ")
    DECIDE_INSTRUCTION_PROPOSAL_INSERT = (
        'INSERT INTO bot_versions (id, bot, name, instructions, tools, model, created, catalog_skills)\n     '
        '               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)')
    DECIDE_INSTRUCTION_PROPOSAL_SELECT = 'SELECT current_version FROM bots WHERE id=%s'
    PROPOSAL_OUTCOMES_SELECT = (
        'SELECT announced_message, state, instructions FROM bot_instruction_proposals\n                WHERE tenant=%s AND '
        'subject=%s AND conversation=%s AND announced_message IS NOT NULL\n                ORDER BY decided, '
        'id')
    PROPOSAL_OUTCOMES_UPDATE = (
        'UPDATE bot_instruction_proposals SET announced_message=%s\n                    WHERE tenant=%s AND '
        "subject=%s AND conversation=%s AND state IN ('approved','declined')\n                    AND "
        'announced_message IS NULL')
    PROPOSAL_OUTCOMES_WAITING_SELECT = (
        'SELECT 1 FROM bot_instruction_proposals WHERE tenant=%s AND subject=%s AND conversation=%s AND '
        "state IN ('approved','declined') AND announced_message IS NULL LIMIT 1")
    SHARE_INSERT = (
        'INSERT INTO bot_shares (bot, subject, created, revoked) VALUES (%s,%s,%s,NULL) ON CONFLICT (bot, '
        'subject) DO UPDATE SET created=excluded.created, revoked=NULL')
    UNSHARE_UPDATE = 'UPDATE bot_shares SET revoked=%s WHERE bot=%s AND subject=%s AND revoked IS NULL'
    SUSPEND_UPDATE = 'UPDATE bots SET suspended=COALESCE(suspended, %s) WHERE id=%s'
    RESUME_UPDATE = 'UPDATE bots SET suspended=NULL WHERE id=%s'
    DELETE_UPDATE = 'UPDATE bots SET deleted=%s WHERE id=%s'
    ASSISTANT_ROW_SELECT = 'SELECT * FROM assistant_calls WHERE call=%s AND tenant=%s AND subject=%s'
    ASSISTANT_MARKS_SELECT = (
        'SELECT outside, closed FROM assistant_conversations WHERE conversation=%s AND tenant=%s AND '
        'subject=%s')
    ASSISTANT_CLOSED_SELECT = (
        'SELECT conversation FROM assistant_conversations WHERE tenant=%s AND subject=%s AND closed=1')
    ASSISTANT_CLOSED_AMONG_SELECT = (
        'SELECT conversation FROM assistant_conversations WHERE tenant=%s AND subject=%s AND closed=1 AND '
        'conversation IN (SELECT value FROM json_array_elements_text(%s::json) AS items(value))')
    MARK_INSERT = (
        'INSERT INTO assistant_conversations (conversation, tenant, subject, outside, closed, updated) '
        'VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (conversation) DO UPDATE SET outside=excluded.outside, '
        'closed=excluded.closed, updated=excluded.updated')
    MARK_SELECT = 'SELECT tenant, subject, outside, closed FROM assistant_conversations WHERE conversation=%s'
    ASSISTANT_MARKS_PAGE_SELECT = (
        'SELECT conversation, updated FROM assistant_conversations WHERE tenant=%s AND (%s::text IS NULL OR '
        'conversation>%s) ORDER BY conversation LIMIT %s')
    ASSISTANT_FORGET_MARKS_DELETE = ('DELETE FROM assistant_conversations WHERE ' + ' OR '.join(
        ['(conversation=%s AND updated=%s AND tenant=%s)'] * ASSISTANT_MARK_BATCH_LIMIT) + ' RETURNING conversation')
    ASSISTANT_RECORD_INSERT = (
        'INSERT INTO assistant_calls (call, tenant, subject, bot, conversation, run, kind, name, event, key, '
        "state, answer, deadline_ms, created) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending',NULL,%s,%s)")
    ASSISTANT_RECORD_SELECT = 'SELECT * FROM assistant_calls WHERE call=%s'
    ASSISTANT_STATE_UPDATE = "UPDATE assistant_calls SET state='expired' WHERE call=%s AND state='pending'"
    ASSISTANT_PENDING_SELECT = (
        'SELECT * FROM assistant_calls WHERE tenant=%s AND subject=%s AND state=%s ORDER BY created, call '
        'LIMIT 16')
    ASSISTANT_ACCEPT_UPDATE = (
        "UPDATE assistant_calls SET state='answered', answer=%s WHERE call=%s AND state='pending'")
    ASSISTANT_FAIL_UPDATE = "UPDATE assistant_calls SET state='failed' WHERE call=%s AND state='pending'"
    ASSISTANT_PURGE_DELETE = 'DELETE FROM assistant_calls WHERE created < %s'
    ERASE_BOTS_SELECT = (
        'SELECT b.id, EXISTS (SELECT 1 FROM bot_shares s WHERE s.bot=b.id AND s.revoked IS NULL) AS shared '
        'FROM bots b WHERE b.tenant=%s AND b.subject=%s ORDER BY b.id')
    ERASE_VERSIONS_UPDATE = (
        "UPDATE bot_versions SET name=%s, instructions='', tools=NULL WHERE bot=%s AND NOT (name=%s AND "
        "instructions='' AND tools IS NULL)")
    ERASE_BOT_UPDATE = 'UPDATE bots SET deleted=COALESCE(deleted, %s), icon=NULL WHERE id=%s'
    ERASE_PROPOSALS_DELETE = 'DELETE FROM bot_instruction_proposals WHERE tenant=%s AND subject=%s'
    ERASE_SHARES_UPDATE = (
        'UPDATE bot_shares SET revoked=%s WHERE subject=%s AND revoked IS NULL AND bot IN (SELECT id FROM '
        'bots WHERE tenant=%s)')
    ERASE_CALLS_DELETE = 'DELETE FROM assistant_calls WHERE tenant=%s AND subject=%s'
    ERASE_MARKS_DELETE = 'DELETE FROM assistant_conversations WHERE tenant=%s AND subject=%s'
    ERASE_AGENT_MESSAGES_DELETE = 'DELETE FROM agent_messages WHERE tenant=%s AND subject=%s'
    DELETE_AGENT_MESSAGES = 'DELETE FROM agent_messages WHERE tenant=%s AND (sender_bot=%s OR target_bot=%s)'
