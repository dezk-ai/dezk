"""Published dispatch access to private conversation content and its keys.

The host model service names an admitted run, never an effective owner or prompt.
These content guards and the key source retain separate peer identities.
This module provides no public HTTP endpoint, model transport, or key lifecycle.
"""
from contextlib import ExitStack, nullcontext
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
from uuid import UUID, uuid4, uuid5

from .activity_state import tool_name
from .conversation_service import (
    PUBLISHER_ACTIONS, ConversationService, former_retention_request, publisher_request, request_part)
from .conversation_custody import ConversationKeys
from .agent_message_tools import message_prompt
from .conversations import (AGENT_RECORD_LIMIT, CONTEXT_PERCENT_LIMIT, KEY_PAIR, READ_ONLY_ORIGINS, AgentMessageBusy, AgentMessageLimit, ConversationStore, alignment_checked, citations_checked,
                            plugin_loads_checked, plugins_checked,
                            bounded_text, published_answer, source_checked)
from .content_delivery import ContentDeliveryBroker, lapsed
from .desktop_authority import canonical_bytes
from .firecracker import ProviderDenied
from .timezones import zone, zone_name
from .model_protocol import LEGACY_ANSWER_BYTES, MAX_FRAME_BYTES, MAX_ROUNDS
from .model_runtime_clock import clock_rules, host_clock_checked
from .room_store import MEMORY_SOURCE, POST_LIMIT

# ADR 0305: the page turns the member's speech into text and can read the answer aloud.
# Without this note a model answered a spoken message that it cannot hear or speak (dev, 2026-12-07).
SPOKEN_NOTE = ('\n\n[The member spoke this message. The page wrote it from speech, so some words can be wrong: '
               'read it for its meaning. The page can read your answer aloud, so you do not need to hear or speak. '
               'Answer in short spoken sentences, without tables, code blocks or long lists, unless the member '
               'asks for them.]')

# Turns whose first clock reading is kept; the oldest is forgotten first.
TURN_CLOCK_LIMIT = 1024
# The content service serves turns on many threads, so the per-turn values share one lock.
_ORIGIN_UNKNOWN = object()
_TURN_VALUES_LOCK = threading.Lock()
# Decision D: how long a kept roster or rooms list is used with no write of its store, and how many are kept.
KEPT_SECONDS = 30.0
KEPT_LIMIT = 4096
# ADR 0133, amendment of 2026-10-25: the line before a routine's room post
# whose answer the run wrote in its final round, at its time or round limit.
RELAY_PARTIAL_MARK = 'This run stopped at its limits. The answer may be incomplete.'


def bounded_agent_context(value):
    """Validate the direct service result against the v2 frame ceiling."""
    try:
        raw = json.dumps(value, sort_keys=True, separators=(',', ':'),
                         ensure_ascii=True, allow_nan=False).encode('ascii')
        if not raw or len(raw) > MAX_FRAME_BYTES:
            raise ValueError
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied('Agent context exceeds the service limit.') from exc
    return value


