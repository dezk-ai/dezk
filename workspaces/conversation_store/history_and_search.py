"""Conversation lifecycle, listing, summaries, search, and history reads."""

import json
import time

from cryptography.exceptions import InvalidTag

from ..citation_evidence import details_checked
from ..connector_completion import silent_run
from ..conversation_records import ConversationOperation as Op
from ..conversation_validators import (
    CONTEXT_PERCENT_LIMIT,
    SEARCH_CURSOR_TOP,
    context_tokens_checked,
    conversation_query_checked,
    conversation_title_checked,
    cut_chunks,
    identifier,
    job_reports_quiet,
    published_answer,
    search_cursor_checked,
    search_snippet,
    source_details,
    verification_checked,
)
from ..errors import ProviderDenied
from ..search_words import SearchWords
from . import _conv


def _apply_turn_marks(store, cipher, subject, conversation, message, turn, chunks, stored, marks, *, include_details):
    """Apply optional per-turn marks (correction, compaction, next-steps cut, set-aside, working, context, failure)."""
    if 'correction' in marks:
        turn['corrected'] = store._correction(cipher, subject, conversation, message, turn['outcome'])
    if 'compacted' in marks and include_details:
        # ADR 0290: this turn summarized the conversation's earlier messages; the member sees a notice.
        turn['compacted'] = True
    if 'remembered' in marks and include_details:
        # ADR 0317: what this turn saved from the member's messages; the member sees it and can undo it.
        # A malformed or future-schema row skips only the notice instead of failing the history read.
        try:
            turn['remembered'] = store.remembered(cipher, subject, conversation, message)['facts']
        except ProviderDenied:
            pass
    # Correction has its own round-limit contract. Other marks retain their old outcomes.
    if turn['outcome'] not in ('completed', 'unverified', 'failed'):
        marks = set()
    if 'next_steps' in marks:
        # ADR 0178: a stored answer ends where its next-steps block began. The owner removed
        # next steps on 2026-11-17; turns recorded before that still hold the block and its mark.
        proposal = store.read(cipher, subject, conversation, message, 'next_steps', 0)
        if (not isinstance(proposal, dict) or set(proposal) != {'at', 'steps'} or type(proposal['at']) is not int
                or not 0 <= proposal['at'] <= len(''.join(chunks))):
            raise ProviderDenied('Invalid next-steps content.')
        chunks = cut_chunks(chunks, proposal['at'])
        turn['chunks'] = chunks
    if 'set_aside' in marks:
        set_aside = store.read(cipher, subject, conversation, message, 'set_aside', 0)
        if (not isinstance(set_aside, dict) or set(set_aside) not in ({'chunks'}, {'chunks', 'restarted'})
                or type(set_aside['chunks']) is not int or not 1 <= set_aside['chunks'] < stored
                or set_aside.get('restarted', True) is not True):
            raise ProviderDenied('Invalid set-aside content.')
        # A next-steps cut may leave no answer after the set-aside part; then nothing is set aside.
        if set_aside['chunks'] < len(chunks):
            turn['set_aside'] = set_aside['chunks']
            if set_aside.get('restarted'):
                # The draft is an answer that a broken reply stream interrupted.
                turn['answer_restarted'] = True
    if 'working' in marks:
        working = store.read(cipher, subject, conversation, message, 'working', 0)
        if (not isinstance(working, dict) or set(working) != {'chunks'} or type(working['chunks']) is not int
                or not 1 <= working['chunks'] < stored):
            raise ProviderDenied('Invalid working content.')
        # As for set-aside text: a next-steps cut may leave no answer after it.
        if working['chunks'] < len(chunks):
            turn['working'] = working['chunks']
    if 'context_fill' in marks and include_details:
        # The chat shows how full the latest turn's history was before a summary.
        fill = store.read(cipher, subject, conversation, message, 'context_fill', 0)
        if (not isinstance(fill, dict) or set(fill) - {'tokens'} != {'percent'} or type(fill['percent']) is not int
                or not 0 <= fill['percent'] <= CONTEXT_PERCENT_LIMIT):
            raise ProviderDenied('Invalid context content.')
        turn['context_percent'] = fill['percent']
        if 'tokens' in fill:
            # The pill's tokens; a turn finished before them has only its percent.
            turn['context_tokens'] = context_tokens_checked(fill['tokens'])
    if 'failure' in marks:
        from ..denials import CATALOG
        failure = store.read(cipher, subject, conversation, message, 'failure', 0)
        if not isinstance(failure, dict) or set(failure) != {'code'} or failure['code'] not in CATALOG:
            raise ProviderDenied('Invalid failure content.')
        turn['failure'] = failure['code']
    if 'stopped' in marks and not include_details:
        # The model context sees that a completed turn answered in its
        # final round from the mark's presence, with no read of its reason. It trusts
        # the reason check of ``finish``; a damaged row only adds a call note.
        # One mark, two names: ``final_round`` only without details, ``stopped``
        # (the reason) only with details. The scheduled pause alert reads
        # ``final_round`` too (ADR 0131, amendment of 2026-10-24).
        turn['final_round'] = True
    if 'clarification' in marks and include_details:
        data = store.read(cipher, subject, conversation, message, 'clarification', 0)
        if not isinstance(data, dict) or set(data) != {'questions'}:
            raise ProviderDenied('Invalid clarification content.')
        from ..hermes_clarification import validate_clarification_questions
        turn['clarification'] = validate_clarification_questions(data['questions'])
    return chunks, marks


