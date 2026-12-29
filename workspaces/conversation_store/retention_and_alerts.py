"""Retention, turn packing, activity window, alerts, and routine problems."""

import json
import math
import time

from ..conversation_records import ConversationOperation as Op
from ..conversation_validators import assistant_scope, identifier
from ..errors import ProviderDenied
from . import _conv


class RetentionAlertsMixin:
    """Retention scans, expiry, packing, company activity, and turn alerts."""

    def expired_terminal_turns(self, cutoff, *, limit=128):
        """List completed turns for a trusted retention caller."""
        if (type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0
                or type(limit) is not int or not 1 <= limit <= 128):
            raise ProviderDenied('Invalid conversation retention window.')
        return [tuple(row) for row in self.records.execute(Op.EXPIRED_TERMINAL_TURNS_SELECT, (cutoff, limit))]

    def pack_finished_turns(self, cutoff, *, deadline, monotonic=time.monotonic):
        """ADR 0229 amendment of 2026-11-03: pack each turn that finished before
        ``cutoff`` into one record. It reads no key and decrypts nothing; each turn is
        one transaction, and the former rows stay. Returns the count packed."""
        from ..conversation_packing import TURN_BATCH, pack_frame
        if type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0:
            raise ProviderDenied('Invalid conversation pack window.')
        packed = 0
        while monotonic() < deadline:
            with self.transaction():
                mark = self.records.execute(Op.PACK_WATERMARK_SELECT).fetchone()
                first = mark is None
                at, activity = (0.0, 0) if first else (mark[0], mark[1])
                candidates = self.records.execute(Op.PACK_CANDIDATES_SELECT,
                    (cutoff, 1 if first else 0, at, at, activity, TURN_BATCH)).fetchall()
            if not candidates:
                break
            for subject, conversation, message, finished_at, activity in candidates:
                if monotonic() >= deadline:
                    return packed
                with self.transaction():
                    rows = self.records.execute(Op.PACK_ROWS_SELECT, (subject, conversation, message)).fetchall()
                    directory, frame = pack_frame([tuple(row) for row in rows])
                    self.records.execute(Op.PACK_INSERT, (conversation, subject, message, finished_at, activity,
                                                          _conv().time.time(), len(rows), directory, frame))
                packed += 1
        return packed

    def remove_packed_rows(self, cutoff, *, deadline, monotonic=time.monotonic):
        """Remove the former content rows of each turn packed before ``cutoff``.
        Only the row numbers its directory names leave, one transaction a turn; a row
        written after the pack stays. Reads no key. Returns the count of turns."""
        from ..conversation_packing import TURN_BATCH
        if type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0:
            raise ProviderDenied('Invalid conversation pack window.')
        removed = 0
        while monotonic() < deadline:
            with self.transaction():
                turns = self.records.execute(Op.PACK_CLEAN_SELECT, (cutoff, TURN_BATCH)).fetchall()
            if not turns:
                break
            for subject, conversation, message in turns:
                if monotonic() >= deadline:
                    return removed
                with self.transaction():
                    self.records.execute(Op.PACK_CLEAN_DELETE, (subject, conversation, message))
                    self.records.execute(Op.PACK_CLEAN_MARK, (subject, conversation, message, _conv().time.time()))
                removed += 1
        return removed

    def _retention_assistant_query(self, bots, cutoff):
        bots = assistant_scope(bots)
        return None if bots is None else json.dumps(sorted(bots))

    def expired_terminal_turns_page(self, cutoff, *, after=None, limit=128, assistant_bots=None):
        """Page old terminal turns beyond an operator's stable scan position."""
        if (type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0
                or type(limit) is not int or not 1 <= limit <= 128):
            raise ProviderDenied('Invalid conversation retention window.')
        if after is not None and (type(after) is not tuple or len(after) != 2
                or type(after[0]) not in (int, float) or not math.isfinite(after[0]) or after[0] < 0
                or type(after[1]) is not int or after[1] < 1):
            raise ProviderDenied('Invalid conversation retention cursor.')
        bots = self._retention_assistant_query(assistant_bots, cutoff)
        operation = Op.RETENTION_TERMINAL_PAGE if bots is None else Op.RETENTION_TERMINAL_PAGE_SCOPED
        scope = (cutoff,) if bots is None else (bots, cutoff, json.dumps(self.TURN_OPERATIONS), cutoff)
        return [tuple(row) for row in self.records.execute(operation,
            (*scope, int(after is None), 0 if after is None else after[0], 0 if after is None else after[0],
             0 if after is None else after[1], limit))]

    def expired_unfinished_turns_page(self, cutoff, *, after=None, limit=128, assistant_bots=None):
        """Page old submitted turns with no terminal, for the trusted retention caller."""
        if (type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0
                or type(limit) is not int or not 1 <= limit <= 128):
            raise ProviderDenied('Invalid conversation retention window.')
        if after is not None and (type(after) is not tuple or len(after) != 2
                or type(after[0]) not in (int, float) or not math.isfinite(after[0]) or after[0] < 0
                or type(after[1]) is not int or after[1] < 1):
            raise ProviderDenied('Invalid conversation retention cursor.')
        bots = self._retention_assistant_query(assistant_bots, cutoff)
        operation = Op.RETENTION_UNFINISHED_PAGE if bots is None else Op.RETENTION_UNFINISHED_PAGE_SCOPED
        scope = (cutoff,) if bots is None else (bots, cutoff, json.dumps(self.TURN_OPERATIONS), cutoff)
        return [tuple(row) for row in self.records.execute(operation,
            (*scope, int(after is None), 0 if after is None else after[0], 0 if after is None else after[0],
             0 if after is None else after[1], limit))]

    def conversations_with_turns(self, conversations):
        """Which of these conversation identifiers still hold a turn, under any
        subject, for the retention operator's pruning of assistant conversation
        marks. A turn that is not expired is still here. One query for a page of at most 128 identifiers."""
        if type(conversations) not in (list, tuple, set, frozenset) or len(conversations) > 128:
            raise ProviderDenied('Invalid conversation retention scope.')
        for conversation in conversations:
            identifier(conversation)
        return {row[0] for row in self.records.execute(
            Op.CONVERSATIONS_WITH_TURNS_SELECT,
            (json.dumps(sorted(conversations)),))}

    def member_turns_page(self, subject, *, after=0, limit=128):
        """One page of a deleted member's turns, with whether each one has a terminal."""
        identifier(subject)
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 128:
            raise ProviderDenied('Invalid conversation retention cursor.')
        return [tuple(row) for row in self.records.execute(Op.RETENTION_MEMBER_PAGE, (subject, after, limit))]

    def expire_terminal_turn(self, subject, conversation, message, cutoff):
        """Erase one old completed turn for the trusted retention caller.

        This trusted store primitive is not exposed as a member or guest operation.
        """
        for value in (subject, conversation, message):
            identifier(value)
        if type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0:
            raise ProviderDenied('Invalid conversation retention window.')
        with self.transaction():
            rows = self.records.execute(Op.EXPIRE_TERMINAL_TURN_SELECT,
                (subject, conversation, message, cutoff)).fetchall()
            if len(rows) != 1:
                raise ProviderDenied('Completed conversation turn is not eligible for expiry.')
            attachments = self._expire_turn_content(subject, conversation, message)
        return {'subject': subject, 'conversation': conversation, 'message': message, 'attachments': attachments}

    def expire_unfinished_turn(self, subject, conversation, message, cutoff):
        """Erase an old unterminated turn for the trusted retention caller."""
        for value in (subject, conversation, message):
            identifier(value)
        if type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0:
            raise ProviderDenied('Invalid conversation retention window.')
        target = (subject, conversation, message)
        with self.transaction():
            submitted = self.records.execute(Op.EXPIRE_UNFINISHED_TURN_SELECT,
                (*target, cutoff)).fetchall()
            terminal = self.records.execute(Op.EXPIRE_UNFINISHED_TURN_SELECT_2, target).fetchone()
            finished = self.records.execute(Op.EXPIRE_UNFINISHED_TURN_SELECT_3, target).fetchone()
            if len(submitted) != 1 or terminal is not None or finished is not None:
                raise ProviderDenied('Unfinished conversation turn is not eligible for expiry.')
            attachments = self._expire_turn_content(*target)
        return {'subject': subject, 'conversation': conversation, 'message': message, 'attachments': attachments}

    def expire_job_turn(self, subject, conversation, message):
        """ADR 0316 retention: erase a background job's hidden turn, finished or not, when its job record goes.
        None when the turn is gone already (an expiry or an erase came first). A trusted store primitive."""
        for value in (subject, conversation, message):
            identifier(value)
        with self.transaction():
            if self.records.execute(Op.TURN_CURSOR_SELECT, (subject, conversation, message)).fetchone() is None:
                return None
            return self._expire_turn_content(subject, conversation, message)

    def _expire_turn_content(self, subject, conversation, message):
        target = (subject, conversation, message)
        cursor = self.records.execute(Op.TURN_CURSOR_SELECT, target).fetchone()
        if cursor is None:
            raise ProviderDenied('Conversation cursor is unavailable.')
        self.records.execute(Op.EXPIRE_TURN_CONTENT_INSERT,
            (conversation, subject, message, cursor[0], _conv().time.time()))
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE, target)
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE_2, target)
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE_3, target)
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE_5, target)
        self.records.execute(Op.PACK_DELETE, target)  # A packed turn expires with its rows.
        # docs/editions.md decision 2g: the turn's usage record leaves with it, also in a member's erase.
        self.records.execute(Op.EXPIRE_TURN_USAGE_DELETE, target)
        # ADR 0290: a summary may hold the expired turn's content, so it expires with any turn it could cover.
        self.records.execute(Op.SUMMARY_DELETE, (conversation, subject, conversation))
        # dezk-ai/dezk#363: a kept plan may hold the expired turn's content too.
        self.records.execute(Op.PLAN_DELETE, (conversation, subject, conversation))
        if self.records.execute(Op.EXPIRE_TURN_CONTENT_SELECT_2,
                           (subject, conversation)).fetchone() is None:
            # ADR 0202 amendment: the owner's title expires with the conversation's last turn.
            self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE_6, (subject, conversation, conversation))
        self.records.execute(Op.EXPIRE_ACTIVITY_ROWS, (*target, json.dumps(self.TURN_OPERATIONS)))
        return self._expire_turn_attachments(*target)

    def _expire_turn_attachments(self, subject, conversation, message):
        """ADR 0141 slice 2: in the turn's own transaction, delete the wrapped
        key of each file the turn carried that no live message still carries.
        Without its key a file's ciphertext opens nothing; the retention run
        then removes the spool files the tombstones name."""
        target = (subject, conversation, message)
        attached = [row[0] for row in self.records.execute(Op.EXPIRE_TURN_ATTACHMENTS_SELECT, target)]
        self.records.execute(Op.EXPIRE_TURN_ATTACHMENTS_DELETE, target)
        expired = []
        for attachment in attached:
            if self.records.execute(Op.EXPIRE_TURN_ATTACHMENTS_SELECT_3,
                               (attachment,)).fetchone() is not None:
                continue
            self.records.execute(Op.EXPIRE_TURN_ATTACHMENTS_DELETE_2, (attachment, subject))
            self.records.execute(Op.EXPIRE_TURN_ATTACHMENTS_INSERT,
                            (attachment, subject, conversation, message, _conv().time.time()))
            expired.append(attachment)
        return expired

    def expired_attachment_files(self, *, after=None, limit=500):
        """The (subject, attachment) pairs retention expired and whose spool
        files no run has removed yet; a trusted operator read, never a member one."""
        rows = self.records.execute(Op.EXPIRED_ATTACHMENT_FILES_SELECT, (after, after, limit)).fetchall()
        return [tuple(row) for row in rows]

    def mark_attachment_files_removed(self, attachments):
        """Record that these tombstones' spool files are gone, so later runs do
        not scan them again; a trusted operator write."""
        attachments = [identifier(value) for value in attachments]
        if not attachments:
            return
        now = _conv().time.time()
        with self.transaction():
            self.records.executemany(Op.MARK_ATTACHMENT_FILES_REMOVED_INSERT,
                                [(attachment, now) for attachment in attachments])

    def activity_window(self, since, limit=5000):
        """ADR 0178: turn starts and finishes since a time, oldest first, each with its
        bot, for the company activity view. Metadata only: no message or target. A
        busy range keeps its newest rows and reports when older rows are omitted."""
        rows = self.records.execute(Op.ACTIVITY_WINDOW_SELECT, (float(since), int(limit) + 1)).fetchall()
        truncated = len(rows) > limit
        rows = rows[:limit][::-1]
        bots = self.bots_of([(subject, conversation) for subject, conversation, *_ in rows])
        return {'rows': [(subject, bots[(subject, conversation)], operation, outcome, at, message)
                         for subject, conversation, operation, outcome, at, message in rows],
                'limit': int(limit), 'truncated': truncated}

    def acknowledge_failure(self, subject, bot, failed_at, since):
        """ADR 0178: an Activity viewer acknowledges a failed run; the bot keeps its state.
        ``bot`` is '' for the owner's default bot. Only a failed run of that bot since
        ``since`` is acknowledged, and older acknowledgements are removed, so the table
        holds at most the window's failures (review)."""
        with self.mutation():
            identifier(subject)
            if bot:
                identifier(bot)
            failed = [row for row in self.records.execute(Op.ACKNOWLEDGE_FAILURE_SELECT,
                (subject, float(failed_at), float(since)))]
            if not any((self.bot_of(subject, conversation) or '') == (bot or '') for conversation, in failed):
                raise ProviderDenied('No such failed run.')
            self.records.execute(Op.ACKNOWLEDGE_FAILURE_DELETE, (float(since),))
            self.records.execute(Op.ACKNOWLEDGE_FAILURE_INSERT,
                (subject, bot or '', float(failed_at), _conv().time.time()))

    def acknowledged(self, since):
        return {(subject, bot or None, failed_at) for subject, bot, failed_at in self.records.execute(
            Op.ACKNOWLEDGED_SELECT, (float(since),))}

    def alert_rows(self, after, limit=200):
        """ADR 0097/0115: finished turns and bounded bot alerts for the notifier.

        ``latest`` is the last row scanned, so the cursor moves past rows that are
        not finished turns; None starts at the newest row and returns none."""
        if after is None:
            return {'latest': self.records.execute(Op.ALERT_ROWS_SELECT).fetchone()[0], 'rows': []}
        # A question or an explicit alert raises its own alert, not a second
        # finished-turn alert for the same message.
        # Walk the small alert-text table and look each activity up by key,
        # not the whole activity table.
        with self.mutation():
            self.records.execute(Op.ALERT_ROWS_DELETE,
                (_conv().time.time() - 7 * 86400,))
            scanned = self.records.execute(Op.ALERT_ROWS_SELECT_2, (after, limit)).fetchall()
            rows = []
            for row in scanned:
                if row[2] == 'turn.clarification':
                    if row[6] is not None:
                        rows.append({'id': row[0], 'subject': row[1], 'outcome': 'clarification',
                                     'conversation': row[4], 'text': row[6]})
                elif row[2] == 'turn.question':
                    # ADR 0316 amendment of 2026-12-28: background work asks its member, or no longer waits for the
                    # answer. The alert has no text: the question stays in the chat.
                    rows.append({'id': row[0], 'subject': row[1], 'outcome': f'question-{row[3]}',
                                 'conversation': row[4], 'turn': row[9]})
                elif row[2] == 'turn.paused':
                    # ADR 0131: a scheduled turn stopped at its limits; the owner is asked to continue.
                    rows.append({'id': row[0], 'subject': row[1], 'outcome': 'paused', 'conversation': row[4],
                                 **({'text': row[6]} if row[6] is not None else {})})
                elif row[2] == 'bot.alert':
                    item = {'id': row[0], 'subject': row[1], 'outcome': 'bot-requested', 'conversation': row[4]}
                    if row[6] is not None:
                        item['text'] = row[6]
                    if row[7] is not None:
                        item['markdown'] = row[7]
                    if row[8] is not None:
                        item['severity'] = row[8]
                    rows.append(item)
                elif row[2] == 'turn.finished' and not row[5]:
                    rows.append({'id': row[0], 'subject': row[1], 'outcome': row[3], 'conversation': row[4]})
            return {'latest': scanned[-1][0] if scanned else after, 'rows': rows}

    def request_bot_alert(self, subject, conversation, message, text=None, markdown=None, severity='info'):
        """Record one bounded alert for the current turn's owner."""
        if text is not None:
            from ..desktop_alert_tools import alert_text
            text = alert_text(text)
        if markdown is not None:
            from ..desktop_alert_tools import alert_markdown, markdown_preview
            markdown = alert_markdown(markdown)
            if text is None:
                text = markdown_preview(markdown)
        from ..desktop_alert_tools import alert_severity
        severity = alert_severity(severity)
        if text is None and severity != 'info':
            text = 'Your agent sent you an alert.'
        self.key(subject, 'append', conversation, message)
        with self.transaction():
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Finished turn cannot request an alert.')
            if not self.records.execute(Op.REQUEST_BOT_ALERT_SELECT, (subject, conversation, message)).fetchone():
                raise ProviderDenied('Alert turn not found.')
            if self.records.execute(Op.REQUEST_BOT_ALERT_SELECT_2,
                (subject, conversation, message)).fetchone():
                return {'queued': False, 'reason': 'already-requested'}
            self.record_activity(subject, 'bot.alert', 'requested', conversation, message)
            if text is not None or markdown is not None or severity != 'info':
                self.records.execute(Op.REQUEST_BOT_ALERT_INSERT,
                    (self._last_activity_id, text, markdown, severity))
        return {'queued': True}

    def record_routine_problem(self, subject, conversation, message, category, *, call_id=None, limit=None):
        """ADR 0313: atomically record one scheduled-turn problem report in tenant_activity,
        enforcing the per-turn cap and idempotency by call_id."""
        from ..routine_problem_tools import MAX_REPORTS_PER_TURN, problem_call_id, problem_category
        category = problem_category(category)
        if call_id is not None:
            call_id = problem_call_id(call_id)
        if limit is None:
            limit = MAX_REPORTS_PER_TURN
        if type(limit) is not int or not 1 <= limit <= MAX_REPORTS_PER_TURN:
            raise ProviderDenied('Invalid routine problem limit.')
        with self.transaction(conversation=conversation):
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Finished turn cannot report a problem.')
            if not self.records.execute(Op.REQUEST_BOT_ALERT_SELECT, (subject, conversation, message)).fetchone():
                raise ProviderDenied('Routine turn not found.')
            existing = self.records.execute(Op.ROUTINE_PROBLEM_SELECT, (subject, conversation, message)).fetchall()
            if call_id is not None:
                for index, row in enumerate(existing, 1):
                    if row[2] == call_id:
                        if row[1] != category:
                            raise ProviderDenied('Conflicting routine problem call.')
                        return {'reported': True, 'category': category, 'count': index}, False
            if len(existing) >= limit:
                return {'reported': False, 'reason': 'limit-reached'}, False
            self.record_activity(subject, 'routine.problem', category, conversation, message, target=call_id)
            return {'reported': True, 'category': category, 'count': len(existing) + 1}, True

    def routine_problems(self, subject, conversation, messages):
        """ADR 0313: closed problem counts and categories recorded in tenant_activity for each
        given message of this owner's conversation. Metadata only; needs no conversation key."""
        from ..routine_problem_tools import CATEGORIES
        from ..schedule_store import rfc3339
        subject, conversation = identifier(subject), identifier(conversation)
        unique = list(dict.fromkeys(identifier(item) for item in messages))
        if not unique:
            return {}
        rows = self.records.execute(
            Op.ROUTINE_PROBLEMS_FOR_MESSAGES, (subject, conversation, json.dumps(unique))).fetchall()
        grouped = {}
        for message, category, recorded_at in rows:
            if category not in CATEGORIES:
                continue
            entry = grouped.setdefault(message, {'count': 0, 'categories': [], 'latest': recorded_at})
            entry['count'] += 1
            if category not in entry['categories']:
                entry['categories'].append(category)
            if recorded_at > entry['latest']:
                entry['latest'] = recorded_at
        return {message: {'count': item['count'], 'categories': item['categories'], 'at': rfc3339(item['latest'])}
                for message, item in grouped.items()}

    def quiet_routine_runs(self, subject, conversation, messages):
        """ADR 0313 amendment: which of the given messages are completed runs that had nothing to report, from
        the activity record of their finish. Metadata only; needs no conversation key."""
        subject, conversation = identifier(subject), identifier(conversation)
        return {row[0] for row in self.records.execute(Op.QUIET_ROUTINE_RUNS_SELECT, (
            subject, conversation, json.dumps([identifier(item) for item in messages])))}

    # ADR 0131: the outcome of a paused scheduled turn's alert row, for each cause, and the
    # outcomes of the earlier alerts of the turn that suppress it.
    # docs/editions.md: an extension's stop of a scheduled run adds its own cause
    # (``workspaces.schedule_store.schedule_stops``, ``paused_alert_causes``).
    PAUSED_ALERT_OUTCOMES = {'limits': 'stopped', 'agent-message': 'agent-message'}
    PAUSED_ALERT_SUPPRESSED_BY = {'limits': ('stopped',), 'agent-message': ('agent-message',)}

    def paused_alert_causes(self):
        """The two tables of the paused alert causes of this edition: the open ones, with the causes of an
        extension's stop. One registry lookup, with no database query."""
        from ..schedule_store import schedule_stops
        stops = schedule_stops()
        if stops is None:
            return self.PAUSED_ALERT_OUTCOMES, self.PAUSED_ALERT_SUPPRESSED_BY
        return stops.paused_alert_causes(self.PAUSED_ALERT_OUTCOMES, self.PAUSED_ALERT_SUPPRESSED_BY)

    def record_paused_alert(self, subject, conversation, message, text, cause='limits'):
        """ADR 0131: one alert for a scheduled turn that stopped and will not
        continue, at most once for each cause; False when it was recorded already."""
        from ..desktop_alert_tools import alert_text
        outcomes, suppressed_by = self.paused_alert_causes()
        outcome = outcomes.get(cause) if isinstance(cause, str) else None
        if outcome is None:
            raise ProviderDenied('Invalid paused alert cause.')
        text = alert_text(text)
        # The schedule's standing authority reads; this writes no conversation content.
        self.key(subject, 'history', conversation)
        with self.transaction():
            earlier = suppressed_by[cause]
            if self.records.execute(Op.RECORD_PAUSED_ALERT_SELECT,
                (subject, conversation, message, json.dumps(earlier))).fetchone():
                return False
            self.record_activity(subject, 'turn.paused', outcome, conversation, message)
            self.records.execute(Op.RECORD_PAUSED_ALERT_INSERT,
                (self._last_activity_id, text, 'warning'))
            self.observe_turn(subject, conversation, message, 'paused')
        return True
