"""ADR 0209 phase 2: the closed contract of an answered assistant call.

The assistants run as Hermes bots of reserved kinds on the member's own
computer. Their server-answered tools stay closed host
tools with the execution mode `answered`: the broker holds the model's call
outstanding, never sends it to the guest for execution, and waits for an
answer from outside the run. The data plane never calls the control plane
(ADR 0001). The answer reaches the run in one way only:

- The chat edge lists the run owner's outstanding calls to the owner's open
  assistant page as `assistant_call` events. The page posts each event to the
  control plane (`POST /company/assistant/call/`, or the call route of the
  kind's own page) with the signed-in session, a CSRF
  token, and a sign-in from the last hour. The control plane builds the
  principal from that session, runs the closed contract, and returns a signed
  answer. The page posts the answer to the chat edge (`assistant_result`).

No control-plane worker reads or answers a call of a bot run. Assistant
routines are control-plane runs of an internal change outside any bot run (ADR 0209
section 7, amended 2026-10-23), so an event has no routine field.

Kinds. The built-in kind is the Admin assistant (:data:`ADMIN`). Registered
providers may add further kinds (:func:`registered`); any unregistered kind
fails closed as invalid.

This module is the seam both sides build against: the wire shapes, their size
bounds, the signature, the published summary entry, the fixed texts, and a
`Protocol` for each side (their fakes are in its test). It has no Django import, so the data
plane and the control plane both use it.

Signature. The control plane derives one key for each company from its own
secret and publishes it to the data plane in the company's model settings
(the authority outbox, ADR 0001 rule 2). The content service signs each call
event, and the control plane signs each answer, over the canonical JSON of the
fields with the tenant and the run owner's subject added. So:

- the page cannot change a call, its outside-content mark, or its owner;
- a call of another member does not verify under the signed-in member;
- the page cannot invent or change an answer, or move one to another call.

Failure semantics.

- The control plane is down or refuses the session: the page gets no answer
  and posts `assistant_unavailable` for the call. That post carries no answer
  and needs no signature, because it can only end the owner's own call early.
  The host records the fixed unavailable result and the turn ends with
  `UNAVAILABLE_MESSAGE`. Other bots and the assistant's own file and skill
  tools are not affected.
- The page is closed: the call stays pending, and at the answer deadline the
  host records the fixed timeout result and the turn ends with
  `TIMEOUT_MESSAGE`. A page opened before the deadline answers the call.
- A second answer for the same call: an exact repeat returns the recorded
  answer and changes nothing; any other answer is refused with `answered`.
- An answer from another member, for an unknown call, with a bad signature,
  or of the wrong shape or size is refused and changes nothing.
- An answer after the deadline is refused with `expired`.
- An answer that the control plane marks `refused` is a closed refusal of the
  contract (ADR 0155 refusal detail) that the model reads; it is not a failure.

Every check here is an application guard in trusted host code or in the
control plane. The signature is not a security boundary: a component that
holds a member's call key (the control plane and the trusted data-plane host
of that member's node) can sign for that member. It makes no security guarantee.
"""
import hashlib
import hmac
import json
import re
from typing import Protocol, TypedDict
from uuid import UUID

SCHEMA = 1
ADMIN = 'admin_assistant'
# The fixed bot name of the open kind (ADR 0209 section 1). The member cannot rename an assistant bot.
ADMIN_NAME = 'Admin assistant'
# The stale limit of the paused reads of ADR 0155.
ANSWER_DEADLINE_SECONDS = 150
# Bounds of the wire. A call names one tool with small arguments; an answer is
# a closed tool result that the model reads.
MAX_ARGUMENTS_BYTES = 8 * 1024
MAX_CONTENT_CHARS = 16_000
MAX_EVENT_BYTES = 16 * 1024
# The chat edge reads a request body of at most 64 KiB; an answer leaves room for its envelope.
MAX_ANSWER_BYTES = 60 * 1024
# The kinds of outside content that mark a round (ADR 0209 section 4). Each is
# a record that the host labels unknown-access under ADR 0028.
OUTSIDE_KINDS = ('connector', 'conversation', 'file', 'note', 'profile', 'skill', 'tool', 'web')
# An answer is a closed result of the contract or a closed refusal.
STATUSES = ('ok', 'refused')
# Fixed texts.
HELD_RESULT = '[Result held by the host.]'
HELD_ANSWER = '[Answer held by the host.]'
TIMEOUT_MESSAGE = 'Open the assistant to continue.'
UNAVAILABLE_MESSAGE = 'The assistant tools are unavailable right now. Try again later.'
# The tool result the host records for a call with no answer before the deadline.
TIMEOUT_RESULT = json.dumps({'error': 'unavailable', 'message': TIMEOUT_MESSAGE}, sort_keys=True,
                            separators=(',', ':'))
