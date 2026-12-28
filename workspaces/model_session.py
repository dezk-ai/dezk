"""Connect a trusted host channel to published model and content services.

The model process receives an immutable admitted binding from its host launcher.
This adapter performs no identity lookup in Django and exposes no guest fields.
"""
import time
from .identifiers import json_copy
import hashlib

from .alignment import (ActionReviewer, default_context, managed_agent_context,
                        managed_context, RequiredCheckDenied)
from .bot_dispatch import ROLES, grant_checked, grant_binding_fields
from .bot_effects import bounded_agent_context
from .conversations import AGENT_RECORD_LIMIT, ConversationStore, identifier
from .citation_evidence import cited_sources
from .dispatch_queue import JOB_SPEND_MICROS
from .errors import ProviderDenied
from .model_protocol import encode_context


AUTHORITY_CACHE_SECONDS = 0.2


_CORRECTION_ABSENT = object()


def _record_steering_seen(session, grant, count):
    """Track steering count observed for this grant's message when the grant identifies a message."""
    message = grant.get('message') if isinstance(grant, dict) else None
    if message is not None:
        session.__dict__.setdefault('_steering_seen', {})[message] = count


def _compaction_checked(value, prefix):
    """ADR 0290: one message identifier for each earlier turn of the prefix, after its summary pair if any, and the
    place and count of the turns that a history over the frame bound left out."""
    if (not isinstance(value, dict) or set(value) - {'omitted'} != {'turns', 'summary'}
            or type(value['summary']) is not bool or not isinstance(value['turns'], list)
            or not isinstance(prefix, dict) or not isinstance(prefix.get('messages'), list)):
        return False
    if 'omitted' in value:
        omitted = value['omitted']
        if (not isinstance(omitted, dict) or set(omitted) != {'at', 'turns'}
                or type(omitted['at']) is not int or not 0 <= omitted['at'] <= len(value['turns'])
                or type(omitted['turns']) is not int or omitted['turns'] < 1):
            return False
    try:
        for item in value['turns']:
            identifier(item)
    except ProviderDenied:
        return False
    return len(prefix['messages']) == 2 * len(value['turns']) + 1 + (2 if value['summary'] else 0)


def _steering_checked(value):
    from .conversations import MESSAGE_LIMIT, bounded_text
    if type(value) is not list or not 1 <= len(value) <= ConversationStore.MAX_STEERING_NOTES:
        return False
    for index, item in enumerate(value):
        if (not isinstance(item, dict) or not {'sequence', 'text'} <= set(item) <= {'sequence', 'text', 'spoken'}
                or item['sequence'] != index or type(item['sequence']) is not int
                or ('spoken' in item and item['spoken'] is not True)):
            return False
        try:
            bounded_text(item['text'], MESSAGE_LIMIT)
        except ProviderDenied:
            return False
    return True


def _plan_checked(value):
    """dezk-ai/dezk#363: a kept plan in the tool's bounds, with at least one open item."""
    from .kept_plan import has_open, plan_checked
    try:
        return plan_checked(value) == value and has_open(value)
    except ValueError:
        return False


def _carried_checked(value):
    """Host-observed tool calls, each followed by its result, within the carried bound."""
    from .conversation_compaction import CARRIED_BYTES
    import json
    if not isinstance(value, list) or not value or len(value) % 2:
        return False
    try:
        if len(json.dumps(value, separators=(',', ':')).encode('utf-8')) > CARRIED_BYTES + 1024:
            return False
        for call, result in zip(value[::2], value[1::2], strict=True):
            ConversationStore.agent_record(1, 'host-observed', call)
            ConversationStore.agent_record(1, 'host-observed', result)
            if (call.get('type') != 'tool_call' or call.get('preload') is True or 'programmatic_parent' in call
                    or result.get('type') != 'tool_result' or result.get('tool_call_id') != call['id']
                    or 'programmatic_parent' in result):
                return False
    except (ProviderDenied, TypeError, ValueError, KeyError):
        return False
    return True


def _roster_checked(value):
    """ADR 0260: the closed shape of a turn's roster."""
    return (type(value) is list and 0 < len(value) <= 64
            and all(type(item) is dict and set(item) == {'id', 'name'}
                    and all(type(field) is str and 0 < len(field) <= 256 for field in item.values())
                    for item in value))


