"""Conversation store actions, attachments, shown files, and history bounding for ``ConversationService``."""

from ..service_rpc import RPC_RESPONSE_LIMIT
from . import _cs

# The companies whose records one content request thread keeps at most.
KEPT_RECORDS_LIMIT = 256
DISPLAY_CUT_NOTE = '\n\n[The rest of this answer is too large to show here.]'


_LIST_ENVELOPE_BYTES = len(b'{"ok":true,"result":[]}\n')


def _strip_turn(turn):
    """Build a shallow copy of ``turn`` with all action previews held back, plus
    the original actions list and exact canonical UTF-8 byte length."""
    cs = _cs()
    actions = turn.get('actions', [])
    omitted = sum(action.get('omitted_after', 0) for action in actions)
    stripped = {**turn, 'actions': []}
    if actions or omitted:
        stripped['actions_omitted'] = len(actions) + omitted
    return stripped, actions, len(cs.canonical(stripped).encode('utf-8'))


def _smallest_size(turn):
    """The turn's encoded size with every action preview held back, as
    bounded_history_response first sizes it: its smallest possible size."""
    return _strip_turn(turn)[2]


def _display_cut(turn, response_limit):
    """A copy of ``turn`` whose text fits ``response_limit`` with actions and
    the trailing part of the answer removed; the note says so. Sizes are
    measured on the wire form (escaped, canonical), never on characters."""
    cs = _cs()
    cut = cs.json_copy(turn)
    cut['actions'] = []
    cut['display_cut'] = True
    # Citation spans describe the complete answer. A display-cut copy uses
    # the historical generic warning, not spans for text that is no longer here.
    cut.pop('citation_details', None)
    # Source titles and snippets are a display aid; the cut copy keeps the text instead.
    cut.pop('source_details', None)
    text = ''.join(chunk for chunk in cut.get('chunks', []) if isinstance(chunk, str))
    user = cut.get('text') if isinstance(cut.get('text'), str) else ''
    note = cs.DISPLAY_CUT_NOTE

    def wire(answer, question, note_on_question):
        value = {**cut, 'chunks': [answer + note] if answer else [],
                 'text': question + (note if note_on_question else '')}
        return len((cs.canonical({'ok': True, 'result': [value]}) + '\n').encode('utf-8')), value

    question_cut = False
    size, value = wire(text, user, question_cut)
    # The answer goes first, a quarter at a time; the question only once the
    # answer is gone, and never below a line of it.
    while size > response_limit and (text or len(user) > 64):
        if text:
            text = text[:len(text) * 3 // 4] if len(text) > 4 else ''
        else:
            user = user[:max(64, len(user) * 3 // 4)]
            question_cut = True
        size, value = wire(text, user, question_cut)
    return value


def bounded_history_response(history, *, response_limit=RPC_RESPONSE_LIMIT, _prepared=None):
    """Fit optional action previews inside the exact existing RPC wire limit."""
    cs = _cs()
    if (_prepared is None
            and not any('actions_omitted' in turn
                        or any(action.get('omitted_after') for action in turn.get('actions', ()))
                        for turn in history)
            and len((cs.canonical({'ok': True, 'result': history}) + '\n').encode('utf-8')) <= response_limit):
        return history
    prepared = [_strip_turn(turn) for turn in history] if _prepared is None else _prepared
    result = [item[0] for item in prepared]
    candidates = [item[1] for item in prepared]
    # Exact UTF-8 wire size of canonical({"ok": True, "result": result}) + "\n".
    size = _LIST_ENVELOPE_BYTES + sum(item[2] for item in prepared) + max(0, len(prepared) - 1)
    if size > response_limit:
        raise cs.ProviderDenied('Conversation history exceeds the transport limit.')
    # Preserve current activity before optional previews from older turns.
    # The returned conversation and per-turn action ordering stay unchanged.
    for turn, actions in zip(reversed(result), reversed(candidates), strict=True):
        for action in actions:
            omitted = turn['actions_omitted']
            action_bytes = len(cs.canonical(action).encode('utf-8')) + (1 if turn['actions'] else 0)
            omitted_delta = -20 if omitted == 1 else len(str(omitted - 1)) - len(str(omitted))
            delta = action_bytes + omitted_delta
            if size + delta > response_limit:
                break
            turn['actions'].append(action)
            if omitted == 1:
                del turn['actions_omitted']
            else:
                turn['actions_omitted'] = omitted - 1
            size += delta
    return result


def bounded_history_page(page, *, response_limit=RPC_RESPONSE_LIMIT):
    """Keep complete newest turns reachable without exceeding the RPC envelope."""
    cs = _cs()
    turns, next_before = page['turns'], page['next_before']
    if not turns:
        return {'turns': [], 'next_before': next_before}
    result_page = {'turns': turns, 'next_before': next_before}
    if (not any('actions_omitted' in turn
                or any(action.get('omitted_after') for action in turn.get('actions', ()))
                for turn in turns)
            and len((cs.canonical({'ok': True, 'result': result_page}) + '\n').encode('utf-8')) <= response_limit):
        return result_page
    # Size each stripped turn once; dropping older turns is O(1) subtraction
    # instead of re-encoding the remainder on every dropped turn.
    prepared = [_strip_turn(turn) for turn in turns]
    body_bytes = sum(item[2] for item in prepared)
    skip = 0
    count = len(prepared)
    while skip < count - 1:
        overhead = len(cs.canonical({'turns': [], 'next_before': next_before}).encode('utf-8')) - 2
        if _LIST_ENVELOPE_BYTES + body_bytes + (count - skip - 1) <= response_limit - overhead:
            break
        body_bytes -= prepared[skip][2]
        skip += 1
        next_before = turns[skip].get('cursor')
    overhead = len(cs.canonical({'turns': [], 'next_before': next_before}).encode('utf-8')) - 2
    if _LIST_ENVELOPE_BYTES + body_bytes + (count - skip - 1) > response_limit - overhead:
        # One turn alone is past the envelope: show it cut rather than
        # refuse the conversation (the product owner's page read "Chat
        # is unavailable" for a conversation whose newest answer was
        # larger than the envelope, 2026-09-21). The record is intact.
        cut_turn = cs._display_cut(turns[-1], response_limit - overhead)
        fitted = cs.bounded_history_response([cut_turn], response_limit=response_limit - overhead)
        return {'turns': fitted, 'next_before': next_before}
    fitted = cs.bounded_history_response(turns[skip:], response_limit=response_limit - overhead,
                                         _prepared=prepared[skip:])
    return {'turns': fitted, 'next_before': next_before}


class StoreActionsAndHistoryMixin:
    """Private conversation store opening, actions, shown file reads, search, and history reads."""

    def open_conversation(self, tenant, *, authorize, resolve_key, owner=None):
        """``owner``: the member whose turns the store records; the service's turn observer, if any, observes them."""
        cs = _cs()
        capability = getattr(self, 'content_database', None)
        if capability is None:
            # Conversations are only in the content database; no SQLite store remains.
            raise cs.ProviderDenied('Current content database required.')
        from ..content_database import open_content_conversations
        from ..conversation_records import ConversationNamespaceMissing
        factory = getattr(self, 'content_factory', None)
        observe = None if owner is None or self.turn_observer is None else self.turn_observer.observer(owner)
        # A request thread reuses the records it opened for this company. Opening them ran the
        # binding and namespace checks; the namespace foreign keys refuse a write of a namespace
        # removed later (BoundNamespaceRecords). The store and its authorization are new.
        kept = None if factory is None else self.kept_records.__dict__.setdefault('records', {})
        records = None if kept is None else kept.get(tenant)
        if records is not None and not records._active:
            store = cs.ConversationStore.from_records(records, authorize=authorize, resolve_key=resolve_key,
                                                      observe=observe, checked=False)
            store.kept_records, store.key_checks = True, self.__dict__.get('key_checks')
            store.transcript_checks = self.__dict__.get('transcript_checks')
            store.notes_known = self.__dict__.get('notes_known')
            return store
        try:
            store = open_content_conversations(capability, tenant, expected_uid=cs.os.geteuid(),
                authorize=authorize, resolve_key=resolve_key, observe=observe,
                factory=factory)
        except ConversationNamespaceMissing:
            raise FileNotFoundError('Conversation namespace not registered.') from None
        if kept is not None:
            if len(kept) >= cs.KEPT_RECORDS_LIMIT:
                kept.clear()
            kept[tenant], store.kept_records = store.records, True
        store.key_checks = self.__dict__.get('key_checks')
        store.transcript_checks = self.__dict__.get('transcript_checks')
        store.notes_known = self.__dict__.get('notes_known')
        return store

    def content_tenants(self, *, after, limit):
        """Registered content namespaces after ``after``, for the hourly pack; no content."""
        records = self.content_factory.open_backend()
        try:
            with records.transaction(readonly=True):
                return [row[0] for row in records._execute('''SELECT tenant FROM content_service.conversation_namespaces
                    WHERE tenant>%s ORDER BY tenant LIMIT %s''', (after, limit)).fetchall()]
        finally:
            records.close()

    def tenant_store(self, tenant):
        """ADR 0107: create a company's conversation store on the first request
        whose login resolved through that company's node binding. Callers pass
        only the owner of such a login, never a presented identifier."""
        cs = _cs()
        if self.role != 'content' or not self.root:
            return
        if getattr(self, 'content_database', None) is None:
            raise cs.ProviderDenied('Current content database required.')
        from ..content_database import register_content_namespace
        # Namespace rows are never deleted, so this process registers each
        # tenant once, not on every request.
        registered = self.__dict__.setdefault('registered_tenants', set())
        with self.store_lock:
            if tenant not in registered:
                register_content_namespace(self.content_database, tenant, expected_uid=cs.os.geteuid())
                registered.add(tenant)

    def shown_file_part(self, store, owner, request):
        import secrets
        cs = _cs()
        lock, reads = self.shown_reads_lock, self.shown_reads
        bound = (owner['tenant'], owner['subject'], request['conversation'], request['message'], request['file'])
        handle = request.get('read')
        if handle is not None and (type(handle) is not str or len(handle) != 32
                                   or any(c not in '0123456789abcdef' for c in handle)):
            raise cs.ProviderDenied('Shown file not found.')
        now = cs.time.monotonic()
        with lock:
            for stale in [key for key, item in reads.items() if item['expires'] <= now]:
                del reads[stale]
            item = reads.get(handle) if handle is not None else None
        if item is not None and item['bound'] == bound:
            data = store.shown_read(item['cipher'], owner['subject'], request['conversation'], request['message'],
                                    item['index'], item['meta'], request['part'])
            return {**item['meta'], 'part': request['part'], 'data': data, 'read': handle}
        cipher, index, meta = store.shown_open(owner['subject'], request['conversation'], request['message'],
                                               request['file'])
        data = store.shown_read(cipher, owner['subject'], request['conversation'], request['message'],
                                index, meta, request['part'])
        if meta['parts'] - 1 <= request['part']:
            return {**meta, 'part': request['part'], 'data': data}
        handle = secrets.token_hex(16)
        with lock:
            while len(reads) >= self.SHOWN_READS:
                del reads[min(reads, key=lambda key: reads[key]['expires'])]
            reads[handle] = {'bound': bound, 'cipher': cipher, 'index': index, 'meta': meta,
                             'expires': now + self.SHOWN_READ_SECONDS}
        return {**meta, 'part': request['part'], 'data': data, 'read': handle}

    def conversation_search(self, store, owner, request):
        """ADR 0204: the owner's current private contexts, newest first, whose bot the owner
        still has. A retired context, a room record, another member's conversation, and a
        conversation of a deleted or no longer shared bot are never read."""
        default = (self.default_bot(owner)
                   if self.bots is not None and self.platform_bot_version is not None else None)
        names = ({bot['id']: bot['name'] for bot in self.bots.list(owner)} if self.bots is not None else None)
        rows = [(bot, conversation) for bot, conversation, _ in store.active_rows(owner['subject'], default_bot=default)
                if names is None or bot in names]
        bots = {conversation: bot for bot, conversation in rows}
        page = store.search(owner['subject'], [conversation for _, conversation in rows], request['query'],
                            cursor=request.get('cursor'))
        for item in page['results']:
            bot = bots[item['conversation']]
            item.update(bot=bot, bot_name=names.get(bot) if names is not None else None)
        return page

    def routine_inbox(self, store, owner, request):
        """Group scheduled routine runs per routine for the signed-in owner, read-only."""
        cs = _cs()
        if self.schedules is None:
            return {'routines': []}
        self.reconcile_schedules(owner, store)
        schedules, turns_by_schedule = self.schedules.owner_inbox(owner, limit=50, turns_limit=400)
        if not schedules:
            return {'routines': []}
        names = ({bot['id']: bot['name'] for bot in self.bots.list(owner)} if self.bots is not None else {})
        conv_messages = {}
        owned_convs = {}
        for item in schedules:
            conv = item['conversation']
            if conv not in owned_convs:
                owned_convs[conv] = bool(store.owned(owner['subject'], conv))
            if not owned_convs[conv]:
                continue
            turn_entries = turns_by_schedule.get(item['id'], [])[:8]
            msg_ids = [entry['message'] for entry in turn_entries if entry.get('message')]
            if msg_ids:
                bucket = conv_messages.setdefault(conv, [])
                for msg_id in msg_ids:
                    if msg_id not in bucket:
                        bucket.append(msg_id)

        summaries_by_conv = {}
        problems_by_conv = {}
        quiet_by_conv = {}
        for conv, msg_ids in conv_messages.items():
            summaries_by_conv[conv] = store.routine_run_summaries(owner['subject'], conv, msg_ids)
            problems_by_conv[conv] = store.routine_problems(owner['subject'], conv, msg_ids)
            quiet_by_conv[conv] = store.quiet_routine_runs(owner['subject'], conv, msg_ids)

        routines = []
        max_bytes = 56000
        used_bytes = len(b'{"routines":[]}')
        for item in schedules:
            conv = item['conversation']
            if not owned_convs.get(conv):
                continue
            prompt_text = ' '.join((item.get('prompt') or '').split())
            if len(prompt_text) > 200:
                prompt_text = prompt_text[:199].rstrip() + '…'
            bot = item.get('bot')
            runs = []
            sum_map = summaries_by_conv.get(conv, {})
            prob_map = problems_by_conv.get(conv, {})
            quiet_set = quiet_by_conv.get(conv, set())
            for entry in turns_by_schedule.get(item['id'], [])[:8]:
                msg_id = entry.get('message')
                if not msg_id:
                    continue
                summary = sum_map.get(msg_id)
                if summary is None:
                    continue
                run = dict(summary)
                if msg_id in prob_map:
                    run['problem'] = prob_map[msg_id]
                if msg_id in quiet_set:
                    run['silent'] = True
                    run['status'] = 'nothing_to_report'
                if 'started_at' not in run and entry.get('started') is not None:
                    run['started_at'] = entry['started']
                runs.append(run)
            record = {
                'id': item['id'],
                'label': cs.routine_label(item.get('name'), item.get('prompt') or ''),
                'conversation': conv,
                'prompt': prompt_text,
                'state': item['state'],
                'due': item['due'],
                'fired_count': item['fired_count'],
                'fired_at': item.get('fired_at'),
                'runs': runs,
            }
            if bot:
                record['bot'] = bot
                if bot in names:
                    record['bot_name'] = names[bot]
            for opt in ('every_seconds', 'timezone', 'calendar', 'paused', 'stopped'):
                if opt in item and item[opt] is not None:
                    record[opt] = item[opt]
            if self.rooms is not None:
                if (room := self.rooms.relay_view(owner['tenant'], owner['subject'], item['id'])) is not None:
                    record['room'] = {'name': room['name'], 'state': room['state']}
            encoded = len(cs.canonical(record).encode('utf-8')) + 1
            if used_bytes + encoded > max_bytes:
                break
            routines.append(record)
            used_bytes += encoded
        return {'routines': routines}

    def _handle_store_action(self, action, request, owner, content, custody, keys):
        cs = _cs()
        access = cs.ConversationAccess(self.consumer, content, custody, keys, self.key_windows)

        def authorize(tenant, subject, operation, conversation, message=None):
            if action == 'cancel' and operation == 'finish' and message == request['message']:
                operation = 'history'
            if (action in ('bot_memory_capture', 'memory_undo') and operation in ('note-read', 'note-write')
                    and conversation == owner['subject']):
                # ADR 0317: the member changes their own notes. Only these two actions reach a note.
                operation = 'feedback'
            return access.authorize(tenant, subject, operation, conversation, message)

        store = self.open_conversation(owner['tenant'], authorize=authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            if action in ('room_share_preview', 'room_share'):
                # ADR 0133, 2026-10-10: a member shares one of their own bot's
                # answers; the room store decides membership and audience.
                return self.room_share(action, request, owner, content, store)
            if action in self._ACTIVE_CONVERSATION_ACTIONS:
                default = self._default_bot_if_enabled(owner)
                if not store.active(owner['subject'], request['conversation'], default_bot=default):
                    raise cs.ProviderDenied('Conversation not found.')
            handler = self._STORE_ACTION_HANDLERS.get(action)
            if handler is None:
                raise cs.ProviderDenied('Content operation denied.')
            result = getattr(self, handler)(store, owner, request)
            self.consumer.check(content)
            # Bound the private transport response; history/history_page are already
            # wire-sized to RPC_HISTORY_RESPONSE_LIMIT by bounded_history_page/response.
            if action not in ('history', 'history_page'):
                from ..model_protocol import MAX_FRAME_BYTES
                cs.canonical_bytes(result, limit=MAX_FRAME_BYTES if action == 'shown_file' else 65536)
            return result
        finally:
            store.close()

    def _transfer_context_state(self, owner, store, conversation, bot, *, previous=None):
        cs = _cs()
        try:
            self.reconcile_schedules(owner, store)
        except (cs.ProviderDenied, cs.sqlite3.Error) as exc:
            # The content pointer has already committed. Let the owner
            # see the successful reset; standing/due reads repair the
            # second store before any old routine can wake.
            cs.logging.getLogger(cs.__name__).warning('Routine transfer pending: %s', type(exc).__name__)
        if previous is not None:
            try:
                self.carry_skills(owner, store, previous, conversation, bot)
            except (cs.ProviderDenied, cs.sqlite3.Error) as exc:
                # The reset has committed; the person reattaches.
                cs.logging.getLogger(cs.__name__).warning('Skill carry-over failed: %s', type(exc).__name__)

    def _create_or_ensure_conversation(self, store, owner, request, *, if_absent):
        cs = _cs()
        bot = request.get('bot')
        if bot is not None:
            cs.identifier(bot)
            if self.bots is None:
                raise cs.ProviderDenied('Agents unavailable.')
            self.bots.current(owner, bot)  # the owner's or shared with them, not suspended or deleted
        elif self.bots is not None and self.platform_bot_version is not None:
            bot = self.default_bot(owner)
        if 'previous' in request:
            cs.identifier(request['previous'])
        result = store.create(owner['subject'], bot, if_absent=if_absent,
                              default_bot=self._default_bot_if_enabled(owner))
        self._transfer_context_state(owner, store, result, bot, previous=request.get('previous'))
        return result

    def _handle_store_create(self, store, owner, request):
        return self._create_or_ensure_conversation(store, owner, request, if_absent=False)

    def _handle_store_ensure(self, store, owner, request):
        return self._create_or_ensure_conversation(store, owner, request, if_absent=True)

    def _handle_store_submit(self, store, owner, request):
        cs = _cs()
        if 'spoken' in request and request['spoken'] is not True:
            raise cs.ProviderDenied('Invalid spoken mark.')  # ADR 0305: true or absent
        voice_status = None
        if 'voice_status' in request:
            from ..voice_tools import optional_voice_status
            voice_status = optional_voice_status(request['voice_status'])
        result = store.submit(owner['subject'], request['conversation'], request['request'], request['text'],
                              attachments=request.get('attachments'), spoken=request.get('spoken', False))
        if voice_status is not None:
            self.record_voice_status(owner, voice_status)
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_cancel(self, store, owner, request):
        store.finish(owner['subject'], request['conversation'], request['message'], 'canceled')
        self.clear_waiting(request['message'])
        if self.schedules is not None:
            self.schedules.agent_messages_cancel(request['message'])  # ADR 0260 section 5
        self.changed(owner, request['conversation'])
        return True

    def _handle_store_steer(self, store, owner, request):
        cs = _cs()
        if 'spoken' in request and request['spoken'] is not True:
            raise cs.ProviderDenied('Invalid spoken mark.')  # ADR 0305: true or absent
        result = store.append_steering(
            owner['subject'], request['conversation'], request['message'],
            request['request'], request['text'], spoken=request.get('spoken') is True)
        self.changed(owner, request['conversation'])
        return result

    # ADR 0316 section 3: the most jobs that the agent panel lists, and the length of a task that it shows.
    JOBS_SHOWN = 20
    JOB_TASK_SHOWN = 1000

    def _handle_store_jobs(self, store, owner, request):
        """The background jobs that this conversation's agent started for its owner: the unended ones first, then the
        newest. Times, limits and closed codes are the host's; the task and the latest step are the owner's content."""
        cs = _cs()
        if self.schedules is None or self.bots is None:
            return {'agent': None, 'jobs': []}
        from ..denials import CATALOG

        def readable(read, row):
            # The conversation that started a job can have expired; the job still shows and stops.
            try:
                return read(row)
            except cs.ProviderDenied:
                return None
        agent, shown = self.conversation_bot(owner, request['conversation']), []
        for row in self.schedules.agent_jobs_of(owner, agent, limit=self.JOBS_SHOWN):
            running = row['ended'] is None
            task = readable(store.agent_job_task, row)
            failed = row['state'] in ('failed', 'expired') and row['outcome'] in CATALOG
            shown.append({
                'id': row['id'], 'state': row['state'], 'stopping': running and row['outcome'] is not None,
                'outcome': None if running else row['outcome'],
                'detail': CATALOG[row['outcome']][1] if failed else None,
                'created': row['created'], 'ended': row['ended'],
                'run_seconds': cs.json.loads(row['limits'])['run_seconds'],
                'task': None if task is None else task[:self.JOB_TASK_SHOWN],
                'step': readable(store.agent_job_step, row) if running and row['job_turn'] is not None else None,
                # ADR 0316 amendment of 2026-12-28: the chat edge shows it only while the queue waits for its answer.
                'question': readable(lambda job: store.question_shown(owner['subject'], job['job_conversation'],
                                                                      job['job_turn']), row)
                if running and row['job_turn'] is not None else None,
                'turn': row['job_turn']})
        return {'agent': agent, 'jobs': shown}

    def _handle_store_job_stop(self, store, owner, request):
        """The member's stop of one background job of this conversation's agent. It is a request that the owner's
        host carries out, as the agent's own stop is. Return whether the job had not ended."""
        cs = _cs()
        cs.identifier(request['job'])
        row = self.schedules.agent_job(request['job']) if self.schedules is not None and self.bots is not None else None
        agent = None if row is None else self.conversation_bot(owner, request['conversation'])
        if row is None or (row['tenant'], row['subject'], row['agent']) != (owner['tenant'], owner['subject'], agent):
            raise cs.ProviderDenied('Background job not found.')
        if row['ended'] is not None:
            return {'stopping': False}
        store.agent_job_stop(owner['subject'], agent, row['id'], 'canceled-by-member')
        self.changed(owner, request['conversation'])
        return {'stopping': True}

    def _handle_store_question_answer(self, store, owner, request):
        """ADR 0316 amendment of 2026-12-28: the member's own answer to the question that a background turn waits for:
        a routine's turn of this conversation, or a job's turn of this conversation's agent. It is text for the agent
        and grants nothing."""
        cs = _cs()
        cs.identifier(request['turn'])
        check_only = request.get('check_only', False)
        if type(check_only) is not bool:
            raise cs.ProviderDenied('Content operation denied.')
        row = (self.schedules.agent_job_for_turn(request['turn'])
               if self.schedules is not None and self.bots is not None else None)
        conversation = request['conversation']
        if row is not None:
            agent = self.conversation_bot(owner, conversation)
            if (row['tenant'], row['subject'], row['agent']) != (owner['tenant'], owner['subject'], agent):
                raise cs.ProviderDenied('Background question not found.')
            conversation = row['job_conversation']
        store.question_answer(owner['subject'], conversation, request['turn'], request['question'], request['text'],
                              shown=request['conversation'], check_only=check_only)
        if not check_only:
            self.changed(owner, request['conversation'])
        return True

    # ADR 0316 section 8: the length of a goal's last result that the panel shows.
    GOAL_RESULT_SHOWN = 1000

    def _handle_store_goal(self, store, owner, request):
        """The goal of this conversation's agent for its owner, or None: one that has not ended, or the newest one when
        it is complete. The state, the counts and the limits are the host's; the texts are the owner's content."""
        cs = _cs()
        if self.schedules is None or self.bots is None:
            return None
        row = self.schedules.agent_goal_of(owner, self.conversation_bot(owner, request['conversation']))
        if row is None or row['state'] == 'cleared':
            return None

        def readable(read, value):
            # The conversation where the member set the goal can have expired; the goal still shows and ends.
            try:
                return read(value)
            except cs.ProviderDenied:
                return None
        content = readable(store.agent_goal_content, row) or {'objective': None, 'check': None}
        job = None if row['job'] is None or not row['settled'] else self.schedules.agent_job(row['job'])
        last = None if job is None else readable(lambda value: self._job_report_item(store, owner, value)['summary'], job)
        return {'id': row['id'], 'state': row['state'], 'reason': row['reason'], **content,
                'runs': row['runs'], 'limits': row['limits'], 'spent_micros': row['spent_micros'],
                'running': not row['settled'], 'next_run': row['next_run'], 'created': row['created'],
                # ADR 0316 amendment of 2026-12-28: when the goal tries its model provider again; a run that waits
                # itself gets its time from the queue. The chat edge reads it there and removes the two identifiers.
                'waits_until': None if row['waiting_since'] is None else row['next_run'],
                'agent': row['agent'], 'job': None if row['settled'] else row['job'],
                'ended': row['ended'], 'last': None if last is None else last[:self.GOAL_RESULT_SHOWN]}

    def _handle_store_goal_decide(self, store, owner, request):
        """The member's own decision on a goal of this conversation's agent: ``start`` or ``decline`` a proposed one,
        ``resume`` one that stopped, or ``clear`` one that has not ended. No model reaches this action. Return whether it changed."""
        cs = _cs()
        decision, limits = request['decision'], {'runs', 'budget_micros'} & set(request)
        cs.identifier(request['goal'])
        if decision not in ('start', 'decline', 'resume', 'clear') or bool(limits) != (decision == 'resume'):
            raise cs.ProviderDenied('Invalid goal decision.')
        row = self.schedules.agent_goal(request['goal']) if self.schedules is not None and self.bots is not None else None
        agent = None if row is None else self.conversation_bot(owner, request['conversation'])
        if row is None or (row['tenant'], row['subject'], row['agent']) != (owner['tenant'], owner['subject'], agent):
            raise cs.ProviderDenied('Goal not found.')
        now = self.wall()
        if decision == 'start':
            changed = self.schedules.agent_goal_confirm(owner, row['id'], now=now)
        elif decision == 'resume':
            changed = self.schedules.agent_goal_resume(owner, row['id'], request['runs'], request['budget_micros'], now=now)
        else:
            changed = self.schedules.agent_goal_clear(owner, row['id'], now=now, proposed=decision == 'decline')
        self.changed(owner, request['conversation'])
        return {'changed': changed}

    def _handle_store_feedback(self, store, owner, request):
        result = store.record_feedback(owner['subject'], request['conversation'], request['message'],
                                       request['rating'], request['comment'])
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_rename(self, store, owner, request):
        # Only the owner's current private context: a room record, a retired
        # context, and another member's conversation are not found above.
        result = store.rename(owner['subject'], request['conversation'], request['title'])
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_learn_draft(self, store, owner, request):
        # ADR 0202 /learn: the owner's inactive draft, for the card under the reply.
        return store.skill_draft(owner['subject'], request['conversation'], request['draft'])

    def _handle_store_learn_draft_close(self, store, owner, request):
        # After the member's Save or Cancel. Closing saves nothing on the computer.
        result = store.close_skill_draft(owner['subject'], request['conversation'], request['draft'])
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_bot_memory_capture(self, store, owner, request):
        # The member who uses the agent decides for their own notes, so the owner of a shared agent decides nothing here.
        cs = _cs()
        if self.bots is None:
            raise cs.ProviderDenied('Agents unavailable.')
        current = self.bots.current(owner, request['bot'])
        if (self.bots.kind_of(owner, request['bot']) is not None
                or current['tools'] is not None and 'memory' not in current['tools']):
            raise cs.ProviderDenied('This agent keeps no memory.')
        if 'on' in request:
            store.set_memory_capture(owner['subject'], request['bot'], request['on'])
        return {'id': request['bot'], 'on': store.memory_capture(owner['subject'], request['bot'])}

    def _handle_store_memory_undo(self, store, owner, request):
        result = store.undo_learned(owner['subject'], request['conversation'], request['message'])
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_past_conversations(self, store, owner, request):
        # Owner, 2026-11-03: the owner's own earlier conversations with one bot, which
        # New chat replaced; the store lists only this owner's records and skips room records.
        cs = _cs()
        cs.identifier(request['bot'])
        default = self._default_bot_if_enabled(owner)
        return store.past_conversations(owner['subject'], request['bot'], default_bot=default,
                                        before=request.get('before'))

    def _handle_store_reopen_conversation(self, store, owner, request):
        # The reopened conversation becomes its bot's current context; the one it replaces
        # stays the owner's record. Routines and selected skills move with the context, as a reset moves them.
        default = self._default_bot_if_enabled(owner)
        bot = store.bot_of(owner['subject'], request['conversation']) or default
        previous = next((current for current_bot, current, _ in store.active_rows(owner['subject'], default_bot=default)
                         if current_bot == bot), None)
        result = store.reopen(owner['subject'], request['conversation'], default_bot=default)
        carry_from = previous if previous is not None and previous != result else None
        self._transfer_context_state(owner, store, result, bot, previous=carry_from)
        self.changed(owner, result)
        return result

    def _handle_store_conversations(self, store, owner, request):
        # Chat lists only current contexts.
        default = self._default_bot_if_enabled(owner)
        return [dict(item, bot=item['bot'] or default)
                for item in store.conversation_list(owner['subject'], before=request.get('before'),
                                                    bot=request.get('bot'), default_bot=default)]

    def _handle_store_active(self, store, owner, request):
        default = self._default_bot_if_enabled(owner)
        return [{'bot': bot, 'conversation': conversation}
                for bot, conversation, _ in store.active_rows(owner['subject'], default_bot=default)]

    def _handle_store_attachment_wrap(self, store, owner, request):
        from ..chat_attachments import key_bytes
        return store.wrap_attachment_key(owner['subject'], request['attachment'], key_bytes(request['key']),
                                         request['size'], request['sha256'])

    def _handle_store_attachment_key(self, store, owner, request):
        from ..chat_attachments import key_value
        return {'key': key_value(store.own_attachment_key(owner['subject'], request['attachment']))}

    def _handle_store_shown_versions(self, store, owner, request):
        return store.shown_versions(owner['subject'], request['conversation'], request['path'])

    def _handle_store_conversation_files(self, store, owner, request):
        from ..conversation_files import checked
        return checked(store.conversation_files(owner['subject'], request['conversation']))

    def _handle_store_history_page(self, store, owner, request):
        # ADR 0061: the owner's own read is the one read that carries feedback.
        cs = _cs()
        return cs.bounded_history_page(store.history_page(
            owner['subject'], request['conversation'], before=request['before'], limit=request['limit'],
            include_feedback=True), response_limit=cs.RPC_HISTORY_RESPONSE_LIMIT)

    def _checked_note_target(self, owner, request):
        cs = _cs()
        scope, bot = request['scope'], request['bot']
        if (type(scope) is not str or scope not in cs.ConversationStore.NOTE_SCOPES
                or type(bot) is not str or (scope == 'bot') != bool(bot)):
            raise cs.ProviderDenied('Invalid workspace note.')
        if scope == 'bot':
            cs.identifier(bot)
            if self.bots is None:
                raise cs.ProviderDenied('Agents unavailable.')
            self.bots.current(owner, bot)
        return scope, bot

    def _handle_store_note_read(self, store, owner, request):
        scope, bot = self._checked_note_target(owner, request)
        return store.member_note_read(owner['subject'], scope, bot)

    def _handle_store_note_append(self, store, owner, request):
        scope, bot = self._checked_note_target(owner, request)
        return store.member_note_append(owner['subject'], scope, request['text'], request['date'], bot)

    def _handle_store_note_save(self, store, owner, request):
        scope, bot = self._checked_note_target(owner, request)
        return store.member_note_save(owner['subject'], scope, request['text'], request['version'], bot)

    def _handle_store_history(self, store, owner, request):
        cs = _cs()
        history = store.history(owner['subject'], request['conversation'], include_requests=True,
                                include_feedback=True)
        try:
            return cs.bounded_history_response(history, response_limit=cs.RPC_HISTORY_RESPONSE_LIMIT)
        except cs.ProviderDenied:
            # The whole conversation no longer fits one reply: answer
            # with the newest turns that do, the last cut for display,
            # as the paged read does (a client on the unpaged read saw
            # "chat unavailable" for a long conversation, 2026-09-21).
            return cs.bounded_history_page({'turns': history, 'next_before': None},
                                           response_limit=cs.RPC_HISTORY_RESPONSE_LIMIT)['turns']
