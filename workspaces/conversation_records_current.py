"""Shared current conversation operation ownership.

docs/editions.md: the operation types that an extension adds are admitted too; one whose values are a
mapping names them, as the namespace check does.
"""
from contextlib import contextmanager
from enum import Enum, unique
import json
import threading

from .content_operation_records import admitted
from .conversation_records import ConversationNamespaceMissing, ConversationOperation
from .errors import ProviderDenied


@unique
class NamespaceOperation(Enum):
    # Named values bind data only. The adapter supplies tenant, never the caller.
    NAMESPACE = 'SELECT tenant FROM conversation_namespaces WHERE tenant=%(tenant)s'


class BoundNamespaceRecords:
    """Use a trusted namespace binding with an existing checked operation leaf.

    Formerly ``workspaces.turn_outcome_records.BoundTurnOutcomeRecords``.

    The namespace is checked at the first operation of these records only. The runtime role
    cannot delete a namespace, and every table that these records use has a foreign key to it, so
    the commit of a later write of a namespace that an operator removed fails; such a namespace has no
    rows left in those tables to read. After a failed operation the next one checks again. The bot
    store tables have no such key."""
    _namespace_checked = False
    @property
    def tenant(self):
        return self._tenant

    @property
    def in_transaction(self):
        return self._active and not self._readonly and self._operation_thread == threading.get_ident()

    @contextmanager
    def operation(self, *, readonly=False, conversation=None, durable=True):
        try:
            with super().operation(readonly=readonly, conversation=conversation, durable=durable):
                self._operation_thread = threading.get_ident()
                try:
                    if not self._namespace_checked:
                        self._check_namespace()
                        self._namespace_checked = True
                    yield
                finally:
                    self._operation_thread = None
        except BaseException:
            # A failed operation, such as a write that a namespace key refused at commit, makes the
            # next operation check the namespace again, so reads then refuse too (review of an internal merge request).
            self._namespace_checked = False
            raise

    @contextmanager
    def read_snapshot(self):
        if self._active:
            if self._operation_thread != threading.get_ident():
                raise ProviderDenied('Conversation transaction belongs to another operation.')
            yield
        else:
            with self.operation(readonly=True):
                yield

    def execute(self, operation, parameters=None):
        if not self._active or self._operation_thread != threading.get_ident():
            raise ProviderDenied('Conversation records require their owning operation.')
        if parameters is not None and (not isinstance(parameters, dict) or 'tenant' in parameters):
            raise ProviderDenied('Conversation record parameters denied.')
        return super().execute(operation, dict(parameters or {}, tenant=self.tenant))

    def read(self, operation, parameters=None):
        """One ``SELECT`` outside an operation, with no transaction (decision E). The first read of these
        records, and the first after a failed operation, runs in a read operation, which checks the namespace."""
        if self._active:
            return BoundNamespaceRecords.execute(self, operation, parameters)
        if not self._namespace_checked:
            with self.operation(readonly=True):
                return BoundNamespaceRecords.execute(self, operation, parameters)
        if parameters is not None and (not isinstance(parameters, dict) or 'tenant' in parameters):
            raise ProviderDenied('Conversation record parameters denied.')
        try:
            return super().read(operation, dict(parameters or {}, tenant=self.tenant))
        except BaseException:
            self._namespace_checked = False
            raise

    def _check_namespace(self):
        if self.execute(NamespaceOperation.NAMESPACE).fetchone() is None:
            raise ProviderDenied('Conversation namespace unavailable.')