class ModelSession:
    """Shared model-channel behaviour over one admitted run binding.

    A subclass supplies ``_authorize_once``, the single current admission read.
    An internal issue removed the legacy per-consumer check; ``NodeModelSession`` reads the
    shared node dispatch. This base class authorizes nothing by itself.
    """

    def __init__(self, binding, targets, call, *, statement, checker=None, checker_session=False,
                 checker_mode='advisory'):
        grant_checked(binding)
        if set(targets) != ROLES or any(targets[role]['id'] != binding['consumers'][role]['id'] for role in ROLES):
            raise ProviderDenied('Model authority placements disagree.')
        try:
            statement_context = default_context(statement)
        except ValueError as exc:
            raise ProviderDenied('Published company alignment unavailable.') from exc
        if binding['statement_version'] != statement_context['version']:
            raise ProviderDenied('Company statement version conflicts with dispatch.')
        if type(checker_session) is not bool or checker_mode not in {'advisory', 'required'}:
            raise ProviderDenied('Invalid checker-session mode.')
        if checker_mode == 'required' and not callable(checker):
            raise ProviderDenied('Required company alignment checker unavailable.')
        if checker is not None and not callable(checker):
            raise ProviderDenied('Invalid company alignment checker.')
        self.binding, self.targets, self.call = json_copy(binding), json_copy(targets), call
        self.answer_text, self.recorded_citations = '', []
        # ADR 0276 amendment of 2026-11-13: the records and answer pieces of each turn that the
        # content service acknowledged, for its finish.
        self.acknowledged = {}
        self._authorized = None
        self.statement, self.checker = json_copy(statement), checker
        self.checker_session, self.checker_mode = checker_session, checker_mode
        self.action_reviewer = (None if checker_session else ActionReviewer(
            self.statement, checker=checker, mode=checker_mode))

    def authorize(self, channel, *, fresh=False):
        if channel is not self:
            raise ProviderDenied('Unknown model channel.')
        # Between effects a pass that succeeded within the last
        # AUTHORITY_CACHE_SECONDS stands, on the scale the broker already polls,
        # so a fast provider's streamed events do not each cost an admission
        # read; every content effect asks for a fresh pass, so a retirement is
        # observed before the next effect.
        now = time.monotonic()
        cached = self._authorized
        if (not fresh and cached is not None
                and now - cached[0] < AUTHORITY_CACHE_SECONDS):
            return json_copy(cached[1])
        try:
            latest = self._authorize_once()
        except ProviderDenied:
            self._authorized = None
            raise
        self._authorized = (time.monotonic(), json_copy(latest))
        return latest

    def _authorize_once(self):
        raise ProviderDenied('Model admission is unavailable.')

    def content(self, grant, action, **values):
        current = self.authorize(self, fresh=True)
        if any(current[key] != grant[key] for key in grant_binding_fields(self.binding)):
            raise ProviderDenied('Model content binding changed.')
        # An effect may be answered by a retirement; the check that follows it
        # must see that, so no pass before the effect stands after it.
        result = self.call(self.targets['content'], {'action': action, 'run': grant['run'], **values})
        # The pass after the effect is fresh too, and no pass taken before or
        # during the effect outlives it: the next check sees any retirement.
        self.authorize(self, fresh=True)
        self._authorized = None
        return result

    def context(self, grant):
        context = self.content(grant, 'context')
        return self.managed(grant, context)

    def managed(self, grant, context):
        try:
            values = {'subject': grant['owner']['subject'], 'checker_session': self.checker_session,
                      'checker_mode': self.checker_mode}
            if self.checker is not None:
                values['checker'] = self.checker
            assembled, result = managed_context(self.statement, context, **values)
        except RequiredCheckDenied as exc:
            raise ProviderDenied('Required company alignment check denied.') from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderDenied('Company alignment context unavailable.') from exc
        return {**assembled, 'alignment': result}

    def tool_source_snapshot(self, grant):
        """Read complete tool labels from the host's admitted conversation only."""
        from .provenance import MAX_SOURCES, validate_source_record
        value = self.content(grant, 'agent.sources', schema=1)
        if (type(value) is not dict or set(value) != {'sources', 'complete'}
                or type(value['complete']) is not bool or type(value['sources']) is not list
                or len(value['sources']) > MAX_SOURCES):
            raise ProviderDenied('Invalid conversation source snapshot.')
        for source in value['sources']:
            source = validate_source_record(source)
            if source['owner'] != grant['owner']:
                raise ProviderDenied('Conversation source owner conflicts.')
        return bounded_agent_context(value)

    def agent_context(self, grant):
        checked = ModelSession._agent_context(self.content(grant, 'agent.context', schema=1), grant, True)
        _record_steering_seen(self, grant, len(checked.get('steering') or ()))
        if checked['records']:
            # ADR 0316: a later attempt of the turn starts with the calls of its earlier rounds in its work tally.
            # The whole context starts at sequence 0, and a call counted at its append is not counted again.
            tally = self._tally(grant)
            for sequence, wrapper in enumerate(checked['records']):
                tally.add(wrapper['round'], sequence, wrapper['origin'], wrapper['record'])
        return checked

    def agent_round(self, grant, start=0):
        """ADR 0024 amendment of 2026-11-13: the context of a round after a turn's first, without the
        fields that come from the earlier turns (the prefix, the base cursor and the earlier-tools note).
        Its records are those from ``start`` on; the caller holds the ones before it."""
        checked = ModelSession._agent_context(self.content(grant, 'agent.round', schema=1, **(
            {'start': start} if start else {})), grant, False, start)
        _record_steering_seen(self, grant, len(checked.get('steering') or ()))
        return checked

    def close_steering(self, grant):
        """Close further mid-turn steering for this turn's final round and return accepted notes."""
        result = self.content(grant, 'steering.close')
        if (not isinstance(result, dict) or set(result) != {'steering'}
                or (result['steering'] != [] and not _steering_checked(result['steering']))):
            raise ProviderDenied('Agent context acknowledgment conflicts.')
        _record_steering_seen(self, grant, len(result['steering']))
        return result['steering']

    @staticmethod
    def _agent_context(value, grant, whole, start=0):
        """The checked reply of ``agent.context`` (``whole``) or of ``agent.round``."""
        fields = {'generation', 'records', 'transcript_start', 'transcript_end', 'next_sequence'} | (
            {'base_cursor', 'prefix'} if whole else set())
        optional = {'bot', 'plugins', 'preload_tools', 'preload_hint_issues', 'attachments', 'host_clock',
                    'sovereignty', 'guest_hub_skills', 'skill_index', 'host_notes', 'agent_roster',
                    'agent_roster_more', 'member_turn', 'scheduled_turn', 'job_turn', 'job_deadline', 'job_spend', 'goal_run',
                    'event_turn', 'steering', 'background_questions'} | (
                        {'earlier_tools', 'compaction', 'carried', 'plan', 'memory_capture', 'question'} if whole else set())
        added = set(value) - optional - fields if isinstance(value, dict) else set()
        answers = None
        if added:
            # The answers of a connector kind may add turn context fields and check them; without answers, as in the
            # open edition, an added field refuses. Answers without the check refuse too.
            from .connector_manifest import turn_answers
            answers = turn_answers()
            if (answers is None or not added <= getattr(answers, 'CONTEXT_FIELDS', frozenset())
                    or not callable(getattr(answers, 'context_checked', None))):
                raise ProviderDenied('Agent context acknowledgment conflicts.')
        if (not isinstance(value, dict)
                or set(value) - optional - added != fields
                or 'agent_roster' in value and not _roster_checked(value['agent_roster'])
                # How many of the member's agents the roster leaves out; only with a full roster.
                or 'agent_roster_more' in value and not (
                    len(value.get('agent_roster') or ()) == 64 and type(value['agent_roster_more']) is int
                    and 0 < value['agent_roster_more'] <= 100_000)
                or 'earlier_tools' in value and (type(value['earlier_tools']) is not str
                                                 or not 0 < len(value['earlier_tools']) <= 4096)
                # The condensed tool results of the unfinished turn before, as call and result pairs.
                or 'carried' in value and not _carried_checked(value['carried'])
                # dezk-ai/dezk#363: the kept plan of an earlier turn, which has an open item.
                or 'plan' in value and not _plan_checked(value['plan'])
                # Present only when the company turned public hub install on.
                # ADR 0290: the earlier turns in the history, by message, and whether a summary starts it.
                or 'compaction' in value and not _compaction_checked(value['compaction'], value['prefix'])
                or 'guest_hub_skills' in value and value['guest_hub_skills'] is not True
                or 'host_notes' in value and value['host_notes'] is not True
                # ADR 0317: only on a turn that the member started, with the notes on the host.
                or 'memory_capture' in value and (value['memory_capture'] is not True
                                                  or value.get('member_turn') is not True or 'host_notes' not in value)
                or 'scheduled_turn' in value and value['scheduled_turn'] is not True
                or 'member_turn' in value and (value['member_turn'] is not True
                                               or 'scheduled_turn' in value or 'job_turn' in value)
                or 'job_turn' in value and value['job_turn'] is not True
                # ADR 0316: the end of a job's run time, as a clock time; only on a job's turn.
                or 'job_deadline' in value and (value.get('job_turn') is not True
                                                or type(value['job_deadline']) not in (int, float)
                                                or not 0 < value['job_deadline'] < 2**40)
                # ADR 0316: the job's spend limit, in millionths of a US dollar; only on a job's turn.
                or 'job_spend' in value and (value.get('job_turn') is not True
                                             or type(value['job_spend']) is not int
                                             or not 0 < value['job_spend'] <= JOB_SPEND_MICROS)
                or 'goal_run' in value and (value['goal_run'] is not True or value.get('job_turn') is not True)
                # ADR 0316 section 5: an outside event started this job's turn, in the member's conversation.
                or 'event_turn' in value and (value['event_turn'] is not True or value.get('job_turn') is not True
                                              or 'goal_run' in value)
                or 'steering' in value and not _steering_checked(value['steering'])
                or 'background_questions' in value and (value['background_questions'] is not True
                                                        or 'member_turn' in value)
                or whole and (type(value['base_cursor']) is not int
                              or not 1 <= value['base_cursor'] < 2 ** 63)
                or type(value['generation']) is not int
                or value['generation'] != grant['generation']
                or not isinstance(value['records'], list)
                or len(value['records']) > AGENT_RECORD_LIMIT
                or value['transcript_start'] != start
                or value['transcript_end'] != start + len(value['records'])
                or type(value['next_sequence']) is not int
                or value['next_sequence'] != value['transcript_end']):
            raise ProviderDenied('Agent context acknowledgment conflicts.')
        try:
            if any(ConversationStore.agent_record(
                    item['round'], item['origin'], item['record']) != item
                    for item in value['records']):
                raise ValueError
        except (KeyError, TypeError, ValueError, ProviderDenied) as exc:
            raise ProviderDenied('Agent context acknowledgment conflicts.') from exc
        if 'question' in value:
            # ADR 0316 amendment of 2026-12-28: only background work asks a question and waits for the answer.
            from .background_questions import question_checked
            if 'background_questions' not in value:
                raise ProviderDenied('Agent context acknowledgment conflicts.')
            value['question'] = question_checked(value['question'])
        if 'skill_index' in value:
            # Metadata rows only; the broker bounds what it renders.
            from .skill_index import checked
            checked(value['skill_index'])
        if answers is not None and answers.context_checked(value) is not True:
            raise ProviderDenied('Agent context acknowledgment conflicts.')
        if 'host_clock' in value:
            from .model_runtime_clock import host_clock_checked
            host_clock_checked(value['host_clock'])
        if 'plugins' in value:
            # ADR 0096: the registry's own shape, checked again at this seam.
            from .connector_endpoint_registry import plugins_checked
            value['plugins'] = plugins_checked(value['plugins'], grant['owner']['tenant'])
        from .tool_preload import MAX_HINT_ISSUES, checked_names
        if 'preload_tools' in value:
            value['preload_tools'] = checked_names(value['preload_tools'])
        if ('preload_hint_issues' in value and (type(value['preload_hint_issues']) is not int
                or not 0 <= value['preload_hint_issues'] <= MAX_HINT_ISSUES)):
            raise ProviderDenied('Agent context preload issues conflict.')
        if 'attachments' in value:
            from .chat_attachments import ATTACHMENTS_PER_MESSAGE, display_name
            names = value['attachments']
            try:
                if (type(names) is not list or not 1 <= len(names) <= ATTACHMENTS_PER_MESSAGE
                        or len(set(names)) != len(names) or any(display_name(name) != name for name in names)):
                    raise ValueError
            except (ProviderDenied, ValueError):
                raise ProviderDenied('Agent context attachments conflict.') from None
        return bounded_agent_context(value)

    def record_plugins(self, grant, plugins):
        """Record the company plugin revisions this turn is offered (ADR 0096)."""
        if self.content(grant, 'plugins', plugins=plugins) is not True:
            raise ProviderDenied('Offered company plugin record unavailable.')

    def record_plugin_loads(self, grant, loads):
        """Record the guest's report of which offered plugins loaded (ADR 0096)."""
        if self.content(grant, 'plugin_loads', loads=loads) is not True:
            raise ProviderDenied('Company plugin load record unavailable.')

    def record_turn_usage(self, record):
        """Record one model call's token usage under the run's current grant."""
        if self.content(self.authorize(self), 'turn.usage', record=record) is not True:
            raise ProviderDenied('Turn usage record unavailable.')

    def agent_plugin(self, grant, name, revision):
        """One offered company plugin revision with its files (ADR 0096)."""
        from .connector_endpoint_registry import plugin_checked
        value = self.content(grant, 'agent.plugin', schema=1, name=name, revision=revision)
        return plugin_checked(value, grant['owner']['tenant'], files=True)

    def agent_review(self, grant, context):
        try:
            values = {'subject': grant['owner']['subject'],
                      'checker_session': self.checker_session,
                      'checker_mode': self.checker_mode}
            if self.checker is not None:
                values['checker'] = self.checker
            assembled, result = managed_agent_context(
                self.statement, context, **values)
        except RequiredCheckDenied as exc:
            raise ProviderDenied('Required company alignment check denied.') from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderDenied('Company alignment context unavailable.') from exc
        # ADR 0290: no guest frame carries the assembled context, so the host context bound applies here.
        encode_context(assembled)
        return {
            'context': assembled,
            'alignment': result,
            'statement_version': default_context(self.statement)['version'],
        }

    def stated_context(self, context):
        """``context`` with the company statement as ``agent_review`` adds it, and no check. The broker sizes a
        request with it before the review."""
        return managed_agent_context(self.statement, context, subject=None, checker_session=True)[0]

    def agent_append(self, grant, round_number, sequence, origin, record):
        wrapper = ConversationStore.agent_record(round_number, origin, record)
        expected_digest = hashlib.sha256(
            ConversationStore.agent_record_bytes(wrapper)).hexdigest()
        result = self.content(grant, 'agent.append', schema=1, round=round_number,
                              sequence=sequence, origin=origin, record=record)
        receipt = self._agent_receipt(grant, round_number, sequence, origin, expected_digest, result)
        self._acknowledge(grant, records=sequence + 1)
        self._tally(grant).add(round_number, sequence, origin, record)
        return receipt

    WORK_TALLIES = 256

    def _tally(self, grant):
        """dezk-ai/dezk#363: the work tally of the grant's turn; the finish sends it and drops it. A turn that never finishes
        leaves its tally until the oldest of WORK_TALLIES are dropped."""
        from .work_log import WorkTally
        tallies = self.__dict__.setdefault('_work_tallies', {})
        if grant['message'] not in tallies:
            while len(tallies) >= self.WORK_TALLIES:
                tallies.pop(next(iter(tallies)))
            tallies[grant['message']] = WorkTally()
        return tallies[grant['message']]

    def summary_write(self, grant, through, text):
        """ADR 0290: store the run's conversation summary, covering its turns through ``through``."""
        result = self.content(grant, 'agent.summary', schema=1, through=through, text=text)
        if result != {'stored': True}:
            raise ProviderDenied('Conversation summary acknowledgment conflicts.')

    def memory_take(self, grant, *, ready):
        """ADR 0317: keep the turn's message for the next batch, and return the batch when it is due, else None.
        ``ready`` False only keeps the message."""
        result = self.content(grant, 'agent.memory.take', schema=1, ready=ready)
        batch = result.get('batch') if isinstance(result, dict) and set(result) == {'batch'} else False
        if batch is not None and not (
                isinstance(batch, dict) and set(batch) == {'known', 'messages'}
                and type(batch['known']) is list and all(type(entry) is str for entry in batch['known'])
                and type(batch['messages']) is list and batch['messages']
                and all(isinstance(item, dict) and set(item) == {'date', 'text'}
                        and all(type(value) is str for value in item.values()) for item in batch['messages'])):
            raise ProviderDenied('Memory capture acknowledgment conflicts.')
        return batch

    def memory_save(self, grant, facts):
        """ADR 0317: add facts to the agent's own note. Return the facts that were added."""
        return self.content(grant, 'agent.memory.save', schema=1, facts=facts)['saved']

    def plan_write(self, grant, todos):
        """dezk-ai/dezk#363: keep the turn's plan for the next turn of its conversation, or remove the kept plan.
        Return whether a plan is kept."""
        result = self.content(grant, 'agent.plan', schema=1, todos=todos)
        if result not in ({'kept': True}, {'kept': False}):
            raise ProviderDenied('Kept plan acknowledgment conflicts.')
        return result['kept']

    def question_ask(self, grant, call, questions):
        """ADR 0316 amendment of 2026-12-28: keep the question of this background turn, and return until when the turn
        waits for its member's answer, or None when it cannot ask."""
        result = self.content(grant, 'agent.question', schema=1, call=call, questions=questions)
        if (not isinstance(result, dict) or set(result) != {'until'}
                or result['until'] is not None and (type(result['until']) not in (int, float)
                                                    or not 0 < result['until'] < 2**40)):
            raise ProviderDenied('Background question acknowledgment conflicts.')
        return result['until']

    def goal_cost(self, grant, cost):
        """ADR 0316 section 8: keep what this goal run's turn cost."""
        if self.content(grant, 'agent.goal', schema=1, result=None, cost=cost) != {'recorded': True}:
            raise ProviderDenied('Goal run cost acknowledgment conflicts.')

    def note_read(self, grant, target):
        """ADR 0243 section 5: one note of the grant's member, or None."""
        return self.content(grant, 'agent.note.read', schema=1, target=target)['text']

    def note_dated(self, grant, target):
        """dezk-ai/dezk#363: an agent's own note or the profile, and for each entry ``[time, conversation]`` of its
        last change or None."""
        result = self.content(grant, 'agent.note.read', schema=1, target=target, dated=True)
        if type(result.get('dates')) is not list:
            raise ProviderDenied('Workspace note dates conflict.')
        return result['text'], result['dates']

    def note_import(self, grant, notes):
        """The one copy of a member's note files; False when it was done before."""
        return self.content(grant, 'agent.note.import', schema=1, notes=notes)['imported']

    def note_write(self, grant, target, text):
        self.content(grant, 'agent.note.write', schema=1, target=target, text=text)

    def agent_answer(self, grant, round_number, sequence, answer_sequence, text):
        """Store one text piece as its transcript record and answer chunk in one effect."""
        wrapper = ConversationStore.agent_record(round_number, 'host-observed', {
            'type': 'message', 'role': 'assistant', 'content': text})
        expected_digest = hashlib.sha256(ConversationStore.agent_record_bytes(wrapper)).hexdigest()
        result = self.content(grant, 'agent.answer', schema=1, round=round_number, sequence=sequence,
                              answer_sequence=answer_sequence, text=text)
        receipt = self._agent_receipt(grant, round_number, sequence, 'host-observed', expected_digest, result)
        self._acknowledge(grant, records=sequence + 1, pieces=answer_sequence + 1)
        self.answer_text += text
        return receipt

    def _acknowledge(self, grant, *, records=0, pieces=0):
        if grant.get('message') is None:
            return  # A grant without a message names no turn to count for.
        counts = self.__dict__.setdefault('acknowledged', {}).setdefault(grant['message'], {'records': 0, 'pieces': 0})
        counts['records'], counts['pieces'] = max(counts['records'], records), max(counts['pieces'], pieces)

    @staticmethod
    def _agent_receipt(grant, round_number, sequence, origin, expected_digest, result):
        fields = {'schema', 'message', 'generation', 'round', 'sequence',
                  'transcript_end', 'origin', 'record_digest'}
        if (not isinstance(result, dict) or set(result) != fields or result['schema'] != 1
                or result['message'] != grant['message']
                or result['generation'] != grant['generation']
                or result['round'] != round_number or result['sequence'] != sequence
                or result['transcript_end'] != sequence + 1 or result['origin'] != origin
                or not isinstance(result['record_digest'], str)
                or len(result['record_digest']) != 64
                or result['record_digest'] != expected_digest
                or any(character not in '0123456789abcdef'
                       for character in result['record_digest'])):
            raise ProviderDenied('Agent transcript acknowledgment conflicts.')
        return result

    def record_alignment(self, grant, round_number, result):
        """Expose the exact reviewed prompt-check result in the owner's private history."""
        if self.content(grant, 'alignment', round=round_number, result=result) is not True:
            raise ProviderDenied('Company alignment record acknowledgment unavailable.')

    def record_source(self, grant, sequence, source):
        """Retain one host-observed connector read for this turn under ADR 0035.

        The host performed the read, so this is evidence of what the turn saw and
        never a model claim. An answer may cite only what is recorded here.
        """
        if self.content(grant, 'source', sequence=sequence, source=source) is not True:
            raise ProviderDenied('Connector source record acknowledgment unavailable.')
        citation = source.get('citation')
        if isinstance(citation, str) and citation not in self.recorded_citations:
            self.recorded_citations.append(citation)

    def append(self, grant, sequence, text):
        if self.content(grant, 'append', sequence=sequence, text=text) != sequence:
            raise ProviderDenied('Answer persistence acknowledgment conflicts.')
        self._acknowledge(grant, pieces=sequence + 1)
        self.answer_text += text

    def cited(self):
        """The recorded citations the visible answer names, in the order they were read."""
        return cited_sources(self.answer_text, self.recorded_citations)

    def finish(self, grant, outcome, *, clarification=False, clarification_questions=None, stopped=None, set_aside=None,
               working=None, failure=None, corrected=_CORRECTION_ABSENT, context=None, context_tokens=None,
               restarted=False):
        if corrected is not _CORRECTION_ABSENT and (outcome != 'round_limit' or type(corrected) is not bool):
            raise ProviderDenied('Invalid correction terminal.')
        if clarification_questions is not None and (outcome != 'completed' or clarification is not True):
            raise ProviderDenied('Invalid clarification terminal.')
        if outcome == 'completed':
            cited = self.cited()
            if cited and self.content(grant, 'citations', citations=cited) is not True:
                raise ProviderDenied('Citation claim acknowledgment unavailable.')
        finish = {'outcome': outcome}
        if corrected is not _CORRECTION_ABSENT:
            finish['corrected'] = corrected
        if outcome == 'completed' and clarification:
            # ADR 0097: the turn ended by asking the member a question.
            finish['clarification'] = True
            if clarification_questions is not None:
                finish['clarification_questions'] = clarification_questions
        if outcome == 'completed' and stopped in ('time', 'rounds', 'repeats', 'corrections'):
            # ADR 0131: the answer came from the turn's final round; Or from the round
            # that the repeated-work guard made final; Or after the correction limit.
            finish['stopped'] = stopped
        if outcome in ('completed', 'failed') and type(set_aside) is int and set_aside > 0:
            # ADR 0068 amendment 2026-10-14: the first chunks were written before
            # the host's correction round and are shown apart from the answer;
            # On a failed turn too.
            finish['set_aside'] = set_aside
            if restarted is True:
                # The set-aside pieces were written before a broken reply stream, and the
                # round started the answer again.
                finish['restarted'] = True
        if outcome == 'completed' and type(working) is int and working > 0:
            # The first chunks are working text from rounds before the answer's last round.
            finish['working'] = working
        if outcome == 'completed' and type(context) is int:
            # How full the turn's history was, in percent of its compaction threshold.
            finish['context'] = context
            if isinstance(context_tokens, dict):
                # The tokens behind the percent, for the context pill.
                finish['context_tokens'] = context_tokens
        if outcome == 'failed' and type(failure) is str:
            # The diagnostics catalog code of the failure, so a room can say why.
            finish['failure'] = failure
        if outcome in ('completed', 'round_limit') and grant.get('message') in getattr(self, 'acknowledged', {}):
            # ADR 0276 amendment of 2026-11-13: what the content service acknowledged before its disk
            # flush; a finish that does not find it stored refuses, also after a content service restart.
            finish['acknowledged'] = dict(self.acknowledged[grant['message']])
        if (outcome == 'completed' and stopped is None
                and grant.get('message') in getattr(self, '_steering_seen', {})):
            finish['steering_seen'] = self._steering_seen[grant['message']]
        tally = self.__dict__.get('_work_tallies', {}).get(grant.get('message'))
        if tally is not None and tally.counts:
            # dezk-ai/dezk#363: the turn's tool calls for its work log entry, so the content service does not read the transcript.
            finish['work'] = tally.value()
        if self.content(grant, 'finish', **finish) is not True:
            raise ProviderDenied('Answer terminal acknowledgment unavailable.')
        self.__dict__.get('_work_tallies', {}).pop(grant.get('message'), None)
