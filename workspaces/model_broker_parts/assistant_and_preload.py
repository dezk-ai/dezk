"""Assistant rounds, context preload rounds, host MCP/note/todo tools, and turn setup."""

from . import _mb
from ..job_spend import JobSpend


class AssistantAndPreloadMixin:
    """Domain mixin for assistant turns, context preloading, notes/todo, and turn assembly."""

    # --- ADR 0209 phase 2: assistant bot turns ---------------------------------

    def _assistant_round(self, context, guest_tools, prior):
        """The declarations of one assistant round, the deferred names presented
        directly, the declarations an event may name, and the names the round admits.

        Guest-local and shared tools are offered until a held read closes the
        conversation; the route of the turn may offer fewer. No schedule tool is ever declared. The answered tools come
        from the member's published summary. No search bridge is declared."""
        mb = _mb()
        from ..assistant_tools import LOCAL_TOOLS, SHARED_HOST_TOOLS, declarations
        kind, summary = self.assistant['kind'], self.assistant['summary']
        self._guest_tools_checked(guest_tools)
        bot = context.get('bot') if isinstance(context, dict) else None
        marks = bot.get('assistant') if isinstance(bot, dict) and isinstance(bot.get('assistant'), dict) else {}
        closed = marks.get('closed') is True or self._assistant_held_in(prior)
        policy = getattr(self, 'turn_route', None)
        allowed = set()
        if not closed:
            allowed = set(LOCAL_TOOLS[kind]) | set(SHARED_HOST_TOOLS)
            if policy is not None:
                allowed = policy.assistant_tools(allowed)
        guest_by_name = {item['function']['name']: item for item in guest_tools}
        bridge = self._tool_search_bridge(guest_tools)
        declared, presented = [], set()
        for name in sorted(allowed):
            if name in SHARED_HOST_TOOLS:
                entry = (self.host_tools or {}).get(name)
                if entry is None or entry['execution'] not in mb.EXECUTION_MODES:
                    continue
                declared.append(mb.deepcopy(entry['declaration']))
                if bridge:
                    presented.add(name)
            elif name in guest_by_name and name not in mb.TOOL_SEARCH_BRIDGE_NAMES:
                declared.append(mb._host_described(guest_by_name[name]))
            elif bridge and name in mb.DEFERRED_LOCAL_GUEST_TOOLS and name in mb.PINNED_GUEST_TOOLS:
                declared.append(mb._host_described(mb.deepcopy(mb.PINNED_GUEST_TOOLS[name])))
                presented.add(name)
        declared += [item for item in declarations(kind, summary)
                     if item['function']['name'] in (self.host_tools or {})]
        if not closed:
            # The Admin assistant's web search, when the company offers it this turn.
            declared += [mb.deepcopy(entry['declaration']) for entry in self.turn_web_tools().values()]
        if len(declared) > mb.MAX_DECLARED_TOOLS:
            raise mb.ProviderDenied('Declared tools exceed the round limit.')
        mb.bounded_model_json(declared, mb._round_tool_bytes())
        names = sorted({item['function']['name'] for item in declared})
        wrapper = guest_by_name.get('tool_call') if bridge else None
        self._assistant_state = {'closed': closed, 'allowed': frozenset(names)}
        # ADR 0209 declares only the offered tools, but the model can still name a tool
        # that a held read closed. An event may name it, so the host can give the refusal; the
        # provider is not offered it. Any other undeclared name still ends the round.
        closed_tools = []
        if closed:
            closed_tools = [mb._host_described(guest_by_name.get(name) or mb.PINNED_GUEST_TOOLS[name])
                            for name in sorted(LOCAL_TOOLS[kind])
                            if name not in names and (name in guest_by_name or name in mb.PINNED_GUEST_TOOLS)]
        self._assistant_closed_tools = tuple(item['function']['name'] for item in closed_tools)
        return (declared, frozenset(presented),
                declared + ([wrapper] if wrapper is not None else []) + closed_tools, names)

    def _assistant_held_in(self, records):
        """Whether these transcript records hold a result that the host held back."""
        mb = _mb()
        from ..assistant_tools import held
        calls = {wrapper['record']['id']: wrapper['record'] for wrapper in records
                 if wrapper['record'].get('type') == 'tool_call'}
        for wrapper in records:
            record = wrapper['record']
            if wrapper['origin'] == 'host-observed' and record.get('type') == 'tool_result':
                call = calls.get(record['tool_call_id'])
                entry = (self.host_tools or {}).get(record['name'])
                if (call is not None and entry is not None and entry['execution'] == mb.ANSWERED
                        and held(self.assistant['kind'], record['name'], call.get('arguments'))):
                    return True
        return False

    def _assistant_kinds(self, records):
        """The outside-content kinds that these records put in the model context (ADR 0028 labels)."""
        from ..assistant_contract import registered
        from ..assistant_tools import held_read_kinds, outside_kind
        calls = {wrapper['record']['id']: wrapper['record'] for wrapper in records
                 if wrapper['record'].get('type') == 'tool_call'}
        # A kind that an extension adds may name answered tools whose results are conversation reads, and an admin
        # tool kind its held read kinds.
        entry = registered().get(self.assistant['kind'])
        reads = entry['conversation_reads'] if entry is not None else frozenset()
        held_kinds = held_read_kinds()
        kinds = set()
        for wrapper in records:
            record = wrapper['record']
            if record.get('type') != 'tool_result' or record.get('preload'):
                continue
            call = calls.get(record['tool_call_id'], {})
            name = record['name']
            if name in ('list_records', 'inspect_record', *reads) and (
                    name in reads
                    or isinstance(call.get('arguments'), dict)
                    and call['arguments'].get('kind') in held_kinds):
                kinds.add('conversation')
                continue
            kind = outside_kind(name, call.get('arguments'), record.get('content'))
            if kind is not None:
                kinds.add(kind)
        return kinds

    def _assistant_marks(self, grant, context, records):
        """Add this round's new outside-content kinds to the conversation's own marks."""
        bot = context.get('bot') if isinstance(context, dict) else None
        marks = bot.get('assistant') if isinstance(bot, dict) and isinstance(bot.get('assistant'), dict) else {}
        known = set(marks.get('outside') or ())
        kinds = self._assistant_kinds(records) - known
        if kinds:
            self.assistant['executor'].mark(grant, sorted(kinds))
            marks['outside'] = sorted(known | kinds)

    def _assistant_instructions(self):
        if self.assistant is None:
            return ''
        from ..assistant_tools import instructions
        return '\n\n' + instructions(self.assistant['kind'], self.assistant['summary'])

    def _assistant_refusal(self, call):
        """A no-effect refusal for an assistant call outside its surface, or None."""
        mb = _mb()
        from ..assistant_contract import registered
        from ..assistant_tools import REFUSED_CLOSED, REFUSED_LOCAL
        state = self._assistant_state or {'closed': True, 'allowed': frozenset()}
        name = call['name']
        entry = (self.host_tools or {}).get(name)
        if entry is not None and entry['execution'] == mb.ANSWERED:
            return None if name in state['allowed'] else REFUSED_LOCAL
        if name == 'clarify' and name in state['allowed']:
            return None
        if state['closed']:
            return REFUSED_CLOSED
        if name not in state['allowed']:
            return REFUSED_LOCAL
        # A kind that an extension adds may refuse a call of its own surface (its ``call_refusal``).
        entry = registered().get(self.assistant['kind'])
        return None if entry is None else entry['call_refusal'](name, call.get('arguments'))

    def _assistant_record_call(self, grant, call, records):
        """Record one answered call in the content service; a held call closes the conversation's computer tools."""
        from ..assistant_tools import held
        is_held = held(self.assistant['kind'], call['name'], call['arguments'])
        self.assistant['executor'].record(grant, call, sorted(self._assistant_kinds(records)), is_held)
        if is_held:
            self._assistant_state = {**self._assistant_state, 'closed': True}
        return {'id': call['id'], 'name': call['name'], 'arguments': call['arguments']}

    async def _assistant_answer(self, channel, grant, call, canceled):
        """Wait for one answered call: its answer's content, or the fixed
        timeout or unavailable result. The broker polls its own content service;
        it never calls the control plane."""
        mb = _mb()
        from ..assistant_contract import ANSWER_DEADLINE_SECONDS, TIMEOUT_RESULT, UNAVAILABLE_RESULT
        from ..assistant_tools import MAX_POLL_SECONDS
        limit = self.monotonic() + ANSWER_DEADLINE_SECONDS + 5
        while True:
            polled = self.assistant['executor'].poll(grant, call['id'])
            state = polled.get('state') if isinstance(polled, dict) else None
            if state == 'answered' and type(polled.get('content')) is str and polled['content']:
                return polled['content']
            if state == 'failed':
                return UNAVAILABLE_RESULT
            if state == 'expired' or state != 'pending' or self.monotonic() >= limit:
                return TIMEOUT_RESULT
            self.check(channel, grant)
            if canceled is not None and canceled.is_set():
                raise mb.ProviderDenied('Local model cancellation.')
            await mb.asyncio.sleep(MAX_POLL_SECONDS)

    def _assistant_deliver(self, deliver):
        """The guest channel of an assistant turn. A held call reaches the guest
        with no arguments and its result as the fixed placeholder; once the
        conversation is closed, every call reaches it with no arguments and each
        round's text as one fixed placeholder. The host's own records keep the
        real values. A broker boundary at the guest channel (ADR 0209 section 5)."""
        mb = _mb()
        from ..assistant_contract import HELD_ANSWER
        from ..assistant_tools import held, placeholder
        held_ids, text_rounds = set(), set()

        async def wrapped(event):
            state = self._assistant_state or {'closed': True}
            kind = event.get('type')
            if kind == 'tool_call':
                call = event['call']
                entry = (self.host_tools or {}).get(call['name'])
                if (entry is not None and entry['execution'] == mb.ANSWERED
                        and held(self.assistant['kind'], call['name'], call['arguments'])):
                    held_ids.add(call['id'])
                    event = {**event, 'call': {**call, 'arguments': {}}}
                elif state['closed']:
                    event = {**event, 'call': {**call, 'arguments': {}}}
            elif kind == 'tool_result' and event['result']['tool_call_id'] in held_ids:
                event = {**event, 'result': {**event['result'], 'content': placeholder(event['result']['name'])}}
            elif kind == 'text' and state['closed']:
                if event['round'] in text_rounds:
                    return
                text_rounds.add(event['round'])
                event = {**event, 'text': HELD_ANSWER}
            await deliver(event)
        return wrapped

    def _assistant_host_check(self, grant, text):
        """ADR 0209 section 5: the host-called check of a finished turn's answer
        text that a kind of an extension gives (`host_check`), recorded as an
        answered call. The turn does not wait for it; the page or the answer
        worker relays it."""
        mb = _mb()
        from ..assistant_contract import registered
        entry = registered().get(self.assistant['kind'])
        check = entry['host_check'](text) if entry is not None else None
        if check is None:
            return
        name, arguments = check
        try:
            call = {'id': str(mb.uuid5(mb.CONTEXT_PRELOAD_NAMESPACE, f"{grant['run']}:{name}")),
                    'name': name, 'arguments': arguments}
            self.assistant['executor'].record(grant, call, [], False)
        except (mb.ProviderDenied, OSError, ValueError, TypeError):
            # The answer stands; its findings are not checked, and the page says so.
            pass

    def _context_preload_round(self, channel, grant, request, context, initial, prior, existing,
                               guest_records, declared, round_limit):
        """Record a turn's host-authored first round; None when it does not apply.

        ADR 0024 amendments 2026-10-07 and 2026-10-23. The calls are recorded as host-observed
        before delivery, as provider calls are, then bound in the ledger. A
        retry finds the same records and binds or confirms the same round.
        """
        mb = _mb()
        from ..chat_attachments import FETCH_TOOL
        names = {name for name, _ in mb.CONTEXT_PRELOAD_CALLS}
        if (not self.context_preload or self.assistant is not None  # ADR 0209: no preload for an assistant
                or request.get('round') != 1 or initial is None
                or prior or guest_records):
            return None
        # A model that keeps its thinking gets the attachments and the skill reads, as text
        # (thinking_preload_messages).
        thinking = getattr(self.profile, 'preserves_thinking', False)
        # ADR 0230: the current guest's notes read; the round declares it like the
        # provider rounds after it, which keep it because this read is in their history.
        reader = None if thinking else mb.notes_reader(request.get('tools', []))
        if reader is not None and not any(item['function']['name'] == 'workspace_notes' for item in declared):
            declared = declared + [mb.deepcopy(reader)]
        offered = {item['function']['name'] for item in declared}
        records = []
        # Every turn, not only the first (amendment 2026-10-23): an earlier turn's
        # preload results are not in the history, and the notes may have changed.
        if not thinking:
            records += mb.opening_context_records(grant['message'], names <= offered, reader is not None,
                                                  guest_absent=self._preload_without_computer(grant))
        if (context.get('attachments') and 'tool_call' in offered and self._catalog is not None
                and self._catalog.offers(FETCH_TOOL)):
            records += mb.attachment_preload_records(grant['message'], context['attachments'])
        if context.get('skill_index'):
            from ..skill_index import commanded, matched
            readable = {'skill_view'} & offered
            if 'tool_call' in offered and self._catalog is not None:
                readable |= {name for name in ('attached_skills.view', 'catalog_skills.view')
                             if self._catalog.offers(name)}
            text = next((item.get('content', '') for item in reversed(context['prefix']['messages'])
                         if item.get('role') == 'user'), '')
            # The message's commands first, then its keyword matches, each skill once. An internal issue removed
            # the skills that an agent read on every turn (always-load).
            rows = commanded(context['skill_index'], text, readable)
            rows += [row for row in matched(context['skill_index'], text, readable) if row not in rows]
            records += mb.skill_command_records(grant['message'], rows, 'skill_view' in readable)
        if not records:
            return None
        if existing and [item['record'] for item in existing] != records:
            return None  # A round one recorded another way replays as it was.
        if existing:
            receipts = [{'schema': 1, 'message': grant['message'], 'generation': grant['generation'],
                         'sequence': offset, 'transcript_end': offset + 1, 'round': 1,
                         'origin': 'host-observed',
                         'record_digest': mb.agent_record_digest(1, 'host-observed', record)}
                        for offset, record in enumerate(records)]
        else:
            receipts = []
            for offset, record in enumerate(records):
                receipts.append(self.agent_append(grant, 1, offset, 'host-observed', record))
                self.check(channel, grant)
        self._preload_declarations = declared
        self.ledger.record_preload_round(
            grant, request, self.profile.version, base_cursor=context['base_cursor'], round_limit=round_limit,
            declarations=declared, observed_calls=records, content_receipt_values=receipts,
            correction_limit=self.correction_limit)
        return records

    def _host_mcp_tools(self, channel):
        """ADR 0263: the host runs each call of a direct remote MCP server, with no computer.
        A server that the launcher does not name as remote keeps the guest."""
        mb = _mb()
        if not callable(self.host_mcp_call):
            return

        def execute(tool):
            # Only a write can wait for an approval, so only a write says that no member watches the turn.
            unattended = {'unattended': True} if self._unattended_turn and tool.get('read') is not True else {}
            return lambda grant, _request, call: self.host_mcp_call(
                grant, tool, call['arguments'], check=lambda: self.check(channel), **unattended)

        tools = {}
        for name, tool in self.native_mcp_tools.items():
            if tool['label'] in self.host_mcp_labels and name not in (self.host_tools or {}):
                is_read = tool.get('read') is True
                tools[name] = {'declaration': mb.deepcopy(tool['declaration']), 'execute': execute(tool),
                               'action_class': 'connector', 'observation_class': 'host-read',
                               'execution': 'guest-called', 'review': 'broker',
                               **({'programmatic_read': True, 'concurrent_read': True} if is_read else {})}
        if tools:
            self._add_host_tools(tools)

    def _add_host_tools(self, tools):
        """Add tools to the turn's table. With a view of `_turn_host_tools`, the whole table gains them too."""
        viewed = self.host_tools is not None and self.host_tools is getattr(self, '_proxy_view', None)
        self.host_tools = {**(self.host_tools or {}), **tools}
        if viewed:
            self._proxy_view = self.host_tools
            self._host_tools_all = {**self._host_tools_all, **tools}

    def host_mcp_tool(self, name):
        """ADR 0263: whether the host runs this remote MCP tool itself."""
        entry = (self.host_tools or {}).get(name)
        if entry is None or entry['execution'] != 'guest-called':
            return False
        from ..tool_provenance import provider_host_entry
        return name in self.native_mcp_tools or provider_host_entry(entry)

    def notes_import_due(self):
        """The member's notes are not on the host yet, and this computer can send them."""
        return self.host_driven and not self.host_notes and self.runner_notes and self.note_session is not None

    def is_correction_limit_final(self, channel, round_number):
        """Whether ``round_number`` is this turn's one correction-limit final answer round. The turn
        loop asks, because the terminal event names no diagnostic; the ledger decides, so a replay agrees."""
        return self.ledger.correction_limit_final(self.check(channel), round_number)

    def is_steering_continuation(self, channel, round_number):
        """Whether ``round_number`` continues because the member sent a late steering note."""
        mb = _mb()
        return self.ledger.previous_continuation_code(self.check(channel), round_number) == mb.STEERING_CONTINUATION

    def notes_imported(self, channel, notes):
        """Copy the note files to the host; this turn then reads them there."""
        self.note_session.note_import(self.check(channel), notes)
        self.host_notes = True

    def _preload_without_computer(self, grant):
        """ADR 0243 section 6: whether the opening round reads only the notes on the host, because
        no computer and no saved copy can answer the other reads. A room turn is preloaded as with
        its fresh computer: it reads none of the member's saved context."""
        return (self.guest_absent and not getattr(self, '_room_turn', False)
                and self._saved_context(grant, 'project_context') is None)

    def _saved_context(self, grant, name):
        """ADR 0243 section 6: this read as the computer last answered it, or None.

        A room turn reads none of the member's saved context (ADR 0133): its fresh
        computer never had the member's files."""
        if getattr(self, '_room_turn', False) or not callable(getattr(self.note_session, 'note_read', None)):
            return None
        if name not in self._context_texts:
            self._context_texts[name] = self.note_session.note_read(grant, name) or None
        return self._context_texts[name]

    def context_call(self, channel, call):
        """The host's copy of a whole read, or None when only the computer can answer."""
        if call['name'] == 'skill_view':
            return self._host_skill_view(channel, call['arguments'])
        return None if call['arguments'] else self._saved_context(self.check(channel), call['name'])

    def _host_skill_view(self, channel, arguments):
        """A skill that the host holds needs no computer, and its read keeps the checks of the host
        view tool. A personal skill is a file on the computer, so it returns None, as does a read
        that the host refuses: the computer then answers as before."""
        mb = _mb()
        rows = [row for row in getattr(self, '_skill_index', []) if row.get('name') == arguments.get('name')]
        read = rows[0]['read'] if len(rows) == 1 else None
        tool = {'catalog': 'catalog_skills.view', 'attached': 'attached_skills.view',
                'platform': 'attached_skills.view'}.get(read)
        if tool is None or not (set(arguments) <= {'name', 'file_path'}) or self._catalog is None or not self._catalog.offers(tool):
            return None
        call = {'name': tool, 'arguments': {**arguments, **({'scope': 'platform'} if read == 'platform' else {})}}
        try:
            return self.host_tools[tool]['execute'](self.check(channel), {}, call)
        except mb.ProviderDenied:
            return None

    def context_saved(self, channel, value):
        grant = self.check(channel)
        for name in ('project_context', 'skills_list'):
            if name not in self._context_texts or self._context_texts[name] != (value[name] or None):
                self.note_session.note_write(grant, name, value[name])
                self._context_texts[name] = value[name] or None

    def todo_call(self, call):
        """ADR 0243: the turn's plan, on the host, with Hermes's bounds. dezk-ai/dezk#363: it starts with the open plan that an
        earlier turn of the conversation kept, and :meth:`keep_plan` keeps it for the next turn."""
        mb = _mb()
        from guest.hermes.planning import bounded_todo
        if self._host_todo is None:
            self._host_todo = mb.HostTodo()
            if self._kept_plan:
                self._host_todo.write(self._kept_plan)
            self._plan_revision = self._host_todo.snapshot()['revision']
        return bounded_todo(call['arguments'], store=self._host_todo)

    def _replay_plan(self, records):
        """ADR 0316: the turn's plan lives in the memory of its attempt, so a later attempt replays, in order, the
        todo_list calls of the earlier rounds that have a recorded result. The plan is then the one that the model
        last read. A call with no recorded result did not change the plan of this attempt and gets the unknown note."""
        from ..bot_turn_loop import HOST_STATE_TOOLS
        answered = {wrapper['record'].get('tool_call_id') for wrapper in records
                    if wrapper['record']['type'] == 'tool_result'}
        for wrapper in records:
            if wrapper['record']['type'] != 'tool_call':
                continue
            call = self._bridge_call(wrapper['record'])
            if call['name'] in HOST_STATE_TOOLS and call['id'] in answered:
                self.todo_call(call)

    def keep_plan(self, grant):
        """dezk-ai/dezk#363: at the end of a turn that changed its plan, keep the plan for the next turn of the conversation,
        or remove the kept plan when no item is open. A turn that did not change it leaves the kept plan as it is.
        A delegated child and a room turn keep nothing. A refused write leaves the turn's outcome as it is."""
        mb = _mb()
        if (self._host_todo is None or self._host_todo.snapshot()['revision'] == self._plan_revision
                or getattr(self, 'delegated_child', None) is not None or getattr(self, '_room_turn', False)
                or not callable(getattr(self.note_session, 'plan_write', None))):
            return
        try:
            self.note_session.plan_write(grant, self._host_todo.read())
        except mb.ProviderDenied:
            pass

    def keep_goal_cost(self, grant, usage=None, cache=None):
        """ADR 0316 section 8: at the end of a goal run's turn, give the content service what the run cost. A refused
        or lost write leaves the turn's outcome as it is, and the goal then counts the run's whole spend limit."""
        if not getattr(self, '_goal_run', False) or self.job_spend is None:
            return
        try:
            self.note_session.goal_cost(grant, self.job_spend.total(usage, cache))
        except _mb().ProviderDenied:
            pass

    def turn_table(self):
        """The tool table of a turn before its computer starts, or None to start it now.
        A room's computer is text-only and declares only the catalog bridge (ADR 0133), so a room
        turn needs no image table."""
        if getattr(self, '_room_turn', False):
            from ..image_tool_catalog import room_tool_catalog
            return room_tool_catalog()
        return getattr(self, 'deferred_catalog', None)

    def room_note_tools(self, tools):
        """A room's computer is text-only, so it declares no memory tool; where the owner
        shares the agent's note with the room, the host adds the pinned one, which the host runs."""
        mb = _mb()
        if (self._room_notes is None or not self.host_notes
                or any(item['function']['name'] == 'memory' for item in tools)):
            return tools
        return [*tools, mb.deepcopy(mb.PINNED_GUEST_TOOLS['memory'])]

    def note_call(self, channel, name, arguments):
        """ADR 0243 section 5: one ``memory`` or ``workspace_notes`` call on the host."""
        mb = _mb()
        from ..workspace_note_tools import NoteTool, inspect_all
        grant = self.check(channel)

        def load(target):
            return self.note_session.note_read(grant, target)

        if self._room_turn:
            # A room only adds to the agent's own note, each entry marked with the room,
            # so a member can neither read the profile nor change or remove an earlier entry.
            content = arguments.get('content')
            if (name != 'memory' or self._room_notes is None or arguments.get('target') != 'memory'
                    or arguments.get('action') != 'add' or arguments.get('operations')
                    or type(content) is not str or not content.strip()):
                return mb.json.dumps({'success': False, 'error': 'In a room you can only add an entry to your own '
                                      'notes: target memory, action add, with content.'})
            arguments = {'target': 'memory', 'action': 'add',
                         'content': f'[room: {self._room_notes[:80]}] {content.strip()}'}
        if name != 'workspace_notes' and getattr(self, '_event_turn', False):
            # ADR 0316 section 5: every later turn reads the saved notes, so no outside event may lead to a change.
            return mb.json.dumps({'success': False, 'error': 'An outside event started this turn, so it cannot change '
                                  'the saved notes. Tell the member what is worth saving.'})
        if name == 'workspace_notes':
            # dezk-ai/dezk#363: with the date of each entry of the own note and the profile.
            dated = (lambda target: self.note_session.note_dated(grant, target)) if callable(
                getattr(self.note_session, 'note_dated', None)) else None
            return inspect_all(arguments, load, dated=dated)
        if self._note_tool is None:
            self._note_tool = NoteTool(load, lambda target, text: self.note_session.note_write(grant, target, text),
                                       removals=not (getattr(self, '_scheduled_turn', False)
                                                    or getattr(self, '_agent_reply_turn', False)))
        return self._note_tool.call(arguments)

    def _prepare_turn_host_tools(self, channel, grant, context):
        """Reset turn host tools, configure room/read-only flags, and return ``(bot, connected)``."""
        # A turn adds the provider tools for its own scope, so none carries over from an earlier turn.
        # This runs once for a turn: `_turn_host_tools` runs for each round.
        viewed = self.host_tools is not None and self.host_tools is getattr(self, '_proxy_view', None)
        whole = self._without_provider_tools(self._host_tools_all if viewed else self.host_tools)
        self.host_tools, self._host_tools_all, self._proxy_view = whole, whole, None
        self._turn_host_tools(context)
        # ADR 0133: a room turn's prompt names the sources it may read, so
        # the unread-connector check would take the room's question for a
        # request for those sources; the owner reviews a sourced answer.
        self._room_turn = isinstance(context.get('bot'), dict) and 'families' in context['bot']
        self._scheduled_turn = context.get('scheduled_turn') is True
        self._job_turn = context.get('job_turn') is True
        self._unattended_turn = context.get('member_turn') is not True
        self._goal_run = self._job_turn and context.get('goal_run') is True
        self._background_questions = context.get('background_questions') is True
        self._event_turn = self._job_turn and context.get('event_turn') is True
        # ADR 0316 amendment of 2026-12-20: the end of the job's run time, by which an attempt pauses for the next.
        self._job_deadline = context.get('job_deadline') if self._job_turn else None
        spend = context.get('job_spend') if self._job_turn else None
        self.job_spend = None if spend is None else JobSpend(spend, self.ledger, grant, self.model_rates)
        # ADR 0317: a room turn, a delegated child and a turn that the member did not start never have it.
        self._memory_capture = context.get('memory_capture') is True and not self._room_turn
        self._read_only_turn = isinstance(context.get('bot'), dict) and context['bot'].get('read_only') is True
        self._agent_reply_turn = isinstance(context.get('bot'), dict) and context['bot'].get('agent_reply') is True
        # ADR 0266: before the catalog, which is how a model finds this tool, and before
        # the bot record, because a read-only turn's list holds the host's marked reads.
        connected = self.provider_connection(grant) if not self._room_turn and callable(
            self.provider_connection) else None
        self._proxy_families = ()
        # docs/editions.md: the host tools of a connector kind; the open edition's broker has no such
        # call, so it offers none.
        from ..connector_manifest import add_turn_host_tools
        add_turn_host_tools(self, context['bot'] if self._room_turn else None, connected is True)
        # ADR 0263: register host-run remote MCP tools before building the catalog and read-only
        # bot allowlist so Read tools are advertised as programmatic reads.
        self._host_mcp_tools(channel)
        return self._bot_record(context), connected

    def _prepare_turn_catalog_and_skills(self, grant, context, bot, connected, message_content):
        """Initialize the turn's catalog, preload hints, skill index, and provider connection state."""
        mb = _mb()
        from ..tool_catalog import CatalogView, RunOwner
        self._catalog_owner = RunOwner(grant['owner']['tenant'], grant['owner']['subject'], grant['run'])
        # Owner, 2026-11-16: the tools that the catalog ranks into the declared list follow the
        # conversation's first member message, or its stored summary after a compaction, not each message.
        first_user = next((item['content'] for item in context['prefix']['messages']
                           if item.get('role') == 'user' and isinstance(item.get('content'), str)),
                          message_content)
        from ..conversation_compaction import MARKER
        summary_prefix = MARKER + '\n\n'
        self._catalog_task = (first_user[len(summary_prefix):]
                              if isinstance(first_user, str) and first_user.startswith(summary_prefix)
                              else first_user)
        bot_tools = mb._bot_tools(bot)
        # ADR 0263: `_proxy_mcp_catalog` adds native MCP tools once; keep them out of `host_definitions`
        # so CatalogView never rejects duplicate declarations.
        host_definitions = [item for item in self.guest_called_tools(bot_tools)
                            if item['function']['name'] not in self.native_mcp_tools]
        self._hub_install = context.get('guest_hub_skills') is True
        # The computer's deferred tools that this agent offers, and the public hub
        # tools only where the company turned them on. A room or read-only turn has none.
        guest_deferred = [] if self._room_turn or self._read_only_turn else [
            mb._host_described(mb.deepcopy(mb.PINNED_GUEST_TOOLS[name])) for name in sorted(mb.CATALOGED_GUEST_TOOLS)
            if (bot_tools is None or name in bot_tools) and (self._hub_install or name not in mb.HUB_INSTALL_TOOLS)] + [
            # A workspace without a local MCP server answers a call with an error, as before.
            mb._host_described(mb.deepcopy(item)) for item in mb.MCP_TOOL_DECLARATIONS
            if bot_tools is None or item['function']['name'] in bot_tools]
        self._catalog = CatalogView(
            self._catalog_owner,
            # ADR 0230: the turn's proxy MCP tools are found and described here too.
            host_definitions + guest_deferred + self._proxy_mcp_catalog(bot_tools, host_definitions),
            programmatic_reads=self.programmatic_read_tools(mb._bot_tools(bot)),
            skill_hints=self._proxy_skill_hints(context))
        from ..tool_preload import MAX_HINT_ISSUES, checked_names
        hints = checked_names(context.get('preload_tools', []))
        issues = context.get('preload_hint_issues', 0)
        if type(issues) is not int or not 0 <= issues <= MAX_HINT_ISSUES:
            raise ValueError
        eligible = {entry['function']['name'] for entry in host_definitions}
        self._catalog_hints = [name for name in hints if name in eligible]
        # The skills this turn may read, rendered as metadata in the instructions.
        self._skill_index = context.get('skill_index') or []
        from ..skill_index import computer_rows
        # A room turn has no member computer, so it adds none of its skills.
        if not self._room_turn:
            self._skill_index = [*self._skill_index, *computer_rows(self._saved_context(grant, 'skills_list'),
                                                                    self._skill_index)]
        from ..connector_completion import member_request
        self._skill_request = member_request(next((item.get('content', '') for item in reversed(
            context['prefix']['messages']) if item.get('role') == 'user'), ''))
        # One bounded read for each turn, and none without a connection row or connection state.
        from ..connector_manifest import turn_answers
        answers = turn_answers()
        self._provider_connected = connected if answers is not None and answers.connection_rows(
            self._skill_index) else None
        self._catalog_hint_issues = min(MAX_HINT_ISSUES, issues + len(hints) - len(self._catalog_hints))

    def _prepare_turn_notes_and_event(self, channel, grant, context, bot, message_content, label, plugins):
        """Configure host-loop notes/MCP state and build the turn event."""
        mb = _mb()
        remaining = int(grant['run_deadline'] - self.wall())
        # ADR 0243: the company's turns run on the host loop, on a computer with the runner.
        # Slice 10: an assistant bot takes it too; its held results stay on the host either way.
        # A room turn does too, with its own guest still booted for now.
        if not self.host_loop_image:
            raise mb.ProviderDenied('This computer needs the current image.')
        self.host_driven = True
        # A room's guest is a fresh workspace with none of the member's files, so it must
        # not write the member's notes or the saved context (ADR 0133).
        if self._room_turn:
            self.runner_notes = self.runner_context = False
        read_only = self._read_only_turn
        # ADR 0316 section 3: a job's own turn delegates nothing, as a Hermes child does not.
        self.host_delegation = bool(self.delegation) and not read_only and context.get('job_turn') is not True
        # A room turn and an assistant turn start no background job.
        self.background_jobs = (self.host_delegation and callable(self.job_content) and not self._room_turn
                                and self.assistant is None)
        # Amendment of 2026-12-22: only where a member waits. A routine, or a report of jobs, that started a job
        # by default could start the next one again and again.
        self.background_default = self.background_jobs and context.get('member_turn') is True
        # A room turn reaches the notes only where its owner shares them with the room.
        self._room_notes = (bot.get('room_notes') if self._room_turn and isinstance(bot, dict)
                            and isinstance(bot.get('room_notes'), str) else None)
        self.host_notes = ((not self._room_turn or self._room_notes is not None)
                           and context.get('host_notes') is True and self.note_session is not None)
        self._own_note_text = None
        self._folders = self._note_folders(grant, bot)
        self._source_choice = self._turn_source_choice(grant, context)
        return mb.build_turn_event(
            message_content, label,
            plugins=plugins,
            catalog={'schema': 1, 'revision': self._catalog.revision},
            run_seconds=min(mb.MAX_RUN_SECONDS, remaining) if remaining > mb.DEFAULT_RUN_SECONDS
            else mb.DEFAULT_RUN_SECONDS,
            bot_memory=bot.get('memory') if isinstance(bot, dict) else None,
            # ADR 0263 slice 4: the guest's own MCP client reaches only the servers that are not remote.
            mcp_servers=self.guest_mcp_labels(),
            # docs/editions.md: the turn fields of an extension's tool kinds, or none.
            extension=mb.turn_extension(self, read_only),
            turn_name=grant['run'] if self.turn_name else None,
            host_driven=True)

    def turn(self, channel):
        """Return the admitted user text without accepting a guest object name."""
        mb = _mb()
        self._host_channel = channel
        if not callable(self.agent_context):
            raise mb.ProviderDenied('Model v2 content path unavailable.')
        self._mark('turn_started')
        grant = self.check(channel)
        # ADR 0316: a later attempt continues the turn's recorded rounds under its own run.
        from ..dispatch_queue import run_attempt
        later = run_attempt(grant['message'], grant['run']) > 1
        self._resume_notes = frozenset()
        resumed = self.ledger.resume_turn(grant) if later else None
        self.round_limit = self.turn_round_limit(grant)
        context = self.agent_context(grant)
        self.check(channel, grant)
        # dezk-ai/dezk#363: each turn starts its own plan, from the plan that an earlier turn of the conversation kept.
        self._host_todo, self._kept_plan, self._plan_revision = None, context.get('plan'), 0
        self.resume_plan = self._resume_plan(grant, context, resumed) if later else None
        if self.resume_plan is not None:
            self._replay_plan(context['records'])
        # ADR 0316 amendment of 2026-12-20: this attempt's own run deadline, for its pause.
        self._attempt_deadline = grant.get('run_deadline')
        self._attempt_pause = False
        try:
            message = context['prefix']['messages'][-1]
            if set(message) != {'role', 'content'} or message['role'] != 'user':
                raise ValueError
            label = mb.hashlib.sha256(
                mb.canonical_bytes({'run': grant['run'], 'message': grant['message']})).hexdigest()
            bot, connected = self._prepare_turn_host_tools(channel, grant, context)
            # A room's text-only computer loads no plugin, so a room turn freezes none.
            plugins = self._freeze_plugins(grant, [] if self._room_turn else context.get('plugins') or [])
            self._prepare_turn_catalog_and_skills(grant, context, bot, connected, message['content'])
            event = self._prepare_turn_notes_and_event(
                channel, grant, context, bot, message['content'], label, plugins)
            self._initial_grant = mb.deepcopy(grant)
            self._initial_context = context
            self._keep_turn_base(grant, context)
            self._mark('turn_ready')
            return event
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise mb.ProviderDenied('Admitted model turn unavailable.') from exc

    def _resume_plan(self, grant, context, turn):
        """ADR 0316 phase 1: where a later attempt continues its turn, or None to start at round 1.

        The plan names the next round, its segment and the loop state that the earlier rounds built. Each call
        that the last recorded round made and whose result no record holds gets the closed note
        ``RESUME_UNKNOWN_NOTE``; no tool call runs again. A next round whose only records are the results of all
        those calls, as a job attempt that paused at its run deadline leaves it, sends those results again. A turn
        that delegated work, a turn whose next round has other records, and a round that recorded output after its
        request (a crash while it streamed) are not covered: the attempt ends as an interrupted turn. The call that
        asked the member a question gets the member's answer (``_member_answer``)."""
        from ..denials import DiagnosticDenied
        from ..model_ledger import (FINAL_CONTINUATION_CODES, RESUME_UNKNOWN_NOTE, STEERING_CONTINUATION)
        records = context['records']
        if turn is None:
            if records:
                raise DiagnosticDenied('turn-interrupted')
            return None
        subject, message = grant['owner']['subject'], grant['message']
        number = turn['expected_round']
        prior = [wrapper for wrapper in records if wrapper.get('round', number) < number]
        previous = self.ledger.records.previous_round_observation((subject, message, number - 1))
        if (turn['state'] != 'active' or number < 2 or previous is None
                or previous['observation_end'] != len(prior)
                or any(wrapper['record']['type'] == 'tool_call' and wrapper['record']['name'] == 'delegate_task'
                       for wrapper in prior)):
            raise DiagnosticDenied('turn-interrupted')
        outstanding = self._outstanding(prior)
        if len(prior) != len(records):
            segment = self._recorded_segment(records[len(prior):], outstanding, number)
            self._resume_notes = frozenset()
        else:
            answered = self._member_answer(context.get('question'), outstanding)
            segment = [{'role': 'tool', 'tool_call_id': call['id'], 'name': self._bridge_call(call)['name'],
                        'content': answered.get(call['id'], RESUME_UNKNOWN_NOTE)} for call in outstanding]
            self._resume_notes = frozenset((number, item['tool_call_id']) for item in segment
                                           if item['tool_call_id'] not in answered)
        corrections, final_taken, last = 0, 0, None
        for row in self.ledger.records.earlier_corrections((subject, message, number)):
            code = self.ledger.records.round((subject, message, row[0]))['terminal_diagnostic']
            if code in FINAL_CONTINUATION_CODES:
                final_taken += 1
            elif code != STEERING_CONTINUATION:
                corrections, last = corrections + 1, row[0]
        progress = last is not None and self.ledger.records.productive_round_between(
            (subject, message, last, number)) is not None
        return {'round': number, 'segment': segment, 'corrections': corrections, 'final_taken': final_taken,
                'progress_since_correction': progress,
                'seen_calls': sorted(wrapper['record']['id'] for wrapper in prior
                                     if wrapper['record']['type'] == 'tool_call')}

    def _member_answer(self, asked, outstanding):
        """ADR 0316 amendment of 2026-12-28: ``{call: result}`` for the outstanding ``clarify`` call whose question the
        content service keeps, or an empty dict. A question that is still open, for example after a crash, lets the
        turn wait again. The work ends when its time passed and it stated no default."""
        from ..background_questions import result
        from ..denials import DiagnosticDenied, diagnostic
        if asked is None or asked['call'] not in {call['id'] for call in outstanding}:
            return {}
        text = result(asked)
        if text is not None:
            return {asked['call']: text}
        if asked['state'] == 'open':
            self.provider_wait = {'until': asked['until']}
        self.last_diagnostic = diagnostic('member-answer' if asked['state'] == 'open' else 'question-expired')
        raise DiagnosticDenied(self.last_diagnostic['code'])

    def asks_member(self):
        """ADR 0316 amendment of 2026-12-28: whether ``clarify`` waits for the member's answer in this turn. It is fixed
        for the turn, so that each round has the same text."""
        return (getattr(self, '_background_questions', False) and self.delegated_child is None and self.assistant is None
                and not getattr(self, '_room_turn', False)
                and callable(getattr(self.note_session, 'question_ask', None)))

    def _recorded_segment(self, pending, outstanding, number):
        """ADR 0316: the guest segment that the next round already recorded, as the guest sent it: one result for
        each outstanding call, in the recorded order. Each must project back to its exact record."""
        from ..denials import DiagnosticDenied
        from ..model_ledger import PROXY_MCP_PREFIX, guest_segment_record
        segment = []
        for wrapper in pending:
            record = wrapper['record']
            if wrapper.get('round') != number or wrapper.get('origin') != 'guest-declared' or record.get('type') != 'tool_result':
                raise DiagnosticDenied('turn-interrupted')
            name = (record['name'] if record['name'].startswith(PROXY_MCP_PREFIX)
                    else record.get('bridge_name', record['name']))
            item = {'role': 'tool', 'tool_call_id': record['tool_call_id'], 'name': name, 'content': record['content']}
            if guest_segment_record(item, outstanding) != record:
                raise DiagnosticDenied('turn-interrupted')
            segment.append(item)
        if sorted(item['tool_call_id'] for item in segment) != sorted(call['id'] for call in outstanding):
            raise DiagnosticDenied('turn-interrupted')
        return segment

    def attempt_continues(self):
        """ADR 0316 amendment of 2026-12-20: whether a later attempt continues this job attempt's turn, because
        the job's run time goes on after this attempt's run deadline."""
        from ..dispatch_queue import JOB_ATTEMPT_MIN_SECONDS
        job, own = getattr(self, '_job_deadline', None), getattr(self, '_attempt_deadline', None)
        return (type(job) in (int, float) and type(own) in (int, float)
                and own < job - JOB_ATTEMPT_MIN_SECONDS)

    def attempt_deadline_passed(self):
        """Whether this job attempt's run deadline passed and a later attempt continues its turn."""
        return self.attempt_continues() and self.wall() >= self._attempt_deadline - 1

    def waits_for_provider(self, records, until):
        """ADR 0316 amendment of 2026-12-28: whether this turn may wait for its model provider until ``until`` (None:
        the provider named no time, or the turn waits for its member) and a later attempt continue it. Only a background
        job's or a routine's turn waits, within the queue's bounds (``dispatch_queue``). A room's turn has a time limit
        of its own, and no later attempt continues a turn that delegated work (``_resume_plan``)."""
        from ..dispatch_queue import JOB_ATTEMPT_MIN_SECONDS, ROUTINE_WAIT_SECONDS
        job, now = getattr(self, '_job_turn', False), self.wall()
        if (not (job or getattr(self, '_scheduled_turn', False)) or getattr(self, '_room_turn', False)
                or self.delegated_child is not None or self.assistant is not None
                or any(item['record']['type'] == 'tool_call' and item['record']['name'] == 'delegate_task'
                       for item in records)):
            return False
        end = (self._job_deadline or 0) - JOB_ATTEMPT_MIN_SECONDS if job else now + ROUTINE_WAIT_SECONDS
        return max(now, until or 0) < end

    def _freeze_plugins(self, grant, offered):
        """ADR 0096: fix this turn's plugin set in name order within 1 MiB of
        files, with one frame each; a plugin whose files cannot be read, changed,
        or do not fit is simply not offered. Returns the turn frame entries."""
        mb = _mb()
        self._turn_plugin_tools, self._plugin_frames, self._offered_plugins = {}, [], {}
        if not offered or not callable(self.agent_plugin) or not callable(self.record_plugins):
            return []
        entries, total = [], 0
        reserved = (set(mb.PINNED_GUEST_TOOLS) | set(mb.TOOL_SEARCH_BRIDGE_NAMES) | set(self.host_tools or ())
                    | set(self.native_mcp_tools) | set(self.native_web_tools))
        for item in sorted(offered, key=lambda value: value['name']):
            try:
                answer = self.agent_plugin(grant, item['name'], item['revision'])
                if answer['digest'] != item['digest']:
                    raise mb.ProviderDenied('Company plugin changed.')
                size = sum(len(text.encode('utf-8')) for text in answer['files'].values())
                if total + size > 1024 * 1024:
                    continue
                declarations = [{'type': 'function', 'function': {
                    'name': tool['name'], 'description': tool['description'], 'parameters': tool['parameters']}}
                    for tool in answer['tools']]
                names = {tool['name'] for tool in answer['tools']}
                if names & reserved or names & set(self._turn_plugin_tools):
                    continue
                entry = {'name': answer['name'], 'revision': answer['revision'], 'digest': answer['digest'],
                         'tools': declarations, 'hooks': sorted(answer['hooks'])}
                frame = mb.build_plugin_frame(entry, answer['files'])
                if len(mb.json.dumps(frame, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode('utf-8')) >= mb.MAX_FRAME_BYTES:
                    continue
                if len(mb.json.dumps(entries + [entry], sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode('utf-8')) > mb.MAX_TOOL_BYTES:
                    continue
            except (mb.ProviderDenied, KeyError, TypeError, ValueError, OSError):
                continue
            total += size
            entries.append(entry)
            self._plugin_frames.append(frame)
            for tool, declaration in zip(answer['tools'], declarations, strict=True):
                self._turn_plugin_tools[tool['name']] = (mb.json.loads(mb.json.dumps(declaration)), tool['action_class'])
        if entries:
            # The turn's record names what the guest will receive before it does;
            # without that record the turn offers nothing.
            try:
                self.record_plugins(grant, [{'name': entry['name'], 'revision': entry['revision'],
                                             'digest': entry['digest']} for entry in entries])
            except (mb.ProviderDenied, OSError, ValueError):
                self._turn_plugin_tools, self._plugin_frames = {}, []
                return []
        self._offered_plugins = {entry['name']: entry['revision'] for entry in entries}
        self._mark('plugins_frozen')
        return entries

    def plugin_frames(self):
        """The frames that follow this turn's event, one per offered plugin, in order."""
        return list(self._plugin_frames)

    def _provenance_source(self, grant, round_number, request_digest, tool_call_id, named_call, content,
                           policy_revisions, *, connector):
        """The host-observed provenance record for one connector or browser read result."""
        mb = _mb()
        from ..provenance import compile_source_record
        digest = mb.hashlib.sha256(content.encode('utf-8')).hexdigest()
        binding = self._browser_source_binding(grant, round_number, request_digest, named_call, digest)
        source = compile_source_record(
            source=self._browser_source_id(binding), owner=grant['owner'],
            source_class='connector-read' if connector else 'browser',
            access=({'kind': 'subject-private', 'subject': grant['owner']['subject']}
                    if connector else {'kind': 'unknown-access'}),
            operation=(mb.personal_connector_call_operation(named_call['name'], named_call.get('arguments'))
                       if connector else named_call['name']),
            acquired_at=self.wall(), policy_revisions=policy_revisions, content_digest=digest)
        return {'type': 'provenance_source', 'tool_call_id': tool_call_id, 'name': named_call['name'],
                'binding_digest': binding, 'source': source}
