"""ADR 0021 encrypted content repository, not a network or isolation boundary.

A trusted service supplies current authorization and a key resolver.
This module does not implement session publication, dispatch admission, provider
calls, retention scheduling, or rollback-resistant backup activation.

Pure record validators, snippet/chunk helpers, and transcript checks live in
``workspaces.conversation_validators`` and are re-exported here for compatibility.
Domain method groups live under ``workspaces.conversation_store`` and compose
``ConversationStore`` here.
"""

from contextlib import contextmanager, nullcontext
import json
import os
import re
import time
from uuid import uuid4 as uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import ProviderDenied
from .metric_hooks import turn_events_staged
from .tool_provenance import provider_read_tools as provider_read_tools
from .conversation_records import ConversationOperation as Op, KEPT_KIND_SET

from .conversation_validators import (
    MESSAGE_LIMIT as MESSAGE_LIMIT,
    cut_chunks as cut_chunks,
    AgentMessageLimit as AgentMessageLimit,
    AgentMessageBusy as AgentMessageBusy,
    AgentJobBusy as AgentJobBusy,
    READ_ONLY_ORIGINS as READ_ONLY_ORIGINS,
    ANSWER_LIMIT as ANSWER_LIMIT,
    CHUNK_OVERHEAD as CHUNK_OVERHEAD,
    FINISH_KINDS as FINISH_KINDS,
    TRANSCRIPT_KINDS as TRANSCRIPT_KINDS,
    CONTEXT_PERCENT_LIMIT as CONTEXT_PERCENT_LIMIT,
    CONTEXT_TOKEN_FIELDS as CONTEXT_TOKEN_FIELDS,
    CONTEXT_TOKENS_LIMIT as CONTEXT_TOKENS_LIMIT,
    context_tokens_checked as context_tokens_checked,
    AGENT_GUEST_CONTENT_LIMIT as AGENT_GUEST_CONTENT_LIMIT,
    AGENT_RECORD_LIMIT as AGENT_RECORD_LIMIT,
    DELIVERY_ENTRY,
    AGENT_RECORD_BYTE_LIMIT as AGENT_RECORD_BYTE_LIMIT,
    AGENT_TOOL_VALUE_LIMIT as AGENT_TOOL_VALUE_LIMIT,
    ALIGNMENT_FIELDS as ALIGNMENT_FIELDS,
    ALIGNMENT_DECISIONS as ALIGNMENT_DECISIONS,
    ALIGNMENT_REASON_LIMIT as ALIGNMENT_REASON_LIMIT,
    ALIGNMENT_ROUND_LIMIT as ALIGNMENT_ROUND_LIMIT,
    ACTION_HISTORY_LIMIT as ACTION_HISTORY_LIMIT,
    ACTION_TEXT_LIMIT as ACTION_TEXT_LIMIT,
    published_answer as published_answer,
    clarification_alert_preview as clarification_alert_preview,
    BROWSER_MARKDOWN_LINK as BROWSER_MARKDOWN_LINK,
    PLAIN_URL as PLAIN_URL,
    browser_link_key as browser_link_key,
    FEEDBACK_RATINGS as FEEDBACK_RATINGS,
    FEEDBACK_COMMENT_LIMIT as FEEDBACK_COMMENT_LIMIT,
    TERMINAL_OUTCOMES as TERMINAL_OUTCOMES,
    CONNECTOR_HEALTH_OUTCOMES as CONNECTOR_HEALTH_OUTCOMES,
    connector_health_outcomes as connector_health_outcomes,
    _health_outcomes as _health_outcomes,
    connector_read_details as connector_read_details,
    _read_details as _read_details,
    SOURCE_LIMIT as SOURCE_LIMIT,
    CITATION_LIMIT as CITATION_LIMIT,
    SOURCE_FIELDS as SOURCE_FIELDS,
    WEB_SOURCE_PROVIDER as WEB_SOURCE_PROVIDER,
    WEB_SOURCE_TEXT as WEB_SOURCE_TEXT,
    resolved_agent_record as resolved_agent_record,
    _bridged_result as _bridged_result,
    resolved_agent_records as resolved_agent_records,
    verification_checked as verification_checked,
    source_checked as source_checked,
    source_details as source_details,
    plugins_checked as plugins_checked,
    plugin_loads_checked as plugin_loads_checked,
    turn_usage_checked as turn_usage_checked,
    citations_checked as citations_checked,
    alignment_checked as alignment_checked,
    identifier,
    bounded_text as bounded_text,
    CONVERSATION_TITLE_CHARACTERS as CONVERSATION_TITLE_CHARACTERS,
    CONVERSATION_TITLE_INPUT_LIMIT as CONVERSATION_TITLE_INPUT_LIMIT,
    UNPRINTABLE_CATEGORIES as UNPRINTABLE_CATEGORIES,
    conversation_title_checked as conversation_title_checked,
    SEARCH_QUERY_CHARACTERS as SEARCH_QUERY_CHARACTERS,
    SEARCH_SNIPPET_CHARACTERS as SEARCH_SNIPPET_CHARACTERS,
    SEARCH_SNIPPET_BEFORE as SEARCH_SNIPPET_BEFORE,
    SEARCH_CURSOR_TOP as SEARCH_CURSOR_TOP,
    SEARCH_CURSOR as SEARCH_CURSOR,
    conversation_query_checked as conversation_query_checked,
    search_cursor_checked as search_cursor_checked,
    search_snippet as search_snippet,
    assistant_scope as assistant_scope,
    _CORRECTION_ABSENT as _CORRECTION_ABSENT,
    KEY_PAIR,
    agent_record_bytes as agent_record_bytes,
    KeyChecks,
    TranscriptState as TranscriptState,
    TranscriptChecks as TranscriptChecks,
)