UNAVAILABLE_RESULT = json.dumps({'error': 'unavailable', 'message': UNAVAILABLE_MESSAGE}, sort_keys=True,
                                separators=(',', ':'))
# The states of an outstanding call.
STATES = ('pending', 'answered', 'expired', 'failed')
# Refusal codes of the answer path, as the chat edge and the content service return them.
REFUSALS = ('not_found', 'answered', 'expired', 'invalid', 'signature', 'unavailable')

_NAME = re.compile(r'^[a-z][a-z0-9_.]{0,63}$')
_HEX64 = re.compile(r'^[0-9a-f]{64}$')
_KEY_LABEL = b'adr0209-assistant-call\0'
# The keys of a kind entry (:func:`registered`). An entry may add keys of its own that only its extension reads.
KIND_KEYS = frozenset(('kind', 'name', 'profile_file', 'local_tools', 'summary_check', 'held',
                       'placeholder', 'call_refusal', 'conversation_reads', 'host_check',
                       'stored_name', 'side'))


def registered():
    """Return ``{kind: entry}`` for registered assistant kinds, refusing malformed or duplicate entries."""
    from .edition import EditionRefused
    from .extensions import provided
    found = {}
    # Note: only an open tree, whose part is None, has no added kind; a part of another shape refuses.
    entries = provided('added_assistants')
    if entries is not None and type(entries) not in (tuple, list):
        raise EditionRefused('An assistant kind entry is malformed.')
    for entry in () if entries is None else entries:
        if (not isinstance(entry, dict) or not KIND_KEYS <= set(entry) or type(entry['kind']) is not str
                or not _NAME.fullmatch(entry['kind']) or entry['kind'] == ADMIN or entry['kind'] in found):
            raise EditionRefused('An assistant kind entry is malformed.')
        found[entry['kind']] = entry
    return found


def kinds():
    """Return the built-in Admin assistant kind followed by any registered kinds."""
    return (ADMIN, *registered())


def names():
    """{kind: fixed bot name} of :func:`kinds`."""
    return {ADMIN: ADMIN_NAME, **{kind: entry['name'] for kind, entry in registered().items()}}


def __getattr__(name):
    """Return ``KINDS`` or ``NAMES`` dynamically (PEP 562)."""
    if name == 'KINDS':
        return kinds()
    if name == 'NAMES':
        return names()
    raise AttributeError(name)


class AssistantContractError(ValueError):
    """A closed refusal of the contract; `code` is one of REFUSALS."""

    def __init__(self, code, message=None):
        if code not in REFUSALS:
            code = 'invalid'
        super().__init__(message or code)
        self.code = code


class CallEvent(TypedDict):
    schema: int
    call: str
    kind: str
    bot: str
    conversation: str
    name: str
    arguments: dict
    outside: list[str]
    issued_at_ms: int
    deadline_at_ms: int
    signature: str


class Answer(TypedDict):
    schema: int
    call: str
    name: str
    status: str
    content: str
    signature: str


class KindSummary(TypedDict, total=False):
    """Base summary fields; registered kinds may add fields validated by their ``summary_check``."""
    section: str
    tools: list[str]
    read_kinds: list[str]


EVENT_KEYS = frozenset(('schema', 'call', 'kind', 'bot', 'conversation', 'name', 'arguments', 'outside',
                        'issued_at_ms', 'deadline_at_ms', 'signature'))
ANSWER_KEYS = frozenset(('schema', 'call', 'name', 'status', 'content', 'signature'))


def canonical(value):
    """Canonical JSON with sorted keys, compact separators, and non-ASCII text escaped."""
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def company_key(secret, tenant):
    """The company's key, derived from the control plane's own secret.

    The control plane derives each member's call key from it
    (tenancy.assistant_bots.call_key) and publishes only the call keys of the
    qualifying members of a node in that node's model settings. The data plane
    reads its call keys from there and never derives one."""
    if not isinstance(secret, (str, bytes)) or not secret:
        raise AssistantContractError('invalid', 'A key secret is required.')
    secret = secret.encode('utf-8') if isinstance(secret, str) else secret
    return hmac.new(secret, _KEY_LABEL + _uuid(tenant).encode('ascii'), hashlib.sha256).hexdigest()


