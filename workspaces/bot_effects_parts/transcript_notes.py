"""Context sizing, transcript formatting, call notes, and turn-note helpers."""

import math
import re
import threading
import time
from collections import Counter

from ..model_protocol import LEGACY_ANSWER_BYTES
from ..work_log import work_text
from . import _be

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
    be = _be()
    try:
        raw = be.json.dumps(value, sort_keys=True, separators=(',', ':'),
                            ensure_ascii=True, allow_nan=False).encode('ascii')
        if not raw or len(raw) > be.MAX_FRAME_BYTES:
            raise ValueError
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise be.ProviderDenied('Agent context exceeds the service limit.') from exc
    return value


def bounded_history_context(value, start):
    """ADR 0290 section 4: an agent context over the frame bound leaves out earlier turns after the summary pair
    at ``start`` until it fits. They go from the middle: the newest turns stay for the answer, and the oldest
    stay for the next summary, which must not cover a turn that nothing summarized. ``omitted`` names the place
    and the count, and the broker then compacts the turns before it. A context whose current message alone does
    not fit is refused as before."""
    be = _be()
    messages, turns = value['prefix']['messages'], value['compaction']['turns']
    left_out = 0
    while True:
        try:
            return be.bounded_agent_context(value)
        except be.ProviderDenied:
            if left_out == len(turns):
                raise
            left_out += max(1, (len(turns) - left_out) // 4)
            first = (len(turns) - left_out + 1) // 2
            after = first + left_out
            value['prefix']['messages'] = messages[:start + 2 * first] + messages[start + 2 * after:]
            value['compaction'] = {**value['compaction'], 'turns': turns[:first] + turns[after:],
                                   'omitted': {'at': first, 'turns': left_out}}


# The most turns one conversation.search decrypts before it reports a
# truncated answer.
SEARCH_TURN_LIMIT = 1000
# The part of a text that one match shows. Ten of them fit the 64 KiB reply also when each character is escaped.
SNIPPET_BEFORE, SNIPPET_CHARACTERS = 160, 480
# The most characters of a turn in one conversation.read: they fit the 32 KiB tool result and the 64 KiB reply
# also when each character is escaped.
READ_CHARACTERS = 4000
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
# ADR 0316 amendment of 2026-12-28: a background turn paused for a temporary AI provider refusal
# is still waiting in the queue to continue, so a later turn must not be told it stopped or ended.
WAITING_REQUEST = ('[Host note: this request is still waiting to continue after a temporary '
                   'AI provider refusal. It has not finished yet; do not repeat its work '
                   'unless the user asks.]')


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
    limit = _be().GIVEN_BACK_BYTES
    if answer is None or len(answer.encode('utf-8')) <= limit:
        return answer
    size = len(answer.encode('utf-8'))
    note = (f'\n\n[Host note: this earlier reply was {size // 1024} KiB. Only its first part is given back '
            'here; the user saw all of it. Ask the user for a later part if it is needed.]')
    kept = answer.encode('utf-8')[:limit - len(note.encode('utf-8'))]
    return kept.decode('utf-8', 'ignore') + note


def searchable_answer(turn):
    """The answer text that ``conversation.search`` may return: what
    ``given_back_answer`` gives back, so only the text of a ``completed`` turn
. The search returns no marked draft; it makes no live check."""
    return _be().given_back_answer(turn) or ''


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
    be = _be()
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
            raise be.ProviderDenied('Invalid correction terminal.')
        corrected = turn['corrected']
    else:
        corrected = not written <= called
    if not draft or text != draft or corrected:
        return None
    return be.PAUSED_DRAFT + '\n\n' + draft


def searched_texts(turn, kind):
    """The (role, offset, text) parts of a turn that ``conversation.search`` reads, the answer first. An offset
    counts the member's message and then the answer, as ``conversation.read`` does."""
    # Set-aside text, a failed or unverified answer, and the draft of an unfinished turn stay with the host.
    # An application guard.
    texts = [] if kind == 'work' else [('assistant', len(turn['text']), _be().searchable_answer(turn)),
                                       ('user', 0, turn['text'])]
    if kind != 'messages' and 'work' in turn:
        # dezk-ai/dezk#363: the turn's work log entry; it finds a silent run, which has no answer to search.
        texts.append(('work', 0, work_text(turn['work'])))
    return texts


def ranked(found, count):
    """The matches of a history search, best first: a text with rarer words of the ``count`` searched, then the one
    with more points, then the newer one. Texts that hold all the words are equal in the first."""
    holders = Counter(index for item in found for index in item[-1].found)
    rarity = [math.log(1 + len(found) / holders[index]) if holders[index] else 0 for index in range(count)]
    return sorted(found, key=lambda item: (-sum(rarity[index] for index in item[-1].found), -item[-1].points))


def date_text(seconds):
    """A time as the work log writes it, or None when the host has no record of it."""
    return None if seconds is None else time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(seconds))