from .conversation_store.evidence_and_finish import EvidenceFinishMixin as _EvidenceFinishMixin
from .conversation_store.event_triggers import EventTriggersMixin as _EventTriggersMixin
from .conversation_store.history_and_search import HistoryAndSearchMixin as _HistoryAndSearchMixin
from .conversation_store.notes_and_files import NotesAndFilesMixin as _NotesAndFilesMixin
from .conversation_store.retention_and_alerts import RetentionAlertsMixin as _RetentionAlertsMixin
from .conversation_store.turns_and_transcripts import TurnsTranscriptsMixin as _TurnsTranscriptsMixin


class ConversationStore(
    _RetentionAlertsMixin,
    _NotesAndFilesMixin,
    _TurnsTranscriptsMixin,
    _EvidenceFinishMixin,
    _HistoryAndSearchMixin,
    _EventTriggersMixin,
):
    """One operator-provisioned tenant database with mandatory injected guards.

    The root is a private service-owned directory. Browser input must never
    choose this path, the tenant, the resolver, or the authorization callback.
    Callbacks must return exactly True for authorization; resolution returns a
    256-bit subject conversation key under the resolver's own checks.
    No default or fallback key exists.
    """

    @classmethod
    def from_records(cls, records, *, authorize, resolve_key, observe=None, checked=True):
        """``checked`` False: ``records`` were checked when they were opened and the caller keeps
        them; every operation still checks the namespace.

        docs/editions.md: ``observe`` gives the store's turn observer over its records (an extension's, through
        ``ConversationService.turn_observer``); :meth:`observe_turn` gives it each turn state in the state's own
        transaction. The open edition gives none."""
        instance = cls.__new__(cls)
        instance.tenant, instance.records = identifier(records.tenant), records
        if not callable(authorize) or not callable(resolve_key):
            raise ProviderDenied('Conversation authorization and custody required.')
        instance.authorize, instance.resolve_key = authorize, resolve_key
        instance.turn_observer = None
        if checked:
            with records.read_snapshot():
                pass
        if observe is not None:
            instance.turn_observer = observe(records)
        return instance

    @contextmanager
    def mutation(self):
        if self.records.in_transaction:
            yield
        else:
            with self.transaction():
                yield

    def observe_turn(self, subject, conversation, message, outcome):
        if self.turn_observer is not None:
            self.turn_observer.record(subject, conversation, message, outcome)

    def record_activity(self, subject, operation, outcome, conversation, message=None, target=None):
        from .alert_changes import CHANGES
        CHANGES.mark(self.tenant)  # The alert notifier reads only marked tenants.
        with self.mutation():
            recorded_at = time.time()
            self._last_activity_id = self.records.execute(Op.RECORD_ACTIVITY_INSERT,
                (recorded_at, subject, operation, outcome, conversation, message, target)).fetchone()[0]
            return recorded_at

    # True when the content service keeps these records for later requests of its thread.
    kept_records = False

    def close(self):
        if not self.kept_records:
            self.records.close()

    # ADR 0275: the delivery broker's entries of one turn, in the content database.
    def _store_delivery_entry(self, pending, outcome='confirmed'):
        """Inside a write transaction: the entry, once, within the turn budget."""
        row = None
        if pending['closed']:
            # The turn's finish is stored: only an exact replay of a listed write may commit.
            row = self.records.execute(Op.DELIVERY_TURN_ENTRY_SELECT, (pending['entry'],)).fetchone()
            if row is None:
                raise ProviderDenied('Content delivery turn already finished.')
        elif self.records.execute(Op.DELIVERY_TURN_ENTRY_INSERT, (
            pending['entry'], pending['turn'], pending['operation'], pending['round'], pending['position'],
            pending['digest'], pending['result_digest'], outcome, pending['budget'])).rowcount == 1:
            return
        row = row or self.records.execute(Op.DELIVERY_TURN_ENTRY_SELECT, (pending['entry'],)).fetchone()
        if row is None:
            raise ProviderDenied('Content delivery turn budget exceeded.')
        if tuple(row[:2]) != (pending['digest'], pending['result_digest']) and not pending.get('keeps_first_decision'):
            # ADR 0275 amendment of 2026-11-12: a replayed delivery keeps its first decision's entry.
            raise ProviderDenied('Conflicting content delivery entry.')

    @contextmanager
    def delivery_entry(self, pending):
        """Around one effect: its first write transaction also stores this entry."""
        DELIVERY_ENTRY.value = dict(pending, tenant=self.tenant)
        try:
            yield
        finally:
            DELIVERY_ENTRY.value = None

    def delivery_denied(self, pending):
        """A write that was refused: its entry says so, unless the write committed first."""
        with self.records.operation():
            self._store_delivery_entry(pending, 'denied')

    def delivery_entries(self, turn):
        with self.records.operation(readonly=True):
            rows = self.records.execute(Op.DELIVERY_TURN_ENTRY_LIST, (turn,)).fetchall()
        return [{'operation': row[0], 'round': row[1],
                 'position': 'terminal' if row[2] == 'terminal' else int(row[2]),
                 'digest': row[3], 'result_digest': row[4], 'outcome': row[5]} for row in rows]

    @contextmanager
    def transaction(self, conversation=None, durable=True):
        """``conversation`` names the one conversation the write changes when it counts nothing across
        conversations; it then waits only for that conversation's writers (ADR 0276 amendment of 2026-11-12).
        ``durable`` False: the commit does not wait for the disk flush (amendment of 2026-11-13). Only an
        append to a running turn and its usage record (docs/editions.md decision 2g) use it; the turn's finish commits
        durably and refuses a lost append."""
        # The turn events of an observer are staged here and sent after the commit; with no observer, none are.
        self._turn_metric_events = [] if turn_events_staged() else None
        scope = {'conversation': conversation} if conversation is not None else {}
        if scope and not durable:
            scope['durable'] = False
        try:
            with self.records.operation(**scope):
                yield
                pending = getattr(DELIVERY_ENTRY, 'value', None)
                if pending is not None and pending['tenant'] == self.tenant:
                    # ADR 0275: the delivery broker's entry commits with the first write of its effect.
                    DELIVERY_ENTRY.value = None
                    self._store_delivery_entry(pending)
            # Never send while a content transaction holds its write lock.
            try:
                from .metric_hooks import emit_committed_turn
                for group, outcome, seconds in self._turn_metric_events or ():
                    try:
                        emit_committed_turn(group, outcome, seconds)
                    except Exception:
                        pass
            except Exception:
                pass
        finally:
            self._turn_metric_events = None

    @contextmanager
    def read_snapshot(self):
        """ADR 0204: a read-only snapshot that never takes the write lock (WAL), so a
        long read does not hold up the writers of other members of the company."""
        with self.records.read_snapshot():
            yield

    def allocate_cursor(self, conversation, subject, message):
        # One upsert that returns the new cursor; the write order holds the conversation lock.
        cursor = self.records.execute(Op.ALLOCATE_CURSOR_UPSERT, (conversation, subject)).fetchone()[0]
        inserted = self.records.execute(Op.ALLOCATE_CURSOR_INSERT_2,
                        (conversation, subject, message, cursor))
        if inserted.rowcount != 1:
            raise ProviderDenied('Conversation cursor source unavailable.')
        return cursor

    # Set by ConversationService.open_conversation: the process's KeyChecks, or None to check each time.
    key_checks = None
    # Set with key_checks: the process's TranscriptChecks, or None to read the whole transcript at each append.
    transcript_checks = None

    def key(self, subject, action, conversation, message=None):
        return self._cipher(subject, action, conversation, message, check=False)[0]

    def _cipher(self, subject, action, conversation, message=None, *, check=True, known=True):
        """The conversation cipher and, with key_checks, whether this key already opened the conversation.
        ``known`` False gives only the key's fingerprint."""
        identifier(subject)
        identifier(conversation)
        if message is not None:
            identifier(message)
        # ADR 0282 decision 1: no step comes between this authorize and this key resolve.
        pair = KEY_PAIR.set(True)
        try:
            if self.authorize(self.tenant, subject, action, conversation, message) is not True:
                raise ProviderDenied('Content access denied.')
            key = self.resolve_key(self.tenant, subject)
        finally:
            KEY_PAIR.reset(pair)
        if not isinstance(key, bytes) or len(key) != 32:
            raise ProviderDenied('Conversation custody unavailable.')
        checks = self.key_checks
        if checks is None or not check:
            return AESGCM(key), None
        fingerprint = KeyChecks.fingerprint(key)
        return AESGCM(key), (fingerprint, known and checks.known(self.tenant, subject, conversation, fingerprint))

    def _key_checked(self, check, subject, conversation):
        """After a read that proved the key: remember it (decision A)."""
        if check is not None and not check[1]:
            self.key_checks.passed_check(self.tenant, subject, conversation, check[0])

    _AAD_PLAIN = re.compile(r'[A-Za-z0-9_.:-]+')

    def aad(self, subject, conversation, message, kind, sequence):
        plain = self._AAD_PLAIN
        tenant = self.tenant
        if (type(sequence) is int
                and type(tenant) is str and plain.fullmatch(tenant)
                and type(subject) is str and plain.fullmatch(subject)
                and type(conversation) is str and plain.fullmatch(conversation)
                and type(message) is str and plain.fullmatch(message)
                and type(kind) is str and plain.fullmatch(kind)):
            return f'[1,"{tenant}","{subject}","{conversation}","{message}","{kind}",{sequence}]'.encode('ascii')
        return json.dumps([1, tenant, subject, conversation, message, kind, sequence],
                          separators=(',', ':')).encode()

    def write(self, cipher, subject, conversation, message, kind, sequence, value):
        nonce = os.urandom(12)
        encrypted = cipher.encrypt(nonce, json.dumps(value, separators=(',', ':')).encode(),
                                   self.aad(subject, conversation, message, kind, sequence))
        self.records.execute(Op.WRITE_INSERT,
                        (conversation, subject, message, kind, sequence, nonce, encrypted))
        if kind in ('user', 'agent-turn', 'terminal'):
            operation = {'user': 'turn.submitted', 'agent-turn': 'turn.started', 'terminal': 'turn.finished'}[kind]
            outcome = value['outcome'] if kind == 'terminal' else ('scheduled' if value.get('origin') == 'schedule' else 'recorded')
            recorded_at = self.record_activity(subject, operation, outcome, conversation, message)
            if kind in ('user', 'agent-turn'):
                self.observe_turn(subject, conversation, message, 'in-progress')
            self._observe_turn_write(subject, conversation, message, kind, sequence, value, recorded_at)
            if kind == 'terminal' and self.transcript_checks is not None:
                self.transcript_checks.drop((self.tenant, subject, conversation, message))
        elif kind == 'answer' and sequence == 0:
            self._observe_turn_write(subject, conversation, message, kind, sequence, value, time.time())
        return nonce

    def _observe_turn_write(self, subject, conversation, message, kind, sequence, value, recorded_at):
        """Stage numeric facts only. Identity stays in this existing content store."""
        pending = getattr(self, '_turn_metric_events', None)
        if pending is None:
            return
        try:
            from .metric_hooks import turn_write_events
            events = turn_write_events(self.records, kind, sequence,
                                       value.get('outcome') if kind == 'terminal' else None, recorded_at,
                                       subject, conversation, message)
            if len(pending) + len(events) <= 8:
                pending.extend(events)
        except Exception:
            # Optional SQL or projection failure cannot refuse content storage.
            return

    def read(self, cipher, subject, conversation, message, kind, sequence):
        op = Op.READ_KEPT_SELECT if kind in KEPT_KIND_SET else Op.READ_SELECT
        row = self.records.execute(op, (conversation, subject, message, kind, sequence)).fetchone()
        if row is None:
            raise ProviderDenied('Content not found.')
        return self._decrypted(cipher, subject, conversation, message, kind, sequence, row[0], row[1])

    def _decrypted(self, cipher, subject, conversation, message, kind, sequence, nonce, ciphertext):
        try:
            return json.loads(cipher.decrypt(nonce, ciphertext,
                              self.aad(subject, conversation, message, kind, sequence)))
        except (InvalidTag, ValueError, TypeError):
            raise ProviderDenied('Content authentication failed.') from None

    # The operations of a turn's own events, which this store writes for each turn (:meth:`record_activity`). A
    # turn's expiry deletes its rows of these operations, and the scoped retention pages read them as recent activity
    # of the conversation. A row of another operation is not a turn's own event: the expiry keeps it and the pages
    # do not read it.
    TURN_OPERATIONS = ('turn.submitted', 'turn.started', 'turn.finished', 'turn.clarification', 'turn.paused',
                       'bot.alert', 'routine.problem', 'routine.quiet', 'turn.question')

    def _prefetched(self, subject, conversation, messages, kinds=None, start=0, include_feedback=False):
        """The turns' content rows in one read, where the records support it; a history page
        made about 18 queries for each turn. Use it inside the read snapshot of those reads. With
        ``kinds``, only those rows of one message are read, and other reads go to the store."""
        if not messages or getattr(self.records, '_prefetch', None) is not None:
            return nullcontext()
        scope = getattr(self.records, 'prefetched', None)
        if scope is None:
            return nullcontext()
        return scope(subject, conversation, messages, **({} if kinds is None else {'kinds': kinds}),
                     **({'start': start} if start else {}),
                     **({'include_feedback': True} if include_feedback else {}))


del (_EvidenceFinishMixin, _HistoryAndSearchMixin, _NotesAndFilesMixin,
     _RetentionAlertsMixin, _TurnsTranscriptsMixin)
