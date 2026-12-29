"""Alignment, sources, citations, plugins, provenance, finish, feedback, and usage."""

from contextlib import ExitStack
import hashlib
import json

from ..citation_evidence import citation_details, has_unread_citations
from ..connector_completion import silent_run
from ..conversation_records import ConversationOperation as Op
from ..conversation_validators import (
    ACTION_HISTORY_LIMIT,
    ACTION_TEXT_LIMIT,
    ALIGNMENT_ROUND_LIMIT,
    BROWSER_MARKDOWN_LINK,
    CONTEXT_PERCENT_LIMIT,
    FEEDBACK_COMMENT_LIMIT,
    FEEDBACK_RATINGS,
    FINISH_KINDS,
    PLAIN_URL,
    SOURCE_LIMIT,
    _CORRECTION_ABSENT,
    alignment_checked,
    browser_link_key,
    citations_checked,
    clarification_alert_preview,
    context_tokens_checked,
    identifier,
    plugin_loads_checked,
    plugins_checked,
    published_answer,
    source_checked,
    turn_usage_checked,
    verification_checked,
)
from ..errors import ProviderDenied
from ..model_follow_through import ROUTINE_RESULT
from ..tool_provenance import BROWSER_NAVIGATE_TOOLS, BROWSER_TOOL_NAMES, browser_page_result
from . import _conv