def _populate_turn_details(store, cipher, subject, conversation, message, turn, chunks, marks, *,
                           prior, include_feedback):
    """Populate detail fields (alignment, actions, provenance, citations, plugins, shown files, feedback)."""
    turn.update(alignment=None, actions=[], provenance=[], sources=[], citations=None)
    if not prior:
        return
    turn.update(
        alignment=store.alignment(cipher, subject, conversation, message),
        actions=store.actions(cipher, subject, conversation, message),
        provenance=store.provenance(cipher, subject, conversation, message),
        citations=store.citations(cipher, subject, conversation, message))
    recorded = store.sources(cipher, subject, conversation, message)
    turn['sources'] = [source['citation'] for source in recorded]
    if (details := source_details(recorded)) is not None:
        turn['source_details'] = details
    if 'citation_details' in marks:
        turn['citation_details'] = details_checked(
            store.read(cipher, subject, conversation, message, 'citation_details', 0),
            ''.join(chunks), turn['sources'])
    connector_health = store.connector_health(cipher, subject, conversation, message)
    # ADR 0061: feedback goes only to its author's own read.
    feedback = store.feedback(cipher, subject, conversation, message) if include_feedback else None
    plugins = store.plugins(cipher, subject, conversation, message)
    if plugins:
        reported = {item['name']: item['outcome']
                    for item in store.plugin_loads(cipher, subject, conversation, message) or ()}
        turn['plugins'] = [{'name': item['name'], 'revision': item['revision'],
                            **({'reported': reported[item['name']]} if item['name'] in reported else {})}
                           for item in plugins]
    if connector_health:
        turn['connector_health'] = connector_health
    if shown := store._shown_meta(cipher, subject, conversation, message):
        # ADR 0145: the files the turn showed; the page reads each by its identifier.
        from ..shown_files import history_summary
        turn['shown'] = [history_summary(meta) for _, meta in shown]
    if turn['outcome'] == 'unverified' and store.records.execute(
            Op.HISTORY_TURN_READ_SELECT_2,
            (subject, conversation, message)).fetchone():
        turn['verification'] = verification_checked(
            store.read(cipher, subject, conversation, message, 'verification', 0))
    if feedback is not None:
        turn['feedback'] = feedback
    if 'stopped' in marks:
        stopped = store.read(cipher, subject, conversation, message, 'stopped', 0)
        if stopped in ({'reason': 'time'}, {'reason': 'rounds'}, {'reason': 'repeats'}, {'reason': 'corrections'}):
            # ADR 0131: the answer came from the turn's final round.
            turn['stopped'] = stopped['reason']


def _populate_user_metadata(turn, user, *, include_requests):
    """Attach user-record metadata (origin, attachments, spoken flag, optional request id)."""
    if user.get('origin') is not None:
        turn['origin'] = user['origin']
        if type(user.get('routine')) is str:
            turn['routine'] = user['routine']
        if type(user.get('agent')) is str:
            turn['agent'] = user['agent']
        if type(user.get('hop')) is int:
            turn['hop'] = user['hop']
        if type(user.get('reports')) is list:
            turn['reports'] = user['reports']  # ADR 0316 section 4: the host's record, as submit checked it.
    if user.get('attachments'):
        # The identifier opens the member's own preview (ADR 0145) at the edge.
        turn['attachments'] = [{'id': item['id'], 'name': item['name'], 'size': item['size']}
                               for item in user['attachments']]
    if user.get('spoken') is True:
        turn['spoken'] = True
    if include_requests:
        turn['request'] = user['request']


