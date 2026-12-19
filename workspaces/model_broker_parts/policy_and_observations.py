"""Host tool execution, model policy admission/review, replay, observations, routing, and images."""

from . import _mb


class PolicyAndObservationsMixin:
    """Domain mixin for policy admission, action review, observations, routing, and images."""

    def _execute_host_tool(self, grant, request, call, whole=None):
        """Run one host tool and bound its result; the guest never runs it.

        With ``whole`` (a dict), a result that one record cannot hold is a preview, and ``whole['result_file']``
        is the whole result for the caller to offer to the guest as a workspace file (ADR 0129)."""
        mb = _mb()
        call = self._semantic_call(call)
        entry = self.host_tools[call['name']]
        # A list, a number or true/false that the model wrote as text is read as its declared type (dev, 2026-11-13).
        from ..model_protocol import coerced_arguments
        declared = ((entry.get('declaration') or {}).get('function') or {}).get('parameters')
        call = {**call, 'arguments': coerced_arguments(call.get('arguments'), declared)}
        if (getattr(self, '_read_only_turn', False) and entry.get('programmatic_read') is not True
                and not (call['name'] == mb.AGENT_MESSAGE_TOOL and getattr(self, '_read_only_messages', False))):
            # ADR 0260 section 6: a broker boundary, whatever the round declared or a person
            # approved earlier. Nothing runs.
            from ..denials import NoEffectDiagnosticDenied
            raise NoEffectDiagnosticDenied('tool-not-admitted')
        if call['name'] == mb.AGENT_MESSAGE_TOOL and (getattr(self, 'delegated_child', None) is not None
                                                      or self._route_refuses_send()):
            # ADR 0260 section 2: a child sends nothing, and its round goes on. Section 9: neither does a
            # turn whose route refuses a send.
            return mb.json.dumps(mb.refused_agent_message('not-allowed'), sort_keys=True, separators=(',', ':'))
        if self.observations is not None:
            # An open collection gap withholds the classes whose review depends on
            # knowing what ran; reads and model turns proceed and record the gap.
            self.observations.require(grant['generation'], entry['observation_class'])
        browser_call = call['name'] in mb.BROWSER_TOOL_NAMES
        if browser_call and not self.ledger.reserve_browser_call(
                grant, request, call, other_messages=mb.turn_other_messages(self, grant)):
            # The model is told and answers from what it has; the turn goes on
            # (it ended "outcome unconfirmed" when this raised, 2026-09-24).
            from ..browser_console import browser_refusal
            from .. import model_ledger
            return browser_refusal(f'This turn has used its {model_ledger.BROWSER_CALL_LIMIT} browser calls; answer from '
                                   'the results already obtained. Nothing ran.')
        try:
            content = entry['execute'](self._effect_grant(grant), mb.deepcopy(request), mb.deepcopy(call))
        except mb.ProviderDenied:
            if browser_call:
                self.ledger.finish_browser_call(grant, request, call, 'unknown')
            raise
        except Exception as exc:
            if browser_call:
                self.ledger.finish_browser_call(grant, request, call, 'unknown')
            raise mb.ProviderDenied('Host tool execution unavailable.') from exc
        try:
            oversize = isinstance(content, str) and len(content.encode('utf-8')) > mb.MAX_RECORD_BYTES
        except UnicodeError:
            oversize = False
        if oversize:
            # One result over the record bound ended the whole turn ("Host tool result invalid"), and the
            # model never knew why (daily paper on dev, 2026-11-12). The model reads that it was too large and
            # asks for less; the result itself is not kept, so it carries no source. The call already ran, so
            # the result says so, and the model checks before it repeats an action.
            from ..browser_console import browser_refusal
            if browser_call:
                self.ledger.finish_browser_call(grant, request, call, 'completed')
            # Models can repeat call IDs across turns, and the guest does not replace a saved file, so the name
            # is of the request and the call.
            offered = (mb.oversized_result_file(call['name'], f"{request.get('request')}:{call.get('id')}", content)
                       if whole is not None else None)
            if offered is not None:
                preview, whole['result_file'] = offered
                return preview
            return browser_refusal(f'The {call["name"]} call ran, but its result was larger than '
                                   f'{mb.MAX_RECORD_BYTES // 1024} KiB, so it was not kept. If the call changed something, '
                                   'check that before you do it again. Ask for less: a smaller max, a shorter period or '
                                   'one part of the page.', ran=True)
        try:
            content = mb.validate_text(content, mb.MAX_RECORD_BYTES)
            self._note_refused_result(call['name'], content)
            if browser_call:
                self.ledger.finish_browser_call(grant, request, call,
                    'unknown' if content == '{"outcome":"unknown"}' else 'completed')
            return content
        except mb.ProviderDenied as exc:
            raise mb.ProviderDenied('Host tool result invalid.') from exc

    @staticmethod
    def _effect_grant(grant):
        """The grant a host tool's executor runs under: this turn's own. ADR 0230:
        a delegated child's broker replaces it with its parent's, because the content service and
        the node model policy admit the turn's message, not the child's ledger key."""
        return grant

    def _expose_alignment(self, grant, round_number, alignment):
        """Record the exact guard result before any provider effect, when configured.

        Exposure is visibility for the owner. A recorded pass grants nothing and
        a recorded concern blocks nothing; authority remains with policy.
        """
        mb = _mb()
        if self.record_alignment is None or alignment is None:
            return
        try:
            self.record_alignment(grant, round_number, alignment)
        except mb.ProviderDenied:
            raise
        except Exception as exc:
            raise mb.ProviderDenied('Company alignment record unavailable.') from exc

    @staticmethod
    def _model_policy_arguments(metadata):
        result = {key: metadata[key] for key in (
            'schema', 'model', 'profile', 'round', 'request_digest',
            'transcript_start', 'transcript_end', 'declarations_digest',
            'bot_version', 'statement_version', 'alignment_digest',
            'payload_digest')}
        if 'catalog_revision' in metadata:
            result['catalog_revision'] = metadata['catalog_revision']
        return result

    def _model_policy_input(self, grant, request, metadata):
        mb = _mb()
        if not isinstance(self.policy_store, mb.PolicyDecisionStore) or not callable(
                self.policy_adapter):
            raise mb.ProviderDenied('Trusted model policy admission is unavailable.')
        arguments = self._model_policy_arguments(metadata)
        try:
            context = self.policy_adapter(mb.deepcopy(grant), mb.deepcopy(metadata))
        except Exception as exc:
            from ..denials import relabeled
            raise relabeled('Trusted model policy admission is unavailable.', exc) from exc
        if not isinstance(context, dict) or set(context) != mb.MODEL_POLICY_CONTEXT_FIELDS:
            raise mb.ProviderDenied('Trusted model policy admission is unavailable.')
        retained = self.policy_store.find_policy_input(request['request'])
        if retained is not None:
            expected_arguments = mb.hashlib.sha256(mb.canonical_bytes(arguments)).hexdigest()
            expected_destination = mb.hashlib.sha256(
                mb.canonical_bytes(context['destination'])).hexdigest()
            expected_audience = mb.hashlib.sha256(mb.canonical_bytes(None)).hexdigest()
            if not (
                    retained['owner'] == grant['owner']
                    and retained['generation'] == grant['generation']
                    and retained['run'] == grant['run']
                    and retained['request'] == request['request']
                    and retained['operation_class'] == 'model'
                    and retained['operation'] == 'model.respond'
                    and retained['arguments_digest'] == expected_arguments
                    and retained['dispatch'] == context['dispatch']
                    and retained['destination_digest'] == expected_destination
                    and retained['audience_digest'] == expected_audience):
                raise mb.ProviderDenied('Retained model policy binding conflicts.')
            if (retained['ceiling'] != context['ceiling']
                    or retained['required_capability'] != context['required_capability']):
                raise mb.ProviderDenied('Retained model policy binding conflicts.')
            return retained, True
        value = mb.compile_policy_input(
            owner=grant['owner'], generation=grant['generation'], run=grant['run'],
            dispatch=context['dispatch'], request=request['request'],
            operation_class='model', operation='model.respond', arguments=arguments,
            destination=context['destination'], audience=None,
            ceiling=context['ceiling'],
            required_capability=context['required_capability'],
            restriction_revision=context['restriction_revision'],
            current_restriction_revision=context['current_restriction_revision'],
            policy_revisions=context['policy_revisions'],
            current_policy_revisions=context['current_policy_revisions'],
            policy_effect=context['policy_effect'], obligations=(),
            evaluated_at=context['evaluated_at'], expires_at=context['expires_at'],
            reevaluate_at=context['reevaluate_at'])
        return value, False

    def _admit_model_policy(self, grant, request, metadata):
        mb = _mb()
        value, retained = self._model_policy_input(grant, request, metadata)
        record = self.policy_store.decide(request['request'], value)
        decision = record['decision']
        if (record['state'] == 'finished'
                and record['outcome']['state'] in {'denied', 'canceled', 'failed'}):
            raise mb.ProviderDenied('Retained model policy outcome denies provider effect.')
        if retained:
            timely = True
        else:
            try:
                now = self.wall()
            except Exception:
                now = None
            timely = (type(now) in (int, float) and mb.math.isfinite(now)
                      and now < decision['expires_at']
                      and now < decision['reevaluate_at'])
        if decision['decision'] != 'allow' or not timely:
            terminal = mb.compile_terminal_outcome(
                state='denied', result=None,
                evidence={'request': request['request'], 'round': request['round'],
                          'policy_result_digest': decision['result_digest'],
                          'payload_digest': metadata['payload_digest'],
                          'reason': ('policy-denied' if decision['decision'] == 'deny'
                                     else 'policy-expired')})
            self.policy_store.finish(request['request'], value, terminal)
            raise mb.ProviderDenied('Model policy decision denied.')
        return value

    def _finish_model_policy(self, value, request, metadata, outcome, usage, event):
        mb = _mb()
        if outcome in {'completed', 'tool_results_required', 'continuation_required', 'round_limit'}:
            state = 'confirmed'
        elif outcome in {'failed', 'canceled', 'unknown', 'denied'}:
            state = outcome
        else:
            state = 'unknown'
        result = ({'outcome': outcome, 'usage': usage}
                  if state in {'confirmed', 'failed'} else None)
        terminal = mb.compile_terminal_outcome(
            state=state, result=result,
            evidence={'request': request['request'], 'round': request['round'],
                      'payload_digest': metadata['payload_digest'],
                      'audit_event': event})
        self.policy_store.finish(request['request'], value, terminal)

    def _revalidate_model_policy(self, grant, metadata, value):
        """Let a stateful policy adapter recheck its live boundary state."""
        mb = _mb()
        revalidate = getattr(self.policy_adapter, 'revalidate', None)
        if revalidate is None:
            return
        if not callable(revalidate):
            raise mb.ProviderDenied('Trusted model policy revalidation is unavailable.')
        try:
            revalidate(mb.deepcopy(grant), mb.deepcopy(metadata), mb.deepcopy(value))
        except mb.ProviderDenied:
            raise
        except Exception as exc:
            raise mb.ProviderDenied(
                'Trusted model policy revalidation is unavailable.') from exc

    def review_tool_call(self, grant, request, call, declarations_digest, audit_event,
                         *, record_review=None, mark_review=None):
        """Review one exact provider call before persisting or delivering it."""
        mb = _mb()
        if call['name'] in self.native_mcp_tools or call['name'] in self.native_web_tools:
            # ADR 0230: the route proxy re-derives the owner, the offered operation
            # and the credential, and stages a write for the member's approval.
            # ADR 0259: the web search service makes its own checks. No host effect runs here.
            return None
        action_class = mb.GUEST_TOOL_ACTION_CLASSES.get(call['name'])
        plugin_tool = self._turn_plugin_tools.get(call['name'])
        if plugin_tool is not None:
            # ADR 0096: the class the administrator declared at publication.
            if plugin_tool[1] != 'shell':
                return None
            action_class = 'shell'
        host_tool = self.host_tools is not None and call['name'] in self.host_tools
        if host_tool:
            action_class = self.host_tools[call['name']]['action_class']
            if self.host_tools[call['name']]['review'] == 'executor':
                # The executor's broker boundary obtains the required review
                # for the exact command it forwards, or denies it.
                return None
        if (action_class is not None and self.review_modes is not None
                and self.review_modes.get(action_class) == 'off'):
            # ADR 0083: trusted resolved policy turned this class's automated review
            # off. Nothing is reviewed, so no reviewer result is recorded; approvals
            # and permissions still apply. Any other mode stays required.
            return None
        # ADR 0083: an advisory class is reviewed and recorded, and its result never
        # stops the call; a concern or an unavailable reviewer is recorded as such.
        advisory = (action_class is not None and self.review_modes is not None
                    and self.review_modes.get(action_class) == 'advisory'
                    and getattr(self, 'advisory_reviewer', None) is not None)
        if host_tool and not advisory:
            if self.action_reviewer is None or self.action_reviewer.mode != 'required':
                raise mb.ProviderDenied('Required host tool action reviewer unavailable.')
        if action_class == 'shell' and not advisory and (
                self.action_reviewer is None
                or self.action_reviewer.mode != 'required'):
            raise mb.ProviderDenied('Required guest shell action reviewer unavailable.')
        if action_class is None:
            if call['name'] in mb.NON_REVIEWED_GUEST_TOOLS:
                return None
            if (self.action_reviewer is not None
                    and self.action_reviewer.mode == 'required'):
                raise mb.ProviderDenied(
                    'Required guest tool action review is unsupported.')
            return None
        authority = {
            'schema': 1, 'owner': grant['owner'], 'run': grant['run'],
            'generation': grant['generation'], 'request': request['request'],
            'round': request['round'], 'call_id': call['id'],
            'declarations_digest': declarations_digest,
        }
        proposal = mb.action_proposal(
            action_class, call['name'], call['arguments'], destination=None,
            audience=None, authority=authority)

        def persist(result):
            recorder = record_review or self.ledger.record_tool_review
            evidence = recorder(grant, request, call, proposal, result)
            self.project_tool_review(
                grant, request, audit_event, evidence, mark_review=mark_review)
            return result

        reviewer = self.advisory_reviewer if advisory else self.action_reviewer
        try:
            reviewed, result = reviewer.review(
                subject=grant['owner']['subject'], action_class=action_class,
                operation=call['name'], arguments=call['arguments'],
                destination=None, audience=None, authority=authority)
        except mb.RequiredCheckDenied as exc:
            persist(exc.result)
            from ..denials import DiagnosticDenied
            # A closed code, so the member reads that review stopped the turn
            # rather than "outcome could not be confirmed" (iteration 483).
            held = isinstance(exc.result, dict) and exc.result.get('decision') == 'hold'
            raise DiagnosticDenied('review-unavailable' if held else 'review-blocked') from exc
        except (TypeError, ValueError) as exc:
            # Frames only, like last_failure: the raise site of a review that the
            # host itself could not accept, never the values it was checking.
            self.last_review_failure = {'type': type(exc).__name__, 'frames': [
                {'function': frame.name, 'line': frame.lineno}
                for frame in mb.traceback.extract_tb(exc.__traceback__)[-8:]]}
            raise mb.ProviderDenied('Guest tool action review unavailable.') from exc
        if reviewed != proposal:
            raise mb.ProviderDenied('Guest tool action review conflicts with its proposal.')
        return persist(result)

    def project_tool_review(self, grant, request, audit_event, evidence, *, mark_review=None):
        """Idempotently project one ledger outbox row into the audit sink."""
        mb = _mb()
        audit_request = {
            'action': 'record-tool-review', 'event': audit_event,
            'request': request['request'], 'round': request['round'],
            **evidence,
        }
        if not mb.audit_accepted(self.audit(audit_request)):
            raise mb.ProviderDenied('Guest tool review audit unavailable.')
        (mark_review or self.ledger.mark_tool_review_projected)(grant, request, evidence)

    def project_pending_tool_reviews(self, grant, request, audit_event):
        """Drain durable review evidence before replay resolves a model round."""
        pending = self.ledger.pending_tool_reviews(grant, request)
        for evidence in pending:
            self.project_tool_review(grant, request, audit_event, evidence)
        return len(pending)

    def check(self, channel, original=None):
        mb = _mb()
        grant = self.authorize(channel)  # Trusted host channel, never request data.
        if grant['run_deadline'] <= self.wall() + .5:
            raise mb.ProviderDenied('Model authority expired.')
        if grant['expires_at'] <= self.wall() + .5:
            # The run still has time; its grant lease lapsed behind a slow renewal.
            raise mb.FreshnessUnavailable('Model authority expired.')
        if original is not None and any(grant[key] != original[key] for key in (
                'owner', 'run', 'generation', 'bot_version', 'conversation', 'message',
                'statement_version', 'session_digest', 'session_epoch', 'permission_revision', 'run_deadline', 'consumers')):
            raise mb.ProviderDenied('Model channel binding changed.')
        return grant

    @staticmethod
    def _segment_record(record, outstanding=()):
        return _mb().guest_segment_record(record, outstanding)

    @staticmethod
    def _bridge_call(call):
        """Project a semantic durable call back to the exact shape the guest was sent."""
        return _mb().guest_call(call)

    @staticmethod
    def _observed_call(call, resolved):
        """Store the resolved operation and retain its exact bridge call."""
        mb = _mb()
        if resolved == call:
            return call
        return {**resolved, 'bridge_name': call['name'],
                'bridge_arguments': mb.deepcopy(call['arguments'])}

    def _model_message(self, record):
        """One record as the model reads it. On a host-loop turn the host applies the wrapper that
        Hermes's agent loop applied; the stored record stays as the tool gave it."""
        mb = _mb()
        if self.assistant is not None:
            # An assistant round declares no bridge, so its model called the tool by its own name.
            record = {key: value for key, value in record.items() if key not in ('bridge_name', 'bridge_arguments')}
        else:
            # When a thinking model called a preloaded host tool directly, replay its native name
            # and arguments so AnthropicProfileV2._tool_replay matches the signed thinking block.
            replay = getattr(self.profile, '_tool_replay', None)
            if replay and record.get('type') in ('tool_call', 'tool_result'):
                cid = record['id'] if record['type'] == 'tool_call' else record.get('tool_call_id')
                entry = (replay.get(cid) or {}).get('calls', {}).get(cid)
                if entry is not None and entry.get('name') == record.get('name'):
                    record = {key: value for key, value in record.items()
                              if key not in ('bridge_name', 'bridge_arguments')}
        message = self._provider_message(record)
        if record['type'] == 'tool_result':
            message['content'] = mb.untrusted_wrapped(record['name'], message['content'])
        return message

    @staticmethod
    def _provider_message(record):
        mb = _mb()
        if record['type'] == 'message':
            return {'role': record['role'], 'content': record['content']}
        if record['type'] == 'tool_result':
            return {'role': 'tool', 'tool_call_id': record['tool_call_id'],
                    'name': record.get('bridge_name', record['name']),
                    'content': record['content']}
        # The exact call the model made: the wrapper of a bridged call.
        call = ({'id': record['id'], 'name': record['bridge_name'], 'arguments': mb.deepcopy(record['bridge_arguments'])}
                if 'bridge_name' in record else record)
        return {'role': 'assistant', 'tool_calls': [{
            'id': call['id'], 'type': 'function',
            'function': {'name': call['name'], 'arguments': call['arguments']}}]}

    def _replayed_tool_result(self, records, request):
        """The recorded event for an exact retry of an already resolved call, or None.

        Only the same call id, wire name and arguments in the current round
        replays; anything else is refused by the outstanding-call checks.
        """
        mb = _mb()
        call_id, round_number = request['call_id'], request['round']
        calls = {item['record']['id']: item['record'] for item in records
                 if item.get('round') == round_number and item['record']['type'] == 'tool_call'}
        results = [index for index, item in enumerate(records)
                   if item.get('round') == round_number and item['record']['type'] == 'tool_result'
                   and item['record']['tool_call_id'] == call_id]
        call = calls.get(call_id)
        if call is None or not results:
            return None
        entry = (self.host_tools or {}).get(call['name'])
        if entry is None or entry['execution'] != 'guest-called':
            return None  # In-round results are never served through tool.call.
        wire = self._bridge_call(call)
        if (wire['name'], wire['arguments']) != (request['name'], request['arguments']):
            return None
        index = results[0]
        result = records[index]['record']
        if result.get('programmatic_parent') is not None:
            return None
        observed = [(item_wire['id'], item_wire['name']) for item in records
                    if item.get('round') == round_number and item['record']['type'] == 'tool_call'
                    for item_wire in (self._bridge_call(item['record']),)]
        resolved = [item['record']['tool_call_id'] for item in records[:index]
                    if item.get('round') == round_number and item['record']['type'] == 'tool_result']
        return mb.build_tool_result_event(
            request['request'], round_number, call_id, wire['name'], result['content'],
            observed_calls=observed, resolved_call_ids=resolved)

    @staticmethod
    def _outstanding(records):
        outstanding = {}
        for wrapper in records:
            record = wrapper['record']
            if record['type'] == 'tool_call':
                outstanding[record['id']] = record
            elif record['type'] == 'tool_result':
                outstanding.pop(record['tool_call_id'], None)
        return list(outstanding.values())

    @staticmethod
    def _browser_source_binding(grant, round_number, request_digest, call, content_digest, *, binding=None):
        """``binding`` is the stored binding of the round, which an earlier attempt's round keeps (ADR 0316)."""
        mb = _mb()
        return mb.hashlib.sha256(mb.canonical_bytes({
            'grant': mb.ModelLedger.binding(grant) if binding is None else binding, 'round': round_number,
            'request_digest': request_digest, 'call': call,
            'content_digest': content_digest})).hexdigest()

    @staticmethod
    def _browser_source_id(binding):
        mb = _mb()
        return str(mb.uuid5(mb.UUID('8f2682d3-2e8d-4b7b-9094-dc582f806bbc'), binding))

    def _check_browser_sources(self, grant, records):
        mb = _mb()
        calls, sources, rounds, accepted = {}, {}, None, None
        for wrapper in records:
            record = wrapper['record']
            if record['type'] == 'tool_call':
                calls[record['id']] = record
            elif record['type'] == 'provenance_source':
                mb.ConversationStore.agent_record(wrapper['round'], wrapper['origin'], record)
                call = calls.get(record['tool_call_id'])
                if rounds is None:
                    # One read of this turn's rounds, not one per retained source.
                    rounds = {row['round_number']: row for row in self.ledger.records.round_provenances((grant['owner']['subject'], grant['message']))}
                    accepted = self.ledger.accepted_bindings(grant)
                row = rounds.get(wrapper['round'])
                if (call is None or row is None or row['binding'] not in accepted
                        or record['source']['owner'] != grant['owner']
                        or record['source']['source'] != self._browser_source_id(record['binding_digest'])
                        or record['name'] != call['name'] or record['tool_call_id'] in sources
                        # Bound to the call as resolved, without the bridge's bookkeeping,
                        # which the stored record keeps (ADR 0030 order 3, 2026-09-24).
                        or record['binding_digest'] != self._browser_source_binding(
                            grant, wrapper['round'], row['request_digest'], self._semantic_call(call),
                            record['source']['content_digest'], binding=row['binding'])):
                    raise mb.ProviderDenied('Retained browser provenance binding conflicts.')
                sources[record['tool_call_id']] = record
            elif record['type'] == 'tool_result' and (mb.browser_page_result(record['name'], record.get('content'))
                    or record['tool_call_id'] in sources):
                from ..browser_console import is_browser_refusal
                if (wrapper['origin'] == 'host-observed' and record['tool_call_id'] not in sources
                        and is_browser_refusal(record['content'])):
                    # A host refusal carries no page content, so it has no source;
                    # a relay result is never shaped as one (_tool_result).
                    continue
                source = sources.get(record['tool_call_id'])
                if (wrapper['origin'] != 'host-observed' or source is None
                        or source['source']['content_digest'] != mb.hashlib.sha256(
                            record['content'].encode('utf-8')).hexdigest()):
                    raise mb.ProviderDenied('Retained browser result has no exact source.')

    @staticmethod
    def _text_parts(value, limit=16 * 1024):
        mb = _mb()
        mb.bounded_text(value, mb.ANSWER_LIMIT)
        parts, current, size = [], [], 0
        for character in value:
            width = len(character.encode('utf-8'))
            if current and size + width > limit:
                parts.append(''.join(current))
                current, size = [], 0
            current.append(character)
            size += width
        if current:
            parts.append(''.join(current))
        return parts

    def begin_observations(self, channel):
        """Bind observation storage to trusted admission without disclosing identity."""
        if self.observations is None:
            return None
        grant = self.check(channel)
        self.observations.admit(grant['generation'], grant['run'], sensor_expected=True)
        return {
            'generation': grant['generation'],
            'run': grant['run'],
            'next_sequence': self.observations.next_sequence(grant['generation']),
        }

    def record_observation(self, binding, report):
        """Add host-bound identity to one identity-free guest report."""
        mb = _mb()
        if self.observations is None or not isinstance(binding, dict):
            raise mb.ProviderDenied('Observation channel is unavailable.')
        value = mb.validate_guest_observation_report(report)
        batch = {**value, 'generation': binding['generation'], 'run': binding['run']}
        sequence = self.observations.record(binding['generation'], binding['run'], batch)
        self._forward_plugin_loads(value['observations'])
        return sequence

    def _forward_plugin_loads(self, observations):
        """ADR 0096: the guest's report of which offered plugins loaded, recorded
        with the turn as guest-declared. It never changes what the host offered or
        admits, and a report the host cannot record is dropped, not fatal."""
        mb = _mb()
        loads = []
        for observation in observations:
            match = mb.re.fullmatch(r'(loaded|refused) ([a-z0-9][a-z0-9_-]{0,63}) ([0-9]{1,16})', observation['detail']) \
                if observation['kind'] == 'plugin' else None
            if match and self._offered_plugins.get(match.group(2)) == int(match.group(3)):
                loads.append({'name': match.group(2), 'revision': int(match.group(3)), 'outcome': match.group(1)})
        if loads and callable(self.record_plugin_loads) and self._initial_grant is not None:
            try:
                self.record_plugin_loads(self._initial_grant, loads)
            except (mb.ProviderDenied, OSError, ValueError):
                pass

    def stop_observations(self, binding, *, final_sequence=None, channel_lost=False,
                          fence_outcome=None):
        """Fence the host-bound observation generation at channel teardown."""
        mb = _mb()
        if self.observations is None:
            return []
        if not isinstance(binding, dict):
            raise mb.ProviderDenied('Observation channel is unavailable.')
        return self.observations.stop(
            binding['generation'], final_sequence=final_sequence,
            channel_lost=channel_lost, fence_outcome=fence_outcome)

    def write_source_snapshot(self, channel, call_id, *, policy_revisions):
        """Conservative complete inputs for a pending host-observed tool call.

        Host-only evidence API. The write-policy adapter supplies current
        revisions; this method grants no connector or disclosure permission.
        """
        mb = _mb()
        from ..model_input_sources import model_input_sources
        mb.identifier(call_id)
        if not callable(self.agent_context):
            raise mb.ProviderDenied('Model input context unavailable.')
        grant = self.check(channel)
        records = self._turn_context(grant)['records']
        calls = [item for item in records if item['record']['type'] == 'tool_call'
                 and item['record']['id'] == call_id]
        if (len(calls) != 1 or calls[0]['origin'] != 'host-observed'
                or not records or calls[0]['round'] != records[-1]['round']
                or call_id not in {call['id'] for call in self._outstanding(records)}):
            raise mb.ProviderDenied('Outstanding model tool call unavailable.')
        result = model_input_sources(self.ledger, self.policy_store, grant,
            through_round=calls[0]['round'], policy_revisions=policy_revisions)
        self.check(channel, grant)
        return result

    def _routing_check(self, records, assembled):
        """docs/editions.md: the route of the turn checks the provider payload before it is sent. A turn without a
        route has no check. Application logic inside the broker boundary."""
        if self.turn_route is not None:
            self.turn_route.check_payload(self._turn_route_state, records, assembled)

    def _route_state(self, context):
        """The turn's conversation state for its route, which the route reads from the context, or 'unknown' with
        no route. This reads no registry."""
        if self.turn_route is None:
            return 'unknown'
        return self.turn_route.round_state(context)

    def _route_refuses_send(self):
        """ADR 0260 section 9: whether the turn's route refuses an agent message. A turn without a route refuses
        none, and makes no registry lookup."""
        if getattr(self, 'turn_route', None) is None:
            return False
        from ..model_class import model_calls
        return model_calls().send_refused(self)

    def _with_turn_images(self, grant, context, assembled):
        """ADR 0141 amendment 2026-10-09: a model that reads images sees the
        member's attached images with their message, after the alignment review,
        on every round of the turn. They are read once from the spool and never
        stored in the transcript; earlier messages' images stay files."""
        if (self.attachment_images is None or not context.get('attachments')
                or not getattr(self.profile, 'accepts_images', False)):
            return assembled
        if self._turn_images is None:
            self._turn_images = self.attachment_images(grant)
        if not self._turn_images:
            return assembled
        target = context['prefix']['messages'][-1]['content']
        messages = assembled['messages']
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if message.get('role') == 'user' and set(message) == {'role', 'content'} and message['content'] == target:
                images = [{'media_type': item['media_type'], 'data': item['data']} for item in self._turn_images]
                return {**assembled, 'messages': [*messages[:index], {**message, 'images': images},
                                                   *messages[index + 1:]]}
        return assembled

    def _with_workspace_images(self, grant, records, assembled):
        """ADR 0238: completed host-observed preparations supply the pixels.

        Pixels enter provider input only; the durable tool result keeps metadata.
        The selected profile still uses its normal policy/reservation.
        """
        mb = _mb()
        from ..model_workspace_images import (BrowserVisionImages, WorkspaceImageExecutor, WorkspaceImages,
                                              VISION_TOOL)
        from ..browser_console import VISION_TOOL as BROWSER_VISION
        # ADR 0296: browser_vision screenshots reach the next round in the same way.
        readers: list[WorkspaceImages] = []
        for name, kind in ((VISION_TOOL, WorkspaceImageExecutor), (BROWSER_VISION, BrowserVisionImages)):
            entry = (self.host_tools or {}).get(name)
            executor = getattr(entry.get('execute'), '__self__', None) if entry else None
            if isinstance(executor, kind):
                readers.append(executor)
        if not readers:
            return assembled
        if getattr(self.profile, 'accepts_tool_images', False) is not True:
            raise mb.ProviderDenied('Selected model does not accept workspace images.')
        images = {}
        for reader in readers:
            images.update(reader.images_for(grant, records))
        if not images:
            return assembled
        # The tool message as the model reads it: a host-loop turn wraps a browser result.
        expected = {message['tool_call_id']: (message['name'], message['content'])
                    for message in (self._model_message(item['record']) for item in records
                                    if item.get('origin') == 'host-observed'
                                    and item.get('record', {}).get('type') == 'tool_result')}
        messages = []
        for message in assembled['messages']:
            call_id = message.get('tool_call_id')
            if (message.get('role') == 'tool' and call_id in images
                    and (message.get('name'), message.get('content')) == expected.get(call_id)):
                if 'images' in message:
                    raise mb.ProviderDenied('Workspace image input conflicts.')
                message = {**message, 'images': images[call_id]}
            messages.append(message)
        return {**assembled, 'messages': messages}
