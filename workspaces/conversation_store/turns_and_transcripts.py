"""Turn submission, answer chunks, agent transcripts, and delivery observation."""

from contextlib import contextmanager
import json

from guest.hermes.protocol import single_tool_search_call

from ..background_questions import (
    QUESTION_LEAST_SECONDS,
    QUESTION_WAIT_SECONDS,
    QUESTIONS_PER_TURN,
    answer_checked,
    questions_checked,
    waited,
)
from ..conversation_records import ConversationOperation as Op
from ..conversation_validators import (
    AGENT_RECORD_LIMIT,
    AGENT_TOOL_VALUE_LIMIT,
    ANSWER_LIMIT,
    CHUNK_OVERHEAD,
    MESSAGE_LIMIT,
    READ_ONLY_ORIGINS,
    TERMINAL_OUTCOMES,
    TRANSCRIPT_KINDS,
    TranscriptState,
    _CORRECTION_ABSENT,
    _bridged_result,
    agent_record_bytes,
    bounded_text,
    identifier,
    resolved_agent_records,
)
from ..errors import ProviderDenied
from ..model_protocol import MAX_ARGUMENT_BYTES, MAX_ROUNDS, NAME, validate_text
from ..tool_provenance import BROWSER_NAVIGATE_TOOLS, BROWSER_PAGE_CONTENT_TOOLS
from . import _conv