def key_checked(value):
    if type(value) is not str or not _HEX64.fullmatch(value):
        raise AssistantContractError('invalid', 'Invalid assistant call key.')
    return value


def _uuid(value):
    try:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError):
        raise AssistantContractError('invalid', 'Invalid identifier.') from None
    return value


def _integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise AssistantContractError('invalid', 'Invalid number.')
    return value


def _closed(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise AssistantContractError('invalid', 'The shape is not the closed shape.')
    return value


def _sign(key, purpose, tenant, subject, fields):
    body = canonical({**fields, 'purpose': purpose, 'tenant': _uuid(tenant), 'subject': _uuid(subject)})
    return hmac.new(key_checked(key).encode('ascii'), body.encode('ascii'), hashlib.sha256).hexdigest()


def _verify(key, purpose, tenant, subject, fields, signature):
    if type(signature) is not str or not _HEX64.fullmatch(signature):
        raise AssistantContractError('signature', 'The signature does not match.')
    if not hmac.compare_digest(_sign(key, purpose, tenant, subject, fields), signature):
        raise AssistantContractError('signature', 'The signature does not match.')


def outside_checked(value):
    if (not isinstance(value, list) or any(item not in OUTSIDE_KINDS for item in value)
            or value != sorted(set(value))):
        raise AssistantContractError('invalid', 'Invalid outside-content kinds.')
    return value


def arguments_checked(value):
    if not isinstance(value, dict) or len(canonical(value)) > MAX_ARGUMENTS_BYTES:
        raise AssistantContractError('invalid', 'Invalid call arguments.')
    return value


def _event_fields(event):
    return {key: value for key, value in event.items() if key != 'signature'}


def call_event_checked(event):
    """The closed shape of an `assistant_call` event, without its signature check."""
    _closed(event, EVENT_KEYS)
    if event['schema'] != SCHEMA or event['kind'] not in kinds():
        raise AssistantContractError('invalid', 'Invalid assistant call.')
    for key in ('call', 'bot', 'conversation'):
        _uuid(event[key])
    if type(event['name']) is not str or not _NAME.fullmatch(event['name']):
        raise AssistantContractError('invalid', 'Invalid tool name.')
    arguments_checked(event['arguments'])
    outside_checked(event['outside'])
    issued, deadline = _integer(event['issued_at_ms'], 1), _integer(event['deadline_at_ms'], 1)
    if not issued < deadline <= issued + ANSWER_DEADLINE_SECONDS * 1000:
        raise AssistantContractError('invalid', 'Invalid answer deadline.')
    if type(event['signature']) is not str or not _HEX64.fullmatch(event['signature']):
        raise AssistantContractError('signature', 'The signature does not match.')
    if len(canonical(event)) > MAX_EVENT_BYTES:
        raise AssistantContractError('invalid', 'The call is too large.')
    return event


def sign_call(key, tenant, subject, *, call, kind, bot, conversation, name, arguments, outside,
              issued_at_ms, deadline_at_ms):
    """The content service's signed `assistant_call` event."""
    event = {'schema': SCHEMA, 'call': call, 'kind': kind, 'bot': bot, 'conversation': conversation,
             'name': name, 'arguments': arguments, 'outside': outside,
             'issued_at_ms': issued_at_ms, 'deadline_at_ms': deadline_at_ms, 'signature': '0' * 64}
    call_event_checked(event)
    event['signature'] = _sign(key, 'call', tenant, subject, _event_fields(event))
    return event


def verify_call(key, tenant, subject, event):
    """The control plane's check of a relayed event: closed shape, then the
    signature for this company and the signed-in member as the run owner."""
    call_event_checked(event)
    _verify(key, 'call', tenant, subject, _event_fields(event), event['signature'])
    return event


def answer_checked(answer):
    _closed(answer, ANSWER_KEYS)
    if answer['schema'] != SCHEMA or answer['status'] not in STATUSES:
        raise AssistantContractError('invalid', 'Invalid assistant answer.')
    _uuid(answer['call'])
    if type(answer['name']) is not str or not _NAME.fullmatch(answer['name']):
        raise AssistantContractError('invalid', 'Invalid tool name.')
    if type(answer['content']) is not str or not answer['content'] or len(answer['content']) > MAX_CONTENT_CHARS:
        raise AssistantContractError('invalid', 'Invalid answer content.')
    if type(answer['signature']) is not str or not _HEX64.fullmatch(answer['signature']):
        raise AssistantContractError('signature', 'The signature does not match.')
    if len(canonical(answer)) > MAX_ANSWER_BYTES:
        raise AssistantContractError('invalid', 'The answer is too large.')
    return answer


def sign_answer(key, tenant, subject, *, call, name, status, content):
    """The control plane's signed answer to one call of the run owner `subject`."""
    answer = {'schema': SCHEMA, 'call': call, 'name': name, 'status': status, 'content': content,
              'signature': '0' * 64}
    answer_checked(answer)
    answer['signature'] = _sign(key, 'answer', tenant, subject, _event_fields(answer))
    return answer


def verify_answer(key, tenant, subject, answer, *, call, name):
    """The content service's check of a posted answer for its own outstanding call."""
    answer_checked(answer)
    if answer['call'] != call or answer['name'] != name:
        raise AssistantContractError('invalid', 'The answer names another call.')
    _verify(key, 'answer', tenant, subject, _event_fields(answer), answer['signature'])
    return answer


def same_answer(first, second):
    """An exact repeat: the same fields and the same signature."""
    return canonical(first) == canonical(second)


SUMMARY_KEYS = frozenset(('section', 'tools', 'read_kinds'))
MAX_SECTION = 4000
MAX_TOOLS = 64


def summary_checked(value):
    """The published assistant summary of one subject: {kind: KindSummary}.

    The control plane builds it from the member's current authority and any
    kind-specific fields. The host builds the "Your access" section
    and the offered tool list of each round from it. The offered list is a
    hint to the model, not a check: the control plane checks the current
    authority at each call. An absent kind means the member does not qualify."""
    added = registered()
    if not isinstance(value, dict) or not value or set(value) - {ADMIN, *added}:
        raise AssistantContractError('invalid', 'Invalid assistant summary.')
    checked = {}
    for kind, entry in value.items():
        if (not isinstance(entry, dict) or kind not in added and set(entry) - SUMMARY_KEYS
                or not {'section', 'tools'} <= set(entry)):
            raise AssistantContractError('invalid', 'Invalid assistant summary.')
        if type(entry['section']) is not str or len(entry['section']) > MAX_SECTION:
            raise AssistantContractError('invalid', 'Invalid assistant summary.')
        for key in ('tools', 'read_kinds'):
            if key in entry and (not isinstance(entry[key], list) or len(entry[key]) > MAX_TOOLS
                                 or any(type(item) is not str or not _NAME.fullmatch(item) for item in entry[key])
                                 or entry[key] != sorted(set(entry[key]))):
                raise AssistantContractError('invalid', 'Invalid assistant summary.')
        # Validate kind-specific fields beyond the base summary keys.
        if kind in added and not added[kind]['summary_check'](entry):
            raise AssistantContractError('invalid', 'Invalid assistant summary.')
        checked[kind] = dict(entry)
    return checked


class Outstanding(TypedDict):
    event: CallEvent
    state: str  # one of STATES
    answer: Answer | None


class OutstandingCalls(Protocol):
    """The data-plane side: the content service's store of answered calls.

    The broker records a call when the model makes it, and polls it until the
    deadline. The chat edge lists the run owner's pending calls and posts
    answers. Nothing else lists or answers a call."""

    def record(self, owner: dict, *, call: str, kind: str, bot: str, conversation: str,
               name: str, arguments: dict, outside: list[str], now_ms: int) -> CallEvent:
        """Record one outstanding call and return its signed event; a repeat of
        the same call identifier returns the recorded event."""

    def poll(self, owner: dict, call: str, *, now_ms: int) -> Outstanding:
        """The call's state; a pending call past its deadline becomes expired."""

    def pending(self, owner: dict, *, now_ms: int) -> list[CallEvent]:
        """The owner's pending calls, oldest first."""

    def accept(self, owner: dict, answer: Answer, *, now_ms: int) -> Answer:
        """Accept one signed answer for the owner's pending call, or return the
        recorded answer for an exact repeat; refuse anything else."""

    def fail(self, owner: dict, call: str, *, now_ms: int) -> Outstanding:
        """End the owner's pending call as failed, because the control plane did
        not answer; a call that is no longer pending is returned unchanged."""


class CallAnswerer(Protocol):
    """The control-plane side: one call answered under a principal built for it."""

    def answer(self, member, event: CallEvent) -> Answer:
        """Verify the event for `member`, run the closed contract, and sign the answer."""