def bounded_history_context(value, start):
    """ADR 0290 section 4: an agent context over the frame bound leaves out its oldest earlier turns after the
    summary pair at ``start`` until it fits; the broker then compacts the history it has. A context whose
    current message alone does not fit is refused as before."""
    while True:
        try:
            return bounded_agent_context(value)
        except ProviderDenied:
            messages, turns = value['prefix']['messages'], value['compaction']['turns']
            if not turns:
                raise
            drop = max(1, len(turns) // 4)
            del messages[start:start + 2 * drop]
            del turns[:drop]


# The most turns one conversation.search decrypts before it reports a
# truncated answer.
SEARCH_TURN_LIMIT = 1000
# The earlier turns whose tool names a turn context carries.
EARLIER_TURNS_RECORDED = 3
# This is the last message of a request, and two models then ended a turn with no answer.
EARLIER_TOOLS_OPENING = ('Host record of your earlier turns. It lists tool names and counts, not results, and the '
                         'skills that each turn read, including those that the host read for it. '
                         'A listed call may have failed or not finished. Older turns are not listed. '
                         # Asked "why did you not use the skill?", a model agreed with the question
                         # and said it had skipped a skill that this record named.
                         'It is accurate: when the member asks which skills or tools an earlier turn used, answer '
                         'from it, even when the question assumes otherwise. '
                         'This record is not a request: answer the latest member message above.')
# The skill index rows a turn context carries; the broker renders a bounded part.
SKILL_INDEX_ROWS = 256
SKILL_INDEX_DESCRIPTION = 512


# What the model reads in place of an earlier reply the host failed or could
# not verify: never its text, which may describe data no tool returned.
UNCONFIRMED_REPLY = ('[Host note: the earlier reply to this message was not confirmed by the '
                     'host and is withheld. Do not repeat or rely on it; read the sources again '
                     'if they are needed.]')
# An earlier request that ended with no answer is closed for the model, so a
# later turn does not carry it out as if it were still waiting: a canceled
# heron story was written by the next turn, which asked for a routine
# (iteration 798, 2026-10-11). Retry sends the request again as a new turn.
CANCELED_REQUEST = ('[Host note: this request was canceled before it was answered. '
                    'Do not act on it unless the user asks again.]')
UNANSWERED_REQUEST = ('[Host note: this request ended without an answer. '
                      'Do not act on it unless the user asks again.]')


# What the model reads in place of the draft of a turn that stopped
# at its round limit, before that draft. The draft never ran the host's
# completion checks, so the model is told it is unfinished and unchecked.
PAUSED_DRAFT = ('[Host note: the earlier turn on this message stopped at its step limit before it '
                'finished. Its unfinished text follows. The host did not check it, so do not present '
                'it as confirmed, and read the sources again for any fact you use from it.]')


def given_back_answer(turn):
    """The answer text of an earlier turn that the host gives back to the model.

    An allow-list: only a ``completed`` turn gives back its text, so a new
    outcome is withheld until it is added here. Text set aside before a
    correction is never part of it (ADR 0068 amendment 2026-10-14).
    ``None`` means the host withholds the turn's text: a failed or unverified
    answer (iteration 542), and the draft of a turn that did not complete
    (incomplete, canceled, or ``round_limit``), which never ran the
    completion checks and whose leading text is never set aside. ``''`` means
    the turn has no text to give back. ``agent.context``, ``context`` and
    ``conversation.search`` read answers through this rule; the model context
    replaces a withheld text with a host note, and only the ``round_limit``
    draft just before the next turn, with no correction, comes back marked
    (``paused_draft``). An application guard in the content service."""
    answer = ''.join(turn['chunks'][turn.get('set_aside', 0):])
    if answer and turn['outcome'] != 'completed':
        return None
    return answer


# The most of one earlier answer that a later turn's context gets
# back. An answer may be MAX_ANSWER_BYTES (128 KiB), half the context bound, and
# the model adapters take at most 64 KiB in one message; the room left serves
# the host notes that may follow the answer.
GIVEN_BACK_BYTES = LEGACY_ANSWER_BYTES - 4 * 1024


def given_back_context(answer):
    """``answer`` as one later turn's context gets it: cut at a character
    boundary within GIVEN_BACK_BYTES, with a host note. ``None`` stays ``None``.
    The stored answer and the page are unchanged. An application guard."""
    if answer is None or len(answer.encode('utf-8')) <= GIVEN_BACK_BYTES:
        return answer
    size = len(answer.encode('utf-8'))
    note = (f'\n\n[Host note: this earlier reply was {size // 1024} KiB. Only its first part is given back '
            'here; the user saw all of it. Ask the user for a later part if it is needed.]')
    kept = answer.encode('utf-8')[:GIVEN_BACK_BYTES - len(note.encode('utf-8'))]
    return kept.decode('utf-8', 'ignore') + note


def searchable_answer(turn):
    """The answer text that ``conversation.search`` may return: what
    ``given_back_answer`` gives back, so only the text of a ``completed`` turn
. The search returns no marked draft; it makes no live check."""
    return given_back_answer(turn) or ''


def paused_draft(turn, records):
    """The marked draft of a turn that stopped at its round limit,
    or None when the host withholds it.

    New terminals carry the host ledger's explicit correction fact.
    Old terminals use the transcript rule below.
    Both paths require exact host-observed text and retain call notes.

    A ``round_limit`` turn moved to its next round only after a round that
    called a tool, and the round limit is reached in a round that called one.
    A round that wrote text and called no tool is a correction round: the host
    refused that text as an answer and asked again. The host sets aside text
    from before a correction only on a finished turn, so a draft with such a
    round is withheld. The host-observed message records must also hold the
    exact text of the stored chunks; otherwise the draft is withheld too."""
    if turn['outcome'] != 'round_limit':
        return None
    text, written, called = '', set(), set()
    for item in records:
        record = item.get('record') if isinstance(item, dict) else None
        if not isinstance(record, dict) or item.get('origin') != 'host-observed':
            continue
        if record.get('type') == 'message' and record.get('role') == 'assistant':
            text += record['content'] if isinstance(record.get('content'), str) else '\0'
            written.add(item.get('round'))
        elif record.get('type') == 'tool_call' and record.get('preload') is not True:
            called.add(item.get('round'))
    draft = ''.join(turn['chunks'])
    if 'corrected' in turn:
        if type(turn['corrected']) is not bool:
            raise ProviderDenied('Invalid correction terminal.')
        corrected = turn['corrected']
    else:
        corrected = not written <= called
    if not draft or text != draft or corrected:
        return None
    return PAUSED_DRAFT + '\n\n' + draft


def search_snippet(text, needle, before=160, after=320):
    """The window of ``text`` around the first case-insensitive match of the
    casefolded ``needle``, or ``None``. Casefolding can change the length of
    the text (``ß`` becomes ``ss``), so the match offsets are mapped back to
    the original characters."""
    folded = text.casefold()
    position = folded.find(needle)
    if position < 0:
        return None
    if len(folded) == len(text):
        first, last = position, position + len(needle)
    else:
        first, ending, folded_at = None, position + len(needle) - 1, 0
        for index, character in enumerate(text):
            folded_at += len(character.casefold())
            if first is None and folded_at > position:
                first = index
            if folded_at > ending:
                last = index + 1
                break
    return text[max(0, first - before):min(len(text), last + after)]


PROPOSAL_OUTCOME_NOTES = {
    'approved': ('[Host note: since your last reply, the user applied your proposed change to your '
                 'instructions. Your instructions above already include it; it is no longer pending.]'),
    'declined': ('[Host note: since your last reply, the user declined your proposed change to your '
                 'instructions. Your instructions are unchanged; do not propose it again unless the user asks.]'),
}


def proposal_outcome_note(states):
    """ADR 0052 amendment 2026-10-08: what the bot reads, before the owner's next
    message, about a proposal the owner decided from its card. Fixed sentences only."""
    return '\n'.join(PROPOSAL_OUTCOME_NOTES[state] for state in states) or None


# The end of every call note. A recorded call may not have run, and a
# Retry sends the same request text again. The model cannot see that a message is
# a Retry, so the note names what it can see.
CALL_NOTE_ENDING = ('Their results are not repeated here, and a recorded call may not have finished; read '
                    'again what is still needed. Before you send a listed write again, check that it did not '
                    'already reach its target, and ask the user if you cannot tell. A user message that '
                    'repeats the same request, such as a Retry, is not by itself a request to send a listed '
                    'write again to a target it already reached.')
# ADR 0024 amendment of 2026-11-20: the same note when the turn's condensed results follow the new message.
CARRIED_NOTE_ENDING = ('Their condensed results follow the new user message, unless this model cannot take them; '
                       'use them and read again only what they do not hold. A recorded call may not have finished. '
                       + CALL_NOTE_ENDING.split('. ', 1)[1])


def stopped_turn_note(records, *, ended=None, carried=False):
    """ADR 0131: what the next turn reads for the turn just before it: the names
    and counts of its observed tool calls, after its withheld or marked text or
    in place of an answer, never their arguments or results. None when it
    recorded no call. A recorded call may not have run or finished (a refused
    call, a failed one, a call in the final round), so the note says only that
    it was recorded.

    ``ended`` is for a turn whose text the model context withholds or marks
: ``'stopped'`` after a withheld stopped run or round-limit draft,
    ``'failed'`` after a withheld failed answer (a failed check or a run that
    failed part way), and ``'listed'`` when the note before it already says how
    the turn ended (``PAUSED_DRAFT``, an unverified answer, ``CANCELED_REQUEST``,
    or the full answer of a completed turn that paused at its final round,
    An internal issue). Every form tells the model that a recorded call may not have
    finished, and asks it to check that a listed write did not already reach
    its target before it sends it again, and to ask the user when it cannot
    tell; a user message that repeats the same request, such as a Retry, is
    not by itself a request to send a listed write again to a target it
    already reached."""
    listed = recorded_calls(records)
    if not listed:
        return None
    opening = {None: 'stopped before it answered. It recorded',
               'stopped': 'stopped before it finished. It recorded',
               'failed': 'ended before it finished; its answer was not confirmed. It recorded',
               'listed': 'recorded'}[ended]
    ending = CARRIED_NOTE_ENDING if carried else CALL_NOTE_ENDING
    return f'[Host note: the earlier turn on this message {opening} these tool calls: {listed}. {ending}]'


def recorded_calls(records):
    """The names and counts of a turn's own tool calls, or '' when it recorded none."""
    counts = {}
    for item in records:
        record = item.get('record') if isinstance(item, dict) else None
        if (item.get('origin') == 'host-observed' and isinstance(record, dict)
                and record.get('type') == 'tool_call' and isinstance(record.get('name'), str)
                and record.get('preload') is not True):
            # A bridged record names the tool itself; bridge_name is the wrapper.
            counts[record['name']] = counts.get(record['name'], 0) + 1
    ranked = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    listed = ', '.join(f'{name} x{count}' for name, count in ranked[:12])
    return listed + (f', and {len(ranked) - 12} more' if len(ranked) > 12 else '')


SKILL_READ_TOOLS = ('attached_skills.view', 'catalog_skills.view', 'skill_view')
CATALOG_SKILL_UNAVAILABLE = ('That skill is not available to this agent. Nothing was read. Read a skill by its name '
                             'from the skills list, or call catalog_skills.search and use the exact reference of '
                             'a result.')
SKILLS_READ_NOTE = ('\n\n[Host note: before this answer, this turn read these skills: {skills}{calls}. '
                    'The host recorded each one, including a skill that it read for the turn. '
                    # The agent said it had skipped the skill when a question assumed so.
                    'This record is accurate: if the member asks whether this turn used a skill or a tool, answer '
                    'from it, even when the question assumes it did not.]')


def read_skills(records):
    """The skills that a turn read, in order, the host's own reads for the turn included.
    A file of a skill, such as a helper, is not a read of the skill."""
    names = []
    for item in records:
        record = item.get('record') if isinstance(item, dict) else None
        if (isinstance(record, dict) and record.get('type') == 'tool_call'
                and record.get('name') in SKILL_READ_TOOLS):
            arguments = record.get('arguments')
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = None
            name = arguments.get('name') if isinstance(arguments, dict) else None
            if (type(name) is str and 0 < len(name) <= 64 and not arguments.get('file_path')
                    and name not in names):
                names.append(name)
    return names[:8]


def command_scripts(records):
    """The Python files that a turn's terminal commands ran, such as a skill's helper, in order."""
    import re
    names = []
    for item in records:
        record = item.get('record') if isinstance(item, dict) else None
        if (isinstance(record, dict) and record.get('type') == 'tool_call' and record.get('name') == 'terminal'
                and item.get('origin') == 'host-observed'):
            arguments = record.get('arguments')
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = None
            command = arguments.get('command') if isinstance(arguments, dict) else None
            for name in re.findall(r'([A-Za-z0-9_-]{1,40}\.py)\b', command if type(command) is str else ''):
                if name not in names:
                    names.append(name)
    return names[:4]


def earlier_tools_note(store, owner, conversation, turns, transcript=None):
    """The host's record of the latest earlier turns, newest first. History holds no
    tool calls (ADR 0024), so models said that a call ran or never ran from their final text.
    Names and counts only. A turn that cannot be read is left out, because this is a hint.
    ``transcript`` reads one turn's records (``EarlierTranscripts.of``); the default reads each alone."""
    lines = []
    for age, turn in enumerate(reversed(turns[-EARLIER_TURNS_RECORDED:]), 1):
        try:
            records = (transcript(turn['message']) if transcript is not None
                       else turn_transcript(store, owner, conversation, turn['message']))
        except ProviderDenied:
            continue
        listed, skills = recorded_calls(records), read_skills(records)
        label = 'Last turn' if age == 1 else f'{age} turns ago'
        # An agent asked about a skill that the host read for it said that it never read it.
        lines.append(f'- {label}: {listed or "no tool calls"}' + (f'; skills read: {", ".join(skills)}' if skills else ''))
    return EARLIER_TOOLS_OPENING + '\n' + '\n'.join(lines) if lines else None


def turn_transcript(store, owner, conversation, message):
    """The host-observed and guest-declared records of one earlier turn, or ``[]``
    when the turn never started its transcript. Any other failure (access,
    integrity, sequence) raises, so the model context fails closed and never
    drops the list of recorded calls."""
    try:
        return store.agent_records(owner['subject'], conversation, message)
    except ProviderDenied:
        if store.agent_turn_started(owner['subject'], conversation, message):
            raise
        return []


def room_readable(catalog_view, item):
    """Owner, 2026-11-16: a catalog skill that a room turn may read: a platform skill, or a
    company skill whose audience is the whole company. A team audience stays out of rooms, because
    the room's members need not be in the team. An application guard in the content service."""
    revision = catalog_view.revisions.get((item.scope, item.catalog_id, item.revision)) if catalog_view else None
    return revision is not None and (item.scope == 'platform' or item.scope == 'company' and not revision.audience)

class EarlierTranscripts:
    """The transcripts of the latest earlier turns of one context, read when the first is
    needed and then in one statement. A context read the transcript of the turn before it in up
    to three places and the two turns before that once, each with one statement for each record.
    A turn that this read does not give (another turn, or one whose read failed) is read alone by
    ``turn_transcript``, with its failure rules. The earlier turns are closed when a context reads
    their transcripts, so one read stays true for the whole context."""
    def __init__(self, store, owner, conversation, messages):
        self.store, self.owner, self.conversation = store, owner, conversation
        self.messages, self.read = tuple(messages), None

    def of(self, message):
        if message in self.messages:
            if self.read is None:
                self.read = self.store.agent_records_of(self.owner['subject'], self.conversation, self.messages)
            if message in self.read:
                return list(self.read[message])
        return turn_transcript(self.store, self.owner, self.conversation, message)


def stored_turn(store, owner, conversation, message):
    """One turn of the owner's conversation without its details, or None;
    never the whole transcript."""
    return store.history_turn(owner['subject'], conversation, message, include_details=False, required=False)



def may_message(turn):
    """ADR 0260 and its amendment of 2026-11-12: a member's turn or a routine turn can send a message,
    and so can a reply turn whose chain has fewer than AGENT_MESSAGE_HOPS replies. A room turn and a
    turn that a message started cannot."""
    from .agent_message_tools import AGENT_MESSAGE_HOPS
    origin = turn.get('origin')
    if origin == 'agent-reply':
        return type(turn.get('hop')) is int and turn['hop'] < AGENT_MESSAGE_HOPS
    return origin not in ('room', *READ_ONLY_ORIGINS)


def run_effects():
    """The run effects of a tool kind (its ``run_effects``): by broker action name, the closed request fields of the
    action and its ``effect(service, action, request, owner, bot, run)``. The open edition has none. A malformed part
    refuses (``EditionRefused``) before any effect, and so does one that names a core action (:meth:`effect`)."""
    from .extensions import part
    effects = part('tools', 'run_effects')
    if effects is None:
        from .edition import open_only
        open_only('A tool kind of this edition gives no run effects.')
        return {}
    if not hasattr(effects, 'items') or any(
            type(name) is not str or not name or type(value) is not tuple
            or len(value) != 2 or type(value[0]) is not frozenset or not {'action', 'run'} <= value[0]
            or not callable(value[1]) for name, value in effects.items()):
        from .edition import EditionRefused
        raise EditionRefused('The run effects of the tool kind are malformed.')
    return effects


def _journal_takes(action):
    from .firecracker import node_groups
    return node_groups().effect_actions(action)


class BotEffectsService:
    # The activity journal of a tracked node effect service, an extension's (see ``_journal_takes``).
    activity_journal = None
    # The consumer roles that this class serves, and the class and the role of its content service. An extension's
    # subclass serves the further role that it gives (docs/editions.md, ``workspaces.bot_authority_service.role_classes``).
    ROLES = frozenset({'content'})
    content_class, content_role = ConversationService, 'content'

    def __init__(self, authority, config, *, initialize=False, keys=None,
                 delivery_broker=None, company_skills=None, egress_requests=None,
                 skill_catalog=None, skill_runtime_profile=None, activity_journal=None):
        self.authority, self.consumer, self.config = authority, authority.consumer, config
        self.activity_journal = activity_journal
        # docs/editions.md (amendment of 2026-11-26): an activity journal of the effects is the generation activity of an
        # extension, which checks this service's configuration and journal (workspaces.firecracker.node_groups). The
        # open edition has none and refuses a journal or a configuration that names one (fail closed); a tree with
        # extensions refuses without its node groups (``provided``).
        from .extensions import provided
        groups = provided('node_groups')
        if groups is None:
            if activity_journal is not None or config.get('fleet_activity') is not None:
                raise ProviderDenied('An effect activity journal is not offered in this edition.')
        else:
            groups.effect_service_activity(self, authority, config, activity_journal)
        # ADR 0092: the control plane's registry answers which company skills a
        # subject receives; None serves the conversation's own attachments only.
        registry = config.get('company_skills')
        if company_skills is None and registry is not None:
            if (not isinstance(registry, dict) or set(registry) != {'registry', 'registry_uid'}
                    or type(registry['registry']) is not str or type(registry['registry_uid']) is not int):
                raise ProviderDenied('Invalid company skill registry configuration.')
            from .connector_endpoint_registry import registry_client
            company_skills = registry_client(registry['registry'], registry['registry_uid'])
        self.company_skill_client = company_skills
        from .skill_catalog_snapshot import PROFILE
        if skill_runtime_profile is None:
            skill_runtime_profile = config.get('skill_runtime_profile')
        if (skill_catalog is not None and not callable(skill_catalog)) or (
                skill_runtime_profile is not None and (
                    type(skill_runtime_profile) is not str or not PROFILE.fullmatch(skill_runtime_profile))):
            raise ProviderDenied('Invalid skill catalog configuration.')
        self.catalog_publication = None
        if skill_catalog is None and skill_runtime_profile is not None and authority.consumer.role == 'content':
            from .skill_catalog_publication import LocalSkillCatalogPublication
            self.catalog_publication = LocalSkillCatalogPublication()
            skill_catalog = self.catalog_publication.current
        self.skill_catalog = skill_catalog
        self.skill_runtime_profile = skill_runtime_profile
        from .skill_catalog_contract import runtime_tools_checked
        self.skill_runtime_tools = runtime_tools_checked(config.get('skill_runtime_tools', ()))
        authoring = config.get('catalog_authoring')
        self.skill_catalog_authoring = None
        if authoring is not None:
            if (authority.consumer.role != 'content' or skill_runtime_profile is None
                    or not isinstance(authoring, dict) or set(authoring) != {'registry', 'registry_uid'}
                    or type(authoring['registry']) is not str or not authoring['registry']
                    or type(authoring['registry_uid']) is not int or authoring['registry_uid'] < 0):
                raise ProviderDenied('Invalid skill catalog authoring configuration.')
            from .connector_endpoint_registry import registry_client
            from .skill_catalog_snapshot import SkillCatalogSnapshot
            client = registry_client(authoring['registry'], authoring['registry_uid'])

            def exact_authoring(owner, scope, catalog_id, revision):
                teams, item = client.catalog_skill(owner['tenant'], owner['subject'], scope,
                                                   catalog_id, revision, self.skill_runtime_profile)
                return SkillCatalogSnapshot(tenant=owner['tenant'], subject=owner['subject'],
                                            active_teams=teams, capabilities=self.current_skill_capabilities(owner),
                                            runtime_tools=self.skill_runtime_tools, revisions=[item],
                                            selections=[], expires_at=time.time() + 5)

            self.skill_catalog_authoring = exact_authoring
        # ADR 0120: the same registry takes a bot's egress access request and
        # lists the subject's own; None refuses the egress effects.
        egress = config.get('egress_requests')
        if egress_requests is None and egress is not None:
            if (not isinstance(egress, dict) or set(egress) != {'registry', 'registry_uid'}
                    or type(egress['registry']) is not str or type(egress['registry_uid']) is not int):
                raise ProviderDenied('Invalid egress request registry configuration.')
            from .connector_endpoint_registry import registry_client
            egress_requests = registry_client(egress['registry'], egress['registry_uid'])
        self.egress_client = egress_requests
        self.company_plugin_files_cache = {}  # digest -> files, bounded (ADR 0096)
        role = self.consumer.role
        if (role not in self.ROLES or type(config['caller_uid']) is not int
                or config['caller_uid'] < 0):
            raise ProviderDenied('Unsupported agent effects role.')
        self.keys = {} if keys is None else dict(keys)
        if delivery_broker is not None and not isinstance(
                delivery_broker, ContentDeliveryBroker):
            raise ProviderDenied('Invalid content delivery broker.')
        self.delivery_broker = delivery_broker
        # ADR 0059: the declared profile's ceiling on the effects this service
        # serves (a closed map; None means every effect the service has).
        capabilities = config.get('capabilities')
        if capabilities is not None and (not isinstance(capabilities, dict) or set(capabilities) != {
                'schedules', 'shared_publication'} or not all(type(v) is bool for v in capabilities.values())):
            raise ProviderDenied('Invalid effects capability ceiling.')
        self.capabilities = capabilities
        self.key_root = None
        if keys is None:
            # docs/editions.md decision 4: the open edition reads conversation keys from LocalKeys. A key service of an
            # extension gives its own source (``request_part``); without one this refuses. Only an open tree takes
            # the local keys: a tree with extensions refuses them before any key is read.
            if 'local_keys' in config:
                from .edition import open_only
                open_only('Local conversation keys are only for the open edition.')
                from .local_keys import LocalKeys
                self.key_source = lambda: LocalKeys(config['local_keys'])
            else:
                further = request_part()
                if further is None:
                    raise ProviderDenied('Conversation key source required.')
                self.key_source = further.key_source(config)
            for envelope in config.get('keys', []):
                adapter = ConversationKeys(self.key_source(), envelope)
                owner = adapter.binding['owner']
                identity = owner['tenant'], owner['subject']
                if identity in self.keys:
                    raise ProviderDenied('Duplicate conversation key owner.')
                self.keys[identity] = adapter
            # Keys this service created at runtime for owners enrolled after
            # the world started (ADR 0059 test 1), kept beside the content so
            # a reopen serves them again; the start set stays authoritative.
            if role == 'content' and config.get('content_root'):
                self.key_root = Path(config['content_root']) / 'keys'
                for path in sorted(self.key_root.glob('*.json')) if self.key_root.is_dir() else []:
                    try:
                        adapter = ConversationKeys(self.key_source(), json.loads(path.read_text()))
                    except (OSError, ValueError, ProviderDenied):
                        continue
                    owner = adapter.binding['owner']
                    self.keys.setdefault((owner['tenant'], owner['subject']), adapter)
        self.admission_lock = threading.Lock()
        with ExitStack() as startup:
            if config.get('schedule_publication') is not None:
                raise ProviderDenied('Schedule publication is retired; remove it from the configuration.')
            self.content = self.content_class(self.consumer, publisher_uid=authority.publisher_uid,
                skill_runtime_tools=self.skill_runtime_tools,
                caller_uid=config['caller_uid'], role=self.content_role,
                content_root=config.get('content_root'), keys=self.keys,
                content_database=config.get('content_database'),
                platform_bot_version=config.get('bot_version'),
                capabilities=self.capabilities,
                skill_catalog=self.current_skill_catalog if skill_catalog is not None else None,
                skill_runtime_profile=skill_runtime_profile,
                skill_catalog_authoring=self.skill_catalog_authoring,
                # ADR 0097: the alert notifier's uid reads finished turns and nothing else.
                alerts_uid=config.get('alerts_uid') if role == 'content' else None,
                observer_target=config.get('observer_target'))
            startup.callback(self.content.close)
            if role == 'content' and self.key_root is not None:
                self.content.admit_key = self.admit_key
            if role == 'content':
                self.content.effects_service = self
            if role == 'content':
                if (type(config['broker_uid']) is not int or config['broker_uid'] < 0
                        or config['broker_uid'] in (authority.publisher_uid, authority.controller_uid, config['caller_uid'])):
                    raise ProviderDenied('Separate model and content caller identities required.')
                bounded_text(config['instructions'], 16384)
                if initialize:
                    for tenant in {tenant for tenant, subject in self.keys}:
                        self.content.tenant_store(tenant)

            startup.pop_all()

    def admit_key(self, owner, access):
        """Create the conversation key of an owner this service did not start
        with, with their published login as the access reference (a key source
        that checks access admits the create on that login alone), record its
        envelope for reopens, and serve it from now on. One create per owner, whatever the concurrency."""
        identity = owner['tenant'], owner['subject']
        with self.admission_lock:
            adapter = self.keys.get(identity)
            if adapter is not None:
                return adapter
            source = self.key_source()
            binding = {'class': 'conversation-key', 'owner': {'tenant': owner['tenant'], 'subject': owner['subject']},
                       'key_version': 1}
            envelope = source.create(str(uuid4()), binding, access=access)
            adapter = ConversationKeys(source, envelope)
            self.key_root.mkdir(mode=0o700, exist_ok=True)
            path = self.key_root / f"{owner['subject']}.json"
            temporary = path.with_suffix('.json.tmp')
            with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as handle:
                handle.write(json.dumps(envelope, sort_keys=True))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            self.keys[identity] = adapter
            logging.getLogger(__name__).warning('Conversation key admitted at runtime: subject=%s', owner['subject'][:8])
            return adapter

    def turn_live(self, message):
        """Whether a run for this message still holds an unretired grant here.
        An earlier turn without a terminal record blocks its conversation only
        while its run is live; a turn whose run retired without finishing (a
        worker killed by a restart, a terminal write that lapsed) reads as
        failed, so the conversation goes on. Before this, one such turn
        refused every later turn of the conversation for good ("Earlier
        conversation turn is incomplete", 2026-09-19)."""
        live = getattr(self.consumer, 'live_message', None)
        if callable(live):
            # Node mode: the shared dispatch record is the one place a run is
            # live (the legacy grant table below does not exist there; reading
            # it raised inside agent.context and every later turn of a
            # conversation with an unfinished earlier turn was refused,
            # iteration 66, 2026-09-20).
            return bool(live(message))
        if type(message) is not str:
            return False
        with self.consumer.lock:
            # Filtered in SQL: no unretired grant of another message is decoded.
            return self.consumer.records.live_message(message)

    _delivery_closed_at = None

    def maintain(self, now=None):
        """ADR 0275: at most each minute, finish the delivery reservations of the turns past their deadline."""
        now = time.time() if now is None else now
        if self.delivery_broker is None or (self._delivery_closed_at is not None
                                            and now - self._delivery_closed_at < 60):
            return 0
        self._delivery_closed_at = now
        return self.delivery_broker.close_expired(lambda tenant: self.content.open_conversation(
            tenant, authorize=lambda *args: False, resolve_key=lambda *args: None), now)

    def peer_request_limit(self, uid):
        """The content service admits a skill catalog revision in one line from the publisher only."""
        from .skill_catalog_contract import CATALOG_REQUEST_BYTES
        if uid == self.authority.publisher_uid and self.consumer.role == 'content' and self.catalog_publication is not None:
            return CATALOG_REQUEST_BYTES
        return None

    def handle(self, request, uid):
        if type(uid) is not int or uid < 0 or not isinstance(request, dict):
            raise ProviderDenied('Invalid agent effect request.')
        action = request.get('action')
        # The generation activity actions of a tracked node effect service. docs/editions.md (amendment of 2026-11-26): an
        # extension gives them and names the actions that it takes; without one they refuse.
        if action == 'generation.describe' or self.activity_journal is not None and _journal_takes(action):
            from .firecracker import node_groups
            return node_groups().effect_handle(self, request, uid)
        if uid == self.authority.publisher_uid and action == 'session':
            # Retain the content and key source pair used by browser history.
            return self.content.handle(request, uid)
        if uid == self.authority.publisher_uid and (action in PUBLISHER_ACTIONS or publisher_request(action) is not None):
            # ADR 0053: the publisher keeps each pending schedule's authority.
            return self.content.handle(request, uid)
        if uid == self.authority.publisher_uid and former_retention_request(request):
            # Note: the one-release retention.sync of an older publisher (an open tree has no handler for it).
            return self.content.handle(request, uid)
        if uid == self.authority.publisher_uid and type(action) is str and action.startswith('skill_catalog.'):
            if self.consumer.role != 'content' or self.catalog_publication is None:
                raise ProviderDenied('Skill catalog publication unavailable.')
            publication = self.catalog_publication
            if action == 'skill_catalog.subject_refs' and set(request) == {'action', 'tenant', 'subject'}:
                return self.content.skills.catalog_subject_refs(
                    {'tenant': request['tenant'], 'subject': request['subject']})
            if action == 'skill_catalog.begin' and set(request) == {
                    'action', 'tenant', 'subject', 'generation', 'active_teams',
                    'capabilities', 'expires_at', 'count'}:
                return publication.begin(**{key: value for key, value in request.items() if key != 'action'})
            if action == 'skill_catalog.add' and set(request) == {'action', 'token', 'revision'}:
                publication.add(request['token'], request['revision'])
                return True
            if action == 'skill_catalog.commit' and set(request) == {'action', 'token'}:
                return publication.commit(request['token'])
            if action == 'skill_catalog.confirm' and set(request) == {'action', 'token'}:
                return publication.confirm(request['token'])
            raise ProviderDenied('Skill catalog publication unavailable.')
        if self.consumer.role == 'content':
            if self.config.get('alerts_uid') is not None and uid == self.config['alerts_uid']:
                # ADR 0097: the content service admits only its alert reads for this uid.
                if action not in ('alerts.since', 'alerts.changes'):
                    raise ProviderDenied('Alert reader denied.')
                return self.content.handle(request, uid)
            if uid == self.config['caller_uid'] and action in (
                    'create', 'ensure', 'submit', 'skill_install_prepare', 'history', 'history_page', 'shown_file', 'shown_versions', 'conversation_files', 'attachment_wrap', 'attachment_key', 'feedback', 'rename', 'conversation_search', 'learn_draft', 'learn_draft_close', 'changes', 'cancel', 'schedules', 'schedule_cancel', 'schedule_pause', 'schedule_room',
                    'schedule_preview', 'schedule_edit',
                    'schedule.due', 'schedule.wake', 'schedule.continue', 'message.due', 'message.wake', 'room.due', 'room.wake', 'room.ended', 'room.turn', 'room.payer', 'room.finished', 'run.bot',  # room.payer: one release
                    'conversations', 'active', 'past_conversations', 'reopen_conversation',
                    'bots', 'bot_create', 'bot_update', 'bot_catalog_skills', 'bot_own_browser', 'bot_delete', 'bot_share', 'bot_unshare',
                    'turn_bot', 'bot_proposal', 'bot_proposal_decide',
                    'assistant_calls', 'assistant_result', 'assistant_unavailable',
                    'rooms', 'room_reviews', 'room_history', 'room_post', 'room_changes', 'room_consent', 'room_routine',
                    'room_share_preview', 'room_share', 'room_folder', 'room_file', 'room_context', 'room_context_chunk', 'room_context_file',
                    'room_context_file_remove',
                    'skills', 'skill_attach', 'skill_detach', 'bot_skills', 'bot_skill_select', 'bot_skill_remove',
                    'bot_skill_catalog_select', 'bot_skill_catalog_remove',
                    'bot_personal_skills', 'bot_personal_select', 'bot_personal_remove', 'personal_skill_forget',
                    'skill_personal_attach', 'skill_personal_detach',
                    'activity_state', 'activity_ack', 'activity_stop_target', 'run_usage'):
                return self.content.handle(request, uid)
            if uid == self.config['caller_uid'] and type(action) is str:
                # docs/editions.md: the content requests of an extension's chat actions come from the chat edge too;
                # the open edition has none.
                from .conversation_service import extension_requests
                if action in extension_requests():
                    return self.content.handle(request, uid)
            if uid == self.config['broker_uid'] and action in (
                    'context', 'append', 'finish', 'agent.context', 'agent.round', 'agent.append', 'agent.answer', 'agent.sources',
                    'agent.note.read', 'agent.note.write', 'agent.note.import', 'agent.message', 'agent.summary',
                    'alignment', 'source', 'citations', 'plugins', 'plugin_loads', 'schedule.propose', 'schedule.list', 'schedule.cancel',
                    'room.files.list', 'room.files.read', 'room.files.write', 'room.files.stage', 'room.skill.helper',
                    'desktop.alert', 'routine.problem', 'egress.propose', 'egress.list', 'app.propose', 'app.run', 'app.list',
                    'bot.propose_instructions', 'personal_skill.draft',
                    'conversation.search', 'skill.list', 'skill.view', 'skill.catalog.search', 'skill.catalog.view', 'skill.catalog.read', 'agent.plugin', 'attachment.list', 'attachment.key',
                    'file.begin', 'file.chunk', 'file.finish',
                    'assistant.call', 'assistant.poll', 'assistant.mark', 'turn.usage') or (
                    uid == self.config['broker_uid'] and type(action) is str and action in run_effects()):
                # One effect reads its owner's node policy once (ADR 0249 note of 2026-11-12).
                scope = getattr(self.consumer, 'owner_scope', None)
                with scope() if scope is not None else nullcontext():
                    return self.effect(request)
        return self.authority.handle(request, uid)

    def assistant_effect(self, action, request, owner, conversation, message, run, bot):
        """ADR 0209 phase 2: record an answered call of an assistant bot, read its
        state, or mark its conversation. Owner, conversation, and bot come from
        the run's grant, never from the request."""
        from .assistant_contract import AssistantContractError
        bots = getattr(self.content, 'bots', None)
        if bots is None or not bot.get('kind'):
            raise ProviderDenied('Assistant calls unavailable.')
        try:
            if action == 'assistant.call':
                if type(request['held']) is not bool:
                    raise ProviderDenied('Invalid assistant call.')
                event = bots.assistant_record(
                    owner, bot=bot['bot'], conversation=conversation, run=run, call=request['call'],
                    name=request['name'], arguments=request['arguments'], outside=request['outside'],
                    held=request['held'], key=request['key'])
                # An open assistant page lists the new call at its next read.
                self.content.changed(owner, conversation)
                return {'event': event}
            if action == 'assistant.poll':
                polled = bots.assistant_poll(owner, request['call'])
                answer = polled['answer']
                return {'state': polled['state'],
                        **({'status': answer['status'], 'content': answer['content']} if answer is not None else {})}
            return bots.assistant_mark(owner, conversation, request['kinds'])
        except AssistantContractError as error:
            raise ProviderDenied('Invalid assistant call.') from error

    def personal_skill_draft(self, store, owner, conversation, message, bot, request):
        """Check one drafted SKILL.md and keep it as an inactive draft, or answer a plain refusal."""
        from .workspace_files import SkillTextRefused, checked_skill_text
        rooms = getattr(self.content, 'rooms', None)
        if rooms is not None and rooms.turn_for(conversation, message) is not None:
            return {'refused': 'A room turn cannot draft a personal skill.'}
        name, description, text = request['name'], request['description'], request['text']
        if type(name) is not str or type(description) is not str or type(text) is not str or len(description) > 1024:
            return {'refused': 'Use name, description, and text.'}
        description = ' '.join(description.split())
        if not text.lstrip().startswith('---'):
            # A text without front matter gets the name and description the call named.
            text = f'---\nname: {name}\ndescription: {json.dumps(description, ensure_ascii=False)}\n---\n\n{text}'
        try:
            checked_skill_text(name, text)
        except SkillTextRefused as exc:
            return {'refused': exc.message[:500]}
        return store.add_skill_draft(owner['subject'], conversation, message, bot, name, description, text)

    def egress_effect(self, action, request, owner, bot, run):
        from .connector_endpoint_registry import EGRESS_DESTINATION_LIMIT, EGRESS_REASON_LIMIT, egress_text
        client = self.egress_client
        if client is None:
            raise ProviderDenied('Egress requests unavailable.')
        if action == 'egress.propose':
            try:
                destination = egress_text(request['destination'], EGRESS_DESTINATION_LIMIT)
                reason = egress_text(request['reason'], EGRESS_REASON_LIMIT)
            except ProviderDenied:
                return {'refused': 'invalid-arguments'}
            try:
                return client.egress_propose(owner['tenant'], owner['subject'], bot=bot, run=run,
                                             destination=destination, reason=reason)
            except (ProviderDenied, OSError, ValueError, TimeoutError):
                # The registry is unreachable or answered badly: the model reads
                # a closed refusal and tells the user; nothing was stored.
                return {'refused': 'unavailable'}
        try:
            return client.egress_list(owner['tenant'], owner['subject'])
        except (ProviderDenied, OSError, ValueError, TimeoutError):
            return []

    def follow_shares(self, owner, conversation, path, name, data):
        """ADR 0280 (owner, 2026-11-09): a shared link follows its file. The new version goes to
        the member's shares of this conversation and path; the control plane checks
        each update. A failure leaves the shares on their earlier version and the tool's result as it is."""
        client = self.egress_client
        if client is None or not path or not hasattr(client, 'share_update'):
            return
        try:
            client.share_update(owner['tenant'], owner['subject'], conversation, path, name, data)
        except (ProviderDenied, OSError, ValueError, TimeoutError) as exc:
            logging.getLogger(__name__).warning('Shared link not updated: conversation=%s reason=%s',
                                                conversation[:8], type(exc).__name__)

    def app_effect(self, action, request, owner, bot, run):
        """ADR 0138: a bot's request to publish an app; only the member approves it."""
        from .app_contract import bot_request_checked, checked_owner_only
        client = self.egress_client
        if client is None:
            return {'refused': 'unavailable'} if action in ('app.propose', 'app.run') else []
        if action in ('app.propose', 'app.run'):
            try:
                name, port, command, cwd = bot_request_checked(request['name'], request['port'], request['command'],
                                                               request['cwd'])
                values = {'name': name, 'port': port, 'command': command, 'cwd': cwd}
                if action == 'app.run':
                    values['owner_only'] = checked_owner_only(request['owner_only'])
            except ProviderDenied:
                return {'refused': 'invalid-arguments'}
            try:
                send = client.app_propose if action == 'app.propose' else client.app_run
                return send(owner['tenant'], owner['subject'], bot=bot, run=run, **values)
            except (ProviderDenied, OSError, ValueError, TimeoutError):
                return {'refused': 'unavailable'}
        try:
            return client.app_list(owner['tenant'], owner['subject'])
        except (ProviderDenied, OSError, ValueError, TimeoutError):
            return []

    def view_offered_skill(self, owner, conversation, bot, run, request, attached, selected, catalog, catalog_view):
        """One file of a skill this turn is offered: the conversation's, the bot's, or the catalog's."""
        skills = self.content.skills
        if any(item['name'] == request['name'] for item in attached):
            return skills.view(owner, conversation, request['name'], request['file_path'], request['offset'])
        if any(item['name'] == request['name'] for item in selected):
            return skills.bot_view(owner, bot['bot'], request['name'], request['file_path'], request['offset'])
        from .tool_catalog import RunOwner
        item = next(item for item in catalog if item.name == request['name'])
        return catalog_view.view(RunOwner(owner['tenant'], owner['subject'], run), bot['bot'],
                                 conversation, self.skill_runtime_profile, item,
                                 request['file_path'], request['offset'])

    def current_skill_capabilities(self, owner):
        """Only an authenticated node reader supplies the compatibility dimensions."""
        reader = getattr(self.consumer, 'skill_capabilities', None)
        capabilities = reader(owner) if callable(reader) else ()
        if (type(capabilities) is not tuple or len(capabilities) > 128
                or any(type(value) is not str or not 1 <= len(value) <= 128 for value in capabilities)):
            raise ProviderDenied('Current node skill permissions unavailable.')
        return capabilities

    def current_skill_catalog(self, owner):
        """Project current node operations for both the owner UI and model reads."""
        from .skill_catalog_snapshot import SkillCatalogSnapshot
        catalog = self.skill_catalog(owner)
        if (not isinstance(catalog, SkillCatalogSnapshot)
                or (catalog.tenant, catalog.subject) != (owner['tenant'], owner['subject'])):
            raise ProviderDenied('Skill catalog unavailable.')
        fresh = getattr(getattr(self, 'content', None), 'fresh_selections', None)
        if fresh is not None:
            catalog = fresh.merged(catalog)  # An internal issue
        return catalog.with_capabilities(self.current_skill_capabilities(owner),
                                         runtime_tools=self.skill_runtime_tools)

    @staticmethod
    def _once(memo, name, read):
        """A value that one request reads once. ``memo`` is that request's own dictionary, and
        None reads each time. A context read made each skill read twice: once for the skill index and
        once for the preload hints. A read that raises keeps nothing."""
        if memo is None:
            return read()
        if name not in memo:
            memo[name] = read()
        return memo[name]

    def _turn_skills(self, memo, owner, conversation, bot, hub, message=None):
        """The skill rows of one read (``SkillStore.turn_offer``). Owner, 2026-11-13: with ``message``,
        the rows that the first read of that turn read are kept for its later rounds, as decision D keeps a
        value: until a skill write commits in this process, and for at most ``KEPT_SECONDS``. A skill change
        made in another process, such as a page, reaches the turn's next round within that limit, and the
        member's next turn at once. A tool call reads them without ``message``, so each call reads again."""
        skills = self.content.skills
        read = lambda: skills.turn_offer(owner, conversation, bot['bot'], hub=hub)
        if message is not None:
            fresh = read
            read = lambda: BotEffectsService._kept(self, '_kept_turn_skills', (
                owner['tenant'], owner['subject'], conversation, message, bot['bot'], hub), skills, fresh)
        return self._once(memo, 'skills', read)

    def offered_skills(self, owner, conversation, bot, run, memo=None, message=None, room=False):
        """The skills offered to this run, in precedence order: attachments, personal
        selections, bot selections, pinned catalog revisions, and the ambient guide.
        attached_skills.list and the turn's skill index both read this.
        Owner, 2026-11-16: a room turn gets only the agent's pinned platform skills and the
        company skills whose audience is the whole company, because every room member reads its answer."""
        skills = self.content.skills
        if skills is None:
            raise ProviderDenied('Attached skills unavailable.')
        once = self._once
        # ADR 0157 item 4: under the company profile of ADR 0157 hub skills, attached or
        # bot-selected, are neither listed nor read; catalog skills still are.
        from .skill_store import hub_skills_offered
        hub = once(memo, 'hub', lambda: hub_skills_offered(self.consumer, owner))
        offer = self._turn_skills(memo, owner, conversation, bot, hub, message)
        attached = offer['attached']
        attached_names = {item['name'] for item in attached}
        # ADR 0202: the bot owner's personal selections come after the attachments
        # and before the other selections. They are allowed under every profile.
        # The run owner keys the read, so a shared bot's recipient gets none.
        # ADR 0202 note 2026-10-21: a personal skill that a skill command attached to
        # this conversation comes first among them, only for the bot it was attached with.
        personal = []
        for item in [*offer['personal_attached'], *offer['bot_personal']]:
            if item['name'] not in attached_names and all(item['name'] != seen['name'] for seen in personal):
                personal.append(item)
        hidden = attached_names | {item['name'] for item in personal}
        selected = [item for item in offer['bot'] if item['name'] not in hidden]
        catalog, catalog_view = once(memo, 'catalog', lambda: self.catalog_skills_for(owner, bot['bot'], conversation, run))
        ambient = [item for item in catalog if catalog_view.revisions[
            (item.scope, item.catalog_id, item.revision)].ambient_guide] if catalog_view else []
        pinned = catalog_view.selected_keys(bot['bot']) if catalog_view else set()
        catalog = [item for item in catalog if (item.scope, item.catalog_id, item.revision) in pinned
                   and item.name not in hidden
                   and item.name not in {selected_item['name'] for selected_item in selected}]
        if room:
            catalog = [item for item in catalog if room_readable(catalog_view, item)]
            return [], [], [], catalog, catalog_view, []
        return attached, personal, selected, catalog, catalog_view, ambient

    def skill_index(self, owner, conversation, bot, run, memo=None, message=None, room=False):
        """The name and description of each skill this run may read, with
        how to read it, in offer precedence. The broker renders the rows as metadata;
        no skill text is read. A failing source leaves the index without its rows."""
        def row(name, description, source, read, **extra):
            return {'name': name, 'description': description[:SKILL_INDEX_DESCRIPTION], 'source': source,
                    'read': read, **extra}
        try:
            attached, personal, selected, catalog, catalog_view, ambient = self.offered_skills(
                owner, conversation, bot, run, memo, message, room)
        except ProviderDenied:
            attached = personal = selected = catalog = ambient = []
            catalog_view = None
        if room:
            # A room turn reads only its offered rows; unselected catalog skills stay out.
            return [row(item.name, item.description, item.scope, 'attached', **self._skill_keywords(catalog_view, item))
                    for item in catalog][:SKILL_INDEX_ROWS]
        rows = ([row(item['name'], item['description'], 'conversation', 'attached') for item in attached]
                + [row(item['name'], item['description'], 'personal', 'skill_view') for item in personal]
                + [row(item['name'], item['description'], 'bot', 'attached') for item in selected]
                + [row(item.name, item.description, item.scope, 'attached', **self._skill_keywords(catalog_view, item))
                   for item in catalog]
                + [row(item.name, item.description, 'guide', 'platform') for item in ambient[:1]
                   if len(ambient) == 1])
        if catalog_view is not None:
            from .tool_catalog import RunOwner
            offered = {item['name'] for item in rows}
            try:
                readable = catalog_view.readable_skills(RunOwner(owner['tenant'], owner['subject'], run),
                                                        bot['bot'], conversation, self.skill_runtime_profile)
            except ProviderDenied:
                readable = []
            # ADR 0270 amendment: an unselected readable skill's keywords take part in the match
            # only while the agent's version turns catalog skills on. Off by default.
            # Owner, 2026-11-13: an agent with no skill of its own (no personal, selected or pinned
            # skill) takes part too, so a new member's agent gets project-plan read for a project plan.
            # A skill that the host pins to every agent of a member (``companion_pins``) is not the agent's own.
            connection = {name for _, name, _ in self.companion_pins()}
            # Note: a revision in a read-only state of the part read_only_skills carries the part's row fields.
            from .skill_catalog_contract import read_only_skills
            marks = read_only_skills() if any(item.state != 'published' for item in readable) else None
            keyworded = bot.get('catalog_skills') is True or not (
                personal or selected or [item for item in catalog if item.name not in connection])
            # With the switch off the keywords still order the index as hints, so a fitting
            # skill shows its description; a hint never makes the host read the skill.
            rows += [row(item.name, item.description, 'catalog', 'catalog', revision=item.revision,
                         **(marks.row_fields(item.state) if marks is not None else {}),
                         **(self._skill_keywords(catalog_view, item) if keyworded
                            else {'hints': words} if (words := self._skill_keywords(catalog_view, item).get('keywords'))
                            else {}))
                     for item in readable if item.name not in offered]
        return rows[:SKILL_INDEX_ROWS]

    @staticmethod
    def _skill_keywords(catalog_view, item):
        """A selected catalog skill's keywords, for the broker to match against the message."""
        from .skill_frontmatter import keywords_of
        revision = catalog_view.revisions.get((item.scope, item.catalog_id, item.revision))
        text = dict(revision.files).get('SKILL.md') if revision is not None else None
        words = keywords_of(text) if isinstance(text, str) else []
        return {'keywords': words} if words else {}

    def catalog_skills_for(self, owner, bot, conversation, run):
        """Current eligible pinned revisions from a trusted local publication."""
        if self.skill_catalog is None or self.skill_runtime_profile is None:
            return [], None
        from .skill_catalog_snapshot import SkillCatalogSnapshot
        from .tool_catalog import RunOwner
        try:
            catalog = self.current_skill_catalog(owner)
            if not isinstance(catalog, SkillCatalogSnapshot):
                raise ProviderDenied('Skill catalog unavailable.')
            kind = self.content.bots.kind_of(owner, bot) if self.content.bots is not None else None
            if kind is not None:
                bound = catalog.with_selections(catalog.assistant_selections(bot, kind))
            else:
                selections = self.content.skills.bot_catalog_refs(owner, bot)
                bound = catalog.with_selections(selections + self._connection_skills(owner, bot, catalog, selections))
            effective = bound.effective_skills(RunOwner(owner['tenant'], owner['subject'], run),
                                               bot, conversation, self.skill_runtime_profile)
        except (ProviderDenied, OSError, ValueError, TypeError):
            return [], None
        return [item for item in effective if item.available], bound

    @staticmethod
    def companions():
        """The named part of the providers registry that pins connection skills, or None: its ``pins`` are the
        ``(provider, skill, beside)`` pins, a skill for a connected provider beside a skill that the agent selects,
        or, with ``beside`` None, for every agent of a member with that connection; its
        ``connected_providers(consumer, owner)`` reads the member's connected providers. The open edition has none,
        so it pins no skill and reads no connection."""
        from .extensions import provided
        return provided('connection_companions')

    @classmethod
    def companion_pins(cls):
        found = cls.companions()
        return () if found is None else tuple(found.pins)

    def _connection_skills(self, owner, bot, catalog, selections):
        """The newest published platform revision of each connection skill the owner's connections
        call for, and of each plugin companion beside a skill that the bot selects, unless the bot already
        selects a skill of that name; none when unknown. With no pins it reads no connection."""
        found = self.companions()
        pins = () if found is None else tuple(found.pins)
        if not pins:
            return []
        try:
            providers = found.connected_providers(self.consumer, owner)
        except ProviderDenied:
            return []
        from .skill_catalog_contract import BotSkillSelection
        chosen = {catalog.revisions[(item.scope, item.catalog_id, item.revision)].name
                  for item in selections if (item.scope, item.catalog_id, item.revision) in catalog.revisions}
        connected = set(providers)
        names = [name for provider, name, beside in sorted(pins, key=lambda pin: pin[0])
                 if beside is None and provider in connected]
        names += [name for provider, name, beside in pins
                  if beside is not None and provider in connected and beside in chosen]
        result = []
        for name in dict.fromkeys(names):
            newest = max((item for item in catalog.revisions.values()
                          if item.scope == 'platform' and item.name == name and item.state == 'published'),
                         key=lambda item: item.revision, default=None)
            if newest is not None and name not in chosen:
                result.append(BotSkillSelection(bot=bot, scope=newest.scope, catalog_id=newest.catalog_id,
                                                revision=newest.revision, digest=newest.digest))
        return result

    def agent_roster(self, owner, sender, *, fresh=False, whole=False):
        """ADR 0260 section 2: the agents that this member's ``sender`` can message: each of the
        member's own active agents, without assistants and shared agents. A sender outside that
        list has no roster, so an assistant or a shared agent cannot send. A failed read has no
        roster. ``fresh`` reads the agent store: the check of a send uses it, the prompt does not.
        ``whole`` keeps the agents past the roster limit, so the prompt can say how many it left out."""
        bots = self.content.bots
        if bots is None:
            return []
        try:
            # Decision D: the member's own agents, kept until a write of the agent store commits.
            read = lambda: {item['id']: {'id': item['id'], 'name': item['name']} for item in bots.list(owner)
                            if not item['shared'] and not item['suspended'] and 'kind' not in item}
            own = read() if fresh else BotEffectsService._kept(
                self, '_kept_rosters', (owner['tenant'], owner['subject']), bots, read)
        except (ProviderDenied, OSError, ValueError, TypeError, KeyError):
            return []
        if sender['bot'] not in own:
            return []
        from .agent_message_tools import ROSTER_LIMIT
        # A member can have more agents than a turn's roster holds, and a longer roster fails the turn.
        others = [{'id': item['id'], 'name': item['name']} for name, item in sorted(own.items()) if name != sender['bot']]
        return others if whole else others[:ROSTER_LIMIT]

    @staticmethod
    def _answer_context(answers, turn, bot):
        """The turn context fields that the ``answers`` of a connector kind add for ``turn`` of ``bot``
        (``context_fields``); none without answers, as in the open edition. Answers without that call refuse
        (``EditionRefused``)."""
        if answers is None:
            return {}
        compose = getattr(answers, 'context_fields', None)
        fields = compose(turn, bot) if callable(compose) else None
        if type(fields) is not dict:
            from .edition import EditionRefused
            raise EditionRefused('The connector answers part is malformed.')
        return fields

    def _roster_context(self, owner, bot, *, fresh=False):
        """ADR 0260: the turn's roster, and how many agents it leaves out past the limit."""
        from .agent_message_tools import ROSTER_LIMIT
        others = self.agent_roster(owner, bot, fresh=fresh, whole=True)
        if not others:
            return {}
        more = len(others) - ROSTER_LIMIT
        return {'agent_roster': others[:ROSTER_LIMIT], **({'agent_roster_more': more} if more > 0 else {})}

    def agent_message(self, grant, store, bot, request):
        """ADR 0260 sections 2, 5 and 8: one send. The sender, the owner and the company come from
        the grant. The host checks the target again here, and the delivery broker reserves the delivery
        before the store writes the message, so a reservation failure stores nothing."""
        from .agent_message_tools import refused
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        turn = next((item for item in store.history(owner['subject'], conversation, include_details=False)
                     if item['message'] == message), None)
        # The check of the target reads the agent store; it does not use the prompt's kept roster.
        names = {item['id']: item['name'] for item in self.agent_roster(owner, bot, fresh=True)}
        if turn is None or not may_message(turn) or request['target'] not in names:
            return refused('not-allowed')
        if self.delivery_broker is None:
            return refused('unavailable')
        delivery = str(uuid5(UUID(grant['run']), request['call']))
        digest = hashlib.sha256(canonical_bytes({'sender': bot['bot'], 'target': request['target'],
                                                 'text': request['text']})).hexdigest()
        try:
            self.delivery_broker.record(
                grant, 'agent.message', request['round'], int(UUID(delivery)) >> 65, digest,
                ledger=store, effect=lambda: store.agent_message_send(
                    owner['subject'], conversation, message, delivery, bot['bot'], bot['bot_version'],
                    request['target'], request['text'], workspace=owner['workspace'], run=grant['run'],
                    session_digest=grant['session_digest'], permission_revision=grant['permission_revision'],
                    sender_name=bot['name'], target_name=names[request['target']]))
        except AgentMessageLimit:
            return refused('limit')  # The refusal names the limit.
        except AgentMessageBusy:
            return refused('busy')
        except ProviderDenied as exc:
            if lapsed(exc):
                raise
            logging.getLogger(__name__).warning('Agent message not stored: run=%s reason=%s', grant['run'], exc)
            return refused('unavailable')
        return {'status': 'queued', 'delivery': delivery}

    def company_plugins_for(self, owner):
        """The company plugins this subject receives now (ADR 0096), without files;
        none without a registry or when it does not answer."""
        client = self.company_skill_client
        if client is None or not callable(getattr(client, 'company_plugins', None)):
            return []
        try:
            return client.company_plugins(owner['tenant'], owner['subject'])
        except (ProviderDenied, OSError, ValueError, TimeoutError):
            # The library grants nothing: unreachable, the turn runs without plugins.
            return []

    def company_plugin_files(self, owner, name, revision):
        """One offered revision with its files, cached by digest. The name and
        revision must be what this subject is offered now."""
        item = next((entry for entry in self.company_plugins_for(owner)
                     if entry['name'] == name and entry['revision'] == revision), None)
        if item is None:
            raise ProviderDenied('Company plugin not offered.')
        files = self.company_plugin_files_cache.get(item['digest'])
        if files is None:
            answer = self.company_skill_client.company_plugin(owner['tenant'], name, revision)
            if answer['digest'] != item['digest']:
                raise ProviderDenied('Company plugin changed.')
            files = answer['files']
            if len(self.company_plugin_files_cache) >= 32:
                self.company_plugin_files_cache.clear()
            self.company_plugin_files_cache[item['digest']] = files
        return {**item, 'files': dict(files)}

    @staticmethod
    def attachment_hints(hints, attachments):
        """ADR 0141 amendment 2026-10-09: the host fetches a message's files in its
        opening round, so the bot always has them; the context names the files."""
        if not attachments:
            return hints
        # Two files may share a name; one fetch of that name is enough to offer it.
        return {**hints, 'attachments': list(dict.fromkeys(item['name'] for item in attachments))}

    def preload_hints(self, owner, conversation, message, store, bot, prompt, run, origin=None, memo=None):
        from .attached_skill_tools import LIST_TOOL, VIEW_TOOL
        from .skill_store import hub_skills_offered
        from .tool_preload import SIDECAR, merge_hints, sidecar_hints
        skills = self.content.skills
        # Only a scheduled wake's user record carries preload hints (ConversationStore.submit refuses
        # them on any other origin), so another turn does not read its user record again for them.
        sources = [(store.preload_tools(owner['subject'], conversation, message) if origin == 'schedule' else [], 0)]
        if self.skill_catalog is not None:
            sources.insert(0, (['catalog_skills.search', 'catalog_skills.view'], 0))
        attached, offered, once = set(), False, self._once
        # ADR 0157 item 4: under the company profile of ADR 0157 no hub skill sidecar reaches the turn.
        hub = once(memo, 'hub', lambda: hub_skills_offered(self.consumer, owner))
        # One read transaction for the turn's skill rows, shared with the skill index of the same read.
        offer = self._turn_skills(memo, owner, conversation, bot, hub, message)
        if hub:
            attached = {item['name'] for item in offer['attached']}
            offered = bool(attached) or bool(offer['bot'])
            sources += [offer['preload'], offer['bot_preload']]
        catalog, publication = once(memo, 'catalog', lambda: self.catalog_skills_for(owner, bot['bot'], conversation, run))
        # A run with offered skills shows the model the tools that read
        # them first, ahead of the workspace's own skills_list.
        # ADR 0202: a selected personal skill is offered under every profile.
        offered = offered or bool(offer['bot_personal']) or bool(offer['personal_attached'])
        if offered or catalog:
            sources.insert(0, ([LIST_TOOL, VIEW_TOOL], 0))
        if publication is not None:
            for selected in catalog:
                if selected.name in attached:
                    continue
                record = publication.revisions[(selected.scope, selected.catalog_id, selected.revision)]
                if record.ambient_guide:
                    continue
                sources.append(sidecar_hints(record.files.get(SIDECAR)))
        names, issues = merge_hints(sources)
        return {**({'preload_tools': names} if names else {}),
                **({'preload_hint_issues': issues} if issues else {})}

    def session_zone(self, grant):
        """The person's IANA zone from their published content session (ADR 0071),
        or None when the session names none; never a reason to fail the turn."""
        try:
            if getattr(self.consumer, 'node_sessions', False):
                return zone_name(self.consumer.timezone(grant['session_digest']))
            return zone_name(self.consumer.session(grant['session_digest'])['payload'].get('timezone'))
        except (ProviderDenied, KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def clock_text(now, zone_id):
        """The host's clock for the model, in the person's zone when it is known.
        The host's zone stands in (one host, its operator's zone) when it is not."""
        from datetime import datetime, timezone as tz
        utc = datetime.fromtimestamp(now, tz.utc)
        local = utc.astimezone(zone(zone_id)) if zone_id is not None else datetime.fromtimestamp(now).astimezone()
        label = zone_id if zone_id is not None else local.strftime('%Z')
        # The local date leads. With the UTC date first, a room turn after 19:00 in
        # America/New_York dated its CRM records and its "yesterday" one day late.
        return ('\n\nCurrent date and time: ' + local.strftime('%A, %B %d, %Y %H:%M') + ' in ' + label
                + ' (' + utc.strftime('%Y-%m-%d %H:%M UTC') + '). '
                'The user\'s date today is ' + local.strftime('%Y-%m-%d') + '. '
                'The user\'s local time zone is ' + label + ' (' + local.strftime('UTC%z') + ').')

    def round_fields(self, grant, store, owner, conversation, message, bot, run, turn, read_only, notes_imported):
        """The fields of an agent context that do not come from the earlier turns: the agent on this turn
        and what the turn is offered. ``agent.context`` and ``agent.round`` give the same values."""
        from .skill_store import hub_install_offered
        from .connector_manifest import turn_answers
        answers = turn_answers()  # docs/editions.md: a connector kind gives them; none in the open edition.
        memo = {}  # The skill index and the preload hints of this read share their skill reads.
        return {
            # ADR 0052: the bot on this turn, for the broker's tool
            # table (a bot narrows, never widens); the reviewed prefix
            # above stays exactly instructions and messages.
            # ADR 0052 amendment 2026-10-08: 'memory' names the folder of the
            # bot's own note in the workspace, never an identity.
            # ADR 0133: a room turn offers no tools; its profile is empty.
            'bot': {'bot_version': bot['bot_version'], 'name': bot['name'],
                    'tools': [] if turn.get('origin') == 'room' else bot['tools'],
                    'memory': bot['bot'],
                    # ADR 0209 phase 2: an assistant bot's reserved kind and its
                    # conversation's marks, from the host's own records.
                    **({'kind': bot['kind'],
                        'assistant': self.content.bots.assistant_marks(owner, conversation)}
                       if bot.get('kind') else {}),
                    # A room profile names the connector services the turn may read.
                    **({'families': self.room_profile(conversation, message)}
                       if turn.get('origin') == 'room' else {}),
                    # The room whose turn shares the agent's own note.
                    **({'room_notes': room_name} if turn.get('origin') == 'room'
                       and notes_imported
                       and (room_name := self.room_notes(conversation, message)) else {}),
                    # ADR 0260: the broker narrows this turn to its reads.
                    **({'read_only': True} if read_only else {}),
                    # A reply turn reports what another agent read for it.
                    **({'agent_reply': True} if turn.get('origin') == 'agent-reply' else {})},
            # ADR 0096: the company plugins this subject receives now, without files.
            # ADR 0260: a plugin's tools are not known to read, so a read-only turn has none.
            **({'plugins': plugins}
               if not read_only and (plugins := self.company_plugins_for(owner)) else {}),
            # Guest public hub search and install, only where the company allows them.
            **({'guest_hub_skills': True}
               if turn.get('origin') != 'room' and not read_only
               and hub_install_offered(self.consumer, owner) else {}),
            # ADR 0260: the agents this turn can message, in the runtime block.
            **(self._roster_context(owner, bot) if may_message(turn) else {}),
            # ADR 0243 section 5: the member's notes are on the host.
            **({'host_notes': True} if notes_imported else {}),
            # ADR 0306: structured problem reporting is offered only on scheduled turns.
            **({'scheduled_turn': True} if turn.get('origin') == 'schedule' else {}),
            # The turn context fields of the answers of a connector kind; none in the open edition.
            **self._answer_context(answers, turn, bot),
            # Every skill this turn may read, as metadata for the broker.
            # A room turn's index holds only the room-readable catalog skills.
            **({'skill_index': index} if (
                index := self.skill_index(owner, conversation, bot, run, memo, message,
                                          room=turn.get('origin') == 'room')) else {}),
            **self.attachment_hints(
                self.preload_hints(owner, conversation, message, store, bot, turn['text'], run,
                                   turn.get('origin'), memo),
                [] if turn.get('origin') == 'room' else turn.get('attachments') or []),
        }

    def turn_clock(self, subject, conversation, message, *, now=None):
        """The host time first read for this turn, kept for its later rounds."""
        return self._turn_value('_turn_clocks', (subject, conversation, message),
                                lambda: time.time() if now is None else now)

    def _kept(self, name, key, store, read):
        """Decision D of the turn-statement review (owner, 2026-11-12): a value read from ``store``,
        kept until a write of that store commits in this process, and for at most ``KEPT_SECONDS``.
        A store with no write mark keeps nothing. The mark is taken before the read, so a write that
        commits during the read makes the next call read again. The time limit bounds a change that
        does not come through the store in this process. This is an application guard."""
        mark = getattr(store, 'write_mark', None)
        if mark is None:
            return read()
        now = time.monotonic()
        with _TURN_VALUES_LOCK:
            values = self.__dict__.setdefault(name, {})
            kept = values.get(key)
            if kept is not None and kept[0] == mark and now - kept[1] < KEPT_SECONDS:
                return kept[2]
        value = read()
        with _TURN_VALUES_LOCK:
            if len(values) >= KEPT_LIMIT:
                values.clear()
            values[key] = (mark, now, value)
        return value

    def _turn_value(self, name, key, read):
        """The first value read for one turn, kept for its later rounds; the oldest turn is forgotten first.
        The read runs outside the lock, and the first value stored wins."""
        with _TURN_VALUES_LOCK:
            values = self.__dict__.setdefault(name, {})
            if key in values:
                return values[key]
        value = read()
        with _TURN_VALUES_LOCK:
            if key not in values:
                while len(values) >= TURN_CLOCK_LIMIT:
                    values.pop(next(iter(values)))
                values[key] = value
            return values[key]

    def kind_note(self, owner, subject, conversation, message):
        """The host sentence of a tool kind for this turn (:meth:`_kind_note_text`), read once per turn so every
        round's prefix is identical."""
        return self._turn_value('_turn_kind_notes', (subject, conversation, message),
                                lambda: self._kind_note_text(owner))

    def accounts_note(self, owner, conversation, message, *, bot=None, text=None, write=False, store=None):
        """The host sentence of the ``answers`` of a connector kind, read once per turn so every round's
        prefix is identical; empty without one."""
        return self._turn_value('_turn_accounts_notes', (owner['subject'], conversation, message),
                                lambda: self._accounts_note_text(owner, bot=bot, text=text, write=write, store=store))

    def _accounts_note_text(self, owner, *, bot=None, text=None, write=False, store=None):
        # docs/editions.md: the accounts note comes from a connector kind; the open edition has none.
        from .connector_manifest import turn_answers
        answers = turn_answers()
        return '' if answers is None else answers.accounts_note(self.consumer, owner, bot=bot, text=text,
                                                                write=write, store=store)

    def rooms_note(self, owner, conversation, message, origin=None):
        """ADR 0133, 2026-10-11: the names of the rooms the member is in, read
        once per turn so every round's prefix is identical; empty without rooms.
        Only a scheduled wake can be a routine's run, so only it reads its schedule chain."""
        return self._turn_value('_turn_rooms_notes', (owner['subject'], conversation, message),
                                lambda: self._rooms_note_text(owner, message if origin == 'schedule' else None))

    def _rooms_note_text(self, owner, message=None):
        rooms = getattr(self.content, 'rooms', None)
        if rooms is None or (self.capabilities is not None and not self.capabilities['shared_publication']):
            return ''
        relay = self._relay_run_note(rooms, message)
        if relay:
            # A run of a routine that posts to a room: the host posts its answer,
            # so the run tried to post it itself through another chat service and failed
            # (iteration 776, 2026-10-11).
            return relay
        try:
            # Decision D: the member's room names, kept until a write of the room store commits.
            names = BotEffectsService._kept(self, '_kept_rooms', (owner['tenant'], owner['subject']), rooms,
                                            lambda: tuple(rooms.relay_rooms(owner['tenant'], owner['subject'])))
        except ProviderDenied:
            return ''
        if not names:
            return ''
        listed = ', '.join(json.dumps(name, ensure_ascii=False) for name in names[:32])
        from .model_wording import wording
        return ('\n\nThe user is in these rooms on this platform: ' + listed + '. A room is a shared conversation '
                f'here with other members of their company, not {wording("chat_space")}. When the user wants a '
                'routine\'s results posted in one, name the room in the schedule proposal; the user approves the room '
                'and its members once before anything is posted, and each run\'s answer is then posted there as '
                'theirs. After setting one up, answer in one or two plain sentences: what will run, how often, '
                'which room it posts to, and that it starts once they approve it on the card below. Never show '
                'identifiers, tool names, tool arguments or how the tools work.')

    def _relay_run_note(self, rooms, message):
        schedules = getattr(self.content, 'schedules', None)
        if schedules is None or message is None:
            return ''
        try:
            chain = schedules.chain(message)
        except ProviderDenied:
            return ''
        if chain is None:
            return ''
        name = rooms.relay_room_name(chain['schedule']['id'])
        if name is None:
            return ''
        from .model_wording import wording
        return ('\n\nThis turn is a run of a routine whose answer the platform posts to the room '
                + json.dumps(name, ensure_ascii=False) + ' as the user\'s message when the turn finishes. '
                'Do the work the routine asks for and answer with the result only. Do not post it yourself, do not '
                f'look for the room in {wording("chat_services")}, and do not set up, change or cancel '
                'routines in this run.')

    def _kind_note_text(self, owner):
        """The host sentence of a tool kind for a turn of ``owner`` (its ``turn_note(service, owner)``), or empty.
        docs/editions.md: the open edition has none; a tree with extensions refuses a missing or malformed part
        (``EditionRefused``)."""
        from .edition import EditionRefused, open_only
        from .extensions import part
        note = part('tools', 'turn_note')
        if note is None:
            open_only('A tool kind of this edition gives no turn note.')
            return ''
        if not callable(note):
            raise EditionRefused('The turn note of the tool kind is malformed.')
        text = note(self, owner)
        if type(text) is not str:
            raise EditionRefused('The turn note of the tool kind is malformed.')
        return text

    def assemble_instructions(self, bot):
        """ADR 0052: the Hermes guidance for the model and the tools, the bot's
        own instructions, then the platform section — the host assembles and
        pins it. The bot's text is owner-authored content between two host
        parts and claims no platform authority by its position."""
        parts = self.config.get('prompt_parts')
        if not bot['instructions']:
            return self.config['instructions']
        if isinstance(parts, list) and len(parts) == 2:
            return parts[0] + '\n\n' + bot['instructions'] + '\n\n' + parts[1]
        return self.config['instructions'] + '\n\n' + bot['instructions']

    def room_profile(self, conversation, message):
        rooms = getattr(self.content, 'rooms', None)
        turn = rooms.turn_for(conversation, message) if rooms is not None else None
        return list(turn['profile']) if turn else []

    def room_notes(self, conversation, message):
        rooms = getattr(self.content, 'rooms', None)
        return rooms.shared_notes(conversation, message) if rooms is not None else None

    def room_note_allowed(self, store, owner, conversation, message, target):
        """A room turn reaches only the agent's own note, and only where its owner shares that note
        with the room (ADR 0254). The model broker narrows a room turn the same way; this is the
        content service's own application guard. The stored origin of the turn decides room or member, and
        a room turn with no room record is refused: a missing record fails closed."""
        key = (owner['subject'], conversation, message)
        with _TURN_VALUES_LOCK:
            origin = self.__dict__.get('_turn_origins', {}).get(key, _ORIGIN_UNKNOWN)
        if origin is _ORIGIN_UNKNOWN:
            # No origin kept for this turn, for example after a restart: read the turn's own request.
            turn = store.history_turn(owner['subject'], conversation, message, include_details=False,
                                      required=False, prior=False)
            if turn is None:
                return False
            origin = turn.get('origin')
        if origin != 'room':
            return True
        rooms = getattr(self.content, 'rooms', None)
        room = rooms.turn_for(conversation, message) if rooms is not None else None
        return room is not None and target == 'memory' and MEMORY_SOURCE in room['profile']

    def shared_notes(self, store, owner, bot, conversation, message):
        """Owner, 2026-11-12: a room turn's text of the agent's own note, where its owner
        shares the note with the room both ways; read under the turn's grant, as the memory tool reads it."""
        if not store.notes_imported(owner['subject']) or (room := self.room_notes(conversation, message)) is None:
            return ''
        note = (store.note_read(owner['subject'], 'bot', bot['bot']) or '').strip()
        return ('\n\nYour own notes, which your owner shares with this room both ways (any member can ask about '
                f'them): {note or "(empty)"}\nWhen something here is worth remembering in your other chats, such '
                'as a decision, a finding or a follow-up, save it with the memory tool, target memory. It is saved '
                f'as from the room "{room}".')

    @staticmethod
    def room_sources_read(store, owner, conversation, message, profile=()):
        """The connector services a room turn called, from the host-observed
        record of the turn; None when the record cannot be read. A
        remote MCP call (`mcp__<label>__<tool>`) is its profile's `mcp:<label>`."""
        try:
            records = store.agent_records(owner['subject'], conversation, message)
        except ProviderDenied:
            return None
        from .connector_manifest import source_tool
        tool = source_tool()  # docs/editions.md: the open edition has no such tool.
        NAME, SOURCE_FAMILIES = (tool.NAME, tool.SOURCE_FAMILIES) if tool is not None else (None, {})
        from guest.hermes.protocol import proxy_mcp_tool_name
        from .room_store import mcp_labels
        servers = {proxy_mcp_tool_name(label, '')[:-2]: f'mcp:{label}' for label in mcp_labels(profile)}
        read = set()
        for item in records:
            entry = item.get('record') if isinstance(item, dict) else None
            if isinstance(entry, dict) and entry.get('type') == 'tool_call':
                name = entry.get('name')
                if type(name) is str and name.startswith('connector.'):
                    read.add(name.rsplit('.', 1)[1])
                elif type(name) is str and name.startswith('mcp__'):
                    # A call that matches no source of the profile cannot be told, so it waits for review.
                    server = next((source for prefix, source in servers.items() if name.startswith(prefix + '__')), None)
                    if server is None:
                        return None
                    read.add(server)
                elif NAME is not None and name == NAME:
                    # ADR 0266: one tool reads several sources. Its action names the source, and
                    # a call that names none means that the reads cannot be told.
                    arguments = entry.get('arguments')
                    action = arguments.get('action') if isinstance(arguments, dict) else None
                    if not isinstance(action, str) or action not in SOURCE_FAMILIES:
                        return None
                    read.add(SOURCE_FAMILIES[action])
        return sorted(read)

    def room_routine_effect(self, rooms, turn, action, request, grant):
        from .schedule_store import ScheduleRefused
        if action == 'schedule.list':
            return rooms.routines(turn['room'], now=self.content.wall())
        if action == 'schedule.cancel':
            return {'refused': "A room routine is canceled by its creator or the agent's owner from the room's routines list."}
        if isinstance(request['spec'], dict) and 'room' in request['spec']:
            # The model names the room it is in; that adds nothing, and any other room is refused.
            try:
                named = rooms.resolve_room(turn['tenant'], turn['asker'], request['spec']['room'])
            except ScheduleRefused:
                named = None
            if named is None or named['id'] != turn['room']:
                return {'refused': 'A routine set up in a room posts only to this room; omit room.'}
        # A room routine has no name; a suggested one is not kept.
        spec = ({key: value for key, value in request['spec'].items() if key not in ('name', 'room')}
                if isinstance(request['spec'], dict) else request['spec'])
        try:
            result = rooms.propose_routine(turn['id'], spec, now=self.content.wall(),
                                           timezone=self.session_zone(grant))
        except ScheduleRefused as exc:
            return {'refused': str(exc)}
        self.content.room_changed(turn['tenant'], turn['room'])
        return result

    def zoned_spec(self, request, grant):
        """ADR 0230 slice 8: a `cronjob_manage` day and time rule names no zone;
        it takes the person's zone from their published session (ADR 0071). A
        rule with no zone and no session zone stays as it is, and the schedule
        bounds refuse it with a reason the model can act on."""
        spec = request.get('spec')
        calendar = spec.get('calendar') if isinstance(spec, dict) else None
        if not isinstance(calendar, dict) or 'timezone' in calendar:
            return request
        zone_id = self.session_zone(grant)
        if zone_id is None:
            return request
        return {**request, 'spec': {**spec, 'calendar': {**calendar, 'timezone': zone_id}}}

    def propose_schedule(self, schedules, rooms, owner, conversation, grant, bot, spec):
        """A private routine; with ``room``, one whose finished answers post to
        that room of the owner's after the owner approves the room and its
        members once (ADR 0133, 2026-10-11). The room is resolved before the
        routine is recorded, so a room the owner is not in records nothing."""
        from .schedule_store import ScheduleRefused
        target = None
        if isinstance(spec, dict) and 'room' in spec:
            spec = dict(spec)
            name = spec.pop('room')
            if rooms is None or (self.capabilities is not None and not self.capabilities['shared_publication']):
                raise ScheduleRefused('Posting to a room is not available here.')
            if type(name) is not str or not name.strip():
                raise ScheduleRefused('Name one of the user\'s rooms for room, or omit it.')
            target = rooms.resolve_room(owner['tenant'], owner['subject'], name)
        result = schedules.propose(owner, conversation, session_digest=grant['session_digest'],
                                   permission_revision=grant['permission_revision'],
                                   run=grant['run'], spec=spec, now=self.content.wall(),
                                   bot=bot['bot'], timezone=self.session_zone(grant))
        if target is None:
            # A private routine needs no approval. Without this, a model said
            # "it starts once you approve the card below" and no card came
            # (GUI sweep, 2026-10-11).
            result['note'] = ('This routine is set up and active now; it needs no approval and there is no card '
                              'to approve. Answer in one or two plain sentences: what will run and when it '
                              'first runs. The user can see and cancel it under Routines. Do not show this id '
                              'or any tool detail.')
            return result
        try:
            result['room'] = rooms.propose_relay(owner['tenant'], owner['subject'], result['id'], conversation,
                                                 target['id'], bot.get('name') or 'an agent', now=self.content.wall(),
                                                 routine_name=result.get('name'))
        except (ScheduleRefused, ProviderDenied):
            schedules.cancel(owner, conversation, result['id'], reason='room-refused')
            raise
        result['note'] = ('Nothing runs or posts until the user approves this room and its members on the routine '
                          'card below your answer. Answer in one or two plain sentences: what will run, how often, '
                          'which room it posts to, and that it starts once they approve. Do not show this id or '
                          'any tool detail. Each run\'s answer is then posted there by the platform; the run '
                          'itself posts nothing.')
        return result

    def publish_relay_answer(self, store, owner, conversation, message):
        """ADR 0133, 2026-10-11: a finished run of a private routine that posts
        to a room: its completed answer is the owner's post there, shared from
        the bot, while the owner's approval of the room's members stands. A
        failed, stopped or unverified run posts nothing. An answer written in
        the run's final round starts with a line that says it may be incomplete
        (owner decision 2026-10-25)."""
        rooms, schedules = getattr(self.content, 'rooms', None), self.content.schedules
        if rooms is None or schedules is None:
            return
        try:
            chain = schedules.chain(message)
        except ProviderDenied:
            return
        if chain is None or rooms.relay_state(chain['schedule']['id']) != 'active':
            return
        try:
            record = stored_turn(store, owner, conversation, message)
            text = published_answer(record) if record else ''
            if not text or record['outcome'] != 'completed':
                return
            if record.get('final_round') is True:
                text = f'{RELAY_PARTIAL_MARK}\n\n{text}'
            if len(text.encode('utf-8')) > POST_LIMIT:
                text = text.encode('utf-8')[:POST_LIMIT - 4].decode('utf-8', 'ignore') + ' …'
            result = rooms.relay_post(chain['schedule']['id'], message, text, now=self.content.wall())
        except ProviderDenied as exc:
            logging.getLogger(__name__).warning('Routine answer not posted to its room: schedule=%s reason=%s',
                                                chain['schedule']['id'], exc)
            return
        if result.get('room'):
            self.content.room_changed(result['tenant'], result['room'])
        if result.get('paused'):
            self.content.changed(owner, conversation)

    def room_file_effect(self, rooms, turn, action, request):
        """ADR 0133, 2026-10-10: the room folder for the run's own room turn;
        a run that is not a room turn has no folder."""
        if rooms is None or turn is None:
            raise ProviderDenied('Room folder unavailable.')
        if action == 'room.files.list':
            return rooms.turn_files(turn['id'])
        if action == 'room.files.read':
            return rooms.turn_file_read(turn['id'], request['name'], request['offset'])
        # ADR 0292: the room skill runner stages a file with the folder version it started from.
        return rooms.turn_file_write(turn['id'], request['name'], request['content'], request['append'],
                                     now=self.content.wall(),
                                     base=request['base'] if action == 'room.files.stage' else None)

    def room_skill_owner(self, turn, owner, conversation, bot, run, message, name):
        """(skill, prefix) when ``name`` starts with the room_files prefix of a skill that this
        room turn's profile names, else None. Such files change only through the skill's pinned helper
        (room.skill.run stages them with room.files.stage), so the records stay consistent. An application
        guard for record consistency, not a security boundary: the helper's own output is equally the model's."""
        from .room_store import skill_names
        from .skill_frontmatter import room_helpers_of
        names = skill_names(turn['profile']) if turn is not None else set()
        if not names or type(name) is not str:
            return None
        _, _, _, catalog, view, _ = self.offered_skills(owner, conversation, bot, run, message=message, room=True)
        for item in catalog:
            if item.name in names:
                pins = room_helpers_of(dict(view.revisions[(item.scope, item.catalog_id, item.revision)].files)
                                       .get('SKILL.md') or '')
                if pins is not None and name.startswith(pins[1]):
                    return item.name, pins[1]
        return None

    def room_skill_helper(self, turn, owner, conversation, bot, run, message, request):
        """ADR 0292: the exact helper of a room-readable skill that the agent selected and that this
        room turn's profile names, with the folder file prefix it may change. The helper's SHA-256 must be the
        one that the skill's SKILL.md pins. Application guards in the content service; the helper runs in the
        turn's own room computer, never on the host."""
        from .room_store import skill_names
        from .skill_frontmatter import room_helpers_of
        if turn is None:
            raise ProviderDenied('Room folder unavailable.')
        skill, helper = request['skill'], request['helper']
        if type(skill) is not str or type(helper) is not str or len(skill) > 64 or len(helper) > 64:
            raise ProviderDenied('Invalid room skill helper.')
        if skill not in skill_names(turn['profile']):
            return {'refused': f'This room does not let this agent run {skill}. The agent\'s owner turns it on '
                               'under Sources for this room.'}
        _, _, _, catalog, view, _ = self.offered_skills(owner, conversation, bot, run, message=message, room=True)
        item = next((entry for entry in catalog if entry.name == skill), None)
        if item is None:
            return {'refused': f'This agent has not selected {skill}, or a room cannot read it.'}
        files = dict(view.revisions[(item.scope, item.catalog_id, item.revision)].files)
        pins = room_helpers_of(files.get('SKILL.md') or '')
        if pins is None or helper not in pins[0]:
            return {'refused': f'{skill} has no room helper named {helper}.'}
        code = files.get(helper)
        if type(code) is not str or hashlib.sha256(code.encode('utf-8')).hexdigest() != pins[0][helper]:
            return {'refused': f'{helper} does not match the SHA-256 that {skill} pins.'}
        return {'skill': skill, 'revision': item.revision, 'helper': helper, 'sha256': pins[0][helper],
                'prefix': pins[1], 'code': code}

    def publish_room_answer(self, store, owner, conversation, message):
        """ADR 0133: a finished room turn's answer is a publication to the room's
        current members, at once when the profile was empty (the answer drew
        only on the room) and after the owner's review otherwise; a turn that
        ended without one tells the room only that the bot did not answer."""
        rooms = getattr(self.content, 'rooms', None)
        if rooms is None:
            return
        turn = rooms.turn_for(conversation, message)
        if turn is None or turn['state'] != 'running':
            return
        review = False
        try:
            record = stored_turn(store, owner, conversation, message)
            text = published_answer(record) if record else ''
            if text and record['outcome'] in ('completed', 'unverified') and turn.get('routine'):
                # ADR 0133, 2026-10-10: a routine run posts when its owner
                # approved exactly this audience and profile, else waits.
                read = (self.room_sources_read(store, owner, conversation, message, turn['profile'])
                        if turn['profile'] else [])
                review = bool(rooms.answer_routine(turn['id'], text, read).get('review'))
            elif text and record['outcome'] in ('completed', 'unverified'):
                read = (self.room_sources_read(store, owner, conversation, message, turn['profile'])
                        if turn['profile'] else [])
                if read is None or read:
                    # An answer that drew on the owner's sources waits for the
                    # owner's review of its text and audience (ADR 0133); one
                    # whose reads cannot be told is treated the same way.
                    rooms.await_consent(turn['id'], text, read=read or [])
                    review = True
                else:
                    # Nothing but the room went into it: it posts at once.
                    rooms.answered(turn['id'], text)
            else:
                # The room learns a catalog code such as a model outage, never more.
                rooms.failed(turn['id'], (record.get('failure') or record['outcome']) if record else 'missing')
        except ProviderDenied as exc:
            logging.getLogger(__name__).warning('Room answer not published: turn=%s reason=%s', turn['id'], exc)
            return
        # ADR 0225: an answer that waits for review wakes its owner's review queue.
        self.content.room_changed(turn['tenant'], turn['room'], owner=turn['owner'] if review else None)

    _shown_uploads = None
    _shown_uploads_lock = threading.Lock()

    def shown_uploads(self):
        from .shown_files import ShownUploads
        if self._shown_uploads is None:
            # One instance only: an upload begun on a second one would be lost.
            with self._shown_uploads_lock:
                if self._shown_uploads is None:
                    self._shown_uploads = ShownUploads(time.monotonic)
        return self._shown_uploads

    def effect(self, request):
        fields = {'context': {'action', 'run'}, 'append': {'action', 'run', 'sequence', 'text'},
                  'finish': {'action', 'run', 'outcome'},
                  'agent.context': {'action', 'schema', 'run'},
                  'agent.round': {'action', 'schema', 'run'},
                  'agent.sources': {'action', 'schema', 'run'},
                  'agent.message': {'action', 'schema', 'run', 'round', 'call', 'target', 'text'},
                  'agent.note.read': {'action', 'schema', 'run', 'target'},
                  'agent.note.write': {'action', 'schema', 'run', 'target', 'text'},
                  'agent.note.import': {'action', 'schema', 'run', 'notes'},
                  'agent.summary': {'action', 'schema', 'run', 'through', 'text'},
                  'agent.append': {
                      'action', 'schema', 'run', 'round', 'sequence', 'origin', 'record'},
                  'agent.answer': {
                      'action', 'schema', 'run', 'round', 'sequence', 'answer_sequence', 'text'},
                  'alignment': {'action', 'run', 'round', 'result'},
                  'source': {'action', 'run', 'sequence', 'source'},
                  'citations': {'action', 'run', 'citations'},
                  'plugins': {'action', 'run', 'plugins'},
                  'plugin_loads': {'action', 'run', 'loads'},
                  'schedule.propose': {'action', 'run', 'spec'},
                  'schedule.list': {'action', 'run'},
                  'schedule.cancel': {'action', 'run', 'schedule'},
                  'room.files.list': {'action', 'run'},
                  'room.files.read': {'action', 'run', 'name', 'offset'},
                  'room.files.write': {'action', 'run', 'name', 'content', 'append'},
                  'room.skill.helper': {'action', 'run', 'skill', 'helper'},
                  'room.files.stage': {'action', 'run', 'name', 'content', 'append', 'base'},
                  'desktop.alert': {'action', 'run'},
                  'routine.problem': {'action', 'run'},
                  'egress.propose': {'action', 'run', 'destination', 'reason'},
                  'egress.list': {'action', 'run'},
                  'app.propose': {'action', 'run', 'name', 'port', 'command', 'cwd'},
                  'app.run': {'action', 'run', 'name', 'port', 'command', 'cwd', 'owner_only'},
                  'app.list': {'action', 'run'},
                  'bot.propose_instructions': {'action', 'run', 'mode', 'text', 'reason'},
                  'personal_skill.draft': {'action', 'run', 'name', 'description', 'text'},
                  'conversation.search': {'action', 'run', 'query', 'limit'},
                  'skill.list': {'action', 'run'},
                  'skill.catalog.search': {'action', 'run', 'query', 'offset'},
                  'skill.catalog.view': {'action', 'run', 'scope', 'catalog_id', 'revision', 'digest', 'file_path', 'offset'},
                  'skill.catalog.read': {'action', 'run', 'name', 'file_path', 'offset'},
                  'skill.view': {'action', 'run', 'name', 'file_path', 'offset'},
                  'attachment.list': {'action', 'run'},
                  'attachment.key': {'action', 'run', 'attachment'},
                  'file.begin': {'action', 'run', 'name', 'title', 'size', 'sha256'},
                  'file.chunk': {'action', 'run', 'offset', 'data'},
                  'file.finish': {'action', 'run'},
                  'agent.plugin': {'action', 'schema', 'run', 'name', 'revision'},
                  # ADR 0209 phase 2: an assistant bot's answered calls and outside-content marks.
                  'assistant.call': {'action', 'run', 'call', 'name', 'arguments', 'outside', 'held', 'key'},
                  'assistant.poll': {'action', 'run', 'call'},
                  'assistant.mark': {'action', 'run', 'kinds'},
                  # docs/editions.md decision 2g: the open broker's usage of one model call of this turn.
                  'turn.usage': {'action', 'run', 'record'}}
        # The run effects of a tool kind add their own closed requests; the open edition has none.
        extra = run_effects()
        if set(extra) & set(fields):
            from .edition import EditionRefused
            raise EditionRefused('The run effects of the tool kind are malformed.')
        fields.update((name, set(value[0])) for name, value in extra.items())
        action = request['action']
        # ADR 0097: a completed finish may say the turn ended by asking a question.
        clarification = False
        if action == 'finish' and 'clarification' in request:
            if request['clarification'] is not True:
                raise ProviderDenied('Invalid agent content operation.')
            clarification = True
            request = {k: v for k, v in request.items() if k != 'clarification'}
        # ADR 0024 amendment of 2026-11-13: a round read may name the records the worker holds.
        round_start = 0
        if action == 'agent.round' and 'start' in request:
            if type(request['start']) is not int or not 0 <= request['start'] <= AGENT_RECORD_LIMIT:
                raise ProviderDenied('Invalid agent content operation.')
            round_start = request['start']
            request = {k: v for k, v in request.items() if k != 'start'}
        # ADR 0131: a completed finish may say the final round produced it.
        stopped = None
        if action == 'finish' and 'stopped' in request:
            if request['stopped'] not in ('time', 'rounds', 'repeats', 'corrections'):
                raise ProviderDenied('Invalid agent content operation.')
            stopped = request['stopped']
            request = {k: v for k, v in request.items() if k != 'stopped'}
        # ADR 0068 amendment 2026-10-14: a completed finish may say how many
        # leading chunks the bot wrote before the host's correction round.
        set_aside = None
        if action == 'finish' and 'set_aside' in request:
            if type(request['set_aside']) is not int or not 1 <= request['set_aside'] <= 4096:
                raise ProviderDenied('Invalid agent content operation.')
            set_aside = request['set_aside']
            request = {k: v for k, v in request.items() if k != 'set_aside'}
        # The set-aside pieces were written before a broken reply stream, and the answer restarted.
        restarted = False
        if action == 'finish' and 'restarted' in request:
            if request['restarted'] is not True or set_aside is None:
                raise ProviderDenied('Invalid agent content operation.')
            restarted = True
            request = {k: v for k, v in request.items() if k != 'restarted'}
        # A completed finish may say how many leading chunks are working
        # text from rounds before the answer's last round.
        working = None
        if action == 'finish' and 'working' in request:
            if (type(request['working']) is not int or not 1 <= request['working'] <= 4096
                    or request.get('outcome') != 'completed'):
                raise ProviderDenied('Invalid agent content operation.')
            working = request['working']
            request = {k: v for k, v in request.items() if k != 'working'}
        # ADR 0276 amendment of 2026-11-13: a completed or round-limit finish may name the records
        # and answer pieces that the content service acknowledged to the model worker.
        acknowledged = None
        if action == 'finish' and 'acknowledged' in request:
            value = request['acknowledged']
            if (request.get('outcome') not in ('completed', 'round_limit') or type(value) is not dict
                    or set(value) != {'records', 'pieces'}
                    or any(type(value[name]) is not int or not 0 <= value[name] <= AGENT_RECORD_LIMIT
                           for name in value)):
                raise ProviderDenied('Invalid agent content operation.')
            acknowledged = dict(value)
            request = {k: v for k, v in request.items() if k != 'acknowledged'}
        # A failed finish may name its diagnostics catalog code.
        failure = None
        if action == 'finish' and 'failure' in request:
            from .denials import CATALOG
            if request['failure'] not in CATALOG or request.get('outcome') != 'failed':
                raise ProviderDenied('Invalid agent content operation.')
            failure = request['failure']
            request = {k: v for k, v in request.items() if k != 'failure'}
        # A completed finish may say how full the turn's history was, in percent of its compaction threshold.
        context_fill = None
        if action == 'finish' and 'context' in request:
            if (type(request['context']) is not int or not 0 <= request['context'] <= CONTEXT_PERCENT_LIMIT
                    or request.get('outcome') != 'completed'):
                raise ProviderDenied('Invalid agent content operation.')
            context_fill = request['context']
            request = {k: v for k, v in request.items() if k != 'context'}
        # And the tokens behind that percent.
        context_tokens = None
        if action == 'finish' and 'context_tokens' in request:
            if context_fill is None:
                raise ProviderDenied('Invalid agent content operation.')
            from .conversations import context_tokens_checked
            context_tokens = context_tokens_checked(request['context_tokens'])
            request = {k: v for k, v in request.items() if k != 'context_tokens'}
        correction = {}
        if action == 'finish' and 'corrected' in request:
            if request.get('outcome') != 'round_limit' or type(request['corrected']) is not bool:
                raise ProviderDenied('Invalid agent content operation.')
            correction['corrected'] = request['corrected']
            request = {k: v for k, v in request.items() if k != 'corrected'}
        alert_text = None
        alert_markdown = None
        alert_severity = 'info'
        if action == 'desktop.alert':
            from .desktop_alert_tools import (alert_text as checked_alert_text,
                alert_markdown as checked_alert_markdown, alert_severity as checked_alert_severity)
            if 'text' in request:
                alert_text = checked_alert_text(request['text'])
            if 'markdown' in request:
                alert_markdown = checked_alert_markdown(request['markdown'])
            if 'severity' in request:
                alert_severity = checked_alert_severity(request['severity'])
            request = {k: v for k, v in request.items() if k not in ('text', 'markdown', 'severity')}
        problem_cat = problem_cid = None
        if action == 'routine.problem':
            from .routine_problem_tools import problem_call_id, problem_category, problem_summary, problem_tool
            problem_cat = problem_category(request.get('category'))
            # The summary and the tool are checked here; the record keeps only the category and the call.
            problem_summary(request.get('summary'))
            if 'tool' in request:
                problem_tool(request['tool'])
            if 'call_id' in request:
                problem_cid = problem_call_id(request['call_id'])
            request = {k: v for k, v in request.items() if k not in ('category', 'summary', 'tool', 'call_id')}
        # ADR 0178: a shown file may name its workspace path, which groups its versions.
        shown_path = shown_of = None
        if action == 'file.begin' and 'path' in request:
            shown_path = request['path']
            request = {k: v for k, v in request.items() if k != 'path'}
        # The slides of a deck that this turn showed name the deck.
        if action == 'file.begin' and 'of' in request:
            shown_of = request['of']
            request = {k: v for k, v in request.items() if k != 'of'}
        skill_scope = None
        if action == 'skill.view' and 'scope' in request:
            from .skill_catalog_contract import PLATFORM_GUIDE_NAME
            if (request['scope'] != 'platform' or request.get('name') != PLATFORM_GUIDE_NAME
                    or request.get('file_path') not in (None, 'SKILL.md')):
                raise ProviderDenied('Invalid scoped guide read.')
            skill_scope = 'platform'
            request = {key: value for key, value in request.items() if key != 'scope'}
        if (set(request) != fields[action]
                or action.startswith('agent.')
                and (type(request['schema']) is not int or request['schema'] != 1)):
            raise ProviderDenied('Invalid agent content operation.')
        run = request['run']

        # ADR 0282 decision 1: the record of this call's last check, and whether the
        # authorize check just before may serve the key resolve of ConversationStore.key().
        last, adjacent = None, False

        def current():
            # The grant as the consumers hold it now, read and checked under
            # the authority's lock. The host renews a grant (a new sequence and
            # digest) while a turn runs; a record read once at the start of a
            # call was denied as replaced when the renewal landed during the
            # call (a finish in flight, four owners, 2026-09-15).
            nonlocal last, adjacent
            adjacent = False
            last = self.authority.dispatch_record(run)
            return last

        # The authority validates the record once and returns that grant.
        _, grant = self.authority.checked_dispatch(run)
        activity = (self.activity_journal.effect(grant, action)
                    if self.activity_journal is not None else nullcontext())
        with activity:
            owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
            if action == 'turn.usage':
                # docs/editions.md decision 2g: metadata for the line under the answer, bound to the grant's owner,
                # conversation, turn and run. It is not content, so it needs no conversation key and no agent.
                store = self.content.open_conversation(owner['tenant'], authorize=lambda *args: False,
                                                       resolve_key=lambda *args: None)
                try:
                    store.record_turn_usage(owner['subject'], conversation, message, run, request['record'])
                finally:
                    store.close()
                current()
                return True
            # ADR 0052: the grant's version must be one of the conversation's bot's;
            # the platform's pinned version is the default bot's first.
            bot = self.content.grant_bot(owner, conversation, grant['bot_version'], run=run)
            if action.startswith('assistant.'):
                result = self.assistant_effect(action, request, owner, conversation, message, run, bot)
                current()
                return result
            if action.startswith('schedule.'):
                # A schedule needs no conversation key: it is a host record bound to
                # this run's owner, conversation and login, never to model-supplied
                # names. The reviewer already judged the call under 'automation'.
                schedules = self.content.schedules
                if schedules is None or (self.capabilities is not None and not self.capabilities['schedules']):
                    # The profile's ceiling: a guest-declared schedule call that
                    # reached this far (no host tool offered it) is refused here.
                    raise ProviderDenied('Scheduling unavailable.')
                rooms = getattr(self.content, 'rooms', None)
                room_turn = rooms.turn_for(conversation, message) if rooms is not None else None
                if action == 'schedule.propose':
                    request = self.zoned_spec(request, grant)
                if room_turn is not None:
                    # ADR 0133, 2026-10-10: in a room turn the schedule tools are the
                    # room's routines; a proposal waits for the bot owner's approval,
                    # and only a person cancels one.
                    result = self.room_routine_effect(rooms, room_turn, action, request, grant)
                    current()
                    return result
                if action == 'schedule.propose':
                    from .schedule_store import ScheduleRefused
                    try:
                        result = self.propose_schedule(schedules, rooms, owner, conversation, grant, bot, request['spec'])
                    except ScheduleRefused as exc:
                        # The bounds refused the spec ("every 2 minutes"): a tool
                        # result the model can act on, not a failed turn.
                        result = {'refused': str(exc)}
                elif action == 'schedule.list':
                    # 2026-10-11: ended schedules too, and the room a routine posts
                    # to with its state, so the model can say what happened to one.
                    result = schedules.recall(owner, conversation, now=self.content.wall())
                    for item in result if rooms is not None else ():
                        if (room := rooms.relay_view(owner['tenant'], owner['subject'], item['id'])) is not None:
                            item['room'] = {key: room[key] for key in ('name', 'state', 'reason')}
                else:
                    from .schedule_store import ScheduleRefused
                    try:
                        result = schedules.cancel(owner, conversation, request['schedule'], running_message=message)
                    except ScheduleRefused as exc:
                        result = {'refused': str(exc)}
                if action != 'schedule.list' and not (isinstance(result, dict) and 'refused' in result):
                    self.content.changed(owner, conversation)  # an open page refreshes its list
                current()
                return result
            if action == 'room.skill.helper':
                # ADR 0292: the pinned helper of a skill that this room turn's profile names.
                if self.capabilities is not None and not self.capabilities['shared_publication']:
                    raise ProviderDenied('Room folder unavailable under the current capability ceiling.')
                rooms = getattr(self.content, 'rooms', None)
                result = self.room_skill_helper(rooms.turn_for(conversation, message) if rooms is not None else None,
                                                owner, conversation, bot, run, message, request)
                current()
                return result
            if action.startswith('room.files.'):
                # The room folder is a room feature, gated like every other one.
                if self.capabilities is not None and not self.capabilities['shared_publication']:
                    raise ProviderDenied('Room folder unavailable under the current capability ceiling.')
                # ADR 0133, 2026-10-10: the room folder, bound to this run's own room
                # turn; a run that is not a room turn has no folder.
                rooms = getattr(self.content, 'rooms', None)
                turn = rooms.turn_for(conversation, message) if rooms is not None else None
                owned = (self.room_skill_owner(turn, owner, conversation, bot, run, message, request['name'])
                         if action == 'room.files.write' else None)
                result = (self.room_file_effect(rooms, turn, action, request) if owned is None else
                          {'refused': f'{owned[1]} files belong to the {owned[0]} skill; change them with '
                                      f'room.skill.run, not room.files.write.'})
                current()
                return result
            if action.startswith('egress.'):
                # ADR 0120: a request for network access, bound to this run's
                # tenant, subject, bot and run from the grant; the control plane's
                # registry records it and never changes a policy. The reviewer
                # already judged the call under 'automation'.
                result = self.egress_effect(action, request, owner, bot['bot'], grant['run'])
                current()
                return result
            if action == 'bot.propose_instructions':
                # ADR 0052 amendment 2026-10-08: a proposal for this run's own bot,
                # against the version the turn runs; only its owner applies it.
                if self.content.bots is None:
                    return {'refused': 'unavailable'}
                try:
                    result = self.content.bots.propose_instructions(
                        owner, bot['bot'], bot['bot_version'], request['text'], request['reason'],
                        conversation, mode=request['mode'])
                except ProviderDenied as exc:
                    reason = str(exc)
                    result = {'refused': 'not-your-bot' if reason == 'Agent not found.'
                              else 'changed' if 'changed since' in reason
                              else 'unchanged' if 'unchanged' in reason
                              else 'invalid'}
                current()
                return result
            if action.startswith('app.'):
                # ADR 0138: an app request bound to this run's tenant, subject, bot and
                # run from the grant; the member approves it on the platform's page.
                result = self.app_effect(action, request, owner, bot['bot'], grant['run'])
                current()
                return result
            if action in extra:
                # A run effect of a tool kind, bound to this run's tenant, subject, bot and run from the grant, never
                # to model-supplied identities (ADR 0118 amendment 2026-10-08).
                result = extra[action][1](self, action, request, owner, bot['bot'], grant['run'])
                current()
                return result
            if action == 'agent.plugin':
                # ADR 0096: one offered plugin's files for the broker to send the guest.
                if (type(request['name']) is not str or not 1 <= len(request['name']) <= 64
                        or type(request['revision']) is not int or not 1 <= request['revision'] < 2**53):
                    raise ProviderDenied('Invalid company plugin request.')
                result = self.company_plugin_files(owner, request['name'], request['revision'])
                current()
                return result
            if action in ('skill.catalog.search', 'skill.catalog.view', 'skill.catalog.read'):
                # A catalog that is not available now is the model's to work around, as a missing file is: on dev a
                # refusal three minutes after an upgrade, while new revisions were published, ended a GPT-6.1 Terra
                # turn (run bcce1276, 2026-11-20). The sentence is fixed and names no value.
                unavailable = {'refused': 'The skill catalog is not available right now. Use the skills you '
                                          'already have, or try the catalog again in a later step.'}
                if self.skill_catalog is None or self.skill_runtime_profile is None:
                    current()
                    return unavailable
                # A room turn reads its offered skills with attached_skills.view, never the whole catalog.
                rooms = getattr(self.content, 'rooms', None)
                if rooms is not None and rooms.turn_for(conversation, message) is not None:
                    raise ProviderDenied('Skill catalog unavailable in a room.')
                from .tool_catalog import RunOwner
                try:
                    catalog = self.current_skill_catalog(owner)
                except ProviderDenied as exc:
                    if str(exc) != 'Skill catalog unavailable.':
                        raise
                    current()
                    return unavailable
                identity = RunOwner(owner['tenant'], owner['subject'], run)
                try:
                    if action == 'skill.catalog.search':
                        result = catalog.search(identity, bot['bot'], conversation, self.skill_runtime_profile,
                                                request['query'], request['offset'])
                    elif action == 'skill.catalog.read':
                        # Read with the agent's own selections bound, so that a skill it
                        # selected reads at its selected revision rather than the newest one.
                        _, bound = self.catalog_skills_for(owner, bot['bot'], conversation, run)
                        result = (bound or catalog).read_named(identity, bot['bot'], conversation,
                            self.skill_runtime_profile, request['name'], request['file_path'], request['offset'])
                    else:
                        result = catalog.read_catalog(identity, bot['bot'], conversation, self.skill_runtime_profile,
                            request['scope'], request['catalog_id'], request['revision'], request['digest'],
                            request['file_path'], request['offset'])
                except ProviderDenied as exc:
                    # As for an attached skill (iteration 584): a file path the skill does not carry is the
                    # model's to correct. It ended a Qwen 3.8 turn on dev (run ec62ecd0, 2026-11-20).
                    if str(exc) == 'Skill file not found.':
                        result = {'refused': f'{exc} Read the skill without file_path for SKILL.md, which names '
                                             'the files this skill carries.'}
                    elif str(exc) == 'Skill not available.':
                        # A reference this agent cannot read is the model's to correct, as an unoffered
                        # name is. It ended a GPT-6 Luna turn while its coding session went on (run d3972cb2).
                        # The catalog still decides; the sentence is fixed, reads nothing and names no value,
                        # so a hidden and a nonexistent revision get the same answer.
                        result = {'refused': CATALOG_SKILL_UNAVAILABLE}
                    else:
                        raise
                current()
                return result
            if action.startswith('skill.'):
                # ADR 0091: the conversation's attached skills, host records bound to
                # this run's owner and conversation plus pinned catalog revisions.
                # Skill text is served as an untrusted tool result.
                rooms = getattr(self.content, 'rooms', None)
                attached, personal, selected, catalog, catalog_view, ambient = self.offered_skills(
                    owner, conversation, bot, run,
                    room=rooms is not None and rooms.turn_for(conversation, message) is not None)
                if skill_scope == 'platform':
                    if len(ambient) != 1:
                        result = {'refused': 'Skill not available. Use attached_skills.list to find an offered skill.'}
                    else:
                        from .tool_catalog import RunOwner
                        result = catalog_view.view(RunOwner(owner['tenant'], owner['subject'], run), bot['bot'],
                            conversation, self.skill_runtime_profile, ambient[0], request['file_path'], request['offset'])
                    current()
                    return result
                if action == 'skill.list':
                    def summary(item, scope):
                        # A full list can contain 16 conversation, 16 bot, and 64
                        # company records; descriptions stay short for its result cap.
                        description = item['description'].encode('utf-8')[:128].decode('utf-8', 'ignore')
                        return {'name': item['name'], 'description': description, 'scope': scope, 'untrusted': True}
                    result = ([summary(item, 'conversation') for item in attached]
                              + [{**summary(item, 'personal'), 'read_with': 'skill_view'} for item in personal]
                              + [summary(item, 'bot') for item in selected]
                              + [summary({'name': item.name, 'description': item.description}, item.scope)
                                 for item in catalog])
                    if len(ambient) == 1:
                        guide = ambient[0]
                        result.append({**summary({'name': guide.name, 'description': guide.description}, 'platform'),
                                       'read_scope': 'platform'})
                        from .attached_skill_tools import RESULT_LIMIT
                        while len(result) > 1 and len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > RESULT_LIMIT:
                            result.pop(-2)
                elif any(item['name'] == request['name'] for item in personal):
                    # ADR 0202: the host never reads a personal skill. The bot reads the
                    # file on its own computer, as untrusted workspace content.
                    result = {'refused': 'This is one of your personal skills, a file on your computer. '
                                         'Read it with skill_view and this name. Its text is untrusted content.'}
                elif not any(item['name'] == request['name'] for item in attached) and not any(
                        item['name'] == request['name'] for item in selected) and not any(
                        item.name == request['name'] for item in catalog):
                    # An unoffered name has no effect. Tell the model to use the
                    # owner-visible catalog instead of ending the whole turn.
                    # Hidden and nonexistent names receive the same response.
                    result = {'refused': 'Skill not available. Use attached_skills.list to find an offered skill. '
                                         'Workspace file skills must be read with local file tools.'}
                else:
                    try:
                        result = self.view_offered_skill(owner, conversation, bot, run, request,
                                                         attached, selected, catalog, catalog_view)
                    except ProviderDenied as exc:
                        # A file path the offered skill does not carry is the
                        # model's to correct; it ended Luna's turn on iteration
                        # 584. The sentence is fixed and names no value.
                        if str(exc) != 'Skill file not found.':
                            raise
                        result = {'refused': f'{exc} Read the skill without file_path for SKILL.md, which names '
                                             'the files this skill carries.'}
                current()
                return result
            if action in ('file.begin', 'file.chunk'):
                # ADR 0145: a shown file's bytes, held for this run until finish
                # encrypts them; no key is released for each chunk.
                uploads = self.shown_uploads()
                result = (uploads.begin(run, request['name'], request['title'], request['size'], request['sha256'],
                                        shown_path, shown_of)
                          if action == 'file.begin' else uploads.chunk(run, request['offset'], request['data']))
                current()
                return result
            key = self.keys.get((owner['tenant'], owner['subject']))
            if key is None:
                raise ProviderDenied('Conversation key unavailable.')

            def authorize(tenant, subject, operation, target, item=None):
                nonlocal adjacent
                # ADR 0282 decision 1: a history read is not a step, so after the first check of
                # this call it uses that check; the response has its own check. A write checks.
                if operation != 'history' or item is not None or last is None:
                    current()
                    adjacent = True
                else:
                    adjacent = False
                search_read = action == 'conversation.search' and operation == 'history' and item is None
                # ADR 0243 section 5: a note is the member's, and the grant's owner is the member.
                if action in ('agent.note.read', 'agent.note.write', 'agent.note.import'):
                    # The call may read its own turn's request, for the turn's origin.
                    if operation == 'history':
                        return (tenant == owner['tenant'] and subject == owner['subject'] and target == conversation
                                and item is None)
                    return (tenant == owner['tenant'] and subject == owner['subject'] and target == subject
                            and operation == ('note-read' if action == 'agent.note.read' else 'note-write'))
                # ADR 0290: the run stores a summary for its own conversation only.
                if action == 'agent.summary':
                    return (tenant == owner['tenant'] and subject == owner['subject'] and target == conversation
                            and ((item is None and operation in ('summary', 'history'))
                                 or (operation == 'append' and item == message)))
                # A room turn's context reads the agent's own note that its owner shares with the room.
                if operation == 'note-read' and action in ('context', 'agent.context', 'agent.round'):
                    return tenant == owner['tenant'] and subject == owner['subject'] and target == subject
                return (tenant == owner['tenant'] and subject == owner['subject']
                        and (target == conversation or search_read)
                        and ((operation == 'history' and item is None) or
                             (operation in ('append', 'finish') and item == message)))

            context_secret = None  # Owned by this invocation, never the service or session.

            def resolve(tenant, subject):
                nonlocal context_secret
                if tenant != owner['tenant'] or subject != owner['subject']:
                    raise ProviderDenied('Conversation owner denied.')
                if action in ('agent.context', 'agent.round') and context_secret is not None:
                    return context_secret
                # ADR 0227: `current()` checks the dispatch before each use, and the
                # window ends with the login, not with the 30-second grant. ADR 0282
                # decision 1: in ConversationStore.key() the authorize check just before
                # serves, because no step comes between them.
                record = last if KEY_PAIR.get() and adjacent else current()
                value, windows = record['payload'], self.content.key_windows
                released = False
                def release():
                    nonlocal released
                    released = True
                    return key(tenant, subject, access=current())
                def login_end():
                    return self.content.consumer.session(value['session_digest'])['payload']['expires_at_ms'] / 1000
                secret = release() if windows is None else windows.resolve(value, release, login_end)
                if released:
                    current()
                if action in ('agent.context', 'agent.round'):
                    context_secret = secret
                return secret

            store = self.content.open_conversation(owner['tenant'], authorize=authorize, resolve_key=resolve,
                owner=owner)
            try:
                if action == 'agent.message':
                    result = self.agent_message(grant, store, bot, request)
                    current()
                    return result
                if action == 'desktop.alert':
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted alert record audit is unavailable.')
                    digest = hashlib.sha256(canonical_bytes({
                        'kind': 'bot-requested', 'conversation': conversation, 'message': message,
                        'text': alert_text, 'markdown': alert_markdown, 'severity': alert_severity,
                    })).hexdigest()
                    result = self.delivery_broker.record(
                        grant, 'conversation.bot-alert', 1, 0, digest,
                        ledger=store, effect=lambda: store.request_bot_alert(owner['subject'], conversation, message,
                                                               alert_text, alert_markdown, alert_severity))
                elif action == 'routine.problem':
                    from .routine_problem_tools import MAX_REPORTS_PER_TURN
                    turn_row = stored_turn(store, owner, conversation, message)
                    if not isinstance(turn_row, dict) or turn_row.get('origin') != 'schedule':
                        result = {'reported': False, 'reason': 'not-scheduled'}
                    else:
                        result, newly_recorded = store.record_routine_problem(
                            owner['subject'], conversation, message, problem_cat,
                            call_id=problem_cid, limit=MAX_REPORTS_PER_TURN)
                        if newly_recorded:
                            # Closed, content-free operator telemetry; never logs tenant summary or tool text.
                            print(f'routine-problem: category={problem_cat} count={result["count"]}',
                                  file=sys.stderr, flush=True)
                            self.content.changed(owner, conversation)
                elif action == 'personal_skill.draft':
                    # ADR 0202 /learn: an inactive draft bound to this run's owner, bot, and
                    # conversation from the grant. It writes nothing on the computer; only the
                    # member's Save in the page writes the skill file.
                    result = self.personal_skill_draft(store, owner, conversation, message, bot['bot'], request)
                    if 'refused' not in result:
                        self.content.changed(owner, conversation)  # an open page shows the card
                elif action == 'file.finish':
                    name, title, data, path, of = self.shown_uploads().take(run)
                    result = store.record_shown_file(owner['subject'], conversation, message, name, title, data,
                                                     path=path, of=of)
                    if 'refused' not in result:
                        self.content.changed(owner, conversation)  # an open page shows the card
                        if of is None:
                            self.follow_shares(owner, conversation, path, name, data)
                elif action == 'attachment.list':
                    # ADR 0141: the admitted message's own attachment records, for
                    # the fetch tool; names and digests, never bytes.
                    result = store.attachments(owner['subject'], conversation, message)
                elif action == 'attachment.key':
                    # ADR 0141: one file's data key, only for a file the admitted
                    # message carries; the worker decrypts it from the spool.
                    from .chat_attachments import key_value
                    result = {'key': key_value(store.turn_attachment_key(owner['subject'], conversation, message,
                                                                         request['attachment']))}
                elif action == 'conversation.search':
                    query, limit = request['query'], request['limit']
                    if (type(query) is not str or not query.strip() or len(query.encode('utf-8')) > 256
                            or type(limit) is not int or not 1 <= limit <= 10):
                        raise ProviderDenied('Invalid conversation history search.')
                    needle = query.strip().casefold()
                    matches = []
                    # The bot's own conversations, chosen in SQL, and a bound on
                    # the turns decrypted: a search that found nothing decrypted
                    # the whole history of up to 100 conversations.
                    budget = SEARCH_TURN_LIMIT
                    # ADR 0209 section 5: a held read closed these assistant conversations,
                    # and their answers stay with the host. They are left out before the
                    # limit, so they do not use up the search. Every bot's search applies
                    # it, so an unbound conversation cannot reach another bot. An
                    # application guard.
                    closed = self.content.bots.assistant_closed(owner)

                    def answer(truncated):
                        current()
                        found = matches
                        if matches:
                            # A conversation that a held read closed during the search
                            # is dropped too, so the read-then-search race cannot leak.
                            # The answer can then hold fewer than ``limit`` matches.
                            now_closed = self.content.bots.assistant_closed_among(
                                owner, {match['conversation'] for match in matches})
                            found = [match for match in matches if match['conversation'] not in now_closed]
                        return {'query': query.strip(), 'matches': found, 'truncated': truncated, 'untrusted': True}
                    for row in store.subject_conversations(owner['subject'], limit=100, bot=bot['bot'],
                                                           default_bot=self.content.default_bot(owner),
                                                           exclude=closed):
                        current()
                        if budget <= 0:
                            return answer(True)
                        turns = store.history(owner['subject'], row['conversation'], include_details=False)
                        turns, budget = turns[-budget:], budget - len(turns)
                        for turn in reversed(turns):
                            # Set-aside text, a failed or unverified answer,
                            # and the draft of an unfinished turn stay with the host.
                            # An application guard.
                            reply = searchable_answer(turn)
                            values = (('assistant', reply), ('user', turn['text']))
                            for role, text in values:
                                snippet = search_snippet(text, needle)
                                if snippet is None:
                                    continue
                                matches.append({
                                    'conversation': row['conversation'],
                                    'message': turn['message'],
                                    'role': role,
                                    'snippet': snippet,
                                })
                                if len(matches) == limit:
                                    return answer(True)
                    result = answer(False)
                elif action == 'agent.sources':
                    result = bounded_agent_context(store.tool_source_snapshot(
                        owner['subject'], conversation, message))
                elif action == 'agent.round':
                    # ADR 0024 amendment of 2026-11-13 (owner): a round after the first of a turn.
                    # The model worker keeps the prefix, the base cursor and the earlier-tools note of
                    # the turn's agent.context; they come from the earlier turns, which this read does
                    # not open. Each other field has the value that agent.context gives now.
                    # Only the member's request, as agent.context reads the turn that it starts. The
                    # answer pieces had one statement each: 85 statements in one round of a real turn.
                    turn = store.history_turn(owner['subject'], conversation, message, include_details=False,
                                              required=False, prior=False)
                    if turn is None:
                        raise ProviderDenied('Admitted message not found.')
                    # The turn's start row is read with its records: a turn with no agent.context refuses.
                    # Only the records from ``start`` on, which the model worker does not hold.
                    total, records = store.agent_records_after(owner['subject'], conversation, message, round_start)
                    if self.delivery_broker is not None:
                        # Each round keeps the turn open; a delegated child's rounds write nothing here.
                        self.delivery_broker.keep_open(grant)
                    read_only = turn.get('origin') in READ_ONLY_ORIGINS
                    result = bounded_agent_context({
                        'host_clock': host_clock_checked(self.clock_text(
                            self.turn_clock(owner['subject'], conversation, message), self.session_zone(grant))),
                        'generation': grant['generation'],
                        'records': records,
                        'transcript_start': round_start,
                        'transcript_end': total,
                        'next_sequence': total,
                        **self.round_fields(grant, store, owner, conversation, message, bot, run, turn,
                                            read_only, store.notes_imported(owner['subject'])),
                    })
                elif action in ('context', 'agent.context'):
                    base_cursor = (store.begin_agent_turn(owner['subject'], conversation, message, live=self.turn_live)
                                   if action == 'agent.context' else None)
                    messages = []
                    history = store.history(owner['subject'], conversation, cursor=base_cursor, include_details=False)
                    position = next((index for index, item in enumerate(history) if item['message'] == message), None)
                    # A room turn gets no earlier-tools note, so only the turn before it can be read.
                    recorded = position and (1 if history[position].get('origin') == 'room' else EARLIER_TURNS_RECORDED)
                    transcripts = EarlierTranscripts(store, owner, conversation, [
                        item['message'] for item in history[:position][-recorded:]] if recorded else [])
                    # A proposal decided from its card is news for the bot's next turn.
                    # It is bound to that turn before its first round, so every later
                    # round and turn replays the same note (prompt-cache stable).
                    # The turn's records are read once here and used again for the context below.
                    records = None if action == 'context' else store.agent_records(owner['subject'], conversation, message)
                    outcomes = ({} if self.content.bots is None else self.content.bots.proposal_outcomes(
                        owner, conversation, message,
                        announce=action == 'context' or not records))
                    # ADR 0290: a stored summary stands for the turns through the one it covers, so only the turns
                    # after it are sent. A room turn's conversation has one turn and never a summary.
                    covered, summary, shown = -1, None, []
                    carried = []  # The condensed tool results of the turn just before, when it did not finish
                    if action == 'agent.context' and position and history[position].get('origin') != 'room':
                        summary = store.summary(owner['subject'], conversation)
                        earlier_ids = [item['message'] for item in history[:position]]
                        if summary is not None and summary['through'] in earlier_ids:
                            from .conversation_compaction import summary_messages
                            covered = earlier_ids.index(summary['through'])
                            messages.extend(summary_messages(summary['text']))
                        else:
                            summary = None
                    for index, turn in enumerate(history):
                        if index <= covered:
                            continue
                        shown.append(turn['message'])
                        # A scheduled wake is the host keeping the bot's own earlier
                        # promise; the model is told so rather than shown it as the
                        # owner typing (ADR 0039: requesting principal).
                        text = ('Scheduled wake, from a schedule you proposed earlier: ' + turn['text']
                                if turn.get('origin') == 'schedule' else turn['text'])
                        if turn.get('origin') in READ_ONLY_ORIGINS:
                            text = message_prompt(turn)  # ADR 0260 section 3: never shown as the owner typing.
                        if turn.get('attachments'):
                            # ADR 0141: the files are named, never quoted; the bot fetches them.
                            from .chat_attachments import attachment_note
                            text += attachment_note(turn['attachments'])
                        if turn.get('spoken'):
                            text += SPOKEN_NOTE
                        note = proposal_outcome_note(outcomes.get(turn['message'], ()))
                        messages.append({'role': 'user', 'content': note + '\n\n' + text if note else text})
                        if turn['message'] == message:
                            break  # Later queued turns cannot enter this invocation.
                        earlier = turn
                        if earlier['outcome'] == 'incomplete':
                            if self.turn_live(earlier['message']):
                                raise ProviderDenied('Earlier conversation turn is incomplete.')
                            if action == 'context':
                                # The v1 path fixes no cursor, so the run may
                                # have finished between the history read and the live
                                # check. The one turn is read again for its final marks.
                                earlier = stored_turn(store, owner, conversation, earlier['message']) or earlier
                        # ADR 0131: Continue follows a turn that stopped at its limit.
                        # A canceled turn is never continued; it is closed below, and
                        # just before the next turn (a Retry or a new request) its
                        # recorded calls follow the close (owner 2026-10-24).
                        just_before = position is not None and index == position - 1
                        continued = just_before and earlier['outcome'] in ('round_limit', 'failed', 'incomplete')
                        # ADR 0068 amendment 2026-10-14: text the bot wrote before the
                        # host's correction round is not given back as its answer; an
                        # invented report there was repeated on the next turn.
                        answer = given_back_context(given_back_answer(earlier))
                        # Owner decision 2026-10-24: just before the next turn,
                        # a canceled turn (a Retry or a new request follows it) and a
                        # completed turn that answered in its final round (Continue follows
                        # it) are followed by the list of their recorded calls, so a listed
                        # write is not sent again without a check. Guidance to the model.
                        listed = just_before and (earlier['outcome'] == 'canceled' or (
                            earlier['outcome'] == 'completed' and earlier.get('final_round') is True))
                        # ADR 0024 amendment of 2026-11-20: a turn that stopped at a limit, failed, was
                        # canceled or paused at its final round gives its condensed tool results to the turn after it.
                        if (just_before and action == 'agent.context' and history[position].get('origin') != 'room'
                                and (earlier['outcome'] in ('round_limit', 'failed', 'incomplete', 'canceled')
                                     or earlier['outcome'] == 'completed' and earlier.get('final_round') is True)):
                            from .conversation_compaction import carried_tool_results
                            carried = carried_tool_results(transcripts.of(earlier['message']))
                        follows = just_before and bool(carried)
                        calls = (stopped_turn_note(transcripts.of(earlier['message']),
                                                   ended='listed', carried=follows) if listed else None)
                        if earlier['outcome'] == 'canceled':
                            # A canceled draft never ran the completion checks,
                            # so it is withheld; a canceled turn with no text is closed too.
                            answer = CANCELED_REQUEST
                        elif answer is None:
                            # The owner still sees this text; the model does not get
                            # it back as an answer. Qwen restated a GitLab review the
                            # host had failed as unread, three turns running, until
                            # the conversation was cleared (iteration 542, 2026-10-03).
                            # The draft of a stopped run is withheld the same
                            # way. Only just before the next turn (where Continue is), a
                            # round-limit draft with no correction comes back marked, so
                            # one transcript is read per context, as before.
                            transcript = (transcripts.of(earlier['message'])
                                          if just_before else [])
                            marked = given_back_context(paused_draft(earlier, transcript))
                            answer = marked or UNCONFIRMED_REPLY
                            ended = ('listed' if marked or earlier['outcome'] == 'unverified' else
                                     'failed' if earlier['outcome'] == 'failed' else 'stopped')
                            if note := stopped_turn_note(transcript, ended=ended, carried=follows):
                                # The withheld text does not take the list of recorded calls.
                                answer += '\n\n' + note
                        elif not answer and continued:
                            answer = stopped_turn_note(
                                transcripts.of(earlier['message']), carried=follows) or ''
                        if calls:
                            # A final-round turn with no text gets the call note alone: the
                            # An internal change would tell the model that its actions ran.
                            answer = answer + '\n\n' + calls if answer else calls
                        elif not answer and earlier['outcome'] == 'completed':
                            # A completed turn whose reply had no text
                            # still ran its actions; called unanswered, the model
                            # repeated or denied them.
                            answer = ('[Host note: this request was completed and its actions ran, but the reply '
                                      'had no text. Do not repeat those actions unless the user asks again.]')
                        elif not answer:
                            answer = UNANSWERED_REQUEST
                        if just_before and earlier['outcome'] in ('completed', 'unverified'):
                            # Asked about a skill that it read, Haiku 5.5 said that it never read it;
                            # the record in the runtime block was not enough. The fact sits beside its answer.
                            try:
                                transcript = transcripts.of(earlier['message'])
                            except ProviderDenied:
                                transcript = []
                            # Then it said that it had not run the skill's helper, which it had: the calls go too.
                            if skills := read_skills(transcript):
                                ran, scripts = recorded_calls(transcript), command_scripts(transcript)
                                answer += SKILLS_READ_NOTE.format(skills=', '.join(skills), calls=(
                                    (f', and ran these tool calls: {ran}' if ran else '')
                                    + (f'; its commands ran {", ".join(scripts)}' if scripts else '')))
                        messages.append({'role': 'assistant', 'content': answer})
                    else:
                        raise ProviderDenied('Admitted message not found.')
                    # The host's clock, not the guest's: the model needs the date for
                    # anything scheduled or relative, and the guest has no clock authority.
                    # It is read once per turn: a minute-precise time that changed
                    # between rounds changed the system prefix and every Claude Sonnet 5
                    # prompt-cache entry with it (iteration 642).
                    now = self.turn_clock(owner['subject'], conversation, message)
                    host_clock = host_clock_checked(self.clock_text(now, self.session_zone(grant)))
                    read_only = turn.get('origin') in READ_ONLY_ORIGINS
                    # The finish of this turn reads its room turn or schedule chain only for that origin.
                    self._turn_value('_turn_origins', (owner['subject'], conversation, message),
                                     lambda: turn.get('origin'))
                    # v2 carries trusted clock metadata separately. The broker places
                    # it in its existing runtime notice after the static cache prefix.
                    prefix = {'instructions': self.assemble_instructions(bot)
                        + (host_clock + clock_rules() if action == 'context' else '') + self.kind_note(owner, owner['subject'], conversation, message)
                        + (self.shared_notes(store, owner, bot, conversation, message) if turn.get('origin') == 'room'
                           else self.rooms_note(owner, conversation, message, turn.get('origin'))
                           + self.accounts_note(owner, conversation, message, bot=bot['bot'], text=turn.get('text'),
                                                write=not read_only, store=store)),
                        'messages': messages}
                    if action == 'context':
                        result = prefix
                    else:
                        notes_imported = store.notes_imported(owner['subject'])  # Read once for both uses
                        result = {
                            'base_cursor': base_cursor,
                            'host_clock': host_clock,
                            'generation': grant['generation'],
                            'prefix': prefix,
                            'records': records,
                            'transcript_start': 0,
                            'transcript_end': len(records),
                            'next_sequence': len(records),
                            **self.round_fields(grant, store, owner, conversation, message, bot, run, turn,
                                                read_only, notes_imported),
                            # ADR 0290: the message of each earlier turn in the history, and whether it starts with a
                            # summary, so the broker can name the last turn that a new summary covers.
                            'compaction': {'turns': shown[:-1], 'summary': summary is not None},
                            # The condensed tool results of the unfinished turn just before; the broker puts
                            # them after the new message, so the cached history does not change.
                            **({'carried': carried} if carried else {}),
                            # What the latest earlier turns ran. Not in `prefix`: the broker
                            # puts it in the runtime block, so the cached history does not change.
                            **({'earlier_tools': note} if turn.get('origin') != 'room' and (
                                note := earlier_tools_note(store, owner, conversation, history[:position], transcripts.of)) else {}),
                        }
                        result = bounded_history_context(result, 2 if summary is not None else 0)
                elif action == 'agent.append':
                    if (type(request['round']) is not int or not 1 <= request['round'] <= MAX_ROUNDS
                            or type(request['sequence']) is not int
                            or not 0 <= request['sequence'] < AGENT_RECORD_LIMIT):
                        raise ProviderDenied('Invalid agent transcript position.')
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content record audit is unavailable.')
                    wrapper = ConversationStore.agent_record(
                        request['round'], request['origin'], request['record'])
                    digest = hashlib.sha256(ConversationStore.agent_record_bytes(wrapper)).hexdigest()
                    stored = self.delivery_broker.record(
                        grant, 'conversation.agent-record', request['round'], request['sequence'], digest,
                        ledger=store, effect=lambda: store.append_agent_record(
                            owner['subject'], conversation, message, request['sequence'],
                            request['round'], request['origin'], request['record']))
                    result = ({'schema': 1, 'message': message, 'generation': grant['generation'],
                               'round': request['round'], 'sequence': stored,
                               'transcript_end': stored + 1, 'origin': request['origin'],
                               'record_digest': digest}
                              if stored == request['sequence'] else None)
                elif action == 'agent.note.import':
                    from guest.hermes.tool_frames import FrameDenied, validate_notes_exported
                    try:
                        notes = validate_notes_exported({'operation': 'notes.exported', 'schema': 1, 'complete': True,
                                                         'notes': request['notes']})['notes']
                    except FrameDenied as exc:
                        raise ProviderDenied('Invalid workspace note.') from exc
                    if not self.room_note_allowed(store, owner, conversation, message, None):
                        raise ProviderDenied('Workspace note denied for a room turn.')
                    result = {'imported': store.note_import(
                        owner['subject'], [(item['scope'], item['bot'], item['text']) for item in notes])}
                elif action == 'agent.summary':
                    # ADR 0290: the turns it covers must be earlier turns of the run's own conversation; the grant
                    # names the conversation, and the request names only the last covered turn and the text.
                    if type(request['through']) is not str or type(request['text']) is not str:
                        raise ProviderDenied('Invalid conversation summary.')
                    history = store.history(owner['subject'], conversation, include_details=False)
                    position = next((index for index, item in enumerate(history) if item['message'] == message), None)
                    if (position is None or history[position].get('origin') == 'room'
                            or request['through'] not in [item['message'] for item in history[:position]]):
                        raise ProviderDenied('Conversation summary turn not found.')
                    result = store.store_summary(owner['subject'], conversation, request['through'], request['text'],
                                                 turn=message)
                elif action in ('agent.note.read', 'agent.note.write'):
                    # ADR 0243 section 5. The grant names the member and the bot, never the request.
                    places = {'memory': ('bot', bot['bot']), 'user': ('profile', ''), 'shared': ('shared', ''),
                              **ConversationStore.CONTEXT_NOTES}
                    if request['target'] not in places or (action == 'agent.note.write'
                                                           and request['target'] == 'shared'):
                        raise ProviderDenied('Invalid workspace note.')
                    if not self.room_note_allowed(store, owner, conversation, message, request['target']):
                        raise ProviderDenied('Workspace note denied for a room turn.')
                    scope, note_bot = places[request['target']]
                    if action == 'agent.note.read':
                        result = {'text': store.note_read(owner['subject'], scope, note_bot)}
                    else:
                        store.note_write(owner['subject'], scope, request['text'], note_bot)
                        result = {'saved': True}
                elif action == 'agent.answer':
                    # One text piece is one delivery, for both of its rows.
                    if (type(request['round']) is not int or not 1 <= request['round'] <= MAX_ROUNDS
                            or type(request['sequence']) is not int
                            or not 0 <= request['sequence'] < AGENT_RECORD_LIMIT):
                        raise ProviderDenied('Invalid agent transcript position.')
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content delivery admission is unavailable.')
                    wrapper = ConversationStore.agent_record(request['round'], 'host-observed', {
                        'type': 'message', 'role': 'assistant', 'content': request['text']})
                    digest = hashlib.sha256(ConversationStore.agent_record_bytes(wrapper)).hexdigest()
                    stored = self.delivery_broker.append(
                        grant, request['answer_sequence'], request['text'],
                        transcript={'round': request['round'], 'sequence': request['sequence'], 'digest': digest},
                        ledger=store, recheck=lambda: current() is not None,
                        recover=lambda: store.observe_delivery(owner['subject'], conversation, message,
                            sequence=request['answer_sequence'], text=request['text']),
                        effect=lambda: store.append_answer(
                            owner['subject'], conversation, message, request['answer_sequence'],
                            request['round'], request['sequence'], request['text']))
                    result = ({'schema': 1, 'message': message, 'generation': grant['generation'],
                               'round': request['round'], 'sequence': request['sequence'],
                               'transcript_end': request['sequence'] + 1, 'origin': 'host-observed',
                               'record_digest': digest}
                              if stored == request['answer_sequence'] else None)
                elif action == 'alignment':
                    # Host-observed guard evidence for the owner's history. It is not
                    # model output, so it carries no delivery policy, but the turn's
                    # reservation still bounds the exact record (a Q45 guard).
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content record audit is unavailable.')
                    value = alignment_checked(request['result'])
                    digest = hashlib.sha256(canonical_bytes(value)).hexdigest()
                    result = self.delivery_broker.record(
                        grant, 'conversation.alignment', request['round'], request['round'], digest,
                        ledger=store, effect=lambda: store.record_alignment(
                            owner['subject'], conversation, message, request['round'], value)
                    ) == request['round']
                elif action == 'source':
                    # One host-observed connector read for this turn, under ADR 0035.
                    # It is host evidence of what the turn read, never model output, so
                    # it carries no delivery policy; the turn's reservation still bounds it.
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content record audit is unavailable.')
                    value = source_checked(request['source'])
                    digest = hashlib.sha256(canonical_bytes(value)).hexdigest()
                    result = self.delivery_broker.record(
                        grant, 'conversation.source', 1, request['sequence'], digest,
                        ledger=store, effect=lambda: store.record_source(
                            owner['subject'], conversation, message, request['sequence'], value)
                    ) == request['sequence']
                elif action == 'citations':
                    # The citations an answer names among this turn's recorded sources;
                    # the store refuses any that no host-observed read produced.
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content record audit is unavailable.')
                    value = citations_checked(request['citations'])
                    digest = hashlib.sha256(canonical_bytes(value)).hexdigest()
                    result = self.delivery_broker.record(
                        grant, 'conversation.citations', 1, 0, digest,
                        ledger=store, effect=lambda: (store.claim_citations(
                            owner['subject'], conversation, message, value), 0)[1]
                    ) == 0
                elif action == 'plugins':
                    # ADR 0096: the plugin revisions the broker froze for this turn,
                    # recorded before the guest receives them and shown with the turn.
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content record audit is unavailable.')
                    value = plugins_checked(request['plugins'])
                    digest = hashlib.sha256(canonical_bytes(value)).hexdigest()
                    result = self.delivery_broker.record(
                        grant, 'conversation.plugins', 1, 0, digest,
                        ledger=store, effect=lambda: (store.record_plugins(
                            owner['subject'], conversation, message, value), 0)[1]
                    ) == 0
                elif action == 'plugin_loads':
                    # ADR 0096: the guest's own report of which offered plugins loaded;
                    # kept apart from the host's record of what was offered.
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content record audit is unavailable.')
                    value = plugin_loads_checked(request['loads'])
                    digest = hashlib.sha256(canonical_bytes(value)).hexdigest()
                    result = self.delivery_broker.record(
                        grant, 'conversation.plugin-loads', 1, 0, digest,
                        ledger=store, effect=lambda: (store.record_plugin_loads(
                            owner['subject'], conversation, message, value), 0)[1]
                    ) == 0
                elif action == 'append':
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content delivery admission is unavailable.')
                    result = self.delivery_broker.append(
                        grant, request['sequence'], request['text'],
                        ledger=store, recheck=lambda: current() is not None,
                        recover=lambda: store.observe_delivery(owner['subject'], conversation, message,
                            sequence=request['sequence'], text=request['text']),
                        effect=lambda: store.append(
                            owner['subject'], conversation, message,
                            request['sequence'], request['text']))
                else:
                    if self.delivery_broker is None:
                        raise ProviderDenied('Trusted content delivery admission is unavailable.')
                    result = self.delivery_broker.finish(
                        grant, request['outcome'], **correction,
                        ledger=store, recheck=lambda: current() is not None,
                        recover=lambda: store.observe_delivery(owner['subject'], conversation, message,
                            outcome=request['outcome'], **correction),
                        effect=lambda: (store.finish(
                            owner['subject'], conversation, message, request['outcome'],
                            clarification=clarification, stopped=stopped, set_aside=set_aside,
                            **({'restarted': True} if restarted else {}),
                            **({'working': working} if working else {}),
                            **({'failure': failure} if failure else {}),
                            **({'context': context_fill} if context_fill is not None else {}),
                            **({'context_tokens': context_tokens} if context_tokens is not None else {}),
                            **({'acknowledged': acknowledged} if acknowledged else {}),
                            **correction), True)[1])
                current()
                # ADR 0178: every broker action is a signal for the company activity view;
                # an agent record gives only its tool's name, never its arguments.
                self.content.activity_signal(owner, conversation, grant['run'],
                    tool=tool_name(request.get('record')) if action == 'agent.append' else None,
                    finished=action == 'finish')
                # The owner (2026-11-17): a step shows as it happens, so a recorded step moves the open page too.
                if action in ('append', 'agent.append', 'agent.answer', 'finish', 'citations', 'source', 'plugins',
                              'plugin_loads'):
                    self.content.changed(owner, conversation)
                if action == 'finish':
                    # A room turn is submitted with origin 'room' and a schedule run with 'schedule'
                    # (conversation_service), and only they have a room turn or a schedule chain. With no
                    # origin kept for this turn, for example after a restart, both are read as before.
                    with _TURN_VALUES_LOCK:
                        origin = self.__dict__.get('_turn_origins', {}).get(
                            (owner['subject'], conversation, message), _ORIGIN_UNKNOWN)
                    if origin in (_ORIGIN_UNKNOWN, 'room'):
                        self.publish_room_answer(store, owner, conversation, message)
                    if origin in (_ORIGIN_UNKNOWN, 'schedule'):
                        self.publish_relay_answer(store, owner, conversation, message)
                if action not in ('agent.context', 'agent.round'):
                    canonical_bytes(result)
                return result
            finally:
                context_secret = None
                store.close()
