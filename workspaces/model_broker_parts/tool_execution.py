"""Round/aside/usage helpers, file steps, concurrent read execution, and host tool call lifecycle."""

from . import _mb


class ToolExecutionMixin:
    """Domain mixin for finish flags, file steps, prepared/staged tool calls, and programmatic reads."""

    def _set_aside(self, grant, round_number, prior, answer_sequence, answer='', *, corrected=False):
        """The finish flag for the answer chunks written before the turn's latest
        correction round, or none (ADR 0068 amendment 2026-10-14).

        ``corrected`` is the caller's read of the latest correction round, or False to read it here."""
        if corrected is False:
            corrected = self.ledger.last_continuation(grant, round_number)
        if corrected is None:
            return {}
        earlier = sum(1 for item in prior if item['origin'] == 'host-observed'
                      and item['record']['type'] == 'message'
                      and item['round'] <= corrected)
        return {'set_aside': earlier} if 0 < earlier < answer_sequence else {}

    def _restart_aside(self, flags, answer_sequence):
        """Owner, 2026-11-19: the finish flags with the answer pieces written before a broken
        reply stream set aside as an interrupted draft, when the restarted reply wrote text after them.
        A correction later in the turn sets aside more, and its draft stays a correction draft."""
        restart = self.answer_restart
        if restart is None or not 0 < restart < answer_sequence or flags.get('set_aside', 0) > restart:
            return flags
        return {**flags, 'set_aside': restart, 'restarted': True}

    def _failure(self):
        """The finish flag that names why a failed turn failed, a code of the
        diagnostics catalog and never provider content, or none."""
        from ..denials import CATALOG
        code = self.last_diagnostic.get('code') if isinstance(self.last_diagnostic, dict) else None
        return {'failure': code} if code in CATALOG else {}

    @staticmethod
    def _working(prior, answer_sequence):
        """The finish flag for the answer chunks written in rounds before
        the round that wrote the answer's last text, or none. A room post and an
        agent reply publish only the text after them; the chat page keeps all."""
        rounds = [item['round'] for item in prior if item['origin'] == 'host-observed'
                  and item['record']['type'] == 'message']
        if len(rounds) < answer_sequence:
            earlier = len(rounds)  # This round wrote text: the earlier rounds are working text.
        else:
            earlier = sum(1 for number in rounds if number < max(rounds, default=0))
        return {'working': earlier} if 0 < earlier < answer_sequence else {}

    def _round_reservation(self, metadata, input_bound, reserve, *, grant=None):
        """The audit reservation for one model call, with the fields of the turn's round terms and route."""
        reservation = {'action': 'reserve', 'metadata': metadata}
        observer = getattr(self.ledger, 'call_observer', None) if grant is not None else None
        if observer is not None:
            # docs/editions.md: an extension that observes the model calls adds its own fields.
            fields = observer.reservation_fields(self, grant, metadata)
            if type(fields) is not dict or fields.keys() & reservation.keys():
                from ..edition import EditionRefused
                raise EditionRefused('The call observer part is malformed.')
            reservation.update(fields)
        # docs/editions.md: the round terms and the route of the turn add their own fields (an extension's; the
        # open edition has neither, so its reservation has only the metadata).
        terms = self.round_limits
        if terms is not None:
            reservation.update(terms.reservation_fields(self.profile.model, input_bound, reserve))
        policy = getattr(self, 'turn_route', None)
        if policy is not None:
            reservation.update(policy.reservation_fields())
        return reservation

    def _acknowledge_retirement(self, grant, request, frame):
        # Primary source and the audit sink already answered. A failure of
        # this local retention marker must not replace their completed result.
        mb = _mb()
        try:
            self.ledger.acknowledge_audit(grant, request, frame)
        except Exception as error:
            mb.logging.getLogger(mb.__name__).warning(
                'Model retirement acknowledgement remains pending: %s', type(error).__name__)

    def _deliver_observations(self, owner):
        # docs/editions.md: an extension's call observer gives its pending records to the audit.
        observer = getattr(self.ledger, 'call_observer', None)
        if observer is not None:
            observer.delivered(owner, self.audit, self.ledger)

    def _record_turn_usage(self, event, usage, cache=None):
        """docs/editions.md decision 2g: give one model call's tokens to the open per-turn usage record, with the company's
        own rate of the model when it set one. The record is an estimate for the line under the answer, not an
        audit, so a failed write is logged and the turn goes on. Nothing happens without the record."""
        mb = _mb()
        if getattr(self, 'side_spend', None) is not None and usage is not None:
            self.side_spend.side(usage, cache)
        if self.turn_usage is None or usage is None:
            return
        record = {'event': event, 'model': self.profile.model, 'usage': dict(usage)}
        if cache is not None:
            record['cache'] = dict(cache)
        rates = (self.turn_rates or {}).get(self.profile.model)
        if rates is not None:
            record['rates'] = dict(rates)
        try:
            self.turn_usage(record)
        except Exception as error:
            mb.logging.getLogger(mb.__name__).warning('Turn usage record not written: %s', type(error).__name__)

    def _reservation_refused(self, exc, round_number):
        """A reservation that the round terms read as refused makes no provider call; the turn records the terms'
        diagnostic and failure. With no terms, nothing is read."""
        terms = self.round_limits
        refusal = None if terms is None else terms.refusal(exc)
        if refusal is None:
            return False
        diagnostic, failure = refusal
        self.last_diagnostic = diagnostic
        self.last_failure = {**failure, 'round': round_number}
        return True

    def guest_file_step(self, channel, request, stage, payload, method):
        """Advance one step ``method`` of an outstanding file call that the guest streams. docs/editions.md (amendment of
        2026-11-26): the step, its tool names and their executor types come from the tool kind that adds the step
        (its ``file_steps``). A step that no kind adds is refused (``NotOffered``) before any read of the round; the
        open edition adds none."""
        from ..extensions import NotOffered, registry
        step = next((kind['file_steps'][method] for kind in registry('tools').entries()
                     if method in kind.get('file_steps', {})), None)
        if step is None:
            raise NotOffered()
        return self._file_step(channel, request, stage, payload, step['tools'], method, step['refusal'],
                               executor=step['executor'])

    def file_show_step(self, channel, request, stage, payload):
        """Advance one current-round file.show or ADR 0238 image preparation."""
        return self._file_step(channel, request, stage, payload, ('file.show', 'vision_analyze'), 'step',
                               'Tool is not file.show.')

    def room_skill_step(self, channel, request, stage, payload):
        """ADR 0292: advance one current-round room.skill.run streamed through the room computer."""
        return self._file_step(channel, request, stage, payload, ('room.skill.run',), 'room_skill_step',
                               'Tool is not room.skill.run.')

    def _file_step(self, channel, request, stage, payload, name, method, refusal, executor=None):
        """Run one step of an outstanding guest-called file call of the current round. ``executor(name)`` gives the
        executor type of a tool that a tool kind adds."""
        mb = _mb()
        mb.validate_tool_call(request)
        grant = self.check(channel)
        records = self._turn_context(grant)['records']
        if not records or records[-1].get('round') != request['round']:
            raise mb.ProviderDenied('Tool call is not in the current round.')
        outstanding_calls = self._outstanding(records)
        outstanding = [(wire['id'], wire['name'], wire['arguments'])
                       for call in outstanding_calls for wire in (self._bridge_call(call),)]
        mb.validate_tool_call(request, outstanding=outstanding)
        call = next(item for item in outstanding_calls if item['id'] == request['call_id'])
        call = self._semantic_call(call)
        if call['name'] not in name:
            raise mb.ProviderDenied(refusal)
        entry = (self.host_tools or {}).get(call['name'])
        served = getattr(entry.get('execute'), '__self__', None) if entry else None
        # ADR 0145: file.show uses the copy frames too. docs/editions.md: a tool kind's copy tool names its executor type.
        if call['name'] in ('file.show', 'vision_analyze'):
            from ..shown_files import FileShowToolExecutor as expected
        elif call['name'] == 'room.skill.run':
            from ..room_file_tools import RoomSkillToolExecutor as expected
        elif executor is not None:
            expected = executor(call['name'])
        else:
            raise mb.ProviderDenied('File copy executor unavailable.')
        if not isinstance(served, expected) or entry['execution'] != 'guest-called':
            raise mb.ProviderDenied('File copy executor unavailable.')
        result = getattr(served, method)(self._effect_grant(grant), call, stage, payload)
        self.check(channel, grant)
        return result

    def is_concurrent_read_host_tool(self, name):
        """Whether a guest-called host tool explicitly opted in as a pure, side-effect-free,
        thread-safe read whose RPC may overlap sibling reads before committing in call order."""
        mb = _mb()
        entry = (self.host_tools or {}).get(name)
        if entry is None or entry['execution'] != 'guest-called':
            return False
        if entry.get('concurrent_read') is not True:
            return False
        if name in mb.BROWSER_TOOL_NAMES or name == mb.AGENT_MESSAGE_TOOL:
            return False
        if callable(entry.get('result_file')):
            return False
        return True

    def prepare_tool_call(self, channel, request):
        """Validate and admit one guest-called host tool on the event loop before threaded execution."""
        mb = _mb()
        if not callable(self.agent_context) or not callable(self.agent_append):
            raise mb.ProviderDenied('Model v2 content path unavailable.')
        mb.validate_tool_call(request)
        grant = self.check(channel)
        if request['round'] >= self.turn_round_limit(grant):
            from ..denials import NoEffectDiagnosticDenied
            raise NoEffectDiagnosticDenied('tool-round-limit')
        from ..denials import NoEffectDiagnosticDenied
        context = self._turn_context(grant)
        records = context['records']
        round_number = request['round']
        rounds = [wrapper.get('round') for wrapper in records]
        if not rounds or rounds[-1] != round_number:
            raise NoEffectDiagnosticDenied('tool-call-unavailable')
        replayed = self._replayed_tool_result(records, request)
        if replayed is not None:
            return replayed
        outstanding_calls = self._outstanding(records)
        if not any(call['id'] == request['call_id'] for call in outstanding_calls):
            raise NoEffectDiagnosticDenied('tool-call-unavailable')
        outstanding = [(wire['id'], wire['name'], wire['arguments'])
                       for call in outstanding_calls
                       for wire in (self._bridge_call(call),)]
        mb.validate_tool_call(request, outstanding=outstanding)
        call = next(item for item in outstanding_calls if item['id'] == request['call_id'])
        wire_call = self._bridge_call(call)
        execution_call = call
        entry = (self.host_tools or {}).get(execution_call['name'])
        bot = self._bot_record(context)
        bot_tools = mb._bot_tools(bot)
        if entry is None or entry['execution'] != 'guest-called':
            raise NoEffectDiagnosticDenied('tool-not-admitted')
        if ('bridge_name' in call and not self._bot_admits_host_tool(
                execution_call['name'], None if bot_tools is None else set(bot_tools))):
            raise NoEffectDiagnosticDenied('tool-not-admitted')
        self.ledger.host_result_admissible(grant, request, call['id'])
        semantic = self._semantic_call(execution_call)
        from ..model_protocol import coerced_arguments
        declared = ((entry.get('declaration') or {}).get('function') or {}).get('parameters')
        coerced = {**semantic, 'arguments': coerced_arguments(semantic.get('arguments'), declared)}
        if (getattr(self, '_read_only_turn', False) and entry.get('programmatic_read') is not True
                and not (coerced['name'] == mb.AGENT_MESSAGE_TOOL and getattr(self, '_read_only_messages', False))):
            raise NoEffectDiagnosticDenied('tool-not-admitted')
        if self.observations is not None:
            self.observations.require(grant['generation'], entry['observation_class'])
        return {'type': 'prepared', 'grant': grant, 'effect_grant': self._effect_grant(grant),
                'call': call, 'wire_call': wire_call, 'entry': entry, 'execution_call': execution_call,
                'coerced_call': coerced, 'round': round_number, 'request': request['request']}

    def execute_prepared_tool_call(self, prepared, *, cancelled=None, whole=None):
        """Execute a prepared read-only host tool RPC in a worker thread with no broker mutation.

        With ``whole`` (a dict), an oversized result (>32 KiB) returns a preview and stores the
        whole result in ``whole['result_file']`` via ``oversized_result_file()``, matching serial
        ``_execute_host_tool()`` instead of discarding the result."""
        mb = _mb()
        if cancelled is not None and cancelled.is_set():
            return {'cancelled': True}
        entry = prepared['entry']
        coerced = prepared['coerced_call']
        try:
            content = entry['execute'](
                prepared['effect_grant'],
                {'request': prepared['request'], 'round': prepared['round']},
                mb.deepcopy(coerced))
        except mb.ProviderDenied as exc:
            from ..connector_tools import ConnectorArgumentsDenied
            if not entry.get('recover_invalid_arguments') or not isinstance(exc, ConnectorArgumentsDenied):
                raise
            # Return the refusal error without mutating self.argument_refusals in the worker thread;
            # commit_prepared_tool_call records it serially in call order only if the batch commits.
            return {'argument_error': exc}
        except Exception as exc:
            raise mb.ProviderDenied('Host tool execution unavailable.') from exc
        if cancelled is not None and cancelled.is_set():
            return {'cancelled': True}
        try:
            oversize = isinstance(content, str) and len(content.encode('utf-8')) > mb.MAX_RECORD_BYTES
        except UnicodeError:
            oversize = False
        result_file = None
        if oversize:
            from ..browser_console import browser_refusal
            offered = (mb.oversized_result_file(
                coerced['name'], f"{prepared['request']}:{prepared['call']['id']}", content)
                if whole is not None else None)
            if offered is not None:
                content, result_file = offered
            else:
                content = browser_refusal(
                    f'The {coerced["name"]} call ran, but its result was larger than '
                    f'{mb.MAX_RECORD_BYTES // 1024} KiB, so it was not kept. If the call changed something, '
                    'check that before you do it again. Ask for less: a smaller max, a shorter period or '
                    'one part of the page.', ran=True)
        try:
            content = mb.validate_text(content, mb.MAX_RECORD_BYTES)
        except mb.ProviderDenied as exc:
            raise mb.ProviderDenied('Host tool result invalid.') from exc
        outcome = {'content': content, 'invalid_arguments': False}
        if result_file is not None:
            if whole is not None:
                whole['result_file'] = result_file
            outcome['result_file'] = result_file
        return outcome

    def commit_prepared_tool_call(self, channel, request, prepared, executed, saved=None):
        """Record one executed read-only host tool durably on the event loop in exact call order."""
        mb = _mb()
        grant = prepared['grant']
        self.check(channel, grant)
        round_number = prepared['round']
        records = self._turn_context(grant)['records']
        observed = [(wire['id'], wire['name']) for item in records
                    if item.get('round') == round_number and item['record']['type'] == 'tool_call'
                    for wire in (self._bridge_call(item['record']),)]
        resolved = [item['record']['tool_call_id'] for item in records
                    if item.get('round') == round_number and item['record']['type'] == 'tool_result']
        if 'argument_error' in executed:
            content = self._argument_correction(prepared['execution_call']['name'], executed['argument_error'])
            invalid_arguments = True
        else:
            content = executed['content']
            invalid_arguments = executed['invalid_arguments']
            if not invalid_arguments:
                self._note_refused_result(prepared['coerced_call']['name'], content)
                content = mb.repeat_skill_view(records, self._semantic_call(prepared['execution_call']), content)
        staged = {'type': 'staged', 'grant': grant, 'call': prepared['call'], 'wire_call': prepared['wire_call'],
                  'entry': prepared['entry'], 'execution_call': prepared['execution_call'], 'content': content,
                  'invalid_arguments': invalid_arguments, 'observed': observed, 'resolved': resolved,
                  'records': records, 'round': round_number, 'result_file': executed.get('result_file')}
        return self.finish_tool_call(channel, request, staged, saved)

    def call_tool(self, channel, request):
        """Serve one guest-called host tool; a whole-result file is not offered."""
        staged = self.stage_tool_call(channel, request)
        if staged.get('type') == 'tool_result':
            return staged
        return self.finish_tool_call(channel, request, staged, saved)

    def stage_tool_call(self, channel, request):
        """Run one guest-called host tool for an outstanding call of the latest round.

        The guest's loop decides to run the tool; the host still reviewed the call when
        it was observed, executes it under its own grant, records the result
        as host-observed, and returns the closed result event. The next round then
        holds that result durably, so the guest neither supplies nor can forge it.
        """
        mb = _mb()
        if not callable(self.agent_context) or not callable(self.agent_append):
            raise mb.ProviderDenied('Model v2 content path unavailable.')
        mb.validate_tool_call(request)
        grant = self.check(channel)
        if request['round'] >= self.turn_round_limit(grant):
            from ..denials import NoEffectDiagnosticDenied
            raise NoEffectDiagnosticDenied('tool-round-limit')
        from ..denials import NoEffectDiagnosticDenied
        context = self._turn_context(grant)
        records = context['records']
        round_number = request['round']
        rounds = [wrapper.get('round') for wrapper in records]
        if not rounds or rounds[-1] != round_number:
            raise NoEffectDiagnosticDenied('tool-call-unavailable')
        replayed = self._replayed_tool_result(records, request)
        if replayed is not None:
            # The guest lost the reply and asked again: answer from the durable
            # result without running the tool a second time.
            return replayed
        outstanding_calls = self._outstanding(records)
        if not any(call['id'] == request['call_id'] for call in outstanding_calls):
            raise NoEffectDiagnosticDenied('tool-call-unavailable')
        outstanding = [(wire['id'], wire['name'], wire['arguments'])
                       for call in outstanding_calls
                       for wire in (self._bridge_call(call),)]
        mb.validate_tool_call(request, outstanding=outstanding)
        call = next(item for item in outstanding_calls if item['id'] == request['call_id'])
        wire_call = self._bridge_call(call)
        execution_call = call
        entry = (self.host_tools or {}).get(execution_call['name'])
        bot = self._bot_record(context)
        bot_tools = mb._bot_tools(bot)
        if entry is None or entry['execution'] != 'guest-called':
            raise NoEffectDiagnosticDenied('tool-not-admitted')
        if ('bridge_name' in call and not self._bot_admits_host_tool(
                execution_call['name'], None if bot_tools is None else set(bot_tools))):
            raise NoEffectDiagnosticDenied('tool-not-admitted')
        observed = [(wire['id'], wire['name']) for item in records
                    if item.get('round') == round_number and item['record']['type'] == 'tool_call'
                    for wire in (self._bridge_call(item['record']),)]
        resolved = [item['record']['tool_call_id'] for item in records
                    if item.get('round') == round_number and item['record']['type'] == 'tool_result']
        # The ledger must be able to record this result before the tool runs.
        self.ledger.host_result_admissible(grant, request, call['id'])
        invalid_arguments = False
        # ADR 0129 amendment (2026-12-19): a guest that can save a whole result gets one that the record cannot
        # hold, in place of a refusal that kept none of it.
        whole = {} if request.get('result_files') == 1 else None
        try:
            content = self._execute_host_tool(
                grant, {'request': request['request'], 'round': round_number}, execution_call, whole=whole)
        except mb.ProviderDenied as exc:
            from ..connector_tools import ConnectorArgumentsDenied
            if not entry.get('recover_invalid_arguments') or not isinstance(exc, ConnectorArgumentsDenied):
                raise
            # The family executor validated before calling the connector service.
            # Return a durable no-effect result so the model can repair its call.
            content = self._argument_correction(execution_call['name'], exc)
            invalid_arguments = True
        if not invalid_arguments:
            content = mb.repeat_skill_view(records, self._semantic_call(execution_call), content)
        self.check(channel, grant)
        # ADR 0129: a truncated MCP read's whole text, offered as a workspace
        # file before the result is recorded; the host authors the note.
        take = entry.get('result_file')
        result_file = take(call['id']) if callable(take) and not invalid_arguments else None
        if result_file is None and whole:
            result_file = whole['result_file']
        return {'type': 'staged', 'grant': grant, 'call': call, 'wire_call': wire_call, 'entry': entry,
                'execution_call': execution_call, 'content': content, 'invalid_arguments': invalid_arguments,
                'observed': observed, 'resolved': resolved, 'records': records, 'round': round_number,
                'result_file': result_file}

    def finish_tool_call(self, channel, request, staged, saved=None):
        """Record and answer a staged call. ``saved`` is the workspace path the
        guest wrote the offered file to, False when an offer failed, and None
        when no file was offered."""
        mb = _mb()
        grant, call, wire_call, entry = staged['grant'], staged['call'], staged['wire_call'], staged['entry']
        execution_call, content = staged['execution_call'], staged['content']
        invalid_arguments, observed, resolved = staged['invalid_arguments'], staged['observed'], staged['resolved']
        records, round_number = staged['records'], staged['round']
        if staged.get('result_file') is not None and saved is not None:
            content = mb.result_file_content(content, staged['result_file'], saved)
        self.check(channel, grant)
        result = {'type': 'tool_result', 'tool_call_id': call['id'],
                  'name': call['name'], 'content': content}
        if 'bridge_name' in call:
            result['bridge_name'] = call['bridge_name']
        event = mb.build_tool_result_event(
            request['request'], round_number, call['id'], wire_call['name'], content,
            observed_calls=observed, resolved_call_ids=resolved)
        from ..tool_provenance import personal_connector_tool
        sequence = len(records)
        source_receipt = None
        if not invalid_arguments and personal_connector_tool(
                execution_call['name'], entry, execution_call.get('arguments')):
            policy = self.policy_store.find_policy_input(request['request'])
            row = self.ledger.records.round_provenance((grant['owner']['subject'], grant['message'], round_number))
            if (policy is None or row is None or row['binding'] != mb.ModelLedger.binding(grant)
                    or policy['owner'] != grant['owner'] or policy['run'] != grant['run']):
                raise mb.ProviderDenied('Connector source policy unavailable.')
            # The read that happened, not the bridge the model reached it through:
            # a deferred call (tool search) names ``tool_call``, which the content
            # store refuses as a provenance name, and every evidence and display
            # surface keys on the connector operation.
            record = self._provenance_source(
                grant, round_number, row['request_digest'], call['id'], self._semantic_call(execution_call),
                content, policy['policy_revisions'], connector=True)
            source_receipt = self.agent_append(grant, round_number, sequence, 'host-observed', record)
            if source_receipt['record_digest'] != mb.agent_record_digest(round_number, 'host-observed', record):
                raise mb.ProviderDenied('Connector source receipt conflicts.')
            sequence += 1
        receipt = self.agent_append(grant, round_number, sequence, 'host-observed', result)
        if receipt['record_digest'] != mb.agent_record_digest(round_number, 'host-observed', result):
            raise mb.ProviderDenied('Tool result receipt conflicts.')
        self.ledger.record_host_result(grant, request, call['id'], receipt, source_receipt=source_receipt)
        self.check(channel, grant)
        return event

    def _admit_programmatic_read(self, channel, request):
        """Validate a programmatic read request, returning ``('event', result)`` or ``('admitted', (grant, records, entry))``."""
        mb = _mb()
        if not callable(self.agent_context) or not callable(self.agent_append):
            raise mb.ProviderDenied('Model v2 content path unavailable.')
        mb.validate_programmatic_read(request)
        grant = self.check(channel)
        if request['round'] >= self.turn_round_limit(grant):
            from ..denials import NoEffectDiagnosticDenied
            raise NoEffectDiagnosticDenied('tool-round-limit')
        context = self._turn_context(grant)
        records = context['records']
        parent = next((item['record'] for item in records
                       if item.get('round') == request['round']
                       and item['record'].get('type') == 'tool_call'
                       and item['record'].get('id') == request['parent_call_id']), None)
        if parent is None or parent['name'] != 'execute_code':
            raise mb.ProviderDenied('Programmatic read has no active execute_code parent.')
        calls = [item['record'] for item in records
                 if item.get('round') == request['round']
                 and item['record'].get('type') == 'tool_call'
                 and item['record'].get('programmatic_parent') == request['parent_call_id']]
        exact = next((call for call in calls if call['id'] == request['call_id']), None)
        results = [item['record'] for item in records
                   if item.get('round') == request['round']
                   and item['record'].get('type') == 'tool_result'
                   and item['record'].get('tool_call_id') == request['call_id']]
        if exact is not None:
            if (exact['name'] != request['name'] or exact['arguments'] != request['arguments']
                    or len(results) != 1 or results[0].get('programmatic_parent') != request['parent_call_id']):
                raise mb.ProviderDenied('Conflicting programmatic read replay.')
            return 'event', mb.build_programmatic_read_result(
                request['request'], request['round'], request['parent_call_id'],
                request['call_id'], request['name'], results[0]['content'])
        if len(calls) >= mb.MAX_PROGRAMMATIC_READS:
            raise mb.ProviderDenied('Programmatic read limit exceeded.')
        if any(item['record'].get('id') == request['call_id']
               for item in records if item['record'].get('type') == 'tool_call'):
            raise mb.ProviderDenied('Programmatic read call identifier conflicts.')
        entry = (self.host_tools or {}).get(request['name'])
        bot = self._bot_record(context)
        bot_tools = mb._bot_tools(bot)
        if (entry is None or not entry.get('programmatic_read', False)
                or entry['execution'] != 'guest-called'
                or not self._bot_admits_host_tool(request['name'], None if bot_tools is None else set(bot_tools))):
            # Nothing runs and nothing is recorded, so a retry gets the same
            # answer. Ending the turn here stopped Qwen's meeting-prep on
            # iteration 585; the model can call the tool directly instead.
            refusal = mb.json.dumps({'ran': False, 'refused': 'not-a-programmatic-read',
                                     'guidance': 'This tool cannot be called from execute_code. Call it '
                                                 'directly as a tool, outside the code.'},
                                    sort_keys=True, separators=(',', ':'))
            return 'event', mb.build_programmatic_read_result(
                request['request'], request['round'], request['parent_call_id'],
                request['call_id'], request['name'], refusal)
        return 'admitted', (grant, records, entry)

    def _record_programmatic_read(self, channel, grant, request, records, call, entry, call_receipt,
                                  content, refused_arguments):
        """Record programmatic read provenance and tool result, returning the protocol result event."""
        mb = _mb()
        stored_call = {**call, 'programmatic_parent': request['parent_call_id']}
        sequence = len(records)
        additions = [call_receipt]
        from ..tool_provenance import personal_connector_tool
        # A refused read returned no content, so it is no source.
        if not refused_arguments and personal_connector_tool(call['name'], entry, call.get('arguments')):
            policy = self.policy_store.find_policy_input(request['request'])
            row = self.ledger.records.round_provenance((grant['owner']['subject'], grant['message'], request['round']))
            if (policy is None or row is None or row['binding'] != mb.ModelLedger.binding(grant)
                    or policy['owner'] != grant['owner'] or policy['run'] != grant['run']):
                raise mb.ProviderDenied('Connector source policy unavailable.')
            # Bound to the call as stored, programmatic parent included, which
            # is what the next round's exact check rebuilds.
            source_record = self._provenance_source(
                grant, request['round'], row['request_digest'], call['id'], stored_call, content,
                policy['policy_revisions'], connector=True)
            source_receipt = self.agent_append(
                grant, request['round'], sequence + 1, 'host-observed', source_record)
            if source_receipt['record_digest'] != mb.agent_record_digest(
                    request['round'], 'host-observed', source_record):
                raise mb.ProviderDenied('Connector source receipt conflicts.')
            additions.append(source_receipt)
        result = {'type': 'tool_result', 'tool_call_id': call['id'], 'name': call['name'],
                  'content': content, 'programmatic_parent': request['parent_call_id']}
        result_receipt = self.agent_append(
            grant, request['round'], sequence + len(additions), 'host-observed', result)
        if result_receipt['record_digest'] != mb.agent_record_digest(
                request['round'], 'host-observed', result):
            raise mb.ProviderDenied('Programmatic read result receipt conflicts.')
        additions.append(result_receipt)
        self.ledger.record_programmatic_result(grant, request, additions)
        self.check(channel, grant)
        return mb.build_programmatic_read_result(
            request['request'], request['round'], request['parent_call_id'],
            request['call_id'], request['name'], content)

    def call_programmatic_read(self, channel, request):
        """Run one selected host read requested by the active execute_code cell."""
        mb = _mb()
        kind, value = self._admit_programmatic_read(channel, request)
        if kind == 'event':
            return value
        grant, records, entry = value
        retained = self.ledger.programmatic_read_context(grant, request)
        call = {'type': 'tool_call', 'id': request['call_id'],
                'name': request['name'], 'arguments': mb.deepcopy(request['arguments'])}
        self.review_tool_call(
            grant, request, call, retained['declarations_digest'], retained['audit_event'],
            record_review=self.ledger.record_programmatic_tool_review,
            mark_review=self.ledger.mark_programmatic_tool_review_projected)
        self.check(channel, grant)
        stored_call = {**call, 'programmatic_parent': request['parent_call_id']}
        call_receipt = self.agent_append(
            grant, request['round'], len(records), 'host-observed', stored_call)
        if call_receipt['record_digest'] != mb.agent_record_digest(
                request['round'], 'host-observed', stored_call):
            raise mb.ProviderDenied('Programmatic read call receipt conflicts.')
        refused_arguments = False
        try:
            content = self._execute_host_tool(grant, request, call)
        except mb.ProviderDenied as exc:
            # A read from execute_code with arguments its connector refuses is
            # as correctable as a direct call; nothing ran; the correction is the recorded result.
            from ..connector_tools import ConnectorArgumentsDenied
            if not entry.get('recover_invalid_arguments') or not isinstance(exc, ConnectorArgumentsDenied):
                raise
            content = self._argument_correction(call['name'], exc)
            refused_arguments = True
        self.check(channel, grant)
        return self._record_programmatic_read(
            channel, grant, request, records, call, entry, call_receipt, content, refused_arguments)