class HistoryAndSearchMixin:
    """Conversation creation/listing/reopen/rename, compaction summaries, search, and history reads."""

    def _turn_times(self, subject, conversation, messages, operation='turn.finished'):
        """When each turn finished, from its turn.finished record; None while it
        is submitted or running, or when the time is not recorded. With
        ``turn.started``, when each turn's latest run started (ADR 0178)."""
        if not messages:
            return {}
        return dict(self.records.execute(Op.TURN_TIMES,
            (subject, conversation, json.dumps(messages), operation)))

    def turn_dates(self, subject, conversation, messages):
        """When each of these turns of the owner's conversation was sent, in seconds. A turn with no record of it is
        left out. The time is a clear host record, so this needs no key."""
        return self._turn_times(identifier(subject), identifier(conversation), messages, 'turn.submitted')

    def turn_neighbours(self, subject, conversation, cursor):
        """The messages of the turns just before and just after the turn at ``cursor``, None where there is none."""
        place = (identifier(subject), identifier(conversation), cursor)
        return tuple(row and row[0] for row in (self.records.execute(operation, place).fetchone()
                                                for operation in (Op.EARLIER_TURN_SELECT, Op.LATER_TURN_SELECT)))

    def _add_turn_times(self, subject, conversation, turns):
        messages = [turn['message'] for turn in turns]
        if not messages:
            return
        starts, finishes = {}, {}
        for message, operation, recorded_at in self.records.execute(
                Op.TURN_TIMES_PAIR, (subject, conversation, messages)):
            if operation == 'turn.started':
                starts[message] = recorded_at
            elif operation == 'turn.finished':
                finishes[message] = recorded_at
        for turn in turns:
            turn.update(started_at=starts.get(turn['message']), finished_at=finishes.get(turn['message']))

    def subject_conversations(self, subject, limit=100, *, before=None, bot=None, default_bot=None, exclude=()):
        """The owner's newest conversation identifiers for user-facing history search.

        It returns no content and grants no authority to decrypt a row.
        ``exclude`` names conversations to leave out before the limit applies.
        """
        identifier(subject)
        exclude = list(exclude)
        for item in exclude:
            identifier(item)
        exclude = json.dumps(exclude) if exclude else None
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ProviderDenied('Invalid subject conversation limit.')
        if bot is not None:
            identifier(bot)
        cursor = None
        if before is not None:
            identifier(before)
            row = self.records.execute(Op.SUBJECT_CONVERSATIONS_SELECT,
                                  (subject, before)).fetchone()
            cursor = row[0] if row else None
            if cursor is None:
                raise ProviderDenied('Conversation not found.')
            if bot is not None and (self.bot_of(subject, before) or default_bot) != bot:
                raise ProviderDenied('Conversation not found.')
        return [{'conversation': conversation, 'turns': turns}
                for conversation, turns in self.records.execute(Op.SUBJECT_CONVERSATIONS,
                    (subject, int(bot is None), bot or '', int(bot == default_bot),
                     exclude or '[]', int(cursor is None), cursor or 0, limit))]

    CONVERSATION_LIST_LIMIT = 50
    TITLE_CHARACTERS = 80

    def active_rows(self, subject, *, default_bot=None):
        identifier(subject)
        if default_bot is not None:
            identifier(default_bot)
        rows = {}
        for bot, conversation, created in self.records.execute(Op.ACTIVE_ROWS_SELECT, (subject,)):
            resolved = bot or default_bot
            if resolved not in rows or created > rows[resolved][1]:
                rows[resolved] = (conversation, created)
        return sorted(((bot, *value) for bot, value in rows.items()), key=lambda row: row[2], reverse=True)

    def active(self, subject, conversation, *, default_bot=None):
        identifier(conversation)
        return any(current == conversation for _, current, _ in self.active_rows(
            subject, default_bot=default_bot))

    def conversation_list(self, subject, limit=CONVERSATION_LIST_LIMIT, *, before=None, bot=None, default_bot=None):
        """The owner's current context for each bot, including an empty reset.

        Titles and counts are read under the owner's history authorization.
        """
        if type(limit) is not int or not 1 <= limit <= self.CONVERSATION_LIST_LIMIT:
            raise ProviderDenied('Invalid conversation list limit.')
        if before is not None:
            identifier(before)
            if not self.owned(subject, before):
                raise ProviderDenied('Conversation not found.')
            return []
        selected = []
        for effective_bot, conversation, _ in self.active_rows(subject, default_bot=default_bot):
            if bot is not None and effective_bot != bot:
                continue
            if len(selected) >= limit:
                break
            selected.append((effective_bot, conversation))
        if not selected:
            return []
        # Each conversation is authorized as a history read; the owner's key,
        # which is per subject, is resolved once per list, not once per row.
        for _, conversation in selected:
            if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
                raise ProviderDenied('Content access denied.')
        cipher = self.key(subject, 'history', selected[0][1])
        conversations = [conversation for _, conversation in selected]
        with self.read_snapshot():
            headers = {}
            titles = {}
            for conversation, kind, nonce, ciphertext in self.records.execute(
                    Op.CONVERSATION_LIST_HEADERS_SELECT, (subject, conversations)):
                if kind == 'conversation':
                    headers[conversation] = (nonce, ciphertext)
                elif kind == 'title':
                    titles[conversation] = (nonce, ciphertext)
            meta = {conversation: (turns, first_msg) for conversation, turns, first_msg in self.records.execute(
                Op.CONVERSATION_LIST_META_SELECT, (subject, conversations))}
            activity = dict(self.records.execute(
                Op.CONVERSATION_LIST_ACTIVITY_SELECT, (subject, conversations)))
            need_first_convs, need_first_msgs = [], []
            for _, conversation in selected:
                if conversation not in headers:
                    raise ProviderDenied('Content not found.')
                if conversation not in titles:
                    first_msg = meta.get(conversation, (0, None))[1]
                    if first_msg is not None:
                        need_first_convs.append(conversation)
                        need_first_msgs.append(first_msg)
            first_users = {}
            if need_first_msgs:
                for conversation, message, is_packed, nonce, ciphertext in self.records.execute(
                        Op.CONVERSATION_LIST_FIRST_USERS_SELECT, (subject, need_first_convs, need_first_msgs)):
                    if is_packed:
                        frame = memoryview(ciphertext)
                        for _, p_kind, p_seq, nonce_hex, offset, length in json.loads(bytes(nonce)):
                            if p_kind == 'user' and p_seq == 0:
                                first_users[(conversation, message)] = (
                                    bytes.fromhex(nonce_hex), bytes(frame[offset:offset + length]))
                                break
                    else:
                        first_users[(conversation, message)] = (nonce, ciphertext)
        listed = []
        for effective_bot, conversation in selected:
            header_nonce, header_ct = headers[conversation]
            self._decrypted(cipher, subject, conversation, conversation, 'conversation', 0, header_nonce, header_ct)
            chosen = ''
            if conversation in titles:
                title_nonce, title_ct = titles[conversation]
                value = self._decrypted(cipher, subject, conversation, conversation, 'title', 0, title_nonce, title_ct)
                if (not isinstance(value, dict) or set(value) != {'title'}
                        or conversation_title_checked(value['title']) != value['title'] or not value['title']):
                    raise ProviderDenied('Conversation title authentication failed.')
                chosen = value['title']
            turns, first_msg = meta.get(conversation, (0, None))
            if chosen:
                title = chosen
            elif first_msg is not None:
                user_row = first_users.get((conversation, first_msg))
                if user_row is None:
                    raise ProviderDenied('Content not found.')
                text = self._decrypted(cipher, subject, conversation, first_msg, 'user', 0, user_row[0], user_row[1])['text']
                title = ' '.join(str(text).split())
                if len(title) > self.TITLE_CHARACTERS:
                    title = title[:self.TITLE_CHARACTERS - 1].rstrip() + '…'
            else:
                title = ''
            updated = activity.get(conversation)
            listed.append({'conversation': conversation, 'bot': effective_bot,
                           'turns': turns, 'updated': int(updated) if updated else None, 'title': title,
                           'renamed': bool(chosen)})
        return listed

    PAST_LIMIT = 20
    PAST_SCAN = 200

    def _past_first(self, cipher, subject, conversation):
        """The first user record of a conversation, or None: its title source and its origin."""
        first = self.records.execute(Op.FIRST_MESSAGE_TITLE_SELECT, (subject, conversation)).fetchone()
        return self.read(cipher, subject, conversation, first[0], 'user', 0) if first else None

    def past_conversations(self, subject, bot, *, default_bot=None, before=None, limit=PAST_LIMIT):
        """Owner, 2026-11-03: the owner's earlier conversations with one bot, newest first.

        A conversation that New chat replaced stays the owner's record; this lists it, under the
        owner's history authorization like the current list, so the owner can reopen it. It never
        lists the current conversation, an empty one, or a room turn's record (its first message
        came from the room). ``before`` is the cursor this list returned; the reply carries the next."""
        identifier(subject)
        identifier(bot)
        if type(limit) is not int or not 1 <= limit <= self.PAST_LIMIT:
            raise ProviderDenied('Invalid conversation list limit.')
        if before is not None and (type(before) is not int or before < 1):
            raise ProviderDenied('Invalid conversation list cursor.')
        if default_bot is not None:
            identifier(default_bot)
        current = {conversation for _, conversation, _ in self.active_rows(subject, default_bot=default_bot)}
        listed, cipher, cursor = [], None, before or (2 ** 62)
        rows = self.records.execute(Op.PAST_SELECT, (subject, cursor, self.PAST_SCAN)).fetchall()
        for conversation, binding, created in rows:
            cursor = created
            if (binding or default_bot) != bot or conversation in current:
                continue
            if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
                raise ProviderDenied('Content access denied.')
            if cipher is None:
                cipher = self.key(subject, 'history', conversation)
            with self.read_snapshot():
                self.read(cipher, subject, conversation, conversation, 'conversation', 0)
                first = self._past_first(cipher, subject, conversation)
                # A room turn and a background job's task live in conversations that the member does not open.
                if first is None or first.get('origin') in ('room', 'job'):
                    continue
                chosen = self._chosen_title(cipher, subject, conversation)
                text = ' '.join(str(first.get('text', '')).split())
                title = chosen or (text[:self.TITLE_CHARACTERS - 1].rstrip() + '…'
                                   if len(text) > self.TITLE_CHARACTERS else text)
                turns = self.records.execute(Op.CONVERSATION_LIST_SELECT, (subject, conversation)).fetchone()[0]
                updated = self.records.execute(Op.LAST_ACTIVITY_SELECT, (subject, conversation)).fetchone()[0]
            listed.append({'conversation': conversation, 'turns': turns, 'title': title, 'renamed': bool(chosen),
                           'updated': int(updated) if updated else None})
            if len(listed) >= limit:
                break
        more = len(rows) == self.PAST_SCAN or len(listed) >= limit
        return {'conversations': listed, 'next_before': cursor if more and rows else None}

    def reopen(self, subject, conversation, *, default_bot=None):
        """Make one of the owner's earlier conversations its bot's current one again.

        The conversation it replaces stays the owner's record and appears among the past ones.
        A foreign, missing, empty, room or job record is not found, as the other owner paths refuse it."""
        identifier(subject)
        identifier(conversation)
        if default_bot is not None:
            identifier(default_bot)
        with self.transaction():
            if not self.owned(subject, conversation):
                raise ProviderDenied('Conversation not found.')
            if self.active(subject, conversation, default_bot=default_bot):
                return conversation
            if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
                raise ProviderDenied('Content access denied.')
            cipher = self.key(subject, 'history', conversation)
            first = self._past_first(cipher, subject, conversation)
            if first is None or first.get('origin') in ('room', 'job'):
                raise ProviderDenied('Conversation not found.')
            binding = self.bot_of(subject, conversation)
            resolved = binding or default_bot
            # One current context for each bot: a pointer under the other key of the same bot
            # (the empty pre-bot key and the default bot's own key) goes, so this one is current.
            for key_bot, _, _ in self.records.execute(Op.ACTIVE_ROWS_SELECT, (subject,)).fetchall():
                if (key_bot or default_bot) == resolved and key_bot != (binding or ''):
                    self.records.execute(Op.ACTIVE_DELETE, (subject, key_bot))
            created = self.records.execute(Op.CREATE_SELECT, (subject, conversation)).fetchone()[0]
            self.records.execute(Op.CREATE_INSERT_2, (subject, binding or '', conversation, created))
        return conversation

    def _first_message_title(self, cipher, subject, conversation):
        """The default title: the first user message, whitespace collapsed, cut to 80 characters."""
        first = self.records.execute(Op.FIRST_MESSAGE_TITLE_SELECT, (subject, conversation)).fetchone()
        text = self.read(cipher, subject, conversation, first[0], 'user', 0)['text'] if first else ''
        title = ' '.join(str(text).split())
        if len(title) > self.TITLE_CHARACTERS:
            title = title[:self.TITLE_CHARACTERS - 1].rstrip() + '…'
        return title

    def _chosen_title(self, cipher, subject, conversation):
        """The owner's stored title, encrypted under the owner's key, or ''."""
        if self.records.execute(Op.CHOSEN_TITLE_SELECT, (conversation, subject, conversation)).fetchone() is None:
            return ''
        value = self.read(cipher, subject, conversation, conversation, 'title', 0)
        if (not isinstance(value, dict) or set(value) != {'title'}
                or conversation_title_checked(value['title']) != value['title'] or not value['title']):
            raise ProviderDenied('Conversation title authentication failed.')
        return value['title']

    def rename(self, subject, conversation, title):
        """ADR 0202 amendment: the owner stores a title for their own conversation.

        An empty title removes the stored title, so the first-message title shows again.
        The caller checks that the conversation is the owner's current private context.
        """
        title = conversation_title_checked(title)
        identifier(subject)
        identifier(conversation)
        cipher = self.key(subject, 'rename', conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            self.records.execute(Op.RENAME_DELETE, (conversation, subject, conversation))
            if title:
                self.write(cipher, subject, conversation, conversation, 'title', 0, {'title': title})
            shown = title or self._first_message_title(cipher, subject, conversation)
        return {'title': shown, 'renamed': bool(title)}

    def summary(self, subject, conversation):
        """ADR 0290: the conversation's stored summary, ``{'through': message, 'text': text}``, or None."""
        from ..conversation_compaction import summary_checked
        identifier(subject)
        identifier(conversation)
        if self.records.execute(Op.SUMMARY_SELECT, (conversation, subject, conversation)).fetchone() is None:
            return None
        cipher = self.key(subject, 'history', conversation)
        value = self.read(cipher, subject, conversation, conversation, 'summary', 0)
        try:
            if not isinstance(value, dict) or set(value) != {'through', 'text'}:
                raise ValueError
            identifier(value['through'])
            summary_checked(value['text'])
        except (ValueError, TypeError, ProviderDenied) as exc:
            raise ProviderDenied('Conversation summary authentication failed.') from exc
        return value

    def store_summary(self, subject, conversation, through, text, turn=None):
        """ADR 0290: replace the conversation's summary with one that covers its turns through ``through``.

        The turn must be a turn of this conversation that has not expired. Saved history stays complete;
        the summary never replaces a turn. The caller checks that the conversation is the run's own."""
        from ..conversation_compaction import summary_checked
        identifier(subject)
        identifier(conversation)
        identifier(through)
        try:
            summary_checked(text)
        except ValueError as exc:
            raise ProviderDenied('Invalid conversation summary.') from exc
        cipher = self.key(subject, 'summary', conversation)
        with self.transaction():
            if self.records.execute(Op.BEGIN_AGENT_TURN_SELECT_2, (conversation, subject, through)).fetchone() is None:
                raise ProviderDenied('Conversation summary turn not found.')
            self.records.execute(Op.SUMMARY_DELETE, (conversation, subject, conversation))
            self.write(cipher, subject, conversation, conversation, 'summary', 0, {'through': through, 'text': text})
            if turn is not None:
                # ADR 0290 section 6: the turn that made the summary shows the member a notice; one mark per turn.
                identifier(turn)
                if self.records.execute(Op.SUMMARY_TURN_MARK_SELECT, (conversation, subject, turn)).fetchone() is None:
                    self.write(self.key(subject, 'append', conversation, turn), subject, conversation, turn,
                               'compacted', 0, {})
        return {'stored': True}

    def plan(self, subject, conversation, bot, *, now=None):
        """dezk-ai/dezk#363: the conversation's kept plan for ``bot``, or None. A plan of another agent, one older than
        ``KEPT_SECONDS``, or one without an open item is not given."""
        from ..kept_plan import KEPT_SECONDS, has_open, plan_checked
        identifier(subject)
        identifier(conversation)
        identifier(bot)
        if self.records.execute(Op.PLAN_SELECT, (conversation, subject, conversation)).fetchone() is None:
            return None
        cipher = self.key(subject, 'history', conversation)
        value = self.read(cipher, subject, conversation, conversation, 'plan', 0)
        try:
            if (not isinstance(value, dict) or set(value) != {'bot', 'saved_at', 'items'}
                    or type(value['saved_at']) not in (int, float)):
                raise ValueError
            identifier(value['bot'])
            items = plan_checked(value['items'])
        except (ValueError, TypeError, ProviderDenied) as exc:
            raise ProviderDenied('Kept plan authentication failed.') from exc
        moment = _conv().time.time() if now is None else now
        if value['bot'] != bot or not moment - KEPT_SECONDS < value['saved_at'] or not has_open(items):
            return None
        return items

    def store_plan(self, subject, conversation, message, bot, items, *, now=None):
        """dezk-ai/dezk#363: keep the plan of the turn ``message`` for the next turn of its conversation, in place of the
        kept one. A plan without an open item, or an empty one, only removes the kept plan.
        The turn must be a current turn of this conversation; the caller checks that the conversation and the
        agent are the run's own."""
        from ..kept_plan import has_open, plan_checked
        identifier(subject)
        identifier(conversation)
        identifier(message)
        identifier(bot)
        try:
            items = plan_checked(items) if items != [] else []
        except ValueError as exc:
            raise ProviderDenied('Invalid plan.') from exc
        cipher = self.key(subject, 'plan', conversation)
        kept = bool(items) and has_open(items)
        with self.transaction():
            if self.records.execute(Op.BEGIN_AGENT_TURN_SELECT_2, (conversation, subject, message)).fetchone() is None:
                raise ProviderDenied('Plan turn not found.')
            self.records.execute(Op.PLAN_DELETE, (conversation, subject, conversation))
            if kept:
                self.write(cipher, subject, conversation, conversation, 'plan', 0, {
                    'bot': bot, 'saved_at': _conv().time.time() if now is None else now, 'items': items})
        return {'kept': kept}

    # ADR 0204: the owner's search of their own current private conversations.
    SEARCH_RESULTS = 20
    SEARCH_TURN_BUDGET = 2000
    SEARCH_SECONDS = 2.0
    SEARCH_BATCH = 100
    # The answer must fit the 64 KiB owner read even when each character is escaped:
    # each result reserves the escaped size of its snippet and matches, and room for a title and a bot name.
    SEARCH_PAGE_BYTES = 54_000
    SEARCH_RESULT_RESERVE = 2_600

    def search(self, subject, conversations, query, *, cursor=None, limit=SEARCH_RESULTS,
               turn_budget=SEARCH_TURN_BUDGET, seconds=SEARCH_SECONDS, clock=time.monotonic):
        """ADR 0204: find the words of ``query`` in the owner's own conversations, newest turn first.

        ``conversations`` is the caller's ordered list of the owner's current private
        contexts. Each is authorized as a history read, and the owner's key is resolved
        once. Clear text exists only in this process for the request; nothing is written.
        The scan stops at ``limit`` results, after ``turn_budget`` turns, or after
        ``seconds``; the answer's cursor then names the exact place to continue.
        """
        identifier(subject)
        words = SearchWords(conversation_query_checked(query))
        order = [identifier(conversation) for conversation in conversations]
        if len(set(order)) != len(order):
            raise ProviderDenied('Invalid conversation search.')
        start, before = 0, None
        if cursor is not None:
            at, before = search_cursor_checked(cursor)
            if at not in order:
                raise ProviderDenied('Conversation not found.')
            start = order.index(at)
        deadline = clock() + seconds
        results, scanned, cipher, next_cursor, size = [], 0, None, None, 0
        def add(item):
            nonlocal size
            results.append(item)
            size += len(json.dumps([item['snippet'], item['matches']])) + self.SEARCH_RESULT_RESERVE
        stop = lambda: (len(results) >= limit or size >= self.SEARCH_PAGE_BYTES or scanned >= turn_budget
                        or clock() >= deadline)
        for index in range(start, len(order)):
            conversation = order[index]
            # None scans from the newest turn and the title; a number continues below that turn.
            resume = before if index == start else None
            if resume == 0:
                continue  # The cursor's conversation is done; the next one starts.
            if stop():
                next_cursor = f'{order[index - 1]}:0'
                break
            if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
                raise ProviderDenied('Content access denied.')
            if cipher is None:
                cipher = self.key(subject, 'history', conversation)
            with self.read_snapshot():
                self.read(cipher, subject, conversation, conversation, 'conversation', 0)
                position, done = resume, False
                if resume is None:
                    found = search_snippet(self._chosen_title(cipher, subject, conversation), words)
                    if found:
                        add({'conversation': conversation, 'message': None, 'turn': None, 'part': 'title', **found})
                while not stop():
                    wanted = min(self.SEARCH_BATCH, turn_budget - scanned)
                    rows = self.records.execute(Op.TURN_PAGE_SELECT, (subject, conversation, int(position is None), position or 0, wanted)).fetchall()
                    if not rows:
                        done = True
                        break
                    texts = self._search_texts(cipher, subject, conversation, [message for message, _ in rows])
                    for message, turn in rows:
                        scanned, position = scanned + 1, turn
                        user, answer = texts.get(message, ('', ''))
                        # One result for each turn: the member's text first, then the bot's.
                        for part, text in (('you', user), ('bot', answer)):
                            found = search_snippet(text, words)
                            if found:
                                add({'conversation': conversation, 'message': message, 'turn': turn, 'part': part, **found})
                                break
                        if stop():
                            break
                    if len(rows) < wanted and position == rows[-1][1]:
                        done = True  # The oldest turn was read.
                        break
                if not done:
                    next_cursor = f'{conversation}:{SEARCH_CURSOR_TOP if position is None else position}'
                self._describe_results(cipher, subject, conversation, results)
            if next_cursor is not None:
                break
        # Authority may expire during a long read; never return on stale access.
        for conversation in {item['conversation'] for item in results}:
            if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
                raise ProviderDenied('Content access denied.')
        return {'results': results, 'cursor': next_cursor}

    def _search_texts(self, cipher, subject, conversation, messages):
        """Each turn's member text and shown answer text, in one read of the batch."""
        parts = {}
        for message, kind, sequence, nonce, ciphertext in self.records.execute(Op.SEARCH_TEXTS, (conversation, subject, json.dumps(messages))):
            try:
                value = json.loads(cipher.decrypt(nonce, ciphertext,
                                                  self.aad(subject, conversation, message, kind, sequence)))
            except (InvalidTag, ValueError, TypeError):
                raise ProviderDenied('Content authentication failed.') from None
            parts.setdefault(message, {}).setdefault(kind, []).append((sequence, value))
        texts = {}
        for message, kinds in parts.items():
            user = kinds.get('user', [(0, {})])[0][1]
            chunks = [value for sequence, value in kinds.get('answer', ())]
            if [sequence for sequence, _ in kinds.get('answer', ())] != list(range(len(chunks))):
                raise ProviderDenied('Incomplete content sequence.')
            steps = kinds.get('next_steps')
            if steps and isinstance(steps[0][1], dict) and type(steps[0][1].get('at')) is int:
                # As the page shows it: a stored answer ends where its next-steps block began.
                chunks = cut_chunks(chunks, steps[0][1]['at'])
            texts[message] = (str(user.get('text', '')) if isinstance(user, dict) else '',
                              ''.join(str(chunk) for chunk in chunks))
        return texts

    def _describe_results(self, cipher, subject, conversation, results):
        """The title and the time of each result of this conversation."""
        own = [item for item in results if item['conversation'] == conversation and 'title' not in item]
        if not own:
            return
        chosen = self._chosen_title(cipher, subject, conversation)
        title, renamed = chosen or self._first_message_title(cipher, subject, conversation), bool(chosen)
        times = self._turn_times(subject, conversation, [item['message'] for item in own if item['message']],
                                 'turn.submitted')
        latest = self.records.execute(Op.LAST_ACTIVITY_SELECT,
                                 (subject, conversation)).fetchone()[0]
        for item in own:
            at = times.get(item['message']) if item['message'] else latest
            item.update(title=title, renamed=renamed, at=int(at) if at else None)

    def owned(self, subject, conversation):
        """Whether this subject has this conversation: the row's clear owner
        columns, no key. For paths that carry no conversation content (the
        schedule list) to refuse a foreign conversation as they refuse a missing one."""
        identifier(subject)
        identifier(conversation)
        return self.records.execute(Op.OWNED_SELECT,
                               (conversation, subject)).fetchone() is not None

    def create(self, subject, bot=None, *, if_absent=False, default_bot=None, active=True):
        """A conversation is created for one bot (ADR 0052) and keeps that binding
        for its life; the binding is a clear host record next to the owner, so
        the service can name the bot without a key. None is the owner's default."""
        conversation = str(_conv().uuid4())
        if bot is not None:
            identifier(bot)
        cipher = self.key(subject, 'create', conversation)
        with self.transaction():
            if if_absent:
                effective_bot = bot or default_bot
                for current_bot, current, _ in self.active_rows(subject, default_bot=default_bot):
                    if current_bot == effective_bot:
                        return current
            self.write(cipher, subject, conversation, conversation, 'conversation', 0,
                       {'version': 1})
            if bot is not None:
                self.records.execute(Op.CREATE_INSERT, (conversation, subject, bot))
            if not active:
                # ADR 0133: a room turn's conversation is the owner's record,
                # never the bot's current context on the owner's page.
                return conversation
            rowid = self.records.execute(Op.CREATE_SELECT, (subject, conversation)).fetchone()[0]
            self.records.execute(Op.CREATE_INSERT_2, (subject, bot or '', conversation, rowid))
        return conversation

    def bot_of(self, subject, conversation):
        """The bot a conversation was created for, or None for the owner's default
        (every conversation from before bots, and any created without a choice)."""
        identifier(subject)
        identifier(conversation)
        row = self.records.execute(Op.BOT_OF_SELECT,
                              (conversation, subject)).fetchone()
        return row[0] if row else None

    def bots_of(self, pairs):
        """``bot_of`` for many (subject, conversation) pairs, in one query for each 500."""
        pairs = list(dict.fromkeys(pairs))
        found = {}
        for start in range(0, len(pairs), 500):
            part = pairs[start:start + 500]
            for subject, conversation, bot in self.records.execute(Op.BOTS_OF, (json.dumps([conversation for _, conversation in part]),)):
                found[(subject, conversation)] = bot
        return {pair: found.get(pair) for pair in pairs}

    def history(self, subject, conversation, *, include_requests=False, cursor=None, include_details=True,
                include_feedback=False, include_work=False):
        """A conversation's turns; feedback only as ``_feedback_shown`` allows. With ``include_work`` a finished
        turn carries its work log entry (dezk-ai/dezk#363), when it has one."""
        cipher = self.key(subject, 'history', conversation)
        include_feedback = self._feedback_shown(subject, conversation, include_feedback)
        with self.read_snapshot():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            if cursor is not None and (type(cursor) is not int or cursor < 1):
                raise ProviderDenied('Invalid conversation cursor.')
            if cursor is not None:
                if self.records.execute(Op.HISTORY_SELECT, (subject, conversation, cursor)).fetchone() is None:
                    raise ProviderDenied('Invalid conversation cursor.')
            messages = list(self.records.execute(Op.HISTORY_MESSAGES,
                (subject, conversation, int(cursor is None), cursor or 0)))
            result = []
            with self._prefetched(subject, conversation, [message for message, _ in messages],
                                  include_feedback=include_feedback):
                for message, user_cursor in messages:
                    result.append(self._history_turn(cipher, subject, conversation, message,
                        prior=cursor is None or user_cursor < cursor,
                        include_requests=include_requests, include_details=include_details,
                        include_feedback=include_feedback, include_work=include_work))
            if include_details and cursor is None:
                self._add_turn_times(subject, conversation, result)
            # Authority may expire during a long read; never return on stale access.
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return result

    def _history_turn(self, cipher, subject, conversation, message, *, prior=True,
                      include_requests=True, include_details=True, include_feedback=False, include_work=False):
        with self.record_scope():
            return self._history_turn_read(cipher, subject, conversation, message, prior=prior,
                                           include_requests=include_requests, include_details=include_details,
                                           include_feedback=include_feedback, include_work=include_work)

    def _history_turn_read(self, cipher, subject, conversation, message, *, prior=True,
                           include_requests=True, include_details=True, include_feedback=False, include_work=False):
        user = self.read(cipher, subject, conversation, message, 'user', 0)
        chunks, terminal = [], None
        if prior:
            chunks = self.chunks(cipher, subject, conversation, message)
            terminal = (self.read(cipher, subject, conversation, message, 'terminal', 0)
                        if self.terminal_exists(subject, conversation, message) else None)
        if terminal and terminal['chunks'] != len(chunks):
            raise ProviderDenied('Incomplete terminal content.')
        turn = {'message': message, 'text': user['text'], 'chunks': chunks,
                'outcome': terminal['outcome'] if terminal else 'incomplete'}
        stored = len(chunks)
        # One read of a finished answer's optional marks (ADR 0131 stopped,
        # ADR 0068 amendment 2026-10-14 set aside).
        marks = {row[0] for row in self.records.execute(
            Op.HISTORY_TURN_READ_SELECT,
            (subject, conversation, message))} if prior else set()
        # Mid-turn steering notes belong to running (incomplete), canceled, and round-limit turns too,
        # so read them before `_apply_turn_marks` clears finished-answer marks.
        if 'steer' in marks:
            turn['steering'] = self.steering_notes(subject, conversation, message, cipher=cipher)
        if include_details and terminal is None and 'question' in marks:
            # ADR 0316 amendment of 2026-12-28: a routine's turn that waits for its member's answer.
            turn['question'] = self.question_shown(subject, conversation, message, cipher=cipher)
        if include_work and 'work' in marks:
            # dezk-ai/dezk#363: before `_apply_turn_marks`, which clears the marks of a canceled or round-limit turn.
            from ..work_log import work_checked
            try:
                turn['work'] = work_checked(self.read(cipher, subject, conversation, message, 'work', 0))
            except ValueError as exc:
                raise ProviderDenied('Invalid work entry.') from exc
        chunks, marks = _apply_turn_marks(
            self, cipher, subject, conversation, message, turn, chunks, stored, marks,
            include_details=include_details)
        if include_details:
            _populate_turn_details(
                self, cipher, subject, conversation, message, turn, chunks, marks,
                prior=prior, include_feedback=include_feedback)
        _populate_user_metadata(turn, user, include_requests=include_requests)
        if ((turn.get('origin') == 'schedule' or job_reports_quiet(turn)) and turn['outcome'] == 'completed'
                and silent_run(published_answer(turn))):
            # ADR 0316 section 4: a report turn is quiet only when each of its jobs finished.
            turn['silent'] = True  # ADR 0313 amendment: the page, the routine list and the room post read this mark.
        return turn

    def history_turn(self, subject, conversation, message, *, include_details=True, required=True,
                     include_requests=True, prior=True, include_work=False):
        """One turn of a conversation with its cursor, as a page shows it: a
        page opens one turn without the whole transcript.
        A host step that needs one turn reads only that turn; with
        ``required=False`` a turn that is not there is None. With ``prior=False``
        only the member's request is read: no answer piece, outcome or mark."""
        identifier(message)
        cipher = self.key(subject, 'history', conversation)
        with self.read_snapshot():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            row = self.records.execute(Op.TURN_CURSOR_SELECT,
                                  (subject, conversation, message)).fetchone()
            if row is None and required:
                raise ProviderDenied('Conversation turn not found.')
            turn = None if row is None else dict(self._history_turn(
                cipher, subject, conversation, message, prior=prior, include_details=include_details,
                include_requests=include_requests, include_work=include_work), cursor=row[0])
            if include_details:
                self._add_turn_times(subject, conversation, [] if turn is None else [turn])
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return turn

    def history_page(self, subject, conversation, *, before, limit, include_feedback=False, include_requests=True):
        from ..history_paging import history_window
        history_window(before, limit)
        cipher = self.key(subject, 'history', conversation)
        include_feedback = self._feedback_shown(subject, conversation, include_feedback)
        with self.read_snapshot():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            if before is not None:
                if self.records.execute(Op.HISTORY_SELECT, (subject, conversation, before)).fetchone() is None:
                    raise ProviderDenied('Invalid conversation cursor.')
            rows = list(self.records.execute(Op.TURN_PAGE_SELECT,
                (subject, conversation, int(before is None), before or 0, limit + 1)))
            with self._prefetched(subject, conversation, [message for message, _ in rows[:limit]],
                                  include_feedback=include_feedback):
                turns = [dict(self._history_turn(cipher, subject, conversation, message,
                                                 include_requests=include_requests,
                                                 include_feedback=include_feedback), cursor=cursor)
                         for message, cursor in reversed(rows[:limit])]
            self._add_turn_times(subject, conversation, turns)
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return {'turns': turns, 'next_before': turns[0]['cursor'] if len(rows) > limit else None}

    def routine_run_summaries(self, subject, conversation, messages, *, summary_limit=220):
        """Read compact status and summary excerpts for scheduled routine turns in one owned conversation."""
        subject, conversation = identifier(subject), identifier(conversation)
        wanted = [identifier(message) for message in messages]
        if not wanted:
            return {}
        limit_codes = frozenset({'turn-time-limit', 'tool-round-limit', 'model-answer-empty'})
        cipher = self.key(subject, 'history', conversation)
        with self.read_snapshot():
            try:
                self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            except ProviderDenied:
                return {}
            cursors = {}
            for message in wanted:
                row = self.records.execute(Op.TURN_CURSOR_SELECT, (subject, conversation, message)).fetchone()
                if row is not None:
                    cursors[message] = row[0]
            if not cursors:
                return {}
            found_ids = list(cursors)
            turns = []
            with self._prefetched(subject, conversation, found_ids, include_feedback=False):
                for message in found_ids:
                    try:
                        turn = dict(
                            self._history_turn(
                                cipher, subject, conversation, message,
                                prior=True, include_details=True, include_feedback=False,
                            ),
                            cursor=cursors[message],
                        )
                    except ProviderDenied:
                        continue
                    turns.append(turn)
            self._add_turn_times(subject, conversation, turns)
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        summaries = {}
        for turn in turns:
            outcome = turn.get('outcome') or 'incomplete'
            failure = turn.get('failure') if isinstance(turn.get('failure'), dict) else None
            failure_code = failure.get('code') if failure else None
            failure_message = failure.get('message') if failure else None
            silent = bool(turn.get('silent'))
            if silent:
                status = 'nothing_to_report'
            elif outcome in ('completed', 'unverified'):
                status = 'completed'
            elif outcome == 'incomplete' and not failure_code:
                status = 'running'
            elif failure_code in limit_codes:
                status = 'paused'
            elif outcome == 'canceled':
                status = 'canceled'
            else:
                status = 'failed'
            text = ' '.join((published_answer(turn) or '').split())
            if not text and failure_message:
                text = ' '.join(str(failure_message).split())
            if len(text) > summary_limit:
                text = text[:summary_limit - 1].rstrip() + '…'
            entry = {
                'message': turn['message'],
                'conversation': conversation,
                'cursor': turn['cursor'],
                'outcome': outcome,
                'silent': silent,
                'status': status,
                'summary': text,
            }
            if turn.get('started_at') is not None:
                entry['started_at'] = turn['started_at']
            if turn.get('finished_at') is not None:
                entry['finished_at'] = turn['finished_at']
            if failure_code:
                entry['failure_code'] = failure_code
            if failure_message:
                entry['failure_message'] = str(failure_message)[:180]
            summaries[turn['message']] = entry
        return summaries
