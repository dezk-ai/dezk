"""ADR 0021 encrypted content repository, not a network or isolation boundary.

A trusted service supplies current authorization and a key resolver.
This module does not implement session publication, dispatch admission, provider
calls, retention scheduling, or rollback-resistant backup activation.
"""

from contextlib import ExitStack, contextmanager
import base64
import functools
import bisect
import contextvars
from guest.hermes.protocol import single_tool_search_call
import hashlib
import html
import json
import math
import os
import re
import threading
import time
import unicodedata
from types import MappingProxyType
from uuid import UUID, uuid4
from urllib.parse import unquote, urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .firecracker import ProviderDenied
from .metric_hooks import turn_events_staged
from .tool_provenance import (BROWSER_NAVIGATE_TOOLS, BROWSER_PAGE_CONTENT_TOOLS, BROWSER_TOOL_NAMES,
                              browser_page_result, provider_read_tools)
from .web_search_contract import DESCRIPTION_BYTES, TITLE_BYTES, plain_text
from .citation_evidence import (citation_details, details_checked,
                                has_unread_citations)
from .conversation_records import ConversationConflict, ConversationOperation as Op
from .connector_completion import verification_codes
from .model_follow_through import ROUTINE_RESULT
from .model_protocol import (MAX_ANSWER_BYTES, MAX_ARGUMENT_BYTES, MAX_RECORD_BYTES, MAX_ROUNDS, MAX_SEGMENT_RECORDS,
                             NAME, validate_text)


MESSAGE_LIMIT = 16 * 1024


def cut_chunks(chunks, at):
    """ADR 0178: a stored answer's chunks with the text from ``at`` on removed, and trailing
    white space before it; chunks emptied by the cut are dropped."""
    kept, used = [], 0
    for chunk in chunks:
        if used >= at:
            break
        kept.append(chunk[:at - used])
        used += len(chunk)
    while kept and not kept[-1].rstrip():
        kept.pop()
    if kept:
        kept[-1] = kept[-1].rstrip()
    return kept


class AgentMessageLimit(ProviderDenied):
    """ADR 0260 section 5: a limit stops this message."""


class AgentMessageBusy(ProviderDenied):
    """ADR 0260 section 1: the owner's queue cannot take this message now."""


# ADR 0260 section 6: a turn that another agent's message started, and the reply turn.
READ_ONLY_ORIGINS = ('agent-message', 'agent-reply')
ANSWER_LIMIT = MAX_ANSWER_BYTES  # 128 KiB.
# The AES-GCM tag (16 bytes) and the two JSON quotes around a stored answer chunk.
CHUNK_OVERHEAD = 18
# The content kinds a finish reads before its first write.
FINISH_KINDS = ('user', 'answer', 'source', 'terminal', 'correction', 'citations')
# The rows of one turn's tool transcript: its start row and its records.
TRANSCRIPT_KINDS = ('agent-turn', 'agent-record')
# A turn's history estimate in percent of its compaction threshold; a failed summary can leave it above 100.
CONTEXT_PERCENT_LIMIT = 999
# The context pill's tokens: the model's window, its compaction threshold, the history estimate, and whether
# the company turned prompt caching off for the model. Bounded as the Models page bounds a window.
CONTEXT_TOKEN_FIELDS = frozenset({'window', 'threshold', 'used'})
CONTEXT_TOKENS_LIMIT = 2**31 - 1


def context_tokens_checked(value):
    """A closed copy of a finish's context tokens, or ProviderDenied."""
    if (not isinstance(value, dict) or not CONTEXT_TOKEN_FIELDS <= set(value) <= CONTEXT_TOKEN_FIELDS | {'caching_off'}
            or any(type(value[name]) is not int or not 0 <= value[name] <= CONTEXT_TOKENS_LIMIT
                   for name in CONTEXT_TOKEN_FIELDS)
            or value['threshold'] < 1 or value['threshold'] > value['window']
            or value.get('caching_off', True) is not True):
        raise ProviderDenied('Invalid context tokens.')
    return {name: value[name] for name in sorted(value)}
AGENT_GUEST_CONTENT_LIMIT = 512 * 1024
AGENT_RECORD_LIMIT = 8 * MAX_SEGMENT_RECORDS
# ADR 0275: the delivery broker sets an entry here around one effect; the store writes it
# in the first write transaction of that effect, on the same thread.
DELIVERY_ENTRY = threading.local()
AGENT_RECORD_BYTE_LIMIT = 128 * 1024
AGENT_TOOL_VALUE_LIMIT = MAX_RECORD_BYTES
ALIGNMENT_FIELDS = frozenset({
    'checker_version', 'statement_version', 'request_digest', 'decision', 'mode', 'reason'})
ALIGNMENT_DECISIONS = {'advisory': frozenset({'pass', 'concern', 'unavailable'}),
                       'required': frozenset({'pass', 'block', 'hold'})}
ALIGNMENT_REASON_LIMIT = 4096
ALIGNMENT_ROUND_LIMIT = MAX_ROUNDS
ACTION_HISTORY_LIMIT = 64
ACTION_TEXT_LIMIT = 1024


def published_answer(turn):
    """The text of a stored turn that leaves the chat, as a room post,
    a relay, a shared answer or an agent reply. It starts after the text set aside
    before a correction round and after the working text the agent wrote between
    tool calls; the chat page still shows both."""
    from .connector_route_sources import readable_citations
    start = max(turn.get('set_aside', 0), turn.get('working', 0))
    # A member reads each route reference by its service, not as an encoded request.
    return readable_citations(''.join(turn['chunks'][start:]).strip())


def clarification_alert_preview(answer):
    """Keep the end of a clarifying answer, where the question normally is.

    A clarify call puts its choices and reply line after the question,
    so they are dropped first; long choices otherwise filled the whole preview."""
    from .hermes_clarification import REPLY_MANY, REPLY_ONE
    paragraphs = answer.strip().split('\n\n')
    if paragraphs[-1].strip() in (REPLY_ONE, REPLY_MANY):
        paragraphs.pop()
        while paragraphs and paragraphs[-1].startswith('- '):
            paragraphs.pop()
        answer = '\n\n'.join(paragraphs) or answer
    plain = ' '.join(''.join(char if char.isprintable() else ' ' for char in answer).split())
    if not plain:
        return None
    if len(plain) > 200:
        plain = '…' + plain[-199:]
    while len(plain.encode('utf-8')) > 400:
        plain = plain[1:]
    from .desktop_alert_tools import alert_text
    return alert_text(plain)
# One level of parentheses inside the URL is part of it: a Wikipedia link to
# ``Nvidia_(company)`` was cut at its first ``)`` and never matched the page read.
BROWSER_MARKDOWN_LINK = re.compile(
    r'\[[^\]\n]{1,512}\]\(\s*<?(https?://(?:[^\s<>()]|\([^\s<>()]{0,256}\)){1,2048})>?\s*\)', re.IGNORECASE)
# Any http(s) URL in connector results or in the member's own message.
PLAIN_URL = re.compile(r'https?://[^\s<>"\'`\])]{1,2048}', re.IGNORECASE)


def browser_link_key(value):
    """Compare a cited page with a final browser URL, ignoring fragments."""
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(html.unescape(value))
        scheme = parsed.scheme.lower()
        if scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            return None
        port = parsed.port or (443 if scheme == 'https' else 80)
        # Chromium reports percent-encoded paths; a model writes the characters.
        return scheme, parsed.hostname.lower(), port, unquote(parsed.path) or '/', unquote(parsed.query)
    except ValueError:
        return None

FEEDBACK_RATINGS = frozenset({'useful', 'incorrect', 'missing-source'})
FEEDBACK_COMMENT_LIMIT = 2 * 1024
# The outcomes a finished turn records; owner history reports one of these
# or 'incomplete'. A model continuation outcome is never one of them.
TERMINAL_OUTCOMES = frozenset({'completed', 'unverified', 'failed', 'canceled', 'round_limit'})
CONNECTOR_HEALTH_OUTCOMES = frozenset({
    'read', 'empty', 'credential-expired', 'missing-permission', 'throttled', 'connector-failure',
    # A connector item the member can act on.
    'not-found'})


def connector_health_outcomes():
    """The closed outcomes of a connector read: :data:`CONNECTOR_HEALTH_OUTCOMES` and the stored outcomes of the
    routes of the connector kinds (``health_outcomes``, workspaces/extensions.py). Note: the open edition
    has none of its own."""
    from .connector_manifest import connector_kinds
    return _health_outcomes(connector_kinds())


@functools.cache
def _health_outcomes(kinds):
    return CONNECTOR_HEALTH_OUTCOMES | frozenset(
        outcome for kind in kinds.entries() for outcome in kind.get('health_outcomes', ()))


def connector_read_details():
    """The fixed host detail of a failed connector read, by outcome: ``workspaces.connector_tools.READ_DETAILS`` and
    the details of the connector kinds (``read_details``, workspaces/extensions.py). Note: the open edition
    has only its own."""
    from .connector_manifest import connector_kinds
    return _read_details(connector_kinds())


@functools.cache
def _read_details(kinds):
    from .connector_tools import READ_DETAILS
    added = {}
    for kind in kinds.entries():
        if 'read_details' in kind:
            added.update(kind['read_details']())
    return MappingProxyType({**added, **READ_DETAILS})
# Sources read through host connectors under ADR 0035, and the citations an answer claims.
SOURCE_LIMIT = 64
CITATION_LIMIT = 512
SOURCE_FIELDS = frozenset({'citation', 'provider', 'operation', 'dispatch', 'read_at'})
WEB_SOURCE_PROVIDER = 'web-search'
WEB_SOURCE_TEXT = {'title': TITLE_BYTES, 'snippet': DESCRIPTION_BYTES}


def resolved_agent_record(record, names):
    """One record of resolved_agent_records. ``names`` holds the bridge calls of the records before it."""
    if record['type'] == 'tool_call' and record['name'] == 'tool_call':
        arguments = single_tool_search_call(record['arguments'])
        # A wrapper naming tool_call again stays as stored: the projected
        # record would fail its own check and refuse every later read of
        # the turn (Gemma, iteration 578, 2026-10-04).
        if (arguments is not None
                and NAME.fullmatch(arguments['name']) is not None
                and arguments['name'] != 'tool_call'):
            names[record['id']] = arguments['name']
            return {
                'type': 'tool_call', 'id': record['id'],
                'name': arguments['name'], 'arguments': arguments['arguments'],
                'bridge_name': 'tool_call', 'bridge_arguments': record['arguments'],
            }
    elif (record['type'] == 'tool_result' and record['name'] == 'tool_call'
            and record['tool_call_id'] in names):
        return {**record, 'name': names[record['tool_call_id']],
                'bridge_name': 'tool_call'}
    return record


def _bridged_result(wrapper):
    """A stored tool result that names the bridge tool, so resolved_agent_record needs its call."""
    record = wrapper.get('record') if isinstance(wrapper, dict) else None
    return isinstance(record, dict) and record.get('type') == 'tool_result' and record.get('name') == 'tool_call'


def resolved_agent_records(records):
    """Project legacy bridge records into the current semantic record shape.

    Stored bytes and their digests stay unchanged.
    Every reader receives the resolved operation plus explicit bridge metadata
    for provider replay and guest call matching.
    """
    resolved, names = [], {}
    for wrapper in records:
        value = resolved_agent_record(wrapper['record'], names)
        resolved.append(wrapper if value is wrapper['record'] else {**wrapper, 'record': value})
    return resolved


def verification_checked(value):
    """Validate bounded host completion diagnostics; never provider content."""
    allowed = {'unread-citations': frozenset(), 'unread-browser-links': frozenset(),
               **verification_codes()}
    if (not isinstance(value, dict) or set(value) != {'code', 'checks'}
            or not isinstance(value['code'], str) or value['code'] not in allowed
            or not isinstance(value['checks'], list)
            or len(value['checks']) > len(allowed[value['code']])
            or any(not isinstance(item, str) or item not in allowed[value['code']]
                   for item in value['checks'])
            or len(value['checks']) != len(set(value['checks']))
            or (value['code'] not in ('unread-citations', 'unread-browser-links') and not value['checks'])):
        raise ProviderDenied('Invalid verification diagnostic.')
    return {'code': value['code'], 'checks': list(value['checks'])}