class TurnsTranscriptsMixin:
    """Turn admission, answer chunks, agent transcript records, and delivery checks."""

    def submitted(self, subject, request):
        """The (conversation, message) that a submit of this request stored, or None."""
        identifier(subject)
        identifier(request)
        with self.records.operation(readonly=True):
            row = self.records.execute(Op.SUBMIT_SELECT, (subject, request)).fetchone()
        return None if row is None else (row[0], row[1])

    def submit(self, subject, conversation, request, text, origin=None, *, preload_tools=None, attachments=None,
               routine=None, agent=None, hop=None, spoken=False, reports=None, event=None):
        identifier(request)
        bounded_text(text, MESSAGE_LIMIT)
        if origin not in (None, 'schedule', 'room', 'job', 'job-report', 'event', *READ_ONLY_ORIGINS):
            raise ProviderDenied('Invalid turn origin.')
        record = {'text': text, 'request': request}
        if (event is not None) != (origin == 'event'):
            raise ProviderDenied('Invalid turn origin.')
        if event is not None:
            # ADR 0316 section 5: the outside event, apart from the text, which is the member's instruction.
            from ..event_triggers import event_checked
            record['event'] = event_checked(event)
        if (reports is not None) != (origin == 'job-report'):
            raise ProviderDenied('Invalid turn origin.')
        if reports is not None:
            # ADR 0316 section 4: the host's closed record of the jobs that this turn reports, and their end states.
            from ..conversation_validators import job_reports_checked
            record['reports'] = job_reports_checked(reports)
        if (agent is not None) != (origin in READ_ONLY_ORIGINS):
            raise ProviderDenied('Invalid turn origin.')
        if agent is not None:
            # ADR 0260 section 3: the host's label of the agent that wrote this text.
            record['agent'] = bounded_text(agent, 256) and agent
        if hop is not None:
            # ADR 0260 amendment 2026-11-12: the host's count of replies in this chain.
            from ..agent_message_tools import AGENT_MESSAGE_HOPS
            if origin != 'agent-reply' or type(hop) is not int or not 1 <= hop <= AGENT_MESSAGE_HOPS:
                raise ProviderDenied('Invalid turn origin.')
            record['hop'] = hop
        if routine is not None:
            # The name of the routine or the event trigger that woke the turn, as it was
            # at the wake; a label for the page, never an identifier.
            from ..schedule_store import ScheduleRefused, checked_name
            try:
                routine = checked_name(routine)
            except ScheduleRefused:
                raise ProviderDenied('Invalid routine name.') from None
            if origin not in ('schedule', 'event'):
                raise ProviderDenied('Only a scheduled wake or an event carries a routine name.')
            if routine is not None:
                record['routine'] = routine
        if attachments:
            # ADR 0141: the member's attachment records, never the bytes.
            from ..chat_attachments import attachment_records
            if origin is not None:
                raise ProviderDenied('Only a member\'s own message carries attachments.')
            record['attachments'] = attachment_records(attachments)
        if spoken is not False:
            # ADR 0305: the member spoke this message; speech recognition wrote the text.
            if spoken is not True or origin is not None:
                raise ProviderDenied('Only a member\'s own message is spoken.')
            record['spoken'] = True
        if preload_tools is not None:
            from ..tool_preload import checked_names
            if origin != 'schedule':
                raise ProviderDenied('Only a scheduled wake carries preload hints.')
            if hints := checked_names(preload_tools):
                record['preload_tools'] = hints
        if origin is not None:
            record['origin'] = origin  # ADR 0039: the requesting principal was a schedule, not the subject.
        cipher, check = self._cipher(subject, 'submit', conversation)
        with self.transaction():
            if check is None or not check[1]:
                # Decision A: the key proof, once for each conversation and key in the process.
                self.read(cipher, subject, conversation, conversation, 'conversation', 0)
                self._key_checked(check, subject, conversation)
            previous = self.records.execute(Op.SUBMIT_SELECT,
                                       (subject, request)).fetchone()
            if previous:
                if previous[0] != conversation:
                    raise ProviderDenied('Conflicting idempotency key.')
                value = self.read(cipher, subject, conversation, previous[1], 'user', 0)
                if value != record:
                    raise ProviderDenied('Conflicting idempotency key.')
                return previous[1]
            message = str(_conv().uuid4())
            self.write(cipher, subject, conversation, message, 'user', 0, record)
            self.allocate_cursor(conversation, subject, message)
            for item in record.get('attachments', []):
                self.records.execute(Op.SUBMIT_INSERT,
                                (item['id'], subject, conversation, message))
            self.records.execute(Op.SUBMIT_INSERT_2,
                            (subject, request, conversation, message))
        return message

    def preload_tools(self, subject, conversation, message):
        """Host-only metadata from the same authorized encrypted user record."""
        from ..tool_preload import checked_names
        cipher = self.key(subject, 'history', conversation)
        user = self.read(cipher, subject, conversation, message, 'user', 0)
        return checked_names(user.get('preload_tools', []))

    def chunk_count(self, subject, conversation, message):
        """The number of a turn's contiguous answer chunks, without decrypting them."""
        return len(self._chunk_sizes(subject, conversation, message))

    def _chunk_sizes(self, subject, conversation, message):
        """The ciphertext size of each contiguous answer chunk, in order, without decrypting them."""
        rows = [tuple(row) for row in self.records.execute(Op.CHUNK_COUNT_SELECT,
            (subject, conversation, message))]
        if [row[0] for row in rows] != list(range(len(rows))):
            raise ProviderDenied('Incomplete content sequence.')
        return [row[1] for row in rows]

    def chunks(self, cipher, subject, conversation, message):
        return [self.read(cipher, subject, conversation, message, 'answer', n)
                for n in range(self.chunk_count(subject, conversation, message))]

    agent_record_bytes = staticmethod(agent_record_bytes)

    @staticmethod
    def agent_tool_name(value):
        if not isinstance(value, str) or NAME.fullmatch(value) is None:
            raise ProviderDenied('Invalid agent tool name.')
        return value

    @staticmethod
    def agent_text(value, limit):
        try:
            return validate_text(value, limit)
        except ProviderDenied as exc:
            raise ProviderDenied('Invalid agent transcript text.') from exc

    @classmethod
    def agent_record(cls, round_number, origin, record):
        if (type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS
                or origin not in ('guest-declared', 'host-observed') or not isinstance(record, dict)):
            raise ProviderDenied('Invalid agent transcript origin.')
        kind = record.get('type')
        if kind == 'message':
            if set(record) != {'type', 'role', 'content'}:
                raise ProviderDenied('Invalid agent message record.')
            cls.agent_text(record['content'], AGENT_TOOL_VALUE_LIMIT)
            roles = ('user', 'assistant') if origin == 'guest-declared' else ('assistant',)
            if record['role'] not in roles:
                raise ProviderDenied('Invalid agent message role.')
        elif kind == 'tool_call':
            fields = set(record)
            # ADR 0024 amendment 2026-10-07: a call the host made itself at
            # the start of a turn carries preload: true.
            if (origin != 'host-observed' or fields not in (
                    {'type', 'id', 'name', 'arguments'},
                    {'type', 'id', 'name', 'arguments', 'preload'},
                    {'type', 'id', 'name', 'arguments', 'programmatic_parent'},
                    {'type', 'id', 'name', 'arguments', 'bridge_name', 'bridge_arguments'},
                    {'type', 'id', 'name', 'arguments', 'bridge_name', 'bridge_arguments', 'preload'})
                    or 'preload' in fields and record['preload'] is not True
                    or not isinstance(record['arguments'], dict)
                    or len(cls.agent_record_bytes(record['arguments'])) > MAX_ARGUMENT_BYTES):
                raise ProviderDenied('Invalid observed tool call.')
            try:
                identifier(record['id'])
            except ProviderDenied as exc:
                raise ProviderDenied('Invalid agent tool-call identifier.') from exc
            cls.agent_tool_name(record['name'])
            if 'programmatic_parent' in record:
                try:
                    identifier(record['programmatic_parent'])
                except ProviderDenied as exc:
                    raise ProviderDenied('Invalid programmatic parent call.') from exc
            elif fields - {'preload'} != {'type', 'id', 'name', 'arguments'}:
                bridge_arguments = record['bridge_arguments']
                if (record['name'] == 'tool_call' or record['bridge_name'] != 'tool_call'
                        or not isinstance(bridge_arguments, dict)
                        or single_tool_search_call(bridge_arguments) != {
                            'name': record['name'], 'arguments': record['arguments']}
                        or len(cls.agent_record_bytes(bridge_arguments)) > MAX_ARGUMENT_BYTES):
                    raise ProviderDenied('Invalid observed tool-call bridge.')
        elif kind == 'provenance_source':
            from ..provenance import validate_source_record
            from ..tool_provenance import (WEB_SEARCH_TOOL, connector_family, connector_source_name,
                                           personal_connector_read)
            if (origin != 'host-observed' or set(record) != {
                    'type', 'tool_call_id', 'name', 'binding_digest', 'source'}
                    or not (record['name'] in BROWSER_PAGE_CONTENT_TOOLS or record['name'] in BROWSER_NAVIGATE_TOOLS
                            or record['name'] == WEB_SEARCH_TOOL
                            or personal_connector_read(record['name'])
                            or connector_family(record['name']) is not None)):
                raise ProviderDenied('Invalid browser provenance record.')
            identifier(record['tool_call_id'])
            digest = record['binding_digest']
            if (not isinstance(digest, str) or len(digest) != 64
                    or any(c not in '0123456789abcdef' for c in digest)):
                raise ProviderDenied('Invalid browser provenance binding.')
            source = validate_source_record(record['source'])
            connector = (personal_connector_read(record['name'])
                         or connector_family(record['name']) is not None)
            expected_access = ({'kind': 'subject-private', 'subject': source['owner']['subject']}
                               if connector else {'kind': 'unknown-access'})
            # ADR 0080: a web search result is a public-source read of unknown access.
            if (source['source_class'] != ('connector-read' if connector else 'public-source'
                                           if record['name'] == WEB_SEARCH_TOOL else 'browser')
                    or not (connector_source_name(record['name'], source['operation']) if connector
                            else source['operation'] == record['name'])
                    or source['access'] != expected_access):
                raise ProviderDenied('Invalid tool provenance label.')
        elif kind == 'tool_result':
            # A guest-declared result is an unconfirmed execution claim.
            # A locally deferred result may retain the exact tool_call wire
            # name while naming the local operation the guest executed.
            # A host-observed result was produced by the host's own relay call.
            fields = set(record)
            if fields not in (
                    {'type', 'tool_call_id', 'name', 'content'},
                    {'type', 'tool_call_id', 'name', 'content', 'programmatic_parent'},
                    {'type', 'tool_call_id', 'name', 'content', 'bridge_name'}):
                raise ProviderDenied('Invalid tool result record.')
            cls.agent_text(record['content'], AGENT_TOOL_VALUE_LIMIT)
            try:
                identifier(record['tool_call_id'])
            except ProviderDenied as exc:
                raise ProviderDenied('Invalid agent tool-call identifier.') from exc
            cls.agent_tool_name(record['name'])
            if 'programmatic_parent' in record:
                try:
                    identifier(record['programmatic_parent'])
                except ProviderDenied as exc:
                    raise ProviderDenied('Invalid programmatic parent call.') from exc
            elif (fields != {'type', 'tool_call_id', 'name', 'content'}
                    and (record['name'] == 'tool_call'
                         or record['bridge_name'] != 'tool_call')):
                raise ProviderDenied('Invalid tool-result bridge.')
        else:
            raise ProviderDenied('Unknown agent transcript record.')
        cls.agent_record_bytes(record)
        return {'round': round_number, 'origin': origin,
                'provenance': 'unknown-access', 'record': record}

    def begin_agent_turn(self, subject, conversation, message, live=None):
        """Fix the base at the admitted user row before any turn output exists."""
        # _cipher authorizes 'append' for this message; a second call with the same values followed it.
        cipher, check = self._cipher(subject, 'append', conversation, message)
        with self.transaction():
            if check is None or not check[1]:
                # Decision A: the key proof, once for each conversation and key in the process.
                # BEGIN_AGENT_TURN_SELECT_2 still requires the admitted user message.
                self.read(cipher, subject, conversation, message, 'user', 0)
                self._key_checked(check, subject, conversation)
            row = self.records.execute(Op.BEGIN_AGENT_TURN_SELECT,
                (conversation, subject, message)).fetchone()
            existing = self.read(cipher, subject, conversation, message, 'agent-turn', 0) if row else None
            if existing is not None:
                if (not isinstance(existing, dict) or set(existing) != {'version', 'base_cursor'}
                        or existing['version'] != 1 or type(existing['base_cursor']) is not int
                        or existing['base_cursor'] < 1):
                    raise ProviderDenied('Invalid agent turn metadata.')
                return existing['base_cursor']
            row = self.records.execute(Op.BEGIN_AGENT_TURN_SELECT_2,
                (conversation, subject, message)).fetchone()
            if row is None:
                raise ProviderDenied('Admitted agent message not found.')
            base_cursor = row[0]
            earlier = [item[0] for item in self.records.execute(Op.BEGIN_AGENT_TURN_SELECT_3,
                (conversation, subject, base_cursor))]
            # Each earlier turn's terminal, chunk count and terminal row in one read.
            with self._prefetched(subject, conversation, earlier):
                for prior in earlier:
                    if not self.terminal_exists(subject, conversation, prior):
                        # ``live`` says whether that turn's run still holds a grant:
                        # a live run's turn is in flight and blocks; a retired
                        # run's unfinished turn reads as failed (2026-09-19).
                        if live is None or live(prior):
                            raise ProviderDenied('Earlier conversation turn is incomplete.')
                        continue
                    # A count of the stored chunks, not their decryption: the
                    # turn's history read decrypts and authenticates each one.
                    count = self.chunk_count(subject, conversation, prior)
                    terminal = self.read(cipher, subject, conversation, prior, 'terminal', 0)
                    if (not isinstance(terminal, dict) or set(terminal) != {'outcome', 'chunks'}
                            or terminal['outcome'] not in TERMINAL_OUTCOMES
                            or terminal['chunks'] != count):
                        raise ProviderDenied('Incomplete terminal content.')
            nonce = self.write(cipher, subject, conversation, message, 'agent-turn', 0,
                               {'version': 1, 'base_cursor': base_cursor})
            if check is not None and self.transcript_checks is not None:
                # The turn starts with this row and no record. An append uses the state only while
                # the stored rows are these rows, so a start that does not commit leaves no effect.
                state = TranscriptState(check[0], [nonce])
                state.pieces = 0
                self.transcript_checks.keep((self.tenant, subject, conversation, message), state)
            return base_cursor

    def agent_turn(self, subject, conversation, message):
        cipher = self.key(subject, 'history', conversation)
        value = self.read(cipher, subject, conversation, message, 'agent-turn', 0)
        if (not isinstance(value, dict) or set(value) != {'version', 'base_cursor'}
                or value['version'] != 1 or type(value['base_cursor']) is not int
                or value['base_cursor'] < 1):
            raise ProviderDenied('Invalid agent turn metadata.')
        return value

    def agent_turn_started(self, subject, conversation, message):
        """Whether the turn began its agent transcript; no content is read."""
        return self.records.execute(Op.AGENT_TURN_EXISTS_SELECT, (subject, conversation, message)).fetchone() is not None

    def terminal_exists(self, subject, conversation, message):
        return self.records.execute(Op.TERMINAL_EXISTS_SELECT, (subject, conversation, message)).fetchone() is not None

    # Set only inside record_scope().
    _record_cache = None

    @contextmanager
    def record_scope(self):
        """Read and check each turn's agent transcript once within this scope.

        A history turn's actions, provenance and connector health, and a
        finish's completion checks, each decrypted and re-validated the whole
        transcript. Only for reads: nothing done inside may append to a
        transcript. Nested scopes share the outer one."""
        if self._record_cache is not None:
            yield
            return
        self._record_cache = {}
        try:
            yield
        finally:
            self._record_cache = None

    def agent_records_with_cipher(self, cipher, subject, conversation, message, *, resolve=True):
        key = (subject, conversation, message, resolve)
        if self._record_cache is not None and key in self._record_cache:
            return list(self._record_cache[key])
        records = self._agent_records(cipher, subject, conversation, message, resolve=resolve)
        if self._record_cache is not None:
            self._record_cache[key] = records
            return list(records)
        return records

    def _agent_records(self, cipher, subject, conversation, message, *, resolve=True, start=0, count=None):
        # The turn's start row and its records in one statement. Each record had its own
        # statement, and each append and each round's context reads the whole transcript, so a
        # turn of 12 records made about 130 statements for it. Inside a wider read of the same
        # rows this adds no statement.
        # A round read that starts after some records reads their rows without the ciphertext.
        with self._prefetched(subject, conversation, [message], kinds=TRANSCRIPT_KINDS, start=start):
            turn = self.read(cipher, subject, conversation, message, 'agent-turn', 0)
            if (not isinstance(turn, dict) or set(turn) != {'version', 'base_cursor'}
                    or turn['version'] != 1 or type(turn['base_cursor']) is not int
                    or turn['base_cursor'] < 1):
                raise ProviderDenied('Invalid agent turn metadata.')
            numbers = [row[0] for row in self.records.execute(Op.AGENT_RECORDS_SELECT, (subject, conversation, message))]
            if numbers != list(range(len(numbers))) or len(numbers) > AGENT_RECORD_LIMIT:
                raise ProviderDenied('Incomplete agent transcript sequence.')
            if count is not None:
                count.append(len(numbers))
            if start > len(numbers):
                raise ProviderDenied('Agent transcript start conflicts.')
            records = [self.read(cipher, subject, conversation, message, 'agent-record', number)
                       for number in numbers[start:]]
            if start and resolve and any(_bridged_result(value) for value in records):
                # A bridged result takes its tool name from a call before it, which may be before ``start``.
                start, records = 0, [self.read(cipher, subject, conversation, message, 'agent-record', number)
                                     for number in numbers]
        # agent_record checked each record before it was stored, and the
        # authenticated encryption binds it to its turn and position, so a read
        # checks only the wrapper.
        for value in records:
            if (not isinstance(value, dict) or set(value) != {'round', 'origin', 'provenance', 'record'}
                    or value['provenance'] != 'unknown-access' or not isinstance(value['record'], dict)):
                raise ProviderDenied('Invalid agent transcript content.')
        return resolved_agent_records(records) if resolve else records

    def agent_records_after(self, subject, conversation, message, start):
        """The turn's count of records and its resolved records from ``start`` on. A round read
        sends only the records that the model worker does not hold; the stored records do not change
        after their append. The records before ``start`` are not decrypted, unless a record from
        ``start`` on is a bridged result: its name comes from a call before it. Then the whole
        transcript is read and resolved, and the records from ``start`` on are returned."""
        if type(start) is not int or not 0 <= start <= AGENT_RECORD_LIMIT:
            raise ProviderDenied('Agent transcript start conflicts.')
        cipher = self.key(subject, 'history', conversation)
        count = []
        with self.read_snapshot():
            records = self._agent_records(cipher, subject, conversation, message, start=start, count=count)
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return count[0], records[len(records) - (count[0] - start):]

    def agent_records(self, subject, conversation, message):
        cipher = self.key(subject, 'history', conversation)
        with self.read_snapshot():
            records = self.agent_records_with_cipher(cipher, subject, conversation, message)
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return records

    def agent_records_of(self, subject, conversation, messages):
        """The agent transcripts of some turns from one read of their content rows: each
        message whose transcript reads and checks, with its records. A message that fails is left
        out; the caller reads that one alone and gets its failure. Before, a context read the
        transcript of the turn before it up to three times, each record with its own statement."""
        cipher = self.key(subject, 'history', conversation)
        found = {}
        with self.read_snapshot(), self._prefetched(subject, conversation, list(messages)):
            for message in messages:
                try:
                    found[message] = self.agent_records_with_cipher(cipher, subject, conversation, message)
                except ProviderDenied:
                    continue
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return found

    def append_agent_record(self, subject, conversation, message, sequence, round_number, origin, record):
        if type(sequence) is not int or not 0 <= sequence < AGENT_RECORD_LIMIT:
            raise ProviderDenied('Invalid agent transcript sequence.')
        value = self.agent_record(round_number, origin, record)
        # _cipher authorizes 'append' for this message; a second call with the same values followed it.
        cipher, check = self._cipher(subject, 'append', conversation, message, known=False)
        # ADR 0276 amendment of 2026-11-13 (owner): an append to a running turn is acknowledged
        # before its disk flush. The finish is durable and refuses a turn that lost an append.
        with self.transaction(conversation, durable=False):
            stored = self._store_agent_record(cipher, subject, conversation, message, sequence, origin, record,
                                              value, check and check[0])
        self._acknowledged(subject, conversation, message)
        return stored

    def _acknowledged(self, subject, conversation, message, piece=None):
        """After the commit of an append: what the turn's finish must find stored.
        ``piece`` is the sequence of an answer piece; without it the write was a record."""
        checks = self.transcript_checks
        state = None if checks is None else checks.get((self.tenant, subject, conversation, message))
        if state is None:
            return
        if piece is None:
            state.record_last = True
        else:
            state.pieces, state.record_last = max(state.pieces or 0, piece + 1), False

    def _acknowledged_stored(self, subject, conversation, message, pieces, acknowledged=None):
        """Inside a finish's transaction: refuse when a write that this process acknowledged before
        its disk flush is not stored. A database failure loses the newest commits first, so the
        answer pieces that the finish read anyway show the loss when the newest write was a piece;
        the record rows are counted only when the newest write was a record (ADR 0276 amendment of
        2026-11-13). A process that started after the append has no state; then the counts that the
        model worker names (``acknowledged``) are checked, with one read of the record count."""
        checks = self.transcript_checks
        state = None if checks is None else checks.get((self.tenant, subject, conversation, message))
        if state is None:
            if acknowledged and (pieces < acknowledged['pieces'] or (
                    acknowledged['records']
                    and self._transcript_token(subject, conversation, message)[0] - 1 < acknowledged['records'])):
                raise ProviderDenied('An acknowledged turn write is not stored.')
            return
        if ((state.pieces is not None and pieces < state.pieces)
                or (state.record_last
                    and self._transcript_token(subject, conversation, message)[0] < state.rows)):
            raise ProviderDenied('An acknowledged turn write is not stored.')

    def _transcript_token(self, subject, conversation, message):
        """The count of the turn's start row and record rows and one digest of their nonces, in the
        order start row, then records: one row, where a read of each nonce gave a row for each record."""
        count, sized, digest = self.records.execute(
            Op.TRANSCRIPT_TOKEN_SELECT, (subject, conversation, message)).fetchone()
        return count, sized, None if digest is None else bytes(digest)

    def _transcript_nonces(self, subject, conversation, message):
        """The nonces of the turn's start row and record rows, in the order of the token: no content."""
        return [bytes(nonce) for _, _, nonce in sorted(
            (kind == 'agent-record', number, nonce) for kind, number, nonce in self.records.execute(
                Op.TRANSCRIPT_ROWS_SELECT, (subject, conversation, message)))]

    def _store_agent_record(self, cipher, subject, conversation, message, sequence, origin, record, value,
                            fingerprint=None):
        """Inside the caller's transaction, which holds the conversation's write lock."""
        checks = self.transcript_checks if fingerprint is not None else None
        key = (self.tenant, subject, conversation, message)
        state = None if checks is None else checks.get(key)
        if state is not None and (state.fingerprint != fingerprint or sequence < state.rows - 1):
            state = None  # Another key or a replay: the whole read decides.
        if state is not None:
            # The check of the stored rows and the insert are one statement. A state whose rows are
            # not the stored rows inserts nothing, and the whole read below decides.
            stored = self._append_kept(cipher, subject, conversation, message, sequence, origin, record, value, state)
            if stored is not None:
                return stored
            state = None
        if state is not None and state.token() != self._transcript_token(subject, conversation, message):
            state = None  # Rows that this state did not take: the whole read decides.
        kept = state is not None
        if kept:
            if sequence != state.rows - 1:
                raise ProviderDenied('Invalid agent transcript sequence.')
        else:
            stored_records = self.agent_records_with_cipher(
                cipher, subject, conversation, message, resolve=False)
            if sequence < len(stored_records):
                if stored_records[sequence] != value:
                    raise ProviderDenied('Conflicting agent transcript replay.')
                return sequence
            if sequence != len(stored_records):
                raise ProviderDenied('Invalid agent transcript sequence.')
            state = TranscriptState(fingerprint)
            for item in stored_records:
                state.add(item['origin'], item['record'])
        state.check(self.tenant, subject, origin, record)
        nonce = self.write(cipher, subject, conversation, message, 'agent-record', sequence, value)
        if checks is not None:
            # The stored rows, with the row of this write, are now the rows of the state.
            for taken in [nonce] if kept else self._transcript_nonces(subject, conversation, message):
                state.took(taken)
            state.add(origin, record)
            if not kept:
                checks.keep(key, state)
        return sequence

    def _append_kept(self, cipher, subject, conversation, message, sequence, origin, record, value, state):
        """An append with the kept state, before any read: the sequence and the record are checked against
        the state, and the insert takes place only while the stored rows are the state's rows. None when they
        are not; nothing is written then. A refusal is given only after a read shows that the state is current."""
        try:
            if sequence != state.rows - 1:
                raise ProviderDenied('Invalid agent transcript sequence.')
            state.check(self.tenant, subject, origin, record)
        except ProviderDenied:
            if state.token() != self._transcript_token(subject, conversation, message):
                return None
            raise
        token = state.token()
        nonce = _conv().os.urandom(12)
        encrypted = cipher.encrypt(nonce, json.dumps(value, separators=(',', ':')).encode(),
                                   self.aad(subject, conversation, message, 'agent-record', sequence))
        inserted = self.records.execute(Op.AGENT_RECORD_CHECKED_INSERT,
            (conversation, subject, message, sequence, nonce, encrypted, token[0], token[2]))
        if inserted.rowcount != 1:
            return None
        state.took(nonce)
        state.add(origin, record)
        return sequence

    def observe_delivery(self, subject, conversation, message, *, sequence=None, text=None, outcome=None,
                         corrected=_CORRECTION_ABSENT):
        """Read an exact committed delivery without writing or replaying it."""
        if corrected is not _CORRECTION_ABSENT and (sequence is not None or outcome != 'round_limit'
                                                    or type(corrected) is not bool):
            raise ProviderDenied('Invalid correction terminal.')
        operation = 'append' if sequence is not None else 'finish'
        cipher = self.key(subject, operation, conversation, message)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            kind, position = ('answer', sequence) if sequence is not None else ('terminal', 0)
            exists = self.records.execute(Op.OBSERVE_DELIVERY_SELECT,
                (subject, conversation, message, kind, position)).fetchone()
            if exists is None:
                return {'found': False}
            expected = text if sequence is not None else {
                'outcome': outcome, 'chunks': len(self.chunks(cipher, subject, conversation, message))}
            if kind == 'terminal' and self._correction(cipher, subject, conversation, message, outcome) is not corrected:
                raise ProviderDenied('Committed correction conflicts.')
            if kind == 'terminal' and outcome == 'completed':
                # A completed request may have been recorded unverified (the
                # answer named a record the turn did not read); the delivery
                # ledger's recovery compares against what was written.
                recorded = self.read(cipher, subject, conversation, message, kind, position)
                if recorded == {**expected, 'outcome': 'unverified'}:
                    return {'found': True, 'result': True}
            if self.read(cipher, subject, conversation, message, kind, position) != expected:
                raise ProviderDenied('Committed delivery conflicts.')
            return {'found': True, 'result': sequence if sequence is not None else True}

    def append_answer(self, subject, conversation, message, sequence, round_number, record_sequence, text):
        """One text piece: its agent transcript record and its answer chunk, in one transaction."""
        if type(sequence) is not int or sequence < 0:
            raise ProviderDenied('Invalid chunk sequence.')
        if type(record_sequence) is not int or not 0 <= record_sequence < AGENT_RECORD_LIMIT:
            raise ProviderDenied('Invalid agent transcript sequence.')
        bounded_text(text, ANSWER_LIMIT)
        record = {'type': 'message', 'role': 'assistant', 'content': text}
        value = self.agent_record(round_number, 'host-observed', record)
        # _cipher authorizes 'append' for this message; a second call with the same values followed it.
        cipher, check = self._cipher(subject, 'append', conversation, message, known=False)
        with self.transaction(conversation, durable=False):  # ADR 0276 amendment of 2026-11-13.
            self._store_agent_record(cipher, subject, conversation, message, record_sequence,
                                     'host-observed', record, value, check and check[0])
            stored = self._store_chunk(cipher, subject, conversation, message, sequence, text)
        self._acknowledged(subject, conversation, message, stored)
        return stored

    def append(self, subject, conversation, message, sequence, text):
        if type(sequence) is not int or sequence < 0:
            raise ProviderDenied('Invalid chunk sequence.')
        bounded_text(text, ANSWER_LIMIT)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation, durable=False):  # ADR 0276 amendment of 2026-11-13.
            stored = self._store_chunk(cipher, subject, conversation, message, sequence, text)
        self._acknowledged(subject, conversation, message, stored)
        return stored

    def _store_chunk(self, cipher, subject, conversation, message, sequence, text):
        """Inside the caller's transaction; acknowledged after its commit. An append commits before the
        disk flush, and the turn's finish refuses a lost piece (ADR 0276 amendment of 2026-11-13)."""
        # An append decrypted every earlier chunk, so an answer of n chunks cost about n*n/2 reads.
        # It now reads the one chunk a replay names, and bounds the answer's size from the ciphertext sizes.
        # One statement gives the user message, the answer chunk sizes and whether the turn has ended.
        user, sizes, ended = None, {}, False
        for kind, number, size, nonce, ciphertext in self.records.execute(
                Op.APPEND_STATE_SELECT, (subject, conversation, message)):
            if kind == 'user' and number == 0:
                user = (nonce, ciphertext)
            elif kind == 'answer':
                sizes[number] = size
            elif kind == 'terminal':
                ended = True
        if user is None:
            raise ProviderDenied('Content not found.')
        self._decrypted(cipher, subject, conversation, message, 'user', 0, *user)
        if sorted(sizes) != list(range(len(sizes))):
            raise ProviderDenied('Incomplete content sequence.')
        sizes = [sizes[number] for number in range(len(sizes))]
        if sequence < len(sizes) and self.read(cipher, subject, conversation, message, 'answer', sequence) == text:
            return sequence
        if ended:
            raise ProviderDenied('Turn already ended.')
        if sequence != len(sizes) or not self._answer_fits(cipher, subject, conversation, message, sizes,
                                                             len(text.encode())):
            raise ProviderDenied('Invalid chunk sequence or answer limit.')
        self.write(cipher, subject, conversation, message, 'answer', sequence, text)
        return sequence

    def _answer_fits(self, cipher, subject, conversation, message, sizes, added):
        """Whether the stored answer chunks and ``added`` bytes stay within ANSWER_LIMIT.

        A chunk is stored as the AES-GCM ciphertext of json.dumps(text): its size less the 16-byte tag
        and the 2 quotes is at least the text's UTF-8 bytes, since JSON escaping never shortens a
        character. When the bound fits, the exact size fits; otherwise the chunks are read and the
        exact UTF-8 bytes decide, as before."""
        if sum(max(size - CHUNK_OVERHEAD, 0) for size in sizes) + added <= ANSWER_LIMIT:
            return True
        return sum(len(chunk.encode()) for chunk in self.chunks(cipher, subject, conversation, message)) + added <= ANSWER_LIMIT

    MAX_STEERING_NOTES = 8

    def append_steering(self, subject, conversation, message, request, text, *, spoken=False):
        """Record a mid-turn steering note from the conversation owner on an unfinished turn."""
        identifier(subject)
        identifier(conversation)
        identifier(message)
        identifier(request)
        bounded_text(text, MESSAGE_LIMIT)
        if type(spoken) is not bool:
            raise ProviderDenied('Invalid spoken flag.')
        cipher = self.key(subject, 'submit', conversation)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            if (self.terminal_exists(subject, conversation, message)
                    or self.records.execute(
                        Op.READ_SELECT, (conversation, subject, message, 'steering_closed', 0)
                    ).fetchone() is not None):
                # The code crosses the service RPC, which drops the text; the chat edge reads it.
                from ..denials import diagnostic
                ended = ProviderDenied('Turn already ended.')
                ended.diagnostic = diagnostic('turn-ended')
                raise ended
            sequences = [row[0] for row in self.records.execute(
                Op.STEER_SELECT, (subject, conversation, message)).fetchall()]
            for seq in sequences:
                existing = self.read(cipher, subject, conversation, message, 'steer', seq)
                if existing['request'] == request:
                    if existing['text'] != text or bool(existing.get('spoken')) != spoken:
                        raise ProviderDenied('Conflict.')
                    return {'message': message, 'sequence': seq}
            if len(sequences) >= self.MAX_STEERING_NOTES:
                from ..denials import diagnostic
                full = ProviderDenied('Too many steering notes for this turn.')
                full.diagnostic = diagnostic('note-limit')
                raise full
            sequence = len(sequences)
            payload = {'request': request, 'text': text, **({'spoken': True} if spoken else {})}
            self.write(cipher, subject, conversation, message, 'steer', sequence, payload)
        return {'message': message, 'sequence': sequence}

    def close_steering(self, subject, conversation, message):
        """Close further steering on the turn's final round and return all accepted notes."""
        identifier(subject)
        identifier(conversation)
        identifier(message)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            if (not self.terminal_exists(subject, conversation, message)
                    and self.records.execute(
                        Op.READ_SELECT, (conversation, subject, message, 'steering_closed', 0)
                    ).fetchone() is None):
                self.write(cipher, subject, conversation, message, 'steering_closed', 0, {'closed': True})
            return self.steering_notes(subject, conversation, message, cipher=cipher)

    # ADR 0316 amendment of 2026-12-28: the questions that a background turn asks its member, and the answers.
    def _stored(self, subject, conversation, message, kind, sequence):
        return self.records.execute(Op.READ_SELECT, (conversation, subject, message, kind, sequence)).fetchone() is not None

    def asked_member(self, subject, conversation, message):
        """Whether this turn asked its member a question. It needs no key."""
        return self._stored(subject, conversation, message, 'question', 0)

    def turn_questions(self, subject, conversation, message, *, cipher=None):
        """The questions of one turn in order, each ``{'call', 'questions', 'asked', 'until', 'answered', 'answer'}``.
        ``answered`` and ``answer`` are None before the member's answer."""
        found = []
        with self.read_snapshot():
            for sequence in range(QUESTIONS_PER_TURN):
                row = self.records.execute(
                    Op.READ_SELECT, (conversation, subject, message, 'question', sequence)).fetchone()
                if row is None:
                    break
                cipher = self.key(subject, 'history', conversation) if cipher is None else cipher
                item = self._decrypted(cipher, subject, conversation, message, 'question', sequence, row[0], row[1])
                reply = self.records.execute(
                    Op.READ_SELECT, (conversation, subject, message, 'question_answer', sequence)).fetchone()
                answer = (self._decrypted(cipher, subject, conversation, message, 'question_answer', sequence,
                                          reply[0], reply[1])
                          if reply is not None else {'answered': None, 'text': None})
                found.append({**item, 'answered': answer['answered'], 'answer': answer['text']})
        return found

    def question_ask(self, subject, conversation, message, call, questions, *, latest=None, shown=None):
        """Keep the question that this turn's ``call`` asks, and return until when the turn waits for the answer, or
        None when it cannot ask another one. The same call again changes nothing. ``latest`` is the end of the turn's
        authority, if it ends. ``shown`` is the conversation that the member's alert opens."""
        identifier(call)
        questions = questions_checked(questions)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            asked, now = self.turn_questions(subject, conversation, message, cipher=cipher), _conv().time.time()
            if asked and asked[-1]['call'] == call:
                if asked[-1]['questions'] != questions:
                    raise ProviderDenied('Conflicting background question.')
                return asked[-1]['until']
            until = now + QUESTION_WAIT_SECONDS - waited(asked, now)
            until = until if latest is None else min(until, latest)
            if len(asked) >= QUESTIONS_PER_TURN or until < now + QUESTION_LEAST_SECONDS:
                return None
            self.write(cipher, subject, conversation, message, 'question', len(asked),
                       {'call': call, 'questions': questions, 'asked': now, 'until': until})
            self.record_activity(subject, 'turn.question', 'asked', conversation if shown is None else shown, message)
        return until

    def question_answer(self, subject, conversation, message, number, text, *, shown=None, check_only=False):
        """Keep the member's answer to question ``number`` of a turn that waits for it. The first answer stands: the
        same answer again changes nothing. A question that is answered, expired or not the latest one takes no other
        answer, and a turn that ended takes none. With ``check_only=True``, only verify that the stored answer matches
        ``text`` identically without writing."""
        answer_checked(message, number, text)
        cipher = self.key(subject, 'submit', conversation)
        if check_only:
            with self.read_snapshot():
                asked = self.turn_questions(subject, conversation, message, cipher=cipher)
                item = asked[number] if number == len(asked) - 1 else None
                if item is not None and item['answered'] is not None and item['answer'] == text:
                    return
            from ..denials import diagnostic
            closed = ProviderDenied('Background question closed.')
            closed.diagnostic = diagnostic('turn-ended')
            raise closed
        with self.transaction(conversation):
            asked = self.turn_questions(subject, conversation, message, cipher=cipher)
            now, item = _conv().time.time(), asked[number] if number == len(asked) - 1 else None
            if item is not None and item['answered'] is not None and item['answer'] == text:
                return
            if (item is None or item['answered'] is not None or now >= item['until']
                    or self.terminal_exists(subject, conversation, message)):
                # The code crosses the service RPC, which drops the text; the chat edge reads it.
                from ..denials import diagnostic
                closed = ProviderDenied('Background question closed.')
                closed.diagnostic = diagnostic('turn-ended')
                raise closed
            self.write(cipher, subject, conversation, message, 'question_answer', number, {'text': text, 'answered': now})
            self.record_activity(subject, 'turn.question', 'closed', conversation if shown is None else shown, message)

    def question_shown(self, subject, conversation, message, *, cipher=None):
        """The latest question of a turn as its member's page shows it, or None: its number and the questions.
        ``answered`` is True when the member answered it. A question whose time passed is not shown."""
        asked = self.turn_questions(subject, conversation, message, cipher=cipher)
        if not asked:
            return None
        if asked[-1]['answered'] is not None:
            return {'answered': True}
        if _conv().time.time() >= asked[-1]['until']:
            return None
        return {'answered': False, 'number': len(asked) - 1, 'questions': asked[-1]['questions']}

    def close_question(self, subject, conversation, message):
        """The turn ended: an alert that still asks for its answer is done."""
        with self.mutation():
            row = self.records.execute(Op.QUESTION_ACTIVITY_SELECT, (subject, message)).fetchone()
            if row is not None and row[0] == 'asked':
                self.record_activity(subject, 'turn.question', 'closed', conversation, message)

    def steering_notes(self, subject, conversation, message, *, cipher=None):
        """Ordered mid-turn steering notes recorded on one turn."""
        identifier(subject)
        identifier(conversation)
        identifier(message)
        if cipher is None:
            with self.read_snapshot():
                has_notes = bool(self.records.execute(
                    Op.STEER_SELECT, (subject, conversation, message)).fetchall())
            if not has_notes:
                return []
            key = self.key(subject, 'history', conversation)
            with self.read_snapshot():
                sequences = [row[0] for row in self.records.execute(
                    Op.STEER_SELECT, (subject, conversation, message)).fetchall()]
                return [
                    {'sequence': seq, 'text': data['text'],
                     **({'spoken': True} if data.get('spoken') else {})}
                    for seq in sequences
                    for data in (self.read(key, subject, conversation, message, 'steer', seq),)]
        sequences = [row[0] for row in self.records.execute(
            Op.STEER_SELECT, (subject, conversation, message)).fetchall()]
        return [
            {'sequence': seq, 'text': data['text'],
             **({'spoken': True} if data.get('spoken') else {})}
            for seq in sequences
            for data in (self.read(cipher, subject, conversation, message, 'steer', seq),)]
