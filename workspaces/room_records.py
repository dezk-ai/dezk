"""Closed room records; clients never supply SQL or a storage principal."""
from enum import Enum, unique
from .errors import ProviderDenied


class RoomConflict(ProviderDenied):
    """A room record conflicts with an immutable or unique record."""


@unique
class RoomOperation(Enum):
    FIRE_ADVANCE = 'UPDATE routines SET due=%s WHERE id=%s'
    FIRE_END = "UPDATE routines SET state='ended', reason='done', ended_at=%s WHERE id=%s"
    FIRE_MISSED = "UPDATE routines SET state='ended', reason='missed', ended_at=%s WHERE id=%s"
    UPLOAD_READ = 'SELECT room,room_bot,tenant,owner,received FROM room_uploads WHERE id=%s'
    UPLOAD_USAGE = 'SELECT count(*),coalesce(sum(received),0) FROM room_uploads u WHERE u.tenant=%s'
    UPLOAD_USAGE_OWNER = (
        'SELECT count(*),coalesce(sum(received),0) FROM room_uploads u WHERE u.tenant=%s AND u.owner=%s')
    UPLOAD_PROGRESS = 'UPDATE room_uploads SET received=%(received)s WHERE id=%(upload)s'
    ALERT_ROUTINE = 'SELECT * FROM routines WHERE id=%s'
    ALERT_RELAY = 'SELECT * FROM relays WHERE id=%s'
    SYNC_CONFLICT = (
        'SELECT id FROM rooms WHERE tenant<>%s AND id IN (SELECT value FROM '
        'json_array_elements_text(%s::json) AS items(value)) LIMIT 1')
    SYNC_DELETE = (
        'DELETE FROM rooms WHERE tenant=%s AND id NOT IN (SELECT value FROM '
        'json_array_elements_text(%s::json) AS items(value))')
    SYNC_DELETE_2 = (
        'DELETE FROM room_files WHERE tenant=%s AND room NOT IN (SELECT value FROM '
        'json_array_elements_text(%s::json) AS items(value))')
    SYNC_DELETE_3 = (
        'DELETE FROM room_contexts WHERE tenant=%s AND room NOT IN (SELECT value FROM '
        'json_array_elements_text(%s::json) AS items(value))')
    SYNC_DELETE_4 = (
        'DELETE FROM room_contexts WHERE room=%s AND room_bot NOT IN (SELECT value FROM '
        'json_array_elements_text(%s::json) AS items(value))')
    SYNC_DELETE_5 = (
        "DELETE FROM room_files WHERE room=%s AND author_kind='context' AND author NOT IN (SELECT value FROM "
        'json_array_elements_text(%s::json) AS items(value))')
    SYNC_INSERT = (
        'INSERT INTO rooms(id,tenant,name,visibility,instructions,instructions_version,members,bots,synced) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET '
        'name=excluded.name,visibility=excluded.visibility,instructions=excluded.instructions,instructions_version=excluded.instructions_version,members=excluded.members,bots=excluded.bots,synced=excluded.synced '
        'WHERE rooms.tenant=excluded.tenant')
    SYNC_SELECT = (
        'SELECT id,name FROM rooms WHERE tenant=%s AND id NOT IN (SELECT value FROM '
        'json_array_elements_text(%s::json) AS items(value))')
    SYNC_SELECT_2 = "SELECT * FROM routines WHERE tenant=%s AND state!='ended'"
    SYNC_SELECT_3 = "SELECT * FROM relays WHERE tenant=%s AND state!='ended'"
    ROOM_SELECT = 'SELECT * FROM rooms WHERE id=%s AND tenant=%s'
    VISIBLE_SELECT = 'SELECT * FROM rooms WHERE tenant=%s ORDER BY name'
    TURNS_USED_SELECT = 'SELECT owner, count(*) FROM turns WHERE room=%s AND created>%s GROUP BY owner'
    REVIEWS_SELECT = (
        'SELECT t.id, t.room, t.bot_name, t.created, r.name, r.members FROM turns t\n                JOIN '
        'rooms r ON r.id = t.room AND r.tenant = t.tenant\n                WHERE t.tenant=%s AND t.owner=%s '
        "AND t.state='consent' ORDER BY t.created")
    HISTORY_SELECT = 'SELECT * FROM posts WHERE room=%s ORDER BY sequence DESC'
    HISTORY_SELECT_2 = (
        'SELECT id,sources_read FROM turns WHERE id IN (SELECT value FROM json_array_elements_text(%s::json) '
        'AS items(value))')
    HISTORY_SELECT_3 = (
        "SELECT * FROM routines WHERE room=%s AND (state!='ended' OR ended_at>%s) ORDER BY created")
    PENDING_SELECT = (
        "SELECT * FROM turns WHERE room=%s AND state IN ('requested','bound','running','consent') ORDER BY "
        'created')
    PENDING_SELECT_2 = "SELECT name FROM room_files WHERE turn=%s AND state='staged' ORDER BY name"
    WRITE_POST_INSERT = (
        'INSERT INTO posts (id, room, sequence, tenant, author_kind, author, author_name, text,\n            '
        'audience, created, request, shared_from, reply_to, shared_routine) VALUES '
        '(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)')
    WRITE_POST_SELECT = 'SELECT COALESCE(MAX(sequence), -1) + 1 FROM posts WHERE room=%s'
    WRITE_POST_SELECT_2 = 'SELECT * FROM posts WHERE id=%s'
    BOT_POST_UPDATE = 'UPDATE posts SET turn=%s WHERE id=%s'
    BOT_POST_UPDATE_2 = 'UPDATE posts SET files=%s, text=text||%s WHERE id=%s'
    POST_UPDATE = 'UPDATE posts SET quoted=%s WHERE id=%s'
    POST_INSERT = (
        'INSERT INTO '
        'turns(id,room,tenant,post,room_bot,owner,bot,bot_name,asker,state,created,instructions_version,profile,profile_version,context_version,position) '
        'VALUES '
        "(%(id)s,%(room)s,%(tenant)s,%(post)s,%(room_bot)s,%(owner)s,%(bot)s,%(bot_name)s,%(asker)s,'requested',%(created)s,%(instructions_version)s,%(profile)s,%(profile_version)s,%(context_version)s,%(position)s)")
    POST_SELECT = 'SELECT * FROM posts WHERE room=%s AND request=%s'
    POST_SELECT_2 = 'SELECT id,room_bot FROM turns WHERE post=%s ORDER BY position,id'
    POST_SELECT_3 = "SELECT * FROM posts WHERE id=%s AND room=%s AND author_kind='bot'"
    LIVE_FILES_SELECT = (
        'SELECT name,type,size,sha256,author_kind,author,author_name,updated FROM room_files WHERE room=%s '
        "AND state='live' ORDER BY name")
    FILE_PART_SELECT = (
        'SELECT name,type,size,sha256,author_kind,author,author_name,updated, substr(data,%s,%s) AS data '
        "FROM room_files WHERE room=%s AND name=%s AND state='live'")
    FILE_PART_SELECT_2 = 'SELECT audience, files FROM posts WHERE id=%s AND room=%s'
    FITS_SELECT = "SELECT COALESCE(SUM(size),0) FROM room_files WHERE room=%s AND state='live'"
    PUT_LIVE_DELETE = "DELETE FROM room_files WHERE room=%s AND name=%s AND state='live'"
    PUT_LIVE_INSERT = (
        'INSERT INTO room_files (id, room, tenant, name, type, size, sha256, data, author_kind,\n            '
        "author, author_name, state, turn, updated) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'live',NULL,%s)")
    PUBLISH_FILES_SELECT = "SELECT * FROM room_files WHERE turn=%s AND state='staged' ORDER BY name"
    PUBLISH_FILES_DELETE = 'DELETE FROM room_files WHERE id=%s'
    PUBLISH_FILES_UPDATE = "UPDATE room_files SET state='live', turn=NULL, updated=%s WHERE id=%s"
    PUBLISH_FILES_SELECT_2 = (
        "SELECT size,author_kind,sha256 FROM room_files WHERE room=%s AND name=%s AND state='live'")
    RUNNING_TURN_SELECT = "SELECT * FROM turns WHERE id=%s AND state='running'"
    ERASE_ROUTINES_UPDATE = "UPDATE routines SET prompt='' WHERE tenant=%s AND owner=%s AND state='ended'"
    ERASE_ALERTS_DELETE = 'DELETE FROM routine_alerts WHERE tenant=%s AND owner=%s'
    TURN_FILES_SELECT = "SELECT * FROM room_files WHERE turn=%s AND state='staged'"
    TURN_FILE_READ_SELECT = "SELECT * FROM room_files WHERE turn=%s AND name=%s AND state='staged'"
    TURN_FILE_READ_SELECT_2 = "SELECT * FROM room_files WHERE room=%s AND name=%s AND state='live'"
    TURN_FILE_WRITE_DELETE = "DELETE FROM room_files WHERE turn=%s AND name=%s AND state='staged'"
    TURN_FILE_WRITE_INSERT = (
        'INSERT INTO room_files (id, room, tenant, name, type, size, sha256, data, author_kind,\n            '
        '    author, author_name, state, turn, updated, base) VALUES '
        "(%s,%s,%s,%s,%s,%s,%s,%s,'bot',%s,%s,'staged',%s,%s,%s)")
    TURN_FILE_WRITE_SELECT = (
        "SELECT COALESCE(SUM(size),0), COUNT(*) FROM room_files WHERE turn=%s AND state='staged' AND name!=%s")
    TURN_FILE_WRITE_SELECT_2 = (
        "SELECT COUNT(*) FROM room_files s WHERE s.turn=%s AND s.state='staged' AND s.name!=%s AND NOT "
        "EXISTS (SELECT 1 FROM room_files l WHERE l.room=s.room AND l.name=s.name AND l.state='live')")
    SET_CONTEXT_INSERT = (
        'INSERT INTO room_contexts(room,room_bot,tenant,owner,notes,version,updated) VALUES '
        '(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(room,room_bot) DO UPDATE SET '
        'notes=excluded.notes,version=excluded.version,updated=excluded.updated WHERE '
        'room_contexts.tenant=excluded.tenant AND room_contexts.owner=excluded.owner')
    SET_CONTEXT_SELECT = 'SELECT version FROM room_contexts WHERE room=%s AND room_bot=%s'
    UPLOAD_CHUNK_DELETE = (
        'DELETE FROM room_upload_chunks WHERE upload IN (SELECT id FROM room_uploads WHERE created<%s)')
    UPLOAD_CHUNK_DELETE_2 = 'DELETE FROM room_uploads WHERE created<%s'
    UPLOAD_CHUNK_INSERT = 'INSERT INTO room_upload_chunks(upload,"offset",data) VALUES (%s,%s,%s)'
    UPLOAD_CHUNK_INSERT_2 = (
        'INSERT INTO room_uploads(id,room,room_bot,tenant,owner,data,created) VALUES (%s,%s,%s,%s,%s,%s,%s)')
    TAKE_UPLOAD_SELECT = 'SELECT "offset",data FROM room_upload_chunks WHERE upload=%s ORDER BY "offset"'
    TAKE_UPLOAD_SELECT_2 = (
        'SELECT data FROM room_uploads WHERE id=%s AND room=%s AND room_bot=%s AND tenant=%s AND owner=%s')
    ADD_CONTEXT_FILE_DELETE = 'DELETE FROM room_upload_chunks WHERE upload=%s'
    ADD_CONTEXT_FILE_DELETE_2 = 'DELETE FROM room_uploads WHERE id=%s'
    ADD_CONTEXT_FILE_SELECT = (
        "SELECT size,author_kind,author FROM room_files WHERE room=%s AND name=%s AND state='live'")
    ADD_CONTEXT_FILE_SELECT_2 = 'SELECT version, notes FROM room_contexts WHERE room=%s AND room_bot=%s'
    REMOVE_CONTEXT_FILE_UPDATE = (
        'UPDATE room_contexts SET version=version+1, updated=%s WHERE room=%s AND room_bot=%s')
    REMOVE_CONTEXT_FILE_DELETE = (
        "DELETE FROM room_files WHERE room=%s AND name=%s AND state='live' AND author_kind='context' AND "
        'author=%s')
    CONTEXTS_SELECT = 'SELECT * FROM room_contexts WHERE room=%s'
    STANDING_SELECT = (
        "SELECT * FROM turns\n            WHERE state IN ('requested','bound','running') OR (state IN "
        "('consent','answered','failed') AND decided > %s)\n            ORDER BY created")
    EXPIRE_STALE_SELECT = (
        "SELECT id FROM turns WHERE state IN ('requested','bound','running') AND created < %s")
    BIND_UPDATE = (
        'UPDATE turns SET authority_digest=%s, workspace=%s,\n                state=CASE WHEN '
        "state='requested' THEN 'bound' ELSE state END WHERE id=%s")
    BIND_SELECT = 'SELECT * FROM turns WHERE id=%s'
    DUE_SELECT = "SELECT * FROM turns WHERE state='bound' AND authority_digest IS NOT NULL ORDER BY created"
    FINISHED_WORKSPACES_SELECT = (
        "SELECT * FROM turns WHERE state IN ('consent','answered','failed') AND workspace IS NOT NULL AND "
        'decided > %s AND workspace NOT IN (SELECT workspace FROM turns WHERE state IN '
        "('requested','bound','running') AND workspace IS NOT NULL) ORDER BY decided")
    TURN_BY_MESSAGE_SELECT = 'SELECT * FROM turns WHERE message=%s'
    TURN_FOR_SELECT = 'SELECT * FROM turns WHERE conversation=%s AND message=%s'
    WOKEN_UPDATE = (
        "UPDATE turns SET state='running', conversation=%s, message=%s\n                WHERE id=%s AND "
        "state='bound' ")
    PROMPT_SELECT = 'SELECT quoted FROM posts WHERE id=%s'
    PROMPT_SELECT_2 = (
        'SELECT * FROM posts WHERE room=%s AND sequence<=(SELECT sequence FROM posts WHERE id=%s) ORDER BY '
        'sequence DESC')
    PROMPT_SELECT_3 = 'SELECT * FROM posts WHERE id=%s AND room=%s'
    ANSWERED_UPDATE = "UPDATE turns SET state='answered', decided=%s WHERE id=%s"
    ANSWERED_SELECT = 'SELECT * FROM rooms WHERE id=%s'
    AWAIT_CONSENT_UPDATE = (
        "UPDATE turns SET state='consent', answer=%s, audience=%s, decided=%s, sources_read=%s WHERE id=%s")
    CONSENT_UPDATE = "UPDATE turns SET state='failed', decided=%s, reason='declined' WHERE id=%s"
    CONSENT_DELETE = "DELETE FROM room_files WHERE turn=%s AND state='staged'"
    CONSENT_UPDATE_2 = 'UPDATE turns SET audience=%s, decided=%s WHERE id=%s'
    CONSENT_SELECT = "SELECT * FROM turns WHERE id=%s AND tenant=%s AND state='consent'"
    FAILED_UPDATE = "UPDATE turns SET state='failed', decided=%s, reason=%s WHERE id=%s"
    FAILED_SELECT = "SELECT * FROM turns WHERE id=%s AND state IN ('requested','bound','running','consent')"
    FOLLOW_UPDATE = 'UPDATE routines SET state=%s, reason=%s, ended_at=%s WHERE id=%s'
    PROPOSE_ROUTINE_INSERT = (
        'INSERT INTO routines (id, room, tenant, room_bot, owner, bot, bot_name, creator,\n                '
        'proposer_turn, prompt, due, every, until, timezone, calendar, state, created, run_check)\n                '
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'approval',%s,%s)")
    PROPOSE_ROUTINE_SELECT = "SELECT count(*) FROM routines WHERE room=%s AND state!='ended'"
    ROUTINES_SELECT = (
        "SELECT * FROM routines WHERE room=%s AND state='ended' AND ended_at>%s ORDER BY ended_at DESC")
    ROUTINES_SELECT_2 = "SELECT * FROM routines WHERE room=%s AND state!='ended' ORDER BY created"
    ROUTINE_DECISION_UPDATE = (
        "UPDATE routines SET state='active', reason=NULL, approved_at=%s, approved_audience=%s,\n            "
        '    approved_profile=%s, approved_profile_version=%s, due=%s WHERE id=%s')
    ROUTINE_DECISION_UPDATE_2 = (
        "UPDATE routines SET state='ended', reason='canceled', ended_at=%s WHERE id=%s")
    ROUTINE_DECISION_UPDATE_3 = (
        "UPDATE routines SET state='ended', reason='declined', ended_at=%s WHERE id=%s")
    ROUTINE_DECISION_UPDATE_4 = "UPDATE routines SET state='ended', reason=%s, ended_at=%s WHERE id=%s"
    ROUTINE_DECISION_SELECT = (
        "SELECT * FROM routines WHERE id=%s AND room=%s AND tenant=%s AND state!='ended'")
    FIRE_DUE_INSERT = (
        'INSERT INTO turns (id, room, tenant, post, room_bot, owner, bot, bot_name, asker,\n                 '
        '   state, created, instructions_version, profile, profile_version, routine, context_version)\n      '
        "              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'requested',%s,%s,%s,%s,%s,%s)")
    FIRE_DUE_UPDATE = 'UPDATE routines SET fired_count=fired_count+1, last_turn=%s WHERE id=%s'
    # ADR 0042, amendment of 2026-12-28: the check before a run (``workspaces.routine_checks``).
    ROUTINE_CHECK_UPDATE = 'UPDATE routines SET run_check=%s WHERE id=%s'
    ROUTINE_CHECK_SELECT = (
        "SELECT author_kind, turn, audience FROM posts WHERE room=%s AND sequence>%s AND author_kind IN ('member','bot')")
    FIRE_DUE_SELECT = "SELECT * FROM routines WHERE state='active' AND due<=%s ORDER BY due"
    FIRE_DUE_SELECT_2 = 'SELECT state FROM turns WHERE id=%s'
    FIRE_DUE_SELECT_3 = 'SELECT count(*) FROM turns WHERE room=%s AND owner=%s AND created>%s'
    ANSWER_ROUTINE_UPDATE = "UPDATE turns SET state='failed', decided=%s, reason='routine-ended' WHERE id=%s"
    ANSWER_ROUTINE_UPDATE_2 = "UPDATE routines SET state='paused', reason=%s WHERE id=%s"
    ALERT_TRANSITION_INSERT = (
        'INSERT INTO routine_alerts (tenant, owner, routine, state, text, conversation, created)\n           '
        "     VALUES (%s,%s,%s,'paused',%s,%s,%s)")
    ALERT_TRANSITION_SELECT = 'SELECT state FROM routine_alerts WHERE routine=%s ORDER BY id DESC LIMIT 1'
    ALERT_TRANSITION_INSERT_2 = (
        'INSERT INTO routine_alerts (tenant, owner, routine, state, created)\n                VALUES '
        "(%s,%s,%s,'resolved',%s)")
    ALERT_TRANSITION_SELECT_2 = 'SELECT name FROM rooms WHERE id=%s AND tenant=%s'
    ENDED_ALERT_INSERT = (
        'INSERT INTO routine_alerts (tenant, owner, routine, state, text, conversation, created)\n           '
        " VALUES (%s,%s,%s,'ended',%s,%s,%s)")
    ALERT_ROWS_DELETE = (
        "DELETE FROM routine_alerts WHERE created<%s AND NOT (state='paused' AND id=(\n            SELECT "
        'MAX(id) FROM routine_alerts latest WHERE latest.routine=routine_alerts.routine))')
    ALERT_ROWS_SELECT = 'SELECT * FROM routine_alerts WHERE tenant=%s AND id>%s ORDER BY id LIMIT %s'
    ALERT_ROWS_SELECT_2 = 'SELECT COALESCE(MAX(id), 0) FROM routine_alerts WHERE tenant=%s'
    PROPOSE_RELAY_INSERT = (
        'INSERT INTO relays (id, room, tenant, owner, conversation, bot_name, state, created,\n              '
        "  routine_name) VALUES (%s,%s,%s,%s,%s,%s,'approval',%s,%s)")
    PROPOSE_RELAY_SELECT = "SELECT count(*) FROM relays WHERE tenant=%s AND owner=%s AND state!='ended'"
    FOLLOW_RELAY_UPDATE = 'UPDATE relays SET state=%s, reason=%s, ended_at=%s WHERE id=%s'
    RELAY_VIEW_SELECT = 'SELECT * FROM relays WHERE id=%s AND tenant=%s AND owner=%s'
    OPEN_RELAYS_SELECT = "SELECT id FROM relays WHERE state!='ended'"
    RELAY_STATE_SELECT = 'SELECT state FROM relays WHERE id=%s'
    RELAY_DECISION_UPDATE = (
        "UPDATE relays SET state='active', reason=NULL, approved_at=%s, approved_audience=%s WHERE id=%s")
    RELAY_DECISION_UPDATE_2 = "UPDATE relays SET state='ended', reason='canceled', ended_at=%s WHERE id=%s"
    RELAY_DECISION_SELECT = "SELECT * FROM relays WHERE id=%s AND tenant=%s AND owner=%s AND state!='ended'"
    RELAY_NAMED_UPDATE = 'UPDATE relays SET routine_name=%s WHERE id=%s'
    END_RELAY_UPDATE = (
        "UPDATE relays SET state='ended', reason=%s, ended_at=%s WHERE id=%s AND state!='ended'")
    RELAY_POST_UPDATE = 'UPDATE relays SET posted_count=posted_count+1 WHERE id=%s'
    RELAY_POST_SELECT = "SELECT * FROM relays WHERE id=%s AND state='active'"
    RELAY_ROOM_NAME_SELECT = (
        'SELECT r.name FROM relays l JOIN rooms r ON r.id=l.room AND r.tenant=l.tenant WHERE l.id=%s AND '
        "l.state!='ended'")
    AGENT_NAMES_SELECT = 'SELECT room_bot, bot_name FROM turns WHERE room=%s ORDER BY created, id'
    TURN_POST_SELECT = 'SELECT post FROM turns WHERE id=%s'