def source_checked(value):
    if (not isinstance(value, dict) or not SOURCE_FIELDS <= set(value)
            or not set(value) - SOURCE_FIELDS <= set(WEB_SOURCE_TEXT)):
        raise ProviderDenied('Invalid source record.')
    # ADR 0035 amendment of 2026-11-17: a web search source may keep the
    # cleaned title and snippet of its result, as bounded plain text.
    text = {}
    for key, limit in WEB_SOURCE_TEXT.items():
        if key in value:
            if value['provider'] != WEB_SOURCE_PROVIDER or not plain_text(value[key], limit):
                raise ProviderDenied('Invalid source text.')
            text[key] = value[key]
    citation = value['citation']
    if not isinstance(citation, str) or not citation or len(citation) > CITATION_LIMIT or any(
            c.isspace() for c in citation):
        raise ProviderDenied('Invalid source citation.')
    for key in ('provider', 'operation'):
        if not isinstance(value[key], str) or not value[key] or len(value[key]) > 64:
            raise ProviderDenied('Invalid source record.')
    identifier(value['dispatch'])
    if type(value['read_at']) not in (int, float) or value['read_at'] < 0:
        raise ProviderDenied('Invalid source record.')
    return {'citation': citation, 'provider': value['provider'], 'operation': value['operation'],
            'dispatch': value['dispatch'], 'read_at': value['read_at'], **text}


def source_details(sources):
    """The title and snippet of each source, in the order of `sources`, or
    None when no source has either; an item is None for a source without them."""
    details = [{key: source[key] for key in WEB_SOURCE_TEXT if key in source} or None for source in sources]
    return details if any(details) else None


def plugins_checked(value):
    """ADR 0096: the company plugin revisions a turn was offered, as the broker froze them."""
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise ProviderDenied('Invalid offered company plugins.')
    names = set()
    for item in value:
        if (not isinstance(item, dict) or set(item) != {'name', 'revision', 'digest'}
                or type(item['name']) is not str or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', item['name'])
                or item['name'] in names
                or type(item['revision']) is not int or not 1 <= item['revision'] < 2**53
                or type(item['digest']) is not str or not re.fullmatch(r'[0-9a-f]{64}', item['digest'])):
            raise ProviderDenied('Invalid offered company plugins.')
        names.add(item['name'])
    return [dict(item) for item in value]


def plugin_loads_checked(value):
    """ADR 0096: the guest's report of each offered plugin, loaded or refused."""
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise ProviderDenied('Invalid company plugin load report.')
    names = set()
    for item in value:
        if (not isinstance(item, dict) or set(item) != {'name', 'revision', 'outcome'}
                or type(item['name']) is not str or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', item['name'])
                or item['name'] in names or type(item['revision']) is not int or not 1 <= item['revision'] < 2**53
                or item['outcome'] not in ('loaded', 'refused')):
            raise ProviderDenied('Invalid company plugin load report.')
        names.add(item['name'])
    return [dict(item) for item in value]


def turn_usage_checked(value):
    """docs/editions.md decision 2g: one model call's usage as the open broker reports it. It names the call's
    audit event, its model, its two token counts, the cached part of its input when the provider reported one,
    and the company's own rate of the model when the company set one. Returns ``(event, model, usage, cache,
    cost)``; the cost is None without a rate. Metadata only: no prompt, no reply and no key."""
    from .model_prices import rates_checked, round_cost
    from .model_protocol import checked_usage
    if type(value) is not dict or set(value) - {'cache', 'rates'} != {'event', 'model', 'usage'}:
        raise ProviderDenied('Invalid turn usage.')
    event, model = identifier(value['event']), value['model']
    if type(model) is not str or not 1 <= len(model) <= 128:
        raise ProviderDenied('Invalid turn usage.')
    usage = dict(checked_usage(value['usage'], 'Invalid turn usage.'))
    cache = value.get('cache')
    if cache is not None and (type(cache) is not dict or set(cache) != {'read', 'write'}
                              or any(type(item) is not int or item < 0 for item in cache.values())
                              or cache['read'] + cache['write'] > usage['input_tokens']):
        raise ProviderDenied('Invalid turn usage.')
    rates = rates_checked(value['rates']) if 'rates' in value else None
    cost = None if rates is None else round_cost(rates, usage['input_tokens'], usage['output_tokens'],
                                                 *((cache['read'], cache['write']) if cache else ()))
    return event, model, usage, None if cache is None else dict(cache), cost


def citations_checked(value):
    if not isinstance(value, list) or len(value) > SOURCE_LIMIT:
        raise ProviderDenied('Invalid citation list.')
    seen = []
    for citation in value:
        if not isinstance(citation, str) or not citation or len(citation) > CITATION_LIMIT or any(
                c.isspace() for c in citation):
            raise ProviderDenied('Invalid citation.')
        if citation not in seen:
            seen.append(citation)
    return seen


def alignment_checked(value):
    """Return one closed company-alignment result suitable for private history.

    The result is application-guard evidence. Storing it grants no authority and
    a stored pass never satisfies a separate approval obligation.
    """
    if not isinstance(value, dict) or set(value) != ALIGNMENT_FIELDS:
        raise ProviderDenied('Invalid company alignment result.')
    digest = value['request_digest']
    try:
        reason_bytes = len(value['reason'].encode()) if isinstance(value['reason'], str) else 0
    except UnicodeError:
        reason_bytes = 0
    if (type(value['checker_version']) is not int or value['checker_version'] < 1
            or type(value['statement_version']) is not int or value['statement_version'] < 1
            or not isinstance(digest, str) or len(digest) != 64
            or any(character not in '0123456789abcdef' for character in digest)
            or value['mode'] not in ALIGNMENT_DECISIONS
            or value['decision'] not in ALIGNMENT_DECISIONS[value['mode']]
            or not 0 < reason_bytes <= ALIGNMENT_REASON_LIMIT):
        raise ProviderDenied('Invalid company alignment result.')
    return {name: value[name] for name in sorted(ALIGNMENT_FIELDS)}