class CurrentConversationRecords(BoundNamespaceRecords):
    operation_type = (ConversationOperation, NamespaceOperation)
    # docs/editions.md: an extension's conversation operations are positional like ConversationOperation, or name
    # their values in a mapping.
    operation_part = 'conversation'
    _prefetch = None

    @contextmanager
    def prefetched(self, subject, conversation, messages, kinds=None, start=0, include_feedback=False):
        """Read every content row of ``messages`` in one statement and answer their per-turn
        reads from it while the scope lasts. Call it inside the read snapshot that the reads use.
        With ``kinds`` only those rows of one message are read, and other reads are not answered.
        With ``start`` the records before it come without their ciphertext, and a read of one goes to the store.
        With ``include_feedback`` (and ``kinds`` None), also read ``answer_feedback`` ratings for the page in one statement."""
        if self._prefetch is not None:
            yield
            return
        feedback_rows = None
        if kinds is None:
            message_list = list(messages)
            rows = self.execute(ConversationOperation.HISTORY_CONTENT_SELECT,
                                (subject, conversation, message_list)).fetchall()
            if include_feedback:
                feedback_rows = self.execute(ConversationOperation.FEEDBACK_PAGE_SELECT,
                                             (conversation, subject, message_list)).fetchall()
        elif start:
            (message,) = messages
            rows = self.execute(ConversationOperation.MESSAGE_CONTENT_FROM_SELECT,
                                (subject, conversation, message, list(kinds), start)).fetchall()
        else:
            (message,) = messages
            rows = self.execute(ConversationOperation.MESSAGE_CONTENT_SELECT,
                                (subject, conversation, message, list(kinds))).fetchall()
        self._prefetch = ContentPrefetch(subject, conversation, messages, rows, kinds, feedback=feedback_rows)
        try:
            yield
        finally:
            self._prefetch = None

    def _check_namespace(self):
        if self.execute(NamespaceOperation.NAMESPACE).fetchone() is None:
            raise ConversationNamespaceMissing('Conversation namespace unavailable.')

    def execute(self, operation, parameters=()):
        if not admitted(self, operation):
            raise ProviderDenied('A conversation query requires its closed operation.')
        prefetch = self._prefetch
        if prefetch is not None and type(parameters) is tuple:
            answered = prefetch.answer(operation, parameters)
            if answered is not None:
                return answered
        if isinstance(operation, NamespaceOperation):
            if parameters == ():
                parameters = None
        elif isinstance(operation, ConversationOperation) or not isinstance(parameters, dict):
            if not isinstance(parameters, (tuple, list)):
                raise ProviderDenied('Conversation operation values denied.')
            if prefetch is not None and type(parameters) is not tuple:
                answered = prefetch.answer(operation, tuple(parameters))
                if answered is not None:
                    return answered
            parameters = {'p' + str(index): value for index, value in enumerate(parameters)}
        if not self._active:
            if not operation.value.lstrip().startswith('SELECT'):
                raise ProviderDenied('Conversation mutation requires its transaction.')
            # ADR 0255 amendment of 2026-11-12 (decision E): one read outside an operation is one statement
            # with no transaction; before, it made a read transaction of its own.
            return self.read(operation, parameters)
        return super().execute(operation, parameters)

    def executemany(self, operation, parameters):
        for values in parameters:
            self.execute(operation, values)


# The per-turn reads of a history page that a page-wide read of its content rows answers.
# Each answer gives the rows that its statement in conversation_records.py gives for the same
# subject, conversation and message: the same kind and sequence filter and the same order.
_ROW_EXISTS = {
    ConversationOperation.TERMINAL_EXISTS_SELECT: ('terminal', None),
    ConversationOperation.AGENT_TURN_EXISTS_SELECT: ('agent-turn', 0),
    ConversationOperation.CITATIONS_SELECT: ('citations', 0),
    ConversationOperation.PLUGINS_SELECT: ('plugins', 0),
    ConversationOperation.PLUGIN_LOADS_SELECT: ('plugin-loads', 0),
    ConversationOperation.HISTORY_TURN_READ_SELECT_2: ('verification', 0),
}
_ROW_SEQUENCES = {
    ConversationOperation.CHUNK_COUNT_SELECT: 'answer',
    ConversationOperation.AGENT_RECORDS_SELECT: 'agent-record',
    ConversationOperation.SOURCES_SELECT: 'source',
    ConversationOperation.STEER_SELECT: 'steer',
    ConversationOperation.SHOWN_META_SELECT: 'shown',
}
_TURN_MARKS = ('stopped', 'set_aside', 'working', 'failure', 'citation_details', 'next_steps', 'correction',
               'compacted', 'context_fill', 'steer', 'clarification', 'work', 'remembered', 'question')


def _kind_of(operation, values):
    """The one content kind an answered operation reads, or None for several kinds."""
    if operation in (ConversationOperation.READ_SELECT, ConversationOperation.READ_KEPT_SELECT,
                     ConversationOperation.OBSERVE_DELIVERY_SELECT):
        return values[3]
    if operation in _ROW_EXISTS:
        return _ROW_EXISTS[operation][0]
    if operation in _ROW_SEQUENCES:
        return _ROW_SEQUENCES[operation]
    if operation is ConversationOperation.ALIGNMENT_SELECT:
        return 'alignment'
    return None