class EvidenceFinishMixin:
    """Turn evidence records, action/provenance views, finish verification, feedback, and usage."""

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
    def action_summary(wrapper, *, _views=None):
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
        if _views is None:
            from ..extensions import part
            views = part('tools', 'action_views')
        else:
            views = _views
        if views and name in views:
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
        from ..provenance import MAX_SOURCES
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
        from ..extensions import part
        views = part('tools', 'action_views')
        action_views = views if views is not None else False
        records = self.agent_records_with_cipher(cipher, subject, conversation, message)
        summaries, labels = [], {}
        for wrapper in records:
            record = wrapper['record']
            if wrapper['origin'] == 'host-observed' and record['type'] == 'provenance_source':
                labels[record['tool_call_id']] = record
                continue
            summary = self.action_summary(wrapper, _views=action_views)
            if summary is None:
                continue
            label = labels.pop(record['tool_call_id'], None) if record['type'] == 'tool_result' else None
            if label is not None and wrapper['origin'] == 'host-observed' and label['name'] == record['name']:
                summary['provenance'] = self.provenance_summary(label)
            summaries.append(summary)
        # A long turn keeps its first and its last steps, so the owner sees how it ended.
        # Preserve the newest accepted todo_list call from the middle if the tail has none
        # so the live plan progress stays visible past ACTION_HISTORY_LIMIT actions.
        omitted = max(0, len(summaries) - ACTION_HISTORY_LIMIT)
        if omitted:
            head = ACTION_HISTORY_LIMIT // 2
            bridge = summaries[head - 1]
            tail = summaries[head + omitted:]

            def _accepted_todo(items, later_items):
                refused = set()
                for entry in reversed(items + later_items):
                    if entry.get('name') != 'todo_list':
                        continue
                    try:
                        payload = json.loads(entry.get('text', ''))
                    except (ValueError, TypeError):
                        continue
                    if entry.get('type') != 'tool_call' and isinstance(payload, dict) and payload.get('error') and entry.get('call_id'):
                        refused.add(entry['call_id'])
                for idx in range(len(items) - 1, -1, -1):
                    entry = items[idx]
                    if entry.get('name') != 'todo_list' or entry.get('type') != 'tool_call':
                        continue
                    if entry.get('call_id') and entry['call_id'] in refused:
                        continue
                    try:
                        payload = json.loads(entry.get('text', ''))
                    except (ValueError, TypeError):
                        continue
                    if isinstance(payload, dict) and isinstance(payload.get('todos'), list):
                        return idx
                return None

            middle_with_old_bridge = summaries[head - 1:head + omitted]
            todo_idx = _accepted_todo(middle_with_old_bridge, tail) if _accepted_todo(tail, []) is None else None
            if todo_idx is not None:
                # Shorten head by one so the full trailing window remains intact.
                kept_bridge = ({**summaries[head - 2], 'omitted_after': todo_idx}
                               if todo_idx > 0 else summaries[head - 2])
                after_todo = omitted - todo_idx
                kept_todo = ({**middle_with_old_bridge[todo_idx], 'omitted_after': after_todo}
                             if after_todo > 0 else middle_with_old_bridge[todo_idx])
                summaries = summaries[:head - 2] + [kept_bridge, kept_todo] + tail
            else:
                summaries = summaries[:head - 1] + [{**bridge, 'omitted_after': omitted}] + tail
        return summaries

    def connector_health(self, cipher, subject, conversation, message):
        """Return closed outcomes from host-observed connector tool results only."""
        from ..connector_tools import no_text_note
        conv = _conv()
        note, details = no_text_note(), conv.connector_read_details()
        row = self.records.execute(Op.AGENT_TURN_EXISTS_SELECT,
            (subject, conversation, message)).fetchone()
        if row is None:
            return []
        health, outcomes = [], conv.connector_health_outcomes()
        for wrapper in self.agent_records_with_cipher(cipher, subject, conversation, message):
            record = wrapper['record']
            if wrapper['origin'] != 'host-observed' or record['type'] != 'tool_result':
                continue
            if record['name'] in conv.provider_read_tools():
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
               clarification_questions=None, stopped=None, set_aside=None, working=None, failure=None,
               corrected=_CORRECTION_ABSENT, acknowledged=None, steering_seen=None, context=None, context_tokens=None,
               restarted=False, work=None):
        with self.record_scope():
            return self._finish(subject, conversation, message, outcome, clock=clock,
                                clarification=clarification, clarification_questions=clarification_questions,
                                stopped=stopped, set_aside=set_aside, working=working,
                                restarted=restarted,
                                failure=failure, acknowledged=acknowledged, steering_seen=steering_seen,
                                context=context, context_tokens=context_tokens, corrected=corrected, work=work)

    def _finish(self, subject, conversation, message, outcome, *, clock=None, clarification=False,
                clarification_questions=None, stopped=None, set_aside=None, working=None, failure=None,
                corrected=_CORRECTION_ABSENT, acknowledged=None, steering_seen=None, context=None, context_tokens=None,
                restarted=False, work=None):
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
        if clarification_questions is not None:
            if not clarification or outcome != 'completed':
                raise ProviderDenied('Invalid clarification terminal.')
            from ..hermes_clarification import validate_clarification_questions
            clarification_questions = validate_clarification_questions(clarification_questions)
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
            from ..denials import CATALOG
            if failure not in CATALOG or outcome != 'failed':
                raise ProviderDenied('Invalid failure terminal.')
        # How full a completed turn's history was, in percent of its compaction threshold.
        if steering_seen is not None and (outcome != 'completed' or type(steering_seen) is not int or steering_seen < 0):
            raise ProviderDenied('Invalid steering acknowledgment.')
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
            if steering_seen is not None and len(
                    self.records.execute(Op.STEER_SELECT, (subject, conversation, message)).fetchall()) > steering_seen:
                # The service RPC carries only the code across, never this text; the broker reads the code.
                from ..denials import diagnostic
                pending = ProviderDenied('Steering pending.')
                pending.diagnostic = diagnostic('member-steering')
                raise pending
            asked = self.asked_member(subject, conversation, message)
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
            if clarification_questions is not None:
                self.write(cipher, subject, conversation, message, 'clarification', 0,
                           {'questions': clarification_questions})
            self.write(cipher, subject, conversation, message, 'terminal', 0, value)
            self._write_work_entry(cipher, subject, conversation, message, user, outcome, chunks, set_aside, working,
                                   work, clock=clock)
            if (outcome == 'completed' and user.get('origin') == 'schedule' and silent_run(published_answer(
                    {'chunks': chunks, 'set_aside': set_aside or 0, 'working': working or 0}))):
                # ADR 0313 amendment: a content-free record for the routine list, which holds no conversation key.
                self.record_activity(subject, 'routine.quiet', 'nothing-to-report', conversation, message)
            preview = clarification_alert_preview(answer) if clarification else None
            if preview:
                self.record_activity(subject, 'turn.clarification', 'asked', conversation, message)
                self.records.execute(Op.FINISH_INSERT,
                                (self._last_activity_id, preview))
            if asked:
                self.close_question(subject, conversation, message)
            state = {'completed': 'successful', 'unverified': 'unverified', 'failed': 'failed',
                     'canceled': 'canceled', 'round_limit': 'limit-reached'}[outcome]
            if outcome == 'completed':
                state = 'limit-reached' if stopped else 'waiting-input' if preview else 'successful'
            self.observe_turn(subject, conversation, message, state)

    def _write_work_entry(self, cipher, subject, conversation, message, user, outcome, chunks, set_aside, working,
                          tally, *, clock=None):
        """dezk-ai/dezk#363: the turn's work log entry beside its terminal. ``tally`` holds the tool calls that the model session
        appended for the turn (None for none), so the finish does not read the transcript again. The answer line is
        the published answer of a completed turn only."""
        from ..work_log import work_entry
        answer = (published_answer({'chunks': chunks, 'set_aside': set_aside or 0, 'working': working or 0})
                  if outcome == 'completed' else None)
        try:
            entry = work_entry(tally, origin=user.get('origin'), outcome=outcome, answer=answer,
                               at=None if clock is None else clock())
        except ValueError as exc:
            raise ProviderDenied('Invalid work entry.') from exc
        self.write(cipher, subject, conversation, message, 'work', 0, entry)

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
            updated_at = _conv().time.time() if clock is None else clock()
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
        recorded_at = _conv().time.time() if clock is None else clock()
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