def identifier(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied('Invalid identifier.') from None
    return value


def bounded_text(value, limit):
    try:
        if not isinstance(value, str) or not value or len(value.encode('utf-8')) > limit:
            raise ValueError
    except (ValueError, UnicodeError):
        raise ProviderDenied('Invalid text size or encoding.') from None
    return value


# ADR 0202 amendment of 2026-10-21: a title that the owner chooses for a conversation.
CONVERSATION_TITLE_CHARACTERS = 120
CONVERSATION_TITLE_INPUT_LIMIT = 4096
# Control, format, surrogate, private-use, unassigned, and line or paragraph separators.
UNPRINTABLE_CATEGORIES = frozenset({'Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'})


def conversation_title_checked(value):
    """The trimmed title, at most 120 printable characters; '' restores the default."""
    if type(value) is not str or len(value) > CONVERSATION_TITLE_INPUT_LIMIT:
        raise ProviderDenied('Invalid conversation title.')
    title = value.strip()
    if (len(title) > CONVERSATION_TITLE_CHARACTERS
            or any(unicodedata.category(character) in UNPRINTABLE_CATEGORIES for character in title)):
        raise ProviderDenied('Invalid conversation title.')
    return title


# ADR 0204: the member's search text, and the place a search continues.
SEARCH_QUERY_CHARACTERS = (2, 200)
SEARCH_SNIPPET_CHARACTERS = 240
SEARCH_SNIPPET_BEFORE = 60
SEARCH_CURSOR_TOP = 2 ** 31
SEARCH_CURSOR = re.compile(r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):(0|[1-9][0-9]{0,9})')


def conversation_query_checked(value):
    """The search text with its white space collapsed: 2 to 200 printable characters."""
    if type(value) is not str or len(value) > CONVERSATION_TITLE_INPUT_LIMIT:
        raise ProviderDenied('Invalid conversation search.')
    query = ' '.join(value.split())
    low, high = SEARCH_QUERY_CHARACTERS
    if (not low <= len(query) <= high
            or any(unicodedata.category(character) in UNPRINTABLE_CATEGORIES for character in query)):
        raise ProviderDenied('Invalid conversation search.')
    return query


def search_cursor_checked(value):
    """A cursor is a conversation and the turn position below which the search continues."""
    match = SEARCH_CURSOR.fullmatch(value) if type(value) is str else None
    if match is None or int(match[2]) > SEARCH_CURSOR_TOP:
        raise ProviderDenied('Invalid conversation search cursor.')
    return identifier(match[1]), int(match[2])


def search_snippet(text, needle):
    """The first match of the folded needle in the text, as a bounded snippet of the text
    with its white space collapsed, and the match's offset and length in the snippet."""
    if not text or not needle:
        return None
    shown = ' '.join(str(text).split())
    folded = shown.casefold()
    found = folded.find(needle)
    if found < 0:
        return None
    if len(folded) == len(shown) and folded.isascii():
        begin, end = found, found + len(needle)
    else:
        # A character can fold to more than one (ß to ss): map back to the shown text.
        starts, position = [], 0
        for character in shown:
            starts.append(position)
            position += len(character.casefold())
        begin = bisect.bisect_right(starts, found) - 1
        end = bisect.bisect_left(starts, found + len(needle))
    low = max(0, begin - SEARCH_SNIPPET_BEFORE)
    high = min(len(shown), max(end, low + SEARCH_SNIPPET_CHARACTERS))
    low = max(0, min(low, high - SEARCH_SNIPPET_CHARACTERS))
    snippet = ('…' if low else '') + shown[low:high] + ('…' if high < len(shown) else '')
    return {'snippet': snippet, 'match': [begin - low + (1 if low else 0), end - begin]}


def assistant_scope(bots):
    """The closed optional assistant page scope; invalid identity fails closed."""
    if bots is not None:
        if type(bots) is not frozenset:
            raise ProviderDenied('Invalid assistant retention filter.')
        for bot in bots:
            identifier(bot)
    return bots


_CORRECTION_ABSENT = object()


# ADR 0282 decision 1: set only inside ConversationStore.key(), where no step comes
# between the authorize check and the key resolve; a resolve outside it checks again.
KEY_PAIR = contextvars.ContextVar('conversation_key_pair', default=False)

class KeyChecks:
    """Decision A of the turn-statement review (owner, 2026-11-12): the key checks that passed in
    this process. A submit decrypts the conversation record, and the start of an agent turn decrypts the
    admitted user row, only to prove that the resolved key opens the conversation before a write under it.
    Once a key has opened a conversation, a later write with the same key needs no second proof: a
    different key (a fingerprint, never the key) checks again. This is an application guard; the write's
    own encryption and the reads that authenticate each row are unchanged."""

    LIMIT = 16384

    def __init__(self):
        self.lock, self.passed = threading.Lock(), {}

    @staticmethod
    def fingerprint(key):
        return hashlib.blake2b(key, digest_size=16, person=b'key-check').digest()

    def known(self, tenant, subject, conversation, fingerprint):
        with self.lock:
            return self.passed.get((tenant, subject, conversation)) == fingerprint

    def passed_check(self, tenant, subject, conversation, fingerprint):
        with self.lock:
            if len(self.passed) >= self.LIMIT:
                self.passed.clear()
            self.passed[(tenant, subject, conversation)] = fingerprint

    def forget(self, tenant, subject):
        with self.lock:
            for key in [key for key in self.passed if key[:2] == (tenant, subject)]:
                del self.passed[key]


class TranscriptState:
    """What an append must know of the records that a running turn has stored. It holds call
    identifiers, tool names, connector operation names, content digests and sizes, and no record content."""

    __slots__ = ('fingerprint', 'rows', 'nonces', 'guest_bytes', 'names', 'outstanding', 'completed', 'sources',
                 'pieces', 'record_last')

    def __init__(self, fingerprint=None, nonces=()):
        self.fingerprint, self.rows, self.nonces = fingerprint, 0, hashlib.sha256()
        self.guest_bytes, self.names, self.outstanding, self.completed, self.sources = 0, {}, {}, set(), {}
        # ADR 0276 amendment of 2026-11-13: the answer pieces that this process acknowledged, when it
        # knows them, and whether the newest acknowledged write of the turn was a record.
        self.pieces, self.record_last = None, False
        for nonce in nonces:
            self.took(nonce)

    def took(self, nonce):
        """The nonce of the next stored row that this state covers: the turn's start row, then each record."""
        self.rows += 1
        self.nonces.update(nonce)

    def token(self):
        """What TRANSCRIPT_TOKEN_SELECT gives while the stored rows are the rows that this state took."""
        return self.rows, True, self.nonces.digest()

    def add(self, origin, record):
        """Take the next stored record, as it was stored. A record that the ones before it do not permit refuses."""
        from .tool_provenance import personal_connector_call_operation
        prior = resolved_agent_record(record, self.names)
        if origin == 'guest-declared':
            self.guest_bytes += len(ConversationStore.agent_record_bytes(prior))
        if prior['type'] == 'provenance_source':
            self.sources[prior['tool_call_id']] = (prior['name'], prior['source'].get('content_digest'))
        if prior['type'] == 'tool_call':
            if prior['id'] in self.outstanding or prior['id'] in self.completed:
                raise ProviderDenied('Duplicate observed tool call.')
            # A provider read's source names the exact read its call made (ADR 0266): the call's
            # operation name is kept, not its arguments.
            self.outstanding[prior['id']] = (
                prior['name'], prior.get('bridge_name'), prior.get('programmatic_parent'),
                personal_connector_call_operation(prior['name'], prior.get('arguments')))
        elif prior['type'] == 'tool_result':
            call_id = prior['tool_call_id']
            if (call_id not in self.outstanding or (
                    prior['name'], prior.get('bridge_name'), prior.get('programmatic_parent'))
                    != self.outstanding[call_id][:3]):
                raise ProviderDenied('Guest tool result has no outstanding call.')
            del self.outstanding[call_id]
            self.completed.add(call_id)

    def check(self, tenant, subject, origin, record):
        """Refuse a new record that the stored records do not permit. It changes nothing."""
        if (origin == 'guest-declared' and self.guest_bytes + len(ConversationStore.agent_record_bytes(record))
                > AGENT_GUEST_CONTENT_LIMIT):
            raise ProviderDenied('Agent guest content limit exceeded.')
        if record['type'] == 'tool_call' and (record['id'] in self.outstanding or record['id'] in self.completed):
            raise ProviderDenied('Duplicate observed tool call.')
        if record['type'] == 'provenance_source':
            call = self.outstanding.get(record['tool_call_id'])
            source_owner = record['source']['owner']
            if (call is None or call[0] != record['name']
                    or record['tool_call_id'] in self.sources
                    or (record['name'] in provider_read_tools() and record['source']['operation'] != call[3])
                    or source_owner['tenant'] != tenant
                    or source_owner['subject'] != subject):
                raise ProviderDenied('Browser provenance source binding conflicts.')
        if record['type'] == 'tool_result':
            # A routing correction answers the bridge call itself, so it is
            # stored as a tool_call result; stored records are read
            # resolved, so the new one is too. Checking it unresolved
            # refused every bridge correction (iteration 350, 2026-09-27).
            correction = record['name'] == 'tool_call'
            checked = resolved_agent_record(record, self.names)
            call = self.outstanding.get(record['tool_call_id'])
            if call is None or (checked['name'], checked.get('bridge_name'),
                                checked.get('programmatic_parent')) != call[:3]:
                raise ProviderDenied('Guest tool result has no outstanding call.')
            # A refusal ({"ran": ..., "refused": ...}) or a correction carries no
            # page content, so the broker records no source for it.
            from .browser_console import is_browser_refusal
            if ((browser_page_result(checked['name'], record['content']) and not correction
                    and not is_browser_refusal(record['content']))
                    or record['tool_call_id'] in self.sources):
                source = self.sources.get(record['tool_call_id'])
                if (origin != 'host-observed' or source is None or source[0] != record['name']
                        or source[1] != hashlib.sha256(record['content'].encode('utf-8')).hexdigest()):
                    raise ProviderDenied('Browser result requires exact provenance source.')


class TranscriptChecks:
    """Owner, 2026-11-13: the append check state of the turns that run in this process.
    An append read, decrypted and checked every stored record of its turn to check one new record, so
    a turn of n records cost about n*n/2 of each. The state of a turn is used only while the stored
    rows are the rows it took: the append compares a digest of the random nonces of the stored rows, and
    the key fingerprint, in its own transaction. Any difference, a replay or a restart reads and checks the
    whole transcript as before. This is an application guard; each reader still authenticates each row."""

    LIMIT = 4096

    def __init__(self):
        self.lock, self.turns = threading.Lock(), {}

    def get(self, key):
        # One dictionary read needs no lock. Only the holder of the conversation's write lock changes a state.
        return self.turns.get(key)

    def keep(self, key, state):
        with self.lock:
            if len(self.turns) >= self.LIMIT and key not in self.turns:
                self.turns.clear()
            self.turns[key] = state

    def drop(self, key):
        with self.lock:
            self.turns.pop(key, None)

    def forget(self, tenant, subject):
        with self.lock:
            for key in [key for key in self.turns if key[:2] == (tenant, subject)]:
                del self.turns[key]


class ConversationStore:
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
        from .conversation_packing import TURN_BATCH, pack_frame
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
                                                          time.time(), len(rows), directory, frame))
                packed += 1
        return packed

    def remove_packed_rows(self, cutoff, *, deadline, monotonic=time.monotonic):
        """Remove the former content rows of each turn packed before ``cutoff``.
        Only the row numbers its directory names leave, one transaction a turn; a row
        written after the pack stays. Reads no key. Returns the count of turns."""
        from .conversation_packing import TURN_BATCH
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
                    self.records.execute(Op.PACK_CLEAN_MARK, (subject, conversation, message, time.time()))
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

    def _expire_turn_content(self, subject, conversation, message):
        target = (subject, conversation, message)
        cursor = self.records.execute(Op.TURN_CURSOR_SELECT, target).fetchone()
        if cursor is None:
            raise ProviderDenied('Conversation cursor is unavailable.')
        self.records.execute(Op.EXPIRE_TURN_CONTENT_INSERT,
            (conversation, subject, message, cursor[0], time.time()))
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE, target)
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE_2, target)
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE_3, target)
        self.records.execute(Op.EXPIRE_TURN_CONTENT_DELETE_5, target)
        self.records.execute(Op.PACK_DELETE, target)  # A packed turn expires with its rows.
        # docs/editions.md decision 2g: the turn's usage record leaves with it, also in a member's erase.
        self.records.execute(Op.EXPIRE_TURN_USAGE_DELETE, target)
        # ADR 0290: a summary may hold the expired turn's content, so it expires with any turn it could cover.
        self.records.execute(Op.SUMMARY_DELETE, (conversation, subject, conversation))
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
                            (attachment, subject, conversation, message, time.time()))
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
        now = time.time()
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
            self.records.execute(Op.ACKNOWLEDGE_FAILURE_INSERT, (subject, bot or '', float(failed_at), time.time()))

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
                (time.time() - 7 * 86400,))
            scanned = self.records.execute(Op.ALERT_ROWS_SELECT_2, (after, limit)).fetchall()
            rows = []
            for row in scanned:
                if row[2] == 'turn.clarification':
                    if row[6] is not None:
                        rows.append({'id': row[0], 'subject': row[1], 'outcome': 'clarification',
                                     'conversation': row[4], 'text': row[6]})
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
            from .desktop_alert_tools import alert_text
            text = alert_text(text)
        if markdown is not None:
            from .desktop_alert_tools import alert_markdown, markdown_preview
            markdown = alert_markdown(markdown)
            if text is None:
                text = markdown_preview(markdown)
        from .desktop_alert_tools import alert_severity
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
        """ADR 0306: atomically record one scheduled-turn problem report in tenant_activity,
        enforcing the per-turn cap and idempotency by call_id."""
        from .routine_problem_tools import MAX_REPORTS_PER_TURN, problem_call_id, problem_category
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
        """ADR 0306: closed problem counts and categories recorded in tenant_activity for each
        given message of this owner's conversation. Metadata only; needs no conversation key."""
        from .routine_problem_tools import CATEGORIES
        from .schedule_store import rfc3339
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

    # ADR 0131: the outcome of a paused scheduled turn's alert row, for each cause, and the
    # outcomes of the earlier alerts of the turn that suppress it.
    # docs/editions.md: an extension's stop of a scheduled run adds its own cause
    # (``workspaces.schedule_store.schedule_stops``, ``paused_alert_causes``).
    PAUSED_ALERT_OUTCOMES = {'limits': 'stopped', 'agent-message': 'agent-message'}
    PAUSED_ALERT_SUPPRESSED_BY = {'limits': ('stopped',), 'agent-message': ('agent-message',)}

    def paused_alert_causes(self):
        """The two tables of the paused alert causes of this edition: the open ones, with the causes of an
        extension's stop. One registry lookup, with no database query."""
        from .schedule_store import schedule_stops
        stops = schedule_stops()
        if stops is None:
            return self.PAUSED_ALERT_OUTCOMES, self.PAUSED_ALERT_SUPPRESSED_BY
        return stops.paused_alert_causes(self.PAUSED_ALERT_OUTCOMES, self.PAUSED_ALERT_SUPPRESSED_BY)

    def record_paused_alert(self, subject, conversation, message, text, cause='limits'):
        """ADR 0131: one alert for a scheduled turn that stopped and will not
        continue, at most once for each cause; False when it was recorded already."""
        from .desktop_alert_tools import alert_text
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

    # ADR 0260 section 5: the limits of a message, checked in one transaction at the send.
    AGENT_MESSAGE_CHARACTERS = 16000
    AGENT_MESSAGES_PER_TURN = 4
    AGENT_MESSAGES_PER_TARGET = 1  # To one agent in one turn.
    AGENT_MESSAGES_PER_DAY = 50
    AGENT_MESSAGES_PENDING = 8  # The turns that the owner's queue holds.

    def _agent_aad(self, subject, delivery, part='message'):
        return json.dumps(['agent-message', 1, self.tenant, subject, delivery, part], separators=(',', ':')).encode()

    def agent_message_text(self, row, reply=False):
        """The text of one stored message, or of its reply, for the turn that delivers it."""
        cipher = self.key(row['subject'], 'history', row['conversation'])
        nonce, encrypted = (row['reply_nonce'], row['reply_ciphertext']) if reply else (row['nonce'], row['ciphertext'])
        try:
            return cipher.decrypt(bytes(nonce), bytes(encrypted),
                                  self._agent_aad(row['subject'], row['id'], 'reply' if reply else 'message')
                                  ).decode('utf-8')
        except (InvalidTag, ValueError, TypeError):
            raise ProviderDenied('Content authentication failed.') from None

    def agent_message_answered(self, row, text):
        """Keep the target's final answer until the reply turn takes it. Only a running message answers."""
        cipher = self.key(row['subject'], 'history', row['conversation'])
        nonce = os.urandom(12)
        encrypted = cipher.encrypt(nonce, text.encode('utf-8'), self._agent_aad(row['subject'], row['id'], 'reply'))
        with self.transaction():
            return self.records.execute(Op.AGENT_MESSAGE_ANSWERED, (nonce, encrypted, row['id'])).rowcount == 1

    def agent_message_send(self, subject, conversation, message, delivery, sender, sender_version, target, text,
                           *, workspace, run, session_digest, permission_revision, sender_name, target_name,
                           now=None):
        """Store one pending message, or raise ``AgentMessageLimit`` when a limit stops it.
        ``delivery`` comes from the run and the call, so a repeated call stores nothing new."""
        for value in (conversation, message, delivery, sender, sender_version, target):
            identifier(value)
        if type(text) is not str or not text or len(text) > self.AGENT_MESSAGE_CHARACTERS:
            raise AgentMessageLimit('Agent message limit.')
        moment = time.time() if now is None else now
        cipher = self.key(subject, 'append', conversation, message)
        aad = self._agent_aad(subject, delivery)
        with self.transaction():
            old = self.records.execute(Op.AGENT_MESSAGE_SELECT, (delivery,)).fetchone()
            if old is not None:
                if (old[0], old[1], old[2]) != (subject, message, target):
                    raise ProviderDenied('Conflicting agent message.')
                return
            turn, day, pending, same = self.records.execute(Op.AGENT_MESSAGE_COUNTS,
                                                            (subject, message, moment - 86400, target)).fetchone()
            # One message to each agent in a turn. Its reply comes in a later turn, so asking again only
            # repeats the request; a turn on dev asked one agent eight times "please send your answer now".
            if (turn >= self.AGENT_MESSAGES_PER_TURN or day >= self.AGENT_MESSAGES_PER_DAY
                    or same >= self.AGENT_MESSAGES_PER_TARGET):
                raise AgentMessageLimit('Agent message limit.')
            if pending >= self.AGENT_MESSAGES_PENDING:
                raise AgentMessageBusy('Agent message queue full.')
            nonce = os.urandom(12)
            self.records.execute(Op.AGENT_MESSAGE_INSERT, (
                delivery, subject, sender, sender_version, target, conversation, message, moment, nonce,
                cipher.encrypt(nonce, text.encode('utf-8'), aad), workspace, run, session_digest,
                permission_revision, sender_name, target_name))

    # ADR 0243 section 5: the notes of a member's workspace, on the host.
    NOTE_SCOPES = ('shared', 'profile', 'bot')
    # ADR 0243 section 6: the host's copy of two computer reads, as bot notes of fixed identifiers
    # that name no agent. The table's closed scope check needs no incompatible migration for them.
    CONTEXT_NOTES = {'project_context': ('bot', '28d55738-6959-5d9f-a7eb-571e2b63a830'),
                     'skills_list': ('bot', 'da433a44-c910-5cd3-a9bb-a3b05f3740c0')}
    NOTE_BYTES = 16 * 1024
    # An import before this time missed notes (an export cut off at 32 agents), so it counts as none.
    # Only one dev member had one. The last slice of ADR 0243 removes this.
    NOTE_IMPORT_FLOOR = 1793820000.0

    def _note_cipher(self, subject, action):
        """A note belongs to the member, not to one conversation, so the member names the access."""
        return self.key(subject, action, subject)

    def _note_aad(self, subject, scope, bot):
        return json.dumps(['workspace-note', 1, self.tenant, subject, scope, bot], separators=(',', ':')).encode()

    def _note_checked(self, scope, bot):
        if scope not in self.NOTE_SCOPES or (scope == 'bot') != bool(bot):
            raise ProviderDenied('Invalid workspace note.')
        if bot:
            identifier(bot)

    def note_read(self, subject, scope, bot=''):
        """One note's text, or None when the member has no such note."""
        self._note_checked(scope, bot)
        cipher = self._note_cipher(subject, 'note-read')
        row = self.records.execute(Op.NOTE_SELECT, (subject, scope, bot)).fetchone()
        if row is None:
            return None
        try:
            return cipher.decrypt(bytes(row[0]), bytes(row[1]), self._note_aad(subject, scope, bot)).decode('utf-8')
        except (InvalidTag, ValueError):
            raise ProviderDenied('Content authentication failed.') from None

    def note_write(self, subject, scope, text, bot='', *, now=None):
        self._note_checked(scope, bot)
        if type(text) is not str or len(text.encode('utf-8')) > self.NOTE_BYTES:
            raise ProviderDenied('Invalid workspace note.')
        cipher = self._note_cipher(subject, 'note-write')
        nonce = os.urandom(12)
        encrypted = cipher.encrypt(nonce, text.encode('utf-8'), self._note_aad(subject, scope, bot))
        with self.transaction():
            self.records.execute(Op.NOTE_UPSERT, (subject, scope, bot, nonce, encrypted,
                                                  time.time() if now is None else now))

    # Set by ConversationService.open_conversation: the members whose notes are known to be on the host
    # (decision D), or None to read each time. Only notes_delete and a member's erase end that state.
    notes_known = None

    def notes_imported(self, subject):
        """Whether this member's notes came from their computer. It reads no note."""
        identifier(subject)
        known = self.notes_known
        if known is not None and (self.tenant, subject) in known:
            return True
        row = self.records.execute(Op.NOTE_IMPORT_SELECT, (subject,)).fetchone()
        imported = row is not None and row[0] >= self.NOTE_IMPORT_FLOOR
        if imported and known is not None and not self.records.in_transaction:
            # Not inside a write, whose rollback would undo an import that this read saw.
            if len(known) >= 65536:
                known.clear()
            known.add((self.tenant, subject))
        return imported

    def note_import(self, subject, notes, *, now=None):
        """The one import from a member's computer: ``[(scope, bot, text)]``, all or nothing.
        A note that the member wrote on the host first stays; a repeat changes nothing."""
        identifier(subject)
        moment = time.time() if now is None else now
        cipher = self._note_cipher(subject, 'note-write')
        with self.transaction():
            if self.notes_imported(subject):
                return False
            held = {(row[0], row[1]) for row in self.records.execute(Op.NOTE_LIST, (subject,)).fetchall()}
            for scope, bot, text in notes:
                self._note_checked(scope, bot)
                if type(text) is not str or len(text.encode('utf-8')) > self.NOTE_BYTES:
                    raise ProviderDenied('Invalid workspace note.')
                if (scope, bot) in held:
                    continue
                nonce = os.urandom(12)
                encrypted = cipher.encrypt(nonce, text.encode('utf-8'), self._note_aad(subject, scope, bot))
                self.records.execute(Op.NOTE_UPSERT, (subject, scope, bot, nonce, encrypted, moment))
            self.records.execute(Op.NOTE_IMPORT_DELETE, (subject,))
            self.records.execute(Op.NOTE_IMPORT_INSERT, (subject, moment))
        return True

    def notes_delete(self, subject):
        """Remove a member's notes and import record, for a workspace deletion."""
        identifier(subject)
        if self.notes_known is not None:
            self.notes_known.discard((self.tenant, subject))
        with self.transaction():
            self.records.execute(Op.NOTE_DELETE_ALL, (subject,))
            self.records.execute(Op.NOTE_IMPORT_DELETE, (subject,))
        if self.notes_known is not None:
            self.notes_known.discard((self.tenant, subject))

    def aad(self, subject, conversation, message, kind, sequence):
        return json.dumps([1, self.tenant, subject, conversation, message, kind, sequence],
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
        row = self.records.execute(Op.READ_SELECT,
            (conversation, subject, message, kind, sequence)).fetchone()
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
                       'bot.alert', 'routine.problem')

    def _turn_times(self, subject, conversation, messages, operation='turn.finished'):
        """When each turn finished, from its turn.finished record; None while it
        is submitted or running, or when the time is not recorded. With
        ``turn.started``, when each turn's latest run started (ADR 0178)."""
        if not messages:
            return {}
        return dict(self.records.execute(Op.TURN_TIMES,
            (subject, conversation, json.dumps(messages), operation)))

    def _add_turn_times(self, subject, conversation, turns):
        messages = [turn['message'] for turn in turns]
        starts = self._turn_times(subject, conversation, messages, 'turn.started')
        finishes = self._turn_times(subject, conversation, messages)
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
        listed, cipher = [], None
        if before is not None:
            identifier(before)
            if not self.owned(subject, before):
                raise ProviderDenied('Conversation not found.')
            return []
        for effective_bot, conversation, _ in self.active_rows(subject, default_bot=default_bot):
            if bot is not None and effective_bot != bot:
                continue
            if len(listed) >= limit:
                break
            # Each conversation is authorized as a history read; the owner's key,
            # which is per subject, is resolved once per list, not once per row.
            if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
                raise ProviderDenied('Content access denied.')
            if cipher is None:
                cipher = self.key(subject, 'history', conversation)
            with self.read_snapshot():
                self.read(cipher, subject, conversation, conversation, 'conversation', 0)
                chosen = self._chosen_title(cipher, subject, conversation)
                title = chosen or self._first_message_title(cipher, subject, conversation)
                turns = self.records.execute(Op.CONVERSATION_LIST_SELECT,
                                        (subject, conversation)).fetchone()[0]
                updated = self.records.execute(Op.LAST_ACTIVITY_SELECT,
                                          (subject, conversation)).fetchone()[0]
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
                if first is None or first.get('origin') == 'room':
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
        A foreign, missing, empty or room record is not found, as the other owner paths refuse it."""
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
            if first is None or first.get('origin') == 'room':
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
        from .conversation_compaction import summary_checked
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
        from .conversation_compaction import summary_checked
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

    # ADR 0204: the owner's search of their own current private conversations.
    SEARCH_RESULTS = 20
    SEARCH_TURN_BUDGET = 2000
    SEARCH_SECONDS = 2.0
    SEARCH_BATCH = 100
    # The answer must fit the 64 KiB owner read even when each character is escaped:
    # each result reserves its snippet's escaped size and room for a title and a bot name.
    SEARCH_PAGE_BYTES = 54_000
    SEARCH_RESULT_RESERVE = 2_600

    def search(self, subject, conversations, query, *, cursor=None, limit=SEARCH_RESULTS,
               turn_budget=SEARCH_TURN_BUDGET, seconds=SEARCH_SECONDS, clock=time.monotonic):
        """ADR 0204: find ``query`` in the owner's own conversations, newest turn first.

        ``conversations`` is the caller's ordered list of the owner's current private
        contexts. Each is authorized as a history read, and the owner's key is resolved
        once. Clear text exists only in this process for the request; nothing is written.
        The scan stops at ``limit`` results, after ``turn_budget`` turns, or after
        ``seconds``; the answer's cursor then names the exact place to continue.
        """
        identifier(subject)
        needle = conversation_query_checked(query).casefold()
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
            size += len(json.dumps(item['snippet'])) + self.SEARCH_RESULT_RESERVE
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
                    found = search_snippet(self._chosen_title(cipher, subject, conversation), needle)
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
                            found = search_snippet(text, needle)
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

    # ADR 0202 /learn: an inactive personal skill draft, encrypted with the turn that made it.
    SKILL_DRAFTS = 4
    SKILL_DRAFT_SECONDS = 24 * 3600

    def _skill_draft_rows(self, cipher, subject, conversation):
        """(message, sequence, value) of each live draft; expired drafts are removed."""
        rows = self.records.execute(Op.SKILL_DRAFT_ROWS_SELECT, (conversation, subject)).fetchall()
        live = []
        for message, sequence in rows:
            value = self.read(cipher, subject, conversation, message, 'skill-draft', sequence)
            if (not isinstance(value, dict) or set(value) != {'id', 'bot', 'name', 'description', 'text', 'created'}
                    or type(value['created']) not in (int, float)):
                raise ProviderDenied('Skill draft authentication failed.')
            if value['created'] + self.SKILL_DRAFT_SECONDS <= time.time():
                self.records.execute(Op.SKILL_DRAFT_ROWS_DELETE, (conversation, subject, message, sequence))
                continue
            live.append((message, sequence, value))
        return live

    def add_skill_draft(self, subject, conversation, message, bot, name, description, text, *, operation='history'):
        """Keep one inactive draft for the conversation's owner; nothing is saved on the computer."""
        for value in (subject, conversation, message, bot):
            identifier(value)
        cipher = self.key(subject, operation, conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            live = self._skill_draft_rows(cipher, subject, conversation)
            if len(live) >= self.SKILL_DRAFTS:
                return {'refused': 'This conversation already has four skill drafts. Ask the user to save or '
                                   'cancel one first.'}
            used = {sequence for row_message, sequence, _ in live if row_message == message}
            used |= {row[0] for row in self.records.execute(Op.ADD_SKILL_DRAFT_SELECT, (conversation, subject, message))}
            sequence = next(index for index in range(self.SKILL_DRAFTS + 1) if index not in used)
            draft = {'id': str(uuid4()), 'bot': bot, 'name': name, 'description': description, 'text': text,
                     'created': time.time()}
            self.write(cipher, subject, conversation, message, 'skill-draft', sequence, draft)
        return {'id': draft['id'], 'state': 'pending', 'name': name}

    def skill_draft(self, subject, conversation, draft):
        """The owner's live draft, or not found when it was closed, expired, or is another's."""
        identifier(subject)
        identifier(conversation)
        identifier(draft)
        cipher = self.key(subject, 'history', conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            for _message, _sequence, value in self._skill_draft_rows(cipher, subject, conversation):
                if value['id'] == draft:
                    return {key: value[key] for key in ('id', 'name', 'description', 'text', 'created')}
        raise ProviderDenied('Skill draft not found.')

    def close_skill_draft(self, subject, conversation, draft):
        """Remove one draft after the member's Save or Cancel."""
        identifier(subject)
        identifier(conversation)
        identifier(draft)
        cipher = self.key(subject, 'feedback', conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            for message, sequence, value in self._skill_draft_rows(cipher, subject, conversation):
                if value['id'] == draft:
                    self.records.execute(Op.SKILL_DRAFT_ROWS_DELETE, (conversation, subject, message, sequence))
                    return True
        raise ProviderDenied('Skill draft not found.')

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
        conversation = str(uuid4())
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

    def submitted(self, subject, request):
        """The (conversation, message) that a submit of this request stored, or None."""
        identifier(subject)
        identifier(request)
        with self.records.operation(readonly=True):
            row = self.records.execute(Op.SUBMIT_SELECT, (subject, request)).fetchone()
        return None if row is None else (row[0], row[1])

    def submit(self, subject, conversation, request, text, origin=None, *, preload_tools=None, attachments=None,
               routine=None, agent=None, hop=None, spoken=False):
        identifier(request)
        bounded_text(text, MESSAGE_LIMIT)
        if origin not in (None, 'schedule', 'room', *READ_ONLY_ORIGINS):
            raise ProviderDenied('Invalid turn origin.')
        record = {'text': text, 'request': request}
        if (agent is not None) != (origin in READ_ONLY_ORIGINS):
            raise ProviderDenied('Invalid turn origin.')
        if agent is not None:
            # ADR 0260 section 3: the host's label of the agent that wrote this text.
            record['agent'] = bounded_text(agent, 256) and agent
        if hop is not None:
            # ADR 0260 amendment 2026-11-12: the host's count of replies in this chain.
            from .agent_message_tools import AGENT_MESSAGE_HOPS
            if origin != 'agent-reply' or type(hop) is not int or not 1 <= hop <= AGENT_MESSAGE_HOPS:
                raise ProviderDenied('Invalid turn origin.')
            record['hop'] = hop
        if routine is not None:
            # The name of the routine that woke the turn, as it was
            # at the wake; a label for the page, never an identifier.
            from .schedule_store import ScheduleRefused, checked_name
            try:
                routine = checked_name(routine)
            except ScheduleRefused:
                raise ProviderDenied('Invalid routine name.') from None
            if origin != 'schedule':
                raise ProviderDenied('Only a scheduled wake carries a routine name.')
            if routine is not None:
                record['routine'] = routine
        if attachments:
            # ADR 0141: the member's attachment records, never the bytes.
            from .chat_attachments import attachment_records
            if origin is not None:
                raise ProviderDenied('Only a member\'s own message carries attachments.')
            record['attachments'] = attachment_records(attachments)
        if spoken is not False:
            # ADR 0305: the member spoke this message; speech recognition wrote the text.
            if spoken is not True or origin is not None:
                raise ProviderDenied('Only a member\'s own message is spoken.')
            record['spoken'] = True
        if preload_tools is not None:
            from .tool_preload import checked_names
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
            message = str(uuid4())
            self.write(cipher, subject, conversation, message, 'user', 0, record)
            self.allocate_cursor(conversation, subject, message)
            for item in record.get('attachments', []):
                self.records.execute(Op.SUBMIT_INSERT,
                                (item['id'], subject, conversation, message))
            self.records.execute(Op.SUBMIT_INSERT_2,
                            (subject, request, conversation, message))
        return message

    def attachments(self, subject, conversation, message):
        """ADR 0141: the message's attachment records, from the user record."""
        from .chat_attachments import attachment_records
        cipher = self.key(subject, 'history', conversation)
        user = self.read(cipher, subject, conversation, message, 'user', 0)
        return attachment_records(user.get('attachments', []))

    # ADR 0141 "Encrypted attachments" (2026-10-09): each attached file's data
    # key, kept wrapped under the member's content key. Deleting a row makes
    # that file's ciphertext unreadable wherever a copy survives.
    def _attachment_key_aad(self, subject, attachment, size, sha256):
        return json.dumps([1, 'attachment-key', self.tenant, subject, attachment, size, sha256],
                          separators=(',', ':')).encode()

    def _member_cipher(self, subject):
        key = self.resolve_key(self.tenant, subject)
        if not isinstance(key, bytes) or len(key) != 32:
            raise ProviderDenied('Conversation custody unavailable.')
        return AESGCM(key)

    def wrap_attachment_key(self, subject, attachment, key, size, sha256):
        """Keep one new file's data key under the member's own key, released
        for the member's own login; a second wrap of one file is refused."""
        from .chat_attachments import ATTACHMENT_LIMIT
        identifier(subject)
        identifier(attachment)
        if (not isinstance(key, bytes) or len(key) != 32 or type(size) is not int
                or not 0 < size <= ATTACHMENT_LIMIT or type(sha256) is not str
                or not re.fullmatch(r'[0-9a-f]{64}', sha256)):
            raise ProviderDenied('Invalid attachment key.')
        cipher = self._member_cipher(subject)
        nonce = os.urandom(12)
        wrapped = cipher.encrypt(nonce, key, self._attachment_key_aad(subject, attachment, size, sha256))
        with self.transaction():
            try:
                self.records.execute(Op.WRAP_ATTACHMENT_KEY_INSERT,
                                (attachment, subject, size, sha256, nonce, wrapped, time.time()))
            except ConversationConflict:
                raise ProviderDenied('Conflicting attachment key.') from None
        return True

    def _attachment_key(self, cipher, subject, attachment, size=None, sha256=None):
        row = self.records.execute(Op.ATTACHMENT_KEY_SELECT, (attachment, subject)).fetchone()
        if row is None or (size is not None and (row[0], row[1]) != (size, sha256)):
            raise ProviderDenied('Attachment not found.')
        try:
            return cipher.decrypt(row[2], row[3], self._attachment_key_aad(subject, attachment, row[0], row[1]))
        except InvalidTag:
            raise ProviderDenied('Attachment not found.') from None

    def own_attachment_key(self, subject, attachment):
        """The data key of one of the member's own files, for their own login."""
        identifier(subject)
        identifier(attachment)
        return self._attachment_key(self._member_cipher(subject), subject, attachment)

    def turn_attachment_key(self, subject, conversation, message, attachment):
        """The data key of one file the admitted message carries; any other
        file, the member's or another's, does not exist here."""
        return self.turn_attachment(subject, conversation, message, attachment)[1]

    def turn_attachment(self, subject, conversation, message, attachment):
        """One file's record on the message and its data key, released
        through this store's custody access."""
        from .chat_attachments import attachment_records
        identifier(attachment)
        cipher = self.key(subject, 'history', conversation)
        user = self.read(cipher, subject, conversation, message, 'user', 0)
        record = next((item for item in attachment_records(user.get('attachments', []))
                       if item['id'] == attachment), None)
        if record is None:
            raise ProviderDenied('Attachment not found.')
        return record, self._attachment_key(cipher, subject, attachment, record['size'], record['sha256'])

    def record_shown_file(self, subject, conversation, message, name, title, data, path=None, of=None):
        """ADR 0145: keep one file the turn shows as its own encrypted content.

        The type comes from the bytes and the name; the record holds the
        digest, and the bytes are stored in bounded parts under the same key
        as the answer. Returns the summary, or a refusal when the turn already
        shows its limit of files. ADR 0178: the workspace path, when the bot
        named one, groups the file's versions within the conversation."""
        from .shown_files import PRESENTATIONS, SHOWN_PER_TURN, STORE_CHUNK, meta_checked, sniff, summary
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction():
            self.read(cipher, subject, conversation, message, 'user', 0)
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            index = self.records.execute(Op.RECORD_SHOWN_FILE_SELECT, (subject, conversation, message)).fetchone()[0] + 1
            if index > SHOWN_PER_TURN:
                return {'refused': 'limit'}
            if of is not None:
                # Slides name a deck that this turn showed and that has no slides yet.
                shown = [meta for _index, meta in self._shown_meta(cipher, subject, conversation, message)]
                if (not any(meta['id'] == of and meta['type'] in PRESENTATIONS for meta in shown)
                        or any(meta.get('of') == of for meta in shown)):
                    raise ProviderDenied('Slides name no shown deck.')
            meta = meta_checked({'id': str(uuid4()), 'name': name, 'title': title, 'type': sniff(name, data),
                                 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                                 'parts': -(-len(data) // STORE_CHUNK), 'created': round(time.time(), 3),
                                 **({'path': path} if path is not None else {}), **({'of': of} if of is not None else {})})
            self.write(cipher, subject, conversation, message, 'shown', index, meta)
            for part in range(meta['parts']):
                piece = data[part * STORE_CHUNK:(part + 1) * STORE_CHUNK]
                self.write(cipher, subject, conversation, message, 'shown-part', index * 1024 + part,
                           {'data': base64.b64encode(piece).decode('ascii')})
        return summary(meta)

    def _shown_meta(self, cipher, subject, conversation, message):
        from .shown_files import meta_checked
        rows = self.records.execute(Op.SHOWN_META_SELECT, (subject, conversation, message)).fetchall()
        return [(row[0], meta_checked(self.read(cipher, subject, conversation, message, 'shown', row[0])))
                for row in rows]

    def shown_open(self, subject, conversation, message, file):
        """ADR 0178: one key release for one file read: the key, the file's place
        in the turn, and its record. The parts are then read with `shown_read`."""
        identifier(message)
        identifier(file)
        cipher = self.key(subject, 'history', conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            found = next(((index, meta) for index, meta in self._shown_meta(cipher, subject, conversation, message)
                          if meta['id'] == file), None)
        if found is None:
            raise ProviderDenied('Shown file not found.')
        return cipher, found[0], found[1]

    def shown_read(self, cipher, subject, conversation, message, index, meta, part):
        """One stored part of a file `shown_open` found, read with its key. A
        conversation deleted since the file was opened has no parts to read."""
        if type(part) is not int or not 0 <= part < meta['parts']:
            raise ProviderDenied('Shown file not found.')
        self.read(cipher, subject, conversation, conversation, 'conversation', 0)
        data = self.read(cipher, subject, conversation, message, 'shown-part', index * 1024 + part)
        if type(data) is not dict or set(data) != {'data'} or type(data['data']) is not str:
            raise ProviderDenied('Shown file part is invalid.')
        return data['data']

    def shown_versions(self, subject, conversation, path, limit=100):
        """ADR 0178: the versions of one workspace file the conversation's turns
        showed, oldest first, read under one key. A record kept before paths were
        recorded has none and is not a version of any path."""
        from .shown_files import history_summary, meta_checked, workspace_path
        if workspace_path(path) != path:
            raise ProviderDenied('Invalid shown file path.')
        cipher = self.key(subject, 'history', conversation)
        versions = []
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            rows = self.records.execute(Op.SHOWN_VERSIONS_SELECT, (subject, conversation)).fetchall()
            for message, sequence in rows:
                meta = meta_checked(self.read(cipher, subject, conversation, message, 'shown', sequence))
                if meta.get('path') == path:
                    versions.append({**history_summary(meta), 'message': message, 'sha256': meta['sha256']})
        return versions[-limit:]

    def conversation_files(self, subject, conversation):
        """ADR 0189: the home files the newest turns' bots read or wrote, from
        host-observed file tool calls and shown files, as untrusted path labels.
        No file content, tool result or other argument leaves this read."""
        from .conversation_files import TURN_LIMIT, home_path, merged, tool_events
        cipher = self.key(subject, 'history', conversation)
        with self.read_snapshot(), self.record_scope():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            rows = self.records.execute(Op.CONVERSATION_FILES_SELECT, (subject, conversation, TURN_LIMIT + 1)).fetchall()
            messages = [row[0] for row in rows[:TURN_LIMIT]]
            finished = self._turn_times(subject, conversation, messages)
            started = self._turn_times(subject, conversation, messages, 'turn.started')
            events = []
            for message in messages:
                at = finished.get(message) or started.get(message)
                if self.records.execute(Op.AGENT_TURN_EXISTS_SELECT, (subject, conversation, message)).fetchone():
                    records = self.agent_records_with_cipher(cipher, subject, conversation, message)
                    events.extend((path, op, at) for path, op in tool_events(records))
                for _, meta in self._shown_meta(cipher, subject, conversation, message):
                    path = home_path(meta.get('path'))
                    if path is not None:
                        events.append((path, 'read', meta.get('created', at)))
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return merged(events, truncated=len(rows) > TURN_LIMIT)

    def preload_tools(self, subject, conversation, message):
        """Host-only metadata from the same authorized encrypted user record."""
        from .tool_preload import checked_names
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

    @staticmethod
    def agent_record_bytes(record):
        try:
            raw = json.dumps(record, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False).encode()
            if not raw or len(raw) > AGENT_RECORD_BYTE_LIMIT:
                raise ValueError
            return raw
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise ProviderDenied('Invalid agent transcript record.') from exc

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
            from .provenance import validate_source_record
            from .tool_provenance import (WEB_SEARCH_TOOL, connector_family, connector_source_name,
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
        nonce = os.urandom(12)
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

    def record_alignment(self, subject, conversation, message, round_number, result):
        """Retain the exact prompt-check result the host observed for one model round.

        The record makes an advisory decision visible to the owner. It is not
        model output, and it neither authorizes nor blocks the turn by itself.
        """
        if type(round_number) is not int or not 1 <= round_number <= ALIGNMENT_ROUND_LIMIT:
            raise ProviderDenied('Invalid alignment round.')
        value = alignment_checked(result)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            row = self.records.execute(Op.RECORD_ALIGNMENT_SELECT,
                (subject, conversation, message, round_number)).fetchone()
            if row is not None:
                if self.read(cipher, subject, conversation, message, 'alignment', round_number) != value:
                    raise ProviderDenied('Conflicting company alignment record.')
                return round_number
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            self.write(cipher, subject, conversation, message, 'alignment', round_number, value)
            if value['mode'] == 'required' and value['decision'] == 'hold':
                self.observe_turn(subject, conversation, message, 'waiting-approval')
            elif value['decision'] == 'pass':
                self.observe_turn(subject, conversation, message, 'in-progress')
        return round_number

    def record_source(self, subject, conversation, message, sequence, source):
        """Retain one host-observed connector read for the turn; exact and idempotent.

        The record is host evidence of what the turn read, never a claim by the
        model. It grants nothing; an answer may cite only what is recorded here.
        """
        if type(sequence) is not int or not 1 <= sequence <= SOURCE_LIMIT:
            raise ProviderDenied('Invalid source sequence.')
        value = source_checked(source)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            row = self.records.execute(Op.RECORD_SOURCE_SELECT,
                (subject, conversation, message, sequence)).fetchone()
            if row is not None:
                if self.read(cipher, subject, conversation, message, 'source', sequence) != value:
                    raise ProviderDenied('Conflicting source record.')
                return sequence
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            self.write(cipher, subject, conversation, message, 'source', sequence, value)
        return sequence

    def sources(self, cipher, subject, conversation, message):
        rows = self.records.execute(Op.SOURCES_SELECT, (subject, conversation, message))
        return [source_checked(self.read(cipher, subject, conversation, message, 'source', row[0]))
                for row in rows]

    def claim_citations(self, subject, conversation, message, citations):
        """Record the citations an answer claims; each must name a recorded source.

        This makes the ADR 0021 rule against invented citations checkable: a
        citation absent from the turn's host-observed sources is denied.
        """
        value = citations_checked(citations)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            known = {source['citation'] for source in self.sources(cipher, subject, conversation, message)}
            unknown = [citation for citation in value if citation not in known]
            if unknown:
                raise ProviderDenied('Citation names a source the turn did not read.')
            row = self.records.execute(Op.CITATIONS_SELECT,
                (subject, conversation, message)).fetchone()
            if row is not None:
                if self.read(cipher, subject, conversation, message, 'citations', 0) != value:
                    raise ProviderDenied('Conflicting citation claim.')
                return value
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            self.write(cipher, subject, conversation, message, 'citations', 0, value)
        return value

    def record_plugins(self, subject, conversation, message, plugins):
        """Record the company plugin revisions this turn was offered (ADR 0096), once, before it ends."""
        value = plugins_checked(plugins)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation):
            self.read(cipher, subject, conversation, message, 'user', 0)
            row = self.records.execute(Op.PLUGINS_SELECT, (subject, conversation, message)).fetchone()
            if row is not None:
                if self.read(cipher, subject, conversation, message, 'plugins', 0) != value:
                    raise ProviderDenied('Conflicting offered company plugins.')
                return value
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            self.write(cipher, subject, conversation, message, 'plugins', 0, value)
        return value

    def record_plugin_loads(self, subject, conversation, message, loads):
        """Record the guest's load report (ADR 0096), once, for plugins this turn was offered."""
        value = plugin_loads_checked(loads)
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction(conversation):
            offered = {item['name']: item['revision'] for item in self.plugins(cipher, subject, conversation, message) or ()}
            if any(offered.get(item['name']) != item['revision'] for item in value):
                raise ProviderDenied('Load report names a plugin the turn was not offered.')
            row = self.records.execute(Op.PLUGIN_LOADS_SELECT, (subject, conversation, message)).fetchone()
            if row is not None:
                if self.read(cipher, subject, conversation, message, 'plugin-loads', 0) != value:
                    raise ProviderDenied('Conflicting company plugin load report.')
                return value
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            self.write(cipher, subject, conversation, message, 'plugin-loads', 0, value)
        return value

    def plugin_loads(self, cipher, subject, conversation, message):
        row = self.records.execute(Op.PLUGIN_LOADS_SELECT, (subject, conversation, message)).fetchone()
        if row is None:
            return None
        return plugin_loads_checked(self.read(cipher, subject, conversation, message, 'plugin-loads', 0))

    def plugins(self, cipher, subject, conversation, message):
        row = self.records.execute(Op.PLUGINS_SELECT, (subject, conversation, message)).fetchone()
        if row is None:
            return None
        return plugins_checked(self.read(cipher, subject, conversation, message, 'plugins', 0))

    def citations(self, cipher, subject, conversation, message):
        row = self.records.execute(Op.CITATIONS_SELECT, (subject, conversation, message)).fetchone()
        if row is None:
            return None
        return citations_checked(self.read(cipher, subject, conversation, message, 'citations', 0))

    def alignment(self, cipher, subject, conversation, message):
        """Return the latest recorded check for the message, or None."""
        row = self.records.execute(Op.ALIGNMENT_SELECT, (subject, conversation, message)).fetchone()
        if row is None or row[0] is None:
            return None
        return alignment_checked(self.read(cipher, subject, conversation, message, 'alignment', row[0]))

    @staticmethod
    def action_summary(wrapper):
        """Return one bounded, owner-readable view of a tool call or result.

        Origin is reported verbatim: a guest-declared result is an unconfirmed
        claim, and a host-observed record proves only that the host saw it.
        """
        record = wrapper['record']
        if record['type'] not in ('tool_call', 'tool_result'):
            return None
        name = record['name']
        if record['type'] == 'tool_call':
            arguments = record['arguments']
            text = json.dumps(arguments, sort_keys=True, separators=(',', ':'),
                              ensure_ascii=False)
            call_id = record['id']
        else:
            text = record['content']
            call_id = record['tool_call_id']
        truncated = len(text) > ACTION_TEXT_LIMIT
        summary = {'round': wrapper['round'], 'origin': wrapper['origin'], 'type': record['type'],
                   'name': name, 'call_id': call_id,
                   'text': text[:ACTION_TEXT_LIMIT], 'truncated': truncated}
        if record.get('preload') is True:
            summary['preload'] = True
        # A tool kind can give the uncut view of a step that a chat card shows (``action_views``,
        # workspaces/extensions.py): the fields that it adds to the summary, never one of the fields above. The open
        # edition has none.
        from .extensions import part
        views = part('tools', 'action_views')
        if views is not None and name in views:
            fields = views[name](record)
            if type(fields) is dict and not fields.keys() & summary.keys():
                summary.update(fields)
        # A long routine prompt cuts the text before its room; the chat finds
        # the routine's card from this compact record, which is never cut.
        if record['type'] == 'tool_result' and name in ROUTINE_RESULT:
            try:
                value = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                value = None
            if isinstance(value, dict):
                routine = value.get(ROUTINE_RESULT[name])
                if isinstance(routine, str) and value.get('room') and len(routine) <= 64:
                    summary['routine'] = routine
        return summary

    @staticmethod
    def provenance_summary(label):
        """The closed, content-free view of one host-observed source label that
        rides on the tool result it labels: its class, the read operation, and
        the kind of access. No content, digest, owner, or source identifier.
        This is application-level visibility for the turn's own readers, not a
        security control."""
        source = label['source']
        return {'source_class': source['source_class'], 'operation': source['operation'],
                'access': source['access']['kind']}

    def tool_source_snapshot(self, subject, conversation, through_message):
        """Untruncated tool labels for a host write context, never authorization.

        This covers tools, not user text or other model inputs. Legacy history
        remains readable but missing source evidence never becomes an empty,
        complete source set.
        """
        from .provenance import MAX_SOURCES
        cipher = self.key(subject, 'history', conversation)
        with self.read_snapshot():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            target = self.records.execute(Op.TURN_CURSOR_SELECT,
                (subject, conversation, through_message)).fetchone()
            if target is None:
                raise ProviderDenied('Conversation source position unavailable.')
            messages = self.records.execute(Op.TOOL_SOURCE_SNAPSHOT_SELECT_2,
                (subject, conversation, target[0])).fetchall()
            sources, complete = [], True
            for (message,) in messages:
                has_turn = self.records.execute(Op.AGENT_TURN_EXISTS_SELECT,
                    (subject, conversation, message)).fetchone()
                if not has_turn:
                    if self.chunks(cipher, subject, conversation, message):
                        complete = False
                    continue
                records = self.agent_records_with_cipher(cipher, subject, conversation, message)
                labels = {}
                for item in records:
                    record = item['record']
                    if record['type'] == 'provenance_source':
                        labels[record['tool_call_id']] = record
                    elif record['type'] == 'tool_result':
                        label = labels.pop(record['tool_call_id'], None)
                        if (label is None or item['origin'] != 'host-observed'
                                or label['name'] != record['name']
                                or label['source']['content_digest'] != hashlib.sha256(
                                    record['content'].encode('utf-8')).hexdigest()):
                            complete = False
                        else:
                            sources.append(label['source'])
                if labels:
                    complete = False
                if len(sources) > MAX_SOURCES:
                    sources, complete = [], False
                    break
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return {'sources': sources, 'complete': complete}

    def provenance(self, cipher, subject, conversation, message):
        """The host-observed provenance source records of one turn (ADR 0028):
        what the turn browsed, as labels and digests. No content, and no new
        right to read any; the owner sees what a later publication would carry."""
        row = self.records.execute(Op.AGENT_TURN_EXISTS_SELECT,
            (subject, conversation, message)).fetchone()
        if row is None:
            return []
        return [{'call_id': item['record']['tool_call_id'], 'name': item['record']['name'],
                 'source': item['record']['source']}
                for item in self.agent_records_with_cipher(cipher, subject, conversation, message)
                if item['origin'] == 'host-observed' and item['record']['type'] == 'provenance_source'][:ACTION_HISTORY_LIMIT]

    def actions(self, cipher, subject, conversation, message):
        """Return bounded tool activity for one turn, or an empty list."""
        row = self.records.execute(Op.AGENT_TURN_EXISTS_SELECT,
            (subject, conversation, message)).fetchone()
        if row is None:
            return []
        records = self.agent_records_with_cipher(cipher, subject, conversation, message)
        summaries, labels = [], {}
        for wrapper in records:
            record = wrapper['record']
            if wrapper['origin'] == 'host-observed' and record['type'] == 'provenance_source':
                labels[record['tool_call_id']] = record
                continue
            summary = self.action_summary(wrapper)
            if summary is None:
                continue
            label = labels.pop(record['tool_call_id'], None) if record['type'] == 'tool_result' else None
            if label is not None and wrapper['origin'] == 'host-observed' and label['name'] == record['name']:
                summary['provenance'] = self.provenance_summary(label)
            summaries.append(summary)
        # A long turn keeps its first and its last steps, so the owner sees how it ended.
        # The gap follows the last kept first step; the frontend numbers the later steps after it.
        omitted = max(0, len(summaries) - ACTION_HISTORY_LIMIT)
        if omitted:
            head = ACTION_HISTORY_LIMIT // 2
            summaries = (summaries[:head - 1] + [{**summaries[head - 1], 'omitted_after': omitted}]
                         + summaries[head + omitted:])
        return summaries

    def connector_health(self, cipher, subject, conversation, message):
        """Return closed outcomes from host-observed connector tool results only."""
        from .connector_tools import no_text_note
        note, details = no_text_note(), connector_read_details()
        row = self.records.execute(Op.AGENT_TURN_EXISTS_SELECT,
            (subject, conversation, message)).fetchone()
        if row is None:
            return []
        health, outcomes = [], connector_health_outcomes()
        for wrapper in self.agent_records_with_cipher(cipher, subject, conversation, message):
            record = wrapper['record']
            if wrapper['origin'] != 'host-observed' or record['type'] != 'tool_result':
                continue
            if record['name'] in provider_read_tools():
                # ADR 0266: a provider tool names one closed outcome on a failed read.
                try:
                    outcome = json.loads(record['content']).get('outcome')
                except (json.JSONDecodeError, AttributeError):
                    continue
                if outcome in outcomes - {'read', 'empty'}:
                    health.append({'name': record['name'], 'outcome': outcome})
                continue
            if not record['name'].startswith('connector.'):
                continue
            try:
                payload = json.loads(record['content'])
                outcome = payload['outcome']
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
            # A failed read carries its fixed host detail, and a
            # read with no text its fixed note; any other text is not a result.
            failure_shape = (outcome in outcomes - {'read', 'empty'}
                             and (set(payload) == {'outcome'} or (
                                 set(payload) == {'outcome', 'detail'}
                                 and payload['detail'] == details.get(outcome))))
            keys = set(payload) - {'citation'}
            result_shape = (outcome in {'read', 'empty'}
                            and keys in ({'outcome', 'untrusted', 'truncated', 'fields'},
                                         {'outcome', 'untrusted', 'truncated', 'fields', 'note'})
                            and payload.get('note', note) == note
                            and payload['untrusted'] is True and type(payload['truncated']) is bool
                            and isinstance(payload['fields'], dict)
                            and ('citation' not in payload or isinstance(payload['citation'], str)))
            if failure_shape or result_shape:
                health.append({'name': record['name'], 'outcome': outcome})
            if len(health) == ACTION_HISTORY_LIMIT:
                break
        return health

    def agent_turn_started(self, subject, conversation, message):
        """Whether the turn began its agent transcript; no content is read."""
        return self.records.execute(Op.AGENT_TURN_EXISTS_SELECT, (subject, conversation, message)).fetchone() is not None

    def terminal_exists(self, subject, conversation, message):
        return self.records.execute(Op.TERMINAL_EXISTS_SELECT, (subject, conversation, message)).fetchone() is not None

    def _correction(self, cipher, subject, conversation, message, outcome):
        exists = self.records.execute(Op.OBSERVE_DELIVERY_SELECT,
            (subject, conversation, message, 'correction', 0)).fetchone()
        if exists is None:
            return _CORRECTION_ABSENT
        value = self.read(cipher, subject, conversation, message, 'correction', 0)
        if (outcome != 'round_limit' or type(value) is not dict or set(value) != {'corrected'}
                or type(value['corrected']) is not bool):
            raise ProviderDenied('Invalid correction content.')
        return value['corrected']

    def finish(self, subject, conversation, message, outcome, *, clock=None, clarification=False,
               stopped=None, set_aside=None, working=None, failure=None, corrected=_CORRECTION_ABSENT,
               acknowledged=None, context=None, context_tokens=None, restarted=False):
        with self.record_scope():
            return self._finish(subject, conversation, message, outcome, clock=clock,
                                clarification=clarification, stopped=stopped, set_aside=set_aside, working=working,
                                restarted=restarted,
                                failure=failure, acknowledged=acknowledged, context=context,
                                context_tokens=context_tokens, corrected=corrected)

    def _finish(self, subject, conversation, message, outcome, *, clock=None, clarification=False,
                stopped=None, set_aside=None, working=None, failure=None, corrected=_CORRECTION_ABSENT,
                acknowledged=None, context=None, context_tokens=None, restarted=False):
        """``clarification`` says the broker saw the turn end by asking the member
        a question (ADR 0097); it is recorded as its own content-free activity.
        ADR 0250 amendment of 2026-11-20: the finish does not check the answer's words
        against the turn's reads; only a citation or browser link that no read produced is marked."""
        if corrected is not _CORRECTION_ABSENT and (outcome != 'round_limit' or type(corrected) is not bool):
            raise ProviderDenied('Invalid correction terminal.')
        if outcome not in ('completed', 'failed', 'canceled', 'round_limit'):
            raise ProviderDenied('Invalid conversation outcome.')
        if type(clarification) is not bool or (clarification and outcome != 'completed'):
            raise ProviderDenied('Invalid clarification terminal.')
        # ADR 0131: a completed answer from the turn's final round, kept as its
        # own record so the terminal keeps its exact shape.
        if stopped not in (None, 'time', 'rounds', 'repeats', 'corrections') or (stopped and outcome != 'completed'):
            raise ProviderDenied('Invalid stopped terminal.')
        # ADR 0068 amendment 2026-10-14: the leading chunks of a completed answer
        # the bot wrote before the host's correction round.
        # A failed turn that had a correction round marks them too.
        if set_aside is not None and (type(set_aside) is not int or set_aside < 1
                                      or outcome not in ('completed', 'failed')):
            raise ProviderDenied('Invalid set-aside terminal.')
        # The set-aside pieces were written before a broken reply stream, and the answer restarted.
        if type(restarted) is not bool or (restarted and set_aside is None):
            raise ProviderDenied('Invalid set-aside terminal.')
        # The leading chunks of a completed answer that are working text.
        if working is not None and (type(working) is not int or working < 1 or outcome != 'completed'):
            raise ProviderDenied('Invalid working terminal.')
        # Why a failed turn failed, as a diagnostics catalog code.
        if failure is not None:
            from .denials import CATALOG
            if failure not in CATALOG or outcome != 'failed':
                raise ProviderDenied('Invalid failure terminal.')
        # How full a completed turn's history was, in percent of its compaction threshold.
        if context is not None and (type(context) is not int or not 0 <= context <= CONTEXT_PERCENT_LIMIT
                                    or outcome != 'completed'):
            raise ProviderDenied('Invalid context terminal.')
        # The tokens behind the percent, only with it.
        if context_tokens is not None:
            if context is None:
                raise ProviderDenied('Invalid context terminal.')
            context_tokens = context_tokens_checked(context_tokens)
        cipher = self.key(subject, 'finish', conversation, message)
        with self.transaction(conversation), ExitStack() as reads:
            # The reads before the first write of a finish come from one read of the message's
            # user, answer, source, terminal, correction and citations rows; other kinds, such as agent
            # records, are read as before.
            reads.enter_context(self._prefetched(subject, conversation, [message], kinds=FINISH_KINDS))
            user = self.read(cipher, subject, conversation, message, 'user', 0)
            chunks = self.chunks(cipher, subject, conversation, message)
            if outcome in ('completed', 'round_limit'):
                self._acknowledged_stored(subject, conversation, message, len(chunks), acknowledged)
            answer = ''.join(chunks)
            stored = len(chunks)
            verification = None
            details = None
            if outcome == 'completed' and chunks:
                details = citation_details(answer, [source['citation'] for source in
                    self.sources(cipher, subject, conversation, message)])
                if self._names_unread_sources(cipher, subject, conversation, message, chunks):
                    verification = {'code': 'unread-citations', 'checks': []}
                elif self._names_unread_browser_links(cipher, subject, conversation, message, answer,
                                                      user.get('text', '')):
                    verification = {'code': 'unread-browser-links', 'checks': []}
                if verification:
                    outcome = 'unverified'
            value = {'outcome': outcome, 'chunks': stored}
            correction = self._correction(cipher, subject, conversation, message, outcome)
            if self.terminal_exists(subject, conversation, message):
                if (self.read(cipher, subject, conversation, message, 'terminal', 0) != value
                        or correction is not corrected):
                    raise ProviderDenied('Conflicting terminal outcome or correction.')
                return
            if correction is not _CORRECTION_ABSENT:
                raise ProviderDenied('Correction content has no terminal.')
            reads.close()  # Before the first write: the prefetched rows no longer describe the message.
            if details and (details['references'] or details['omitted']):
                self.write(cipher, subject, conversation, message, 'citation_details', 0, details)
            if verification:
                self.write(cipher, subject, conversation, message, 'verification', 0,
                           verification_checked(verification))
            if stopped:
                self.write(cipher, subject, conversation, message, 'stopped', 0, {'reason': stopped})
            if set_aside is not None:
                if set_aside >= stored:
                    raise ProviderDenied('Invalid set-aside terminal.')
                self.write(cipher, subject, conversation, message, 'set_aside', 0,
                           {'chunks': set_aside, **({'restarted': True} if restarted else {})})
            if working is not None:
                if working >= stored:
                    raise ProviderDenied('Invalid working terminal.')
                self.write(cipher, subject, conversation, message, 'working', 0, {'chunks': working})
            if failure is not None:
                self.write(cipher, subject, conversation, message, 'failure', 0, {'code': failure})
            if context is not None:
                self.write(cipher, subject, conversation, message, 'context_fill', 0,
                           {'percent': context, **({'tokens': context_tokens} if context_tokens else {})})
            if corrected is not _CORRECTION_ABSENT:
                self.write(cipher, subject, conversation, message, 'correction', 0, {'corrected': corrected})
            self.write(cipher, subject, conversation, message, 'terminal', 0, value)
            preview = clarification_alert_preview(answer) if clarification else None
            if preview:
                self.record_activity(subject, 'turn.clarification', 'asked', conversation, message)
                self.records.execute(Op.FINISH_INSERT,
                                (self._last_activity_id, preview))
            state = {'completed': 'successful', 'unverified': 'unverified', 'failed': 'failed',
                     'canceled': 'canceled', 'round_limit': 'limit-reached'}[outcome]
            if outcome == 'completed':
                state = 'limit-reached' if stopped else 'waiting-input' if preview else 'successful'
            self.observe_turn(subject, conversation, message, state)

    def _names_unread_sources(self, cipher, subject, conversation, message, chunks):
        """Whether the answer text carries a connector citation shape that no
        host-observed read of this turn produced."""
        text = ''.join(chunk if isinstance(chunk, str) else '' for chunk in chunks)
        sources = [source['citation'] for source in self.sources(cipher, subject, conversation, message)]
        return has_unread_citations(text, sources)

    def _names_unread_browser_links(self, cipher, subject, conversation, message, answer, user_text=''):
        """Check Markdown page links against this turn's observed final URLs.

        A link the member gave in their message, or one a connector result of
        this turn returned (a Drive file's web link), is not a page the answer
        claims to have read in the browser, and it is not checked. A link that
        appears only inside a browser page's text still needs its own read.
        """
        named = [browser_link_key(match.group(1)) for match in BROWSER_MARKDOWN_LINK.finditer(answer)]
        if not named:
            return False
        has_agent_turn = self.records.execute(Op.AGENT_TURN_EXISTS_SELECT,
            (subject, conversation, message)).fetchone()
        if not has_agent_turn:
            return False
        attempted, read = False, set()
        vouched = {browser_link_key(url) for url in PLAIN_URL.findall(user_text or '')}
        for wrapper in self.agent_records_with_cipher(cipher, subject, conversation, message):
            record = wrapper['record']
            if wrapper['origin'] != 'host-observed' or record['type'] != 'tool_result':
                continue
            name = record.get('name')
            if isinstance(name, str) and name not in BROWSER_TOOL_NAMES and isinstance(record.get('content'), str):
                vouched.update(browser_link_key(url) for url in PLAIN_URL.findall(record['content']))
            # A navigation that returned the page text read that page too.
            navigation = name in BROWSER_NAVIGATE_TOOLS
            if name not in ('browser.read', 'browser_read') and not navigation:
                continue
            if navigation and not browser_page_result(name, record['content']):
                continue
            attempted = True
            try:
                payload = json.loads(record['content'])
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict) or not isinstance(payload.get('text'), str):
                continue
            if key := browser_link_key(payload.get('url')):
                read.add(key)
        return attempted and any(key not in read and key not in vouched for key in named)

    def record_feedback(self, subject, conversation, message, rating, comment, *, clock=None):
        """Store one owner-private rating and encrypted optional comment for a completed answer."""
        if rating not in FEEDBACK_RATINGS:
            raise ProviderDenied('Invalid answer feedback rating.')
        try:
            if not isinstance(comment, str) or len(comment.encode('utf-8')) > FEEDBACK_COMMENT_LIMIT:
                raise ValueError
        except (ValueError, UnicodeError):
            raise ProviderDenied('Invalid answer feedback comment.') from None
        cipher = self.key(subject, 'feedback', conversation, message)
        value = {'rating': rating, 'comment': comment}
        with self.transaction():
            terminal = self.read(cipher, subject, conversation, message, 'terminal', 0)
            if terminal.get('outcome') != 'completed' or terminal.get('chunks', 0) < 1:
                raise ProviderDenied('Answer feedback requires a completed answer.')
            row = self.records.execute(Op.FEEDBACK_SELECT,
                (conversation, subject, message)).fetchone()
            if row is not None:
                current = self.read(cipher, subject, conversation, message, 'feedback', 0)
                if current == value and row[0] == rating:
                    return value
                self.records.execute(Op.RECORD_FEEDBACK_DELETE,
                    (conversation, subject, message))
            self.write(cipher, subject, conversation, message, 'feedback', 0, value)
            updated_at = time.time() if clock is None else clock()
            if type(updated_at) not in (int, float) or updated_at < 0:
                raise ProviderDenied('Invalid answer feedback time.')
            self.records.execute(Op.RECORD_FEEDBACK_INSERT,
                (conversation, subject, message, rating, updated_at))
        return value

    def feedback(self, cipher, subject, conversation, message):
        row = self.records.execute(Op.FEEDBACK_SELECT,
            (conversation, subject, message)).fetchone()
        if row is None:
            return None
        value = self.read(cipher, subject, conversation, message, 'feedback', 0)
        if (not isinstance(value, dict) or set(value) != {'rating', 'comment'}
                or value['rating'] != row[0] or value['rating'] not in FEEDBACK_RATINGS
                or not isinstance(value['comment'], str)):
            raise ProviderDenied('Answer feedback authentication failed.')
        return value

    def record_turn_usage(self, subject, conversation, message, run, record, *, clock=None):
        """docs/editions.md decision 2g: store the tokens of one model call of this turn, priced at the company's
        own rate that the call ran at, or with no cost. ``record`` is :func:`turn_usage_checked`. The owner, the
        conversation, the message and the run come from the run's grant, never from the request. One insert under
        the conversation's write lock (ADR 0276). It is an estimate that a running turn writes after each model call,
        so, as an answer append, its commit does not wait for the disk flush."""
        for value in (subject, conversation, message, run):
            identifier(value)
        event, model, usage, cache, cost = turn_usage_checked(record)
        recorded_at = time.time() if clock is None else clock()
        with self.transaction(conversation, durable=False):
            self.records.execute(Op.TURN_USAGE_INSERT, (
                event, subject, conversation, message, run, model, recorded_at, usage['input_tokens'],
                usage['output_tokens'], None if cache is None else cache['read'],
                None if cache is None else cache['write'], cost))

    def run_usage(self, subject, runs):
        """docs/editions.md decision 2g: the tokens and the cost of the subject's own runs, in the shape of the model
        audit's ``run_usage``. A run with no priced call has no cost fields. A run of another member or company
        has no row here, so it is absent. One statement."""
        identifier(subject)
        if type(runs) is not list or len(runs) > 100:
            raise ProviderDenied('Run usage read denied.')
        for run in runs:
            identifier(run)
        result = {}
        if not runs:
            return result
        for (run, rounds, input_tokens, output_tokens, cache_read, cache_write, cache_reported, largest, cost,
             priced, models) in self.records.execute(Op.RUN_USAGE_SELECT, (subject, json.dumps(sorted(set(runs))))):
            entry = {'rounds': rounds, 'input_tokens': int(input_tokens), 'output_tokens': int(output_tokens),
                     'largest_input_tokens': largest,
                     'models': [{'model': name, 'label': name, 'revision': None, 'effort': None}
                                for name in (models or [])[:4]]}
            if cache_reported:
                entry |= {'cache_read_tokens': int(cache_read), 'cache_write_tokens': int(cache_write)}
            if priced:
                entry |= {'estimated_micro_usd': int(cost), 'unpriced': priced < rounds}
            result[run] = entry
        return result

    def feedback_summary(self):
        """Return aggregate counts without resolving a subject key or feedback comment."""
        counts = dict(self.records.execute(Op.FEEDBACK_SUMMARY_SELECT))
        return {'responses': sum(counts.values()),
                'participants': self.records.execute(
                    Op.FEEDBACK_SUMMARY_SELECT_2).fetchone()[0],
                'ratings': {rating: counts.get(rating, 0) for rating in sorted(FEEDBACK_RATINGS)}}

    def _feedback_shown(self, subject, conversation, wanted):
        """Answer feedback is private to its author (ADR 0061, owner decision
        2026-10-23). A read shows it only when the caller asks for it and the
        reader's own access admits the ``feedback`` operation on this
        conversation: the owner's login does; any other login, a store
        without authority and any denial do not."""
        if not wanted:
            return False
        try:
            return self.authorize(self.tenant, subject, 'feedback', conversation, None) is True
        except ProviderDenied:
            return False

    def history(self, subject, conversation, *, include_requests=False, cursor=None, include_details=True,
                include_feedback=False):
        """A conversation's turns; feedback only as ``_feedback_shown`` allows."""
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
            with self._prefetched(subject, conversation, [message for message, _ in messages]):
                for message, user_cursor in messages:
                    result.append(self._history_turn(cipher, subject, conversation, message,
                        prior=cursor is None or user_cursor < cursor,
                        include_requests=include_requests, include_details=include_details,
                        include_feedback=include_feedback))
            if include_details and cursor is None:
                self._add_turn_times(subject, conversation, result)
            # Authority may expire during a long read; never return on stale access.
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return result

    @contextmanager
    def _prefetched(self, subject, conversation, messages, kinds=None, start=0):
        """The turns' content rows in one read, where the records support it; a history page
        made about 18 queries for each turn. Use it inside the read snapshot of those reads. With
        ``kinds``, only those rows of one message are read, and other reads go to the store."""
        scope = getattr(self.records, 'prefetched', None)
        if scope is None or not messages:
            yield
            return
        with scope(subject, conversation, messages, **({} if kinds is None else {'kinds': kinds}),
                   **({'start': start} if start else {})):
            yield

    def _history_turn(self, cipher, subject, conversation, message, *, prior=True,
                      include_requests=True, include_details=True, include_feedback=False):
        with self.record_scope():
            return self._history_turn_read(cipher, subject, conversation, message, prior=prior,
                                           include_requests=include_requests, include_details=include_details,
                                           include_feedback=include_feedback)

    def _history_turn_read(self, cipher, subject, conversation, message, *, prior=True,
                           include_requests=True, include_details=True, include_feedback=False):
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
        if 'correction' in marks:
            turn['corrected'] = self._correction(cipher, subject, conversation, message, turn['outcome'])
        if 'compacted' in marks and include_details:
            # ADR 0290: this turn summarized the conversation's earlier messages; the member sees a notice.
            turn['compacted'] = True
        # Correction has its own round-limit contract. Other marks retain their old outcomes.
        if turn['outcome'] not in ('completed', 'unverified', 'failed'):
            marks = set()
        if 'next_steps' in marks:
            # ADR 0178: a stored answer ends where its next-steps block began. The owner removed
            # next steps on 2026-11-17; turns recorded before that still hold the block and its mark.
            proposal = self.read(cipher, subject, conversation, message, 'next_steps', 0)
            if (not isinstance(proposal, dict) or set(proposal) != {'at', 'steps'} or type(proposal['at']) is not int
                    or not 0 <= proposal['at'] <= len(''.join(chunks))):
                raise ProviderDenied('Invalid next-steps content.')
            chunks = cut_chunks(chunks, proposal['at'])
            turn['chunks'] = chunks
        if 'set_aside' in marks:
            set_aside = self.read(cipher, subject, conversation, message, 'set_aside', 0)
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
            working = self.read(cipher, subject, conversation, message, 'working', 0)
            if (not isinstance(working, dict) or set(working) != {'chunks'} or type(working['chunks']) is not int
                    or not 1 <= working['chunks'] < stored):
                raise ProviderDenied('Invalid working content.')
            # As for set-aside text: a next-steps cut may leave no answer after it.
            if working['chunks'] < len(chunks):
                turn['working'] = working['chunks']
        if 'context_fill' in marks and include_details:
            # The chat shows how full the latest turn's history was before a summary.
            fill = self.read(cipher, subject, conversation, message, 'context_fill', 0)
            if (not isinstance(fill, dict) or set(fill) - {'tokens'} != {'percent'} or type(fill['percent']) is not int
                    or not 0 <= fill['percent'] <= CONTEXT_PERCENT_LIMIT):
                raise ProviderDenied('Invalid context content.')
            turn['context_percent'] = fill['percent']
            if 'tokens' in fill:
                # The pill's tokens; a turn finished before them has only its percent.
                turn['context_tokens'] = context_tokens_checked(fill['tokens'])
        if 'failure' in marks:
            from .denials import CATALOG
            failure = self.read(cipher, subject, conversation, message, 'failure', 0)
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
        if include_details:
            turn.update(alignment=None, actions=[], provenance=[], sources=[], citations=None)
            if prior:
                turn.update(
                    alignment=self.alignment(cipher, subject, conversation, message),
                    actions=self.actions(cipher, subject, conversation, message),
                    provenance=self.provenance(cipher, subject, conversation, message),
                    citations=self.citations(cipher, subject, conversation, message))
                recorded = self.sources(cipher, subject, conversation, message)
                turn['sources'] = [source['citation'] for source in recorded]
                if (details := source_details(recorded)) is not None:
                    turn['source_details'] = details
                if 'citation_details' in marks:
                    turn['citation_details'] = details_checked(
                        self.read(cipher, subject, conversation, message, 'citation_details', 0),
                        ''.join(chunks), turn['sources'])
                connector_health = self.connector_health(cipher, subject, conversation, message)
                # ADR 0061: feedback goes only to its author's own read.
                feedback = self.feedback(cipher, subject, conversation, message) if include_feedback else None
                plugins = self.plugins(cipher, subject, conversation, message)
                if plugins:
                    reported = {item['name']: item['outcome']
                                for item in self.plugin_loads(cipher, subject, conversation, message) or ()}
                    turn['plugins'] = [{'name': item['name'], 'revision': item['revision'],
                                        **({'reported': reported[item['name']]} if item['name'] in reported else {})}
                                       for item in plugins]
                if connector_health:
                    turn['connector_health'] = connector_health
                if shown := self._shown_meta(cipher, subject, conversation, message):
                    # ADR 0145: the files the turn showed; the page reads each by its identifier.
                    from .shown_files import history_summary
                    turn['shown'] = [history_summary(meta) for _, meta in shown]
                if turn['outcome'] == 'unverified' and self.records.execute(
                        Op.HISTORY_TURN_READ_SELECT_2,
                        (subject, conversation, message)).fetchone():
                    turn['verification'] = verification_checked(
                        self.read(cipher, subject, conversation, message, 'verification', 0))
                if feedback is not None:
                    turn['feedback'] = feedback
                if 'stopped' in marks:
                    stopped = self.read(cipher, subject, conversation, message, 'stopped', 0)
                    if stopped in ({'reason': 'time'}, {'reason': 'rounds'}, {'reason': 'repeats'}, {'reason': 'corrections'}):
                        # ADR 0131: the answer came from the turn's final round.
                        turn['stopped'] = stopped['reason']
        if user.get('origin') is not None:
            turn['origin'] = user['origin']
            if type(user.get('routine')) is str:
                turn['routine'] = user['routine']
            if type(user.get('agent')) is str:
                turn['agent'] = user['agent']
            if type(user.get('hop')) is int:
                turn['hop'] = user['hop']
        if user.get('attachments'):
            # The identifier opens the member's own preview (ADR 0145) at the edge.
            turn['attachments'] = [{'id': item['id'], 'name': item['name'], 'size': item['size']}
                                   for item in user['attachments']]
        if user.get('spoken') is True:
            turn['spoken'] = True
        if include_requests:
            turn['request'] = user['request']
        return turn

    def history_turn(self, subject, conversation, message, *, include_details=True, required=True,
                     include_requests=True, prior=True):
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
                include_requests=include_requests), cursor=row[0])
            if include_details:
                self._add_turn_times(subject, conversation, [] if turn is None else [turn])
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return turn

    def history_page(self, subject, conversation, *, before, limit, include_feedback=False, include_requests=True):
        from .history_paging import history_window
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
            with self._prefetched(subject, conversation, [message for message, _ in rows[:limit]]):
                turns = [dict(self._history_turn(cipher, subject, conversation, message,
                                                 include_requests=include_requests,
                                                 include_feedback=include_feedback), cursor=cursor)
                         for message, cursor in reversed(rows[:limit])]
            self._add_turn_times(subject, conversation, turns)
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return {'turns': turns, 'next_before': turns[0]['cursor'] if len(rows) > limit else None}