class PrefetchedRows(list):
    """The rows of one answered query, read as a cursor."""
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class ContentPrefetch:
    """The content rows of some messages of one subject's conversation, read in one statement."""
    def __init__(self, subject, conversation, messages, rows, kinds=None, feedback=None):
        self.subject, self.conversation, self.messages = subject, conversation, frozenset(messages)
        self.kinds = None if kinds is None else frozenset(kinds)
        self.rows = {}
        for message, kind, sequence, nonce, ciphertext in rows:
            if message not in self.messages:
                raise ProviderDenied('Prefetched content names another message.')
            if kind is None:
                frame = memoryview(ciphertext)
                for _, p_kind, p_seq, nonce_hex, offset, length in json.loads(bytes(nonce)):
                    if self.kinds is not None and p_kind not in self.kinds:
                        continue
                    self.rows.setdefault((message, p_kind), {})[p_seq] = (
                        bytes.fromhex(nonce_hex), bytes(frame[offset:offset + length]))
                continue
            if self.kinds is not None and kind not in self.kinds:
                raise ProviderDenied('Prefetched content names another message.')
            self.rows.setdefault((message, kind), {})[sequence] = (nonce, ciphertext)
        if feedback is None:
            self.feedback = None
        else:
            self.feedback = {}
            for message, rating in feedback:
                if message not in self.messages:
                    raise ProviderDenied('Prefetched content names another message.')
                self.feedback[message] = rating

    def answer(self, operation, values):
        """The rows that ``operation`` gives for ``values``, or None when this read does not cover it."""
        if operation is ConversationOperation.READ_SELECT or operation is ConversationOperation.READ_KEPT_SELECT:
            conversation, subject, message, kind, sequence = values
            if subject != self.subject or conversation != self.conversation or message not in self.messages:
                return None
            if self.kinds is not None and kind not in self.kinds:
                return None
            row = self.rows.get((message, kind), {}).get(sequence)
            if row is not None and row[1] is None:
                return None  # Read without its ciphertext (a start): the store answers.
            return PrefetchedRows([] if row is None else [row])
        if operation is ConversationOperation.FEEDBACK_SELECT:
            if self.feedback is None:
                return None
            conversation, subject, message = values
            if (subject, conversation) != (self.subject, self.conversation) or message not in self.messages:
                return None
            rating = self.feedback.get(message)
            return PrefetchedRows([] if rating is None else [(rating,)])
        if operation is ConversationOperation.OBSERVE_DELIVERY_SELECT:
            subject, conversation, message, kind, sequence = values
        elif operation in _ROW_EXISTS or operation in _ROW_SEQUENCES or operation in (
                ConversationOperation.ALIGNMENT_SELECT, ConversationOperation.HISTORY_TURN_READ_SELECT):
            subject, conversation, message = values
        else:
            return None
        if (subject, conversation) != (self.subject, self.conversation) or message not in self.messages:
            return None
        if self.kinds is not None and _kind_of(operation, values) not in self.kinds:
            return None  # A kind this read did not fetch: the store answers.
        if operation is ConversationOperation.OBSERVE_DELIVERY_SELECT:
            return PrefetchedRows([(1,)] if sequence in self.rows.get((message, kind), {}) else [])
        if operation in _ROW_EXISTS:
            kind, sequence = _ROW_EXISTS[operation]
            found = self.rows.get((message, kind), {})
            count = len(found) if sequence is None else int(sequence in found)
            return PrefetchedRows([(1,)] * count)
        if operation in _ROW_SEQUENCES:
            found = self.rows.get((message, _ROW_SEQUENCES[operation]), {})
            if operation is ConversationOperation.CHUNK_COUNT_SELECT:
                # The size column of the answer query: its ciphertext's bytes.
                return PrefetchedRows([(sequence, len(found[sequence][1])) for sequence in sorted(found)])
            return PrefetchedRows([(sequence,) for sequence in sorted(found)])
        if operation is ConversationOperation.ALIGNMENT_SELECT:
            return PrefetchedRows([(max(self.rows.get((message, 'alignment'), {None: None})),)])
        return PrefetchedRows([(kind,) for kind in _TURN_MARKS if 0 in self.rows.get((message, kind), {})])
