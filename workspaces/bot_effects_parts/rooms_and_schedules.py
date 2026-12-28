"""Room profiles, shared notes, room files/helpers, schedules/routines, and room/relay answer publishing."""

from . import _be


class RoomsAndSchedulesMixin:
    """Domain mixin for room turns, room files/helpers, schedules/routines, and answer relays."""

    def room_profile(self, conversation, message):
        rooms = getattr(self.content, 'rooms', None)
        turn = rooms.turn_for(conversation, message) if rooms is not None else None
        return list(turn['profile']) if turn else []

    def room_notes(self, conversation, message):
        rooms = getattr(self.content, 'rooms', None)
        return rooms.shared_notes(conversation, message) if rooms is not None else None

    def room_note_allowed(self, store, owner, conversation, message, target, *, write=False):
        """A room turn reaches only the agent's own note, and only where its owner shares that note
        with the room (ADR 0254). The model broker narrows a room turn the same way; this is the
        content service's own application guard. The stored origin of the turn decides room or member, and
        a room turn with no room record is refused: a missing record fails closed."""
        be = _be()
        origin = self.stored_origin(store, owner, conversation, message)
        if origin is be._ORIGIN_UNKNOWN:
            return False
        if origin != 'room':
            # ADR 0316 section 5: an event's turn reads the notes and changes none.
            return not (write and origin == 'event')
        rooms = getattr(self.content, 'rooms', None)
        room = rooms.turn_for(conversation, message) if rooms is not None else None
        return room is not None and target == 'memory' and be.MEMORY_SOURCE in room['profile']

    def stored_origin(self, store, owner, conversation, message):
        """The stored origin of the turn, None for the member's own message, or _ORIGIN_UNKNOWN for no such turn."""
        be = _be()
        key = (owner['subject'], conversation, message)
        with be._TURN_VALUES_LOCK:
            origin = self.__dict__.get('_turn_origins', {}).get(key, be._ORIGIN_UNKNOWN)
        if origin is be._ORIGIN_UNKNOWN:
            # No origin kept for this turn, for example after a restart: read the turn's own request.
            turn = store.history_turn(owner['subject'], conversation, message, include_details=False,
                                      required=False, prior=False)
            origin = be._ORIGIN_UNKNOWN if turn is None else turn.get('origin')
        return origin

    def captures_memory(self, store, owner, bot, origin):
        """ADR 0317: whether a turn may save facts from the member's messages. The member started the turn and
        turned the capture on for this agent, the agent has its memory tool, and no room reads the agent's own note:
        such a room would show what the member said in a private chat."""
        be = _be()
        if origin is not None or bot.get('kind') or (bot['tools'] is not None and 'memory' not in bot['tools']):
            return False
        try:
            enabled = store.memory_capture(owner['subject'], bot['bot'])
        except be.ProviderDenied:
            return False
        if not enabled:
            return False
        rooms = getattr(self.content, 'rooms', None)
        return rooms is None or not any(
            item['bot'] == bot['bot'] and item['owner'] == owner['subject'] and be.MEMORY_SOURCE in item['profile']
            for room in rooms.visible(owner['tenant'], owner['subject']) for item in room['bots'])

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
        be = _be()
        try:
            records = store.agent_records(owner['subject'], conversation, message)
        except be.ProviderDenied:
            return None
        from ..connector_manifest import source_tool
        tool = source_tool()  # docs/editions.md: the open edition has no such tool.
        NAME, SOURCE_FAMILIES = (tool.NAME, tool.SOURCE_FAMILIES) if tool is not None else (None, {})
        from guest.hermes.protocol import proxy_mcp_tool_name
        from ..room_store import mcp_labels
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
        from ..schedule_store import ScheduleRefused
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
        from ..schedule_store import ScheduleRefused
        be = _be()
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
        except (ScheduleRefused, be.ProviderDenied):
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
        failed, stopped or unverified run posts nothing, and neither does a run
        with nothing to report (ADR 0313 amendment). An answer written in
        the run's final round starts with a line that says it may be incomplete
        (owner decision 2026-10-25)."""
        be = _be()
        rooms, schedules = getattr(self.content, 'rooms', None), self.content.schedules
        if rooms is None or schedules is None:
            return
        try:
            chain = schedules.chain(message)
        except be.ProviderDenied:
            return
        if chain is None or rooms.relay_state(chain['schedule']['id']) != 'active':
            return
        try:
            record = be.stored_turn(store, owner, conversation, message)
            text = be.published_answer(record) if record else ''
            if not text or record['outcome'] != 'completed' or record.get('silent'):
                return
            if record.get('final_round') is True:
                text = f'{be.RELAY_PARTIAL_MARK}\n\n{text}'
            if len(text.encode('utf-8')) > be.POST_LIMIT:
                text = text.encode('utf-8')[:be.POST_LIMIT - 4].decode('utf-8', 'ignore') + ' …'
            result = rooms.relay_post(chain['schedule']['id'], message, text, now=self.content.wall())
        except be.ProviderDenied as exc:
            be.logging.getLogger(__name__).warning('Routine answer not posted to its room: schedule=%s reason=%s',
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
            raise _be().ProviderDenied('Room folder unavailable.')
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
        from ..room_store import skill_names
        from ..skill_frontmatter import room_helpers_of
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
        from ..room_store import skill_names
        from ..skill_frontmatter import room_helpers_of
        be = _be()
        if turn is None:
            raise be.ProviderDenied('Room folder unavailable.')
        skill, helper = request['skill'], request['helper']
        if type(skill) is not str or type(helper) is not str or len(skill) > 64 or len(helper) > 64:
            raise be.ProviderDenied('Invalid room skill helper.')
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
        if type(code) is not str or be.hashlib.sha256(code.encode('utf-8')).hexdigest() != pins[0][helper]:
            return {'refused': f'{helper} does not match the SHA-256 that {skill} pins.'}
        return {'skill': skill, 'revision': item.revision, 'helper': helper, 'sha256': pins[0][helper],
                'prefix': pins[1], 'code': code}

    def publish_room_answer(self, store, owner, conversation, message):
        """ADR 0133: a finished room turn's answer is a publication to the room's
        current members, at once when the profile was empty (the answer drew
        only on the room) and after the owner's review otherwise; a turn that
        ended without one tells the room only that the bot did not answer."""
        be = _be()
        rooms = getattr(self.content, 'rooms', None)
        if rooms is None:
            return
        turn = rooms.turn_for(conversation, message)
        if turn is None or turn['state'] != 'running':
            return
        review = False
        try:
            record = be.stored_turn(store, owner, conversation, message)
            text = be.published_answer(record) if record else ''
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
        except be.ProviderDenied as exc:
            be.logging.getLogger(__name__).warning('Room answer not published: turn=%s reason=%s', turn['id'], exc)
            return
        # ADR 0225: an answer that waits for review wakes its owner's review queue.
        self.content.room_changed(turn['tenant'], turn['room'], owner=turn['owner'] if review else None)

    def _effect_schedule(self, action, request, grant, bot, opts):
        # A schedule needs no conversation key: it is a host record bound to
        # this run's owner, conversation and login, never to model-supplied
        # names. The reviewer already judged the call under 'automation'.
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        schedules = self.content.schedules
        if schedules is None or (self.capabilities is not None and not self.capabilities['schedules']):
            # The profile's ceiling: a guest-declared schedule call that
            # reached this far (no host tool offered it) is refused here.
            raise _be().ProviderDenied('Scheduling unavailable.')
        rooms = getattr(self.content, 'rooms', None)
        room_turn = rooms.turn_for(conversation, message) if rooms is not None else None
        if action == 'schedule.propose':
            request = self.zoned_spec(request, grant)
        if room_turn is not None:
            # ADR 0133, 2026-10-10: in a room turn the schedule tools are the
            # room's routines; a proposal waits for the bot owner's approval,
            # and only a person cancels one.
            return self.room_routine_effect(rooms, room_turn, action, request, grant)
        if action != 'schedule.list' and (schedules.agent_job_for_turn(message) or {}).get('subscription') is not None:
            # ADR 0316 section 5: no outside event may lead to a routine, which would run again without the event.
            return {'refused': 'An outside event started this turn, so it cannot change routines. Tell the member '
                               'what to set up.'}
        if action == 'schedule.propose':
            from ..schedule_store import ScheduleRefused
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
            from ..schedule_store import ScheduleRefused
            try:
                result = schedules.cancel(owner, conversation, request['schedule'], running_message=message)
            except ScheduleRefused as exc:
                result = {'refused': str(exc)}
        if action != 'schedule.list' and not (isinstance(result, dict) and 'refused' in result):
            self.content.changed(owner, conversation)  # an open page refreshes its list
        return result

    def _effect_room_skill_helper(self, action, request, grant, bot, opts):
        # ADR 0292: the pinned helper of a skill that this room turn's profile names.
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise _be().ProviderDenied('Room folder unavailable under the current capability ceiling.')
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        rooms = getattr(self.content, 'rooms', None)
        return self.room_skill_helper(rooms.turn_for(conversation, message) if rooms is not None else None,
                                      owner, conversation, bot, request['run'], message, request)

    def _effect_room_files(self, action, request, grant, bot, opts):
        # The room folder is a room feature, gated like every other one.
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise _be().ProviderDenied('Room folder unavailable under the current capability ceiling.')
        # ADR 0133, 2026-10-10: the room folder, bound to this run's own room
        # turn; a run that is not a room turn has no folder.
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        rooms = getattr(self.content, 'rooms', None)
        turn = rooms.turn_for(conversation, message) if rooms is not None else None
        owned = (self.room_skill_owner(turn, owner, conversation, bot, request['run'], message, request['name'])
                 if action == 'room.files.write' else None)
        if owned is not None:
            return {'refused': f'{owned[1]} files belong to the {owned[0]} skill; change them with '
                               'room.skill.run, not room.files.write.'}
        return self.room_file_effect(rooms, turn, action, request)