def proposal_outcome_note(states):
    """ADR 0052 amendment 2026-10-08: what the bot reads, before the owner's next
    message, about a proposal the owner decided from its card. Fixed sentences only."""
    notes = _be().PROPOSAL_OUTCOME_NOTES
    return '\n'.join(notes[state] for state in states) or None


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
    be = _be()
    listed = be.recorded_calls(records)
    if not listed:
        return None
    opening = {None: 'stopped before it answered. It recorded',
               'stopped': 'stopped before it finished. It recorded',
               'failed': 'ended before it finished; its answer was not confirmed. It recorded',
               'listed': 'recorded'}[ended]
    ending = be.CARRIED_NOTE_ENDING if carried else be.CALL_NOTE_ENDING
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
    be = _be()
    names = []
    for item in records:
        record = item.get('record') if isinstance(item, dict) else None
        if (isinstance(record, dict) and record.get('type') == 'tool_call'
                and record.get('name') in be.SKILL_READ_TOOLS):
            arguments = record.get('arguments')
            if isinstance(arguments, str):
                try:
                    arguments = be.json.loads(arguments)
                except ValueError:
                    arguments = None
            name = arguments.get('name') if isinstance(arguments, dict) else None
            if (type(name) is str and 0 < len(name) <= 64 and not arguments.get('file_path')
                    and name not in names):
                names.append(name)
    return names[:8]


def command_scripts(records):
    """The Python files that a turn's terminal commands ran, such as a skill's helper, in order."""
    be = _be()
    names = []
    for item in records:
        record = item.get('record') if isinstance(item, dict) else None
        if (isinstance(record, dict) and record.get('type') == 'tool_call' and record.get('name') == 'terminal'
                and item.get('origin') == 'host-observed'):
            arguments = record.get('arguments')
            if isinstance(arguments, str):
                try:
                    arguments = be.json.loads(arguments)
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
    be = _be()
    lines = []
    for age, turn in enumerate(reversed(turns[-be.EARLIER_TURNS_RECORDED:]), 1):
        try:
            records = (transcript(turn['message']) if transcript is not None
                       else be.turn_transcript(store, owner, conversation, turn['message']))
        except be.ProviderDenied:
            continue
        listed, skills = be.recorded_calls(records), be.read_skills(records)
        label = 'Last turn' if age == 1 else f'{age} turns ago'
        # An agent asked about a skill that the host read for it said that it never read it.
        lines.append(f'- {label}: {listed or "no tool calls"}' + (f'; skills read: {", ".join(skills)}' if skills else ''))
    return be.EARLIER_TOOLS_OPENING + '\n' + '\n'.join(lines) if lines else None


def turn_transcript(store, owner, conversation, message):
    """The host-observed and guest-declared records of one earlier turn, or ``[]``
    when the turn never started its transcript. Any other failure (access,
    integrity, sequence) raises, so the model context fails closed and never
    drops the list of recorded calls."""
    be = _be()
    try:
        return store.agent_records(owner['subject'], conversation, message)
    except be.ProviderDenied:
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
        return _be().turn_transcript(self.store, self.owner, self.conversation, message)


def stored_turn(store, owner, conversation, message):
    """One turn of the owner's conversation without its details, or None;
    never the whole transcript."""
    return store.history_turn(owner['subject'], conversation, message, include_details=False, required=False)


def may_message(turn):
    """ADR 0260 and its amendment of 2026-11-12: a member's turn or a routine turn can send a message,
    and so can a reply turn whose chain has fewer than AGENT_MESSAGE_HOPS replies. A room turn, a
    background job's turn or an event's turn (ADR 0316) and a turn that a message started cannot."""
    from ..agent_message_tools import AGENT_MESSAGE_HOPS
    origin = turn.get('origin')
    if origin == 'agent-reply':
        return type(turn.get('hop')) is int and turn['hop'] < AGENT_MESSAGE_HOPS
    return origin not in ('room', 'job', 'event', *_be().READ_ONLY_ORIGINS)


def run_effects():
    """The run effects of a tool kind (its ``run_effects``): by broker action name, the closed request fields of the
    action and its ``effect(service, action, request, owner, bot, run)``. The open edition has none. A malformed part
    refuses (``EditionRefused``) before any effect, and so does one that names a core action (:meth:`effect`)."""
    from ..extensions import part
    effects = part('tools', 'run_effects')
    if effects is None:
        from ..edition import open_only
        open_only('A tool kind of this edition gives no run effects.')
        return {}
    if not hasattr(effects, 'items') or any(
            type(name) is not str or not name or type(value) is not tuple
            or len(value) != 2 or type(value[0]) is not frozenset or not {'action', 'run'} <= value[0]
            or not callable(value[1]) for name, value in effects.items()):
        from ..edition import EditionRefused
        raise EditionRefused('The run effects of the tool kind are malformed.')
    return effects


def _journal_takes(action):
    from ..firecracker import node_groups
    return node_groups().effect_actions(action)
