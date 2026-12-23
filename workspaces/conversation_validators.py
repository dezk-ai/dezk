"""ADR 0021 encrypted content repository, not a network or isolation boundary.

A trusted service supplies current authorization and a key resolver.
This module does not implement session publication, dispatch admission, provider
calls, retention scheduling, or rollback-resistant backup activation.
"""

import functools
import bisect
import contextvars
from guest.hermes.protocol import single_tool_search_call
import hashlib
import html
import json
import re
import threading
import unicodedata
from types import MappingProxyType
from uuid import UUID
from urllib.parse import unquote, urlsplit

from .errors import ProviderDenied
from .identifiers import canonical_uuid
from .tool_provenance import browser_page_result, provider_read_tools
from .web_search_contract import DESCRIPTION_BYTES, TITLE_BYTES, plain_text
from .connector_completion import verification_codes
from .model_protocol import (MAX_ANSWER_BYTES, MAX_RECORD_BYTES, MAX_ROUNDS, MAX_SEGMENT_RECORDS,
                             NAME)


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


# ADR 0316 section 4: one report turn carries the reports that wait together, at most one for each job that an agent
# may run at the same time.
JOB_REPORTS_PER_TURN = 3
JOB_END_STATES = ('finished', 'failed', 'stopped', 'expired')
# ADR 0316 section 8: the last run of a goal that needs the member; its report is never silent.
GOAL_REPORT = 'goal'


def job_reports_checked(reports):
    """Return a report turn's closed list of ``[job, state]`` pairs; refuse anything else."""
    if (type(reports) is not list or not 1 <= len(reports) <= JOB_REPORTS_PER_TURN
            or any(type(pair) is not list or len(pair) != 2 or pair[1] not in (*JOB_END_STATES, GOAL_REPORT)
                   for pair in reports)):
        raise ProviderDenied('Invalid job report.')
    return [[canonical_uuid(job, ProviderDenied, 'Invalid job report.'), state] for job, state in reports]


def job_reports_quiet(turn):
    """Whether a report turn may end silently: only when each of its jobs finished. A failed, stopped or expired
    job always reports (ADR 0316 section 4)."""
    return turn.get('origin') == 'job-report' and all(state == 'finished' for _, state in turn.get('reports', ()))


class AgentJobBusy(ProviderDenied):
    """ADR 0316 section 3: the agent has as many unended background jobs as it may have."""


# ADR 0260 section 6: a turn that another agent's message started, and the reply turn.
READ_ONLY_ORIGINS = ('agent-message', 'agent-reply')
ANSWER_LIMIT = MAX_ANSWER_BYTES  # 128 KiB.
# The AES-GCM tag (16 bytes) and the two JSON quotes around a stored answer chunk.
CHUNK_OVERHEAD = 18
# The content kinds a finish reads before its first write.
FINISH_KINDS = ('user', 'answer', 'source', 'terminal', 'correction', 'citations', 'steer')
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

    A clarify call puts its choices and reply line after each question,
    so they are dropped first; long choices otherwise filled the whole preview."""
    from .hermes_clarification import REPLY_MANY, REPLY_ONE
    paragraphs = [part for part in answer.strip().split('\n\n') if part.strip()]
    removed = set()
    for i, paragraph in enumerate(paragraphs):
        if paragraph.strip() in (REPLY_ONE, REPLY_MANY):
            removed.add(i)
            j = i - 1
            while j >= 0 and paragraphs[j].startswith('- '):
                removed.add(j)
                j -= 1
    if removed:
        kept = [part for idx, part in enumerate(paragraphs) if idx not in removed]
        answer = '\n\n'.join(kept) or answer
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


def agent_record_bytes(record):
    try:
        raw = json.dumps(
            record, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False,
        ).encode()
        if not raw or len(raw) > AGENT_RECORD_BYTE_LIMIT:
            raise ValueError
        return raw
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied('Invalid agent transcript record.') from exc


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
            self.guest_bytes += len(agent_record_bytes(prior))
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
        if (origin == 'guest-declared' and self.guest_bytes + len(agent_record_bytes(record))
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
