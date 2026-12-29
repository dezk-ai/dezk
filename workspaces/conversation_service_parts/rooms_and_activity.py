"""Room actions, room turns, alerts, and tenant activity handlers for ``ConversationService``."""

import time

from ..activity_state import WINDOW_SECONDS
from . import _cs


class RoomAndActivityMixin:
    """Room operations, routine relays, alerts, and activity snapshots."""

    def room_action(self, action, request, owner, content):
        """A member's room reads and posts, under their current login. The room
        store decides membership and audience from the publisher's copy; a room
        the member is not in answers as not found."""
        cs = _cs()
        if self.rooms is None:
            raise cs.ProviderDenied('Rooms unavailable.')
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise cs.ProviderDenied('Rooms are unavailable in this profile.')
        self.consumer.check(content)
        tenant, subject = owner['tenant'], owner['subject']
        if action == 'rooms':
            visible = self.rooms.visible(tenant, subject)
            labels = None
            if self.bots is not None and visible:
                bot_ids = sorted({bot['bot'] for room in visible for bot in room['bots'] if bot.get('bot')})
                labels = self.bots.activity_labels(tenant, bot_ids) if bot_ids else {}
            return [self.named_bots(tenant, room, labels=labels) for room in visible]
        if action == 'room_reviews':
            # ADR 0178: one queue of the owner's answers awaiting review, across rooms.
            return self.rooms.reviews(tenant, subject)
        cs.identifier(request['room'])
        if action == 'room_changes':
            with self.versions_lock:
                return {'version': self.room_versions.get((tenant, request['room']), 0)}
        if action == 'room_history':
            result = self.rooms.history(tenant, subject, request['room'], now=self.wall(), **(
                {'limit': request['limit']} if 'limit' in request else {}))
            result['room'] = self.named_bots(tenant, result['room'])
            return result
        if action == 'room_routine':
            # ADR 0133, 2026-10-10: the bot owner approves or declines a room
            # routine; the owner or its creator cancels it.
            result = self.rooms.routine_decision(tenant, subject, request['room'], request['routine'],
                                                 request['decision'], now=self.wall())
            self.room_changed(tenant, request['room'])
            return result
        if action == 'room_folder':
            return self.rooms.folder(tenant, subject, request['room'])
        if action == 'room_file':
            # ADR 0145 as amended by ADR 0178: a preview from a post's file chip names the post.
            return self.rooms.file_part(tenant, subject, request['room'], request['name'], request['part'],
                                        post=request.get('post'))
        if action == 'room_context_chunk':
            import base64
            import binascii
            try:
                data = base64.b64decode(request['data'], validate=True) if type(request['data']) is str else None
            except (binascii.Error, ValueError):
                data = None
            if data is None:
                raise cs.ProviderDenied('Invalid room file part.')
            return self.rooms.upload_chunk(tenant, subject, request['room'], request['room_bot'], request['upload'],
                                           request['offset'], data, now=self.wall())
        if action in ('room_context', 'room_context_file', 'room_context_file_remove'):
            # ADR 0133, 2026-10-10: only the bot's owner gives it context for a room.
            if action == 'room_context':
                result = self.rooms.set_context(tenant, subject, request['room'], request['room_bot'],
                                                request['notes'], now=self.wall())
            elif action == 'room_context_file':
                data = self.rooms.take_upload(tenant, subject, request['room'], request['room_bot'],
                                              request['upload'], request['size'], request['sha256'])
                result = self.rooms.add_context_file(tenant, subject, request['room'], request['room_bot'],
                                                     request['name'], data, now=self.wall(), upload=request['upload'])
            else:
                result = self.rooms.remove_context_file(tenant, subject, request['room'], request['room_bot'],
                                                        request['name'], now=self.wall())
            self.room_changed(tenant, request['room'])
            return result
        if action == 'room_consent':
            # ADR 0133: the owner's review of an answer that drew on their sources.
            self.rooms.require_member(tenant, subject, request['room'])
            result = self.rooms.consent(tenant, subject, request['turn'], request['decision'], now=self.wall(),
                                        room=request['room'])
            self.room_changed(tenant, request['room'], owner=subject)
            return result
        ask, asks = request.get('ask'), request.get('asks')
        if asks is not None and (type(asks) is not list or not asks):
            raise cs.ProviderDenied('Invalid room agents.')
        names = {}
        for value in ([ask] if ask is not None else asks or []):
            # A mention names an accepted bot of the room; its owner's bot name
            # is the content service's record, shown on the answer.
            bot = self.rooms.bot_in(tenant, subject, request['room'], value)
            names[value] = self.bots.name_of(tenant, bot['bot']) if self.bots is not None else None
        post = self.rooms.post(tenant, subject, request['room'], request['request'], request['text'],
                               now=self.wall(), ask=ask, bot_name=names.get(ask), asks=asks,
                               bot_names=names if asks is not None else None, quote=request.get('quote'))
        self.room_changed(tenant, request['room'])
        return post

    def schedule_room(self, owner, request):
        """ADR 0133, 2026-10-11: the owner approves the room a private routine of
        this conversation posts to, for its members now, or cancels the routine."""
        cs = _cs()
        if self.rooms is None:
            raise cs.ProviderDenied('Rooms unavailable.')
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise cs.ProviderDenied('Rooms are unavailable in this profile.')
        cs.identifier(request['schedule'])
        if not any(item['id'] == request['schedule'] for item in self.schedules.list(owner, request['conversation'])):
            raise cs.ProviderDenied('Schedule not found.')
        if request['decision'] == 'cancel':
            self.schedules.cancel(owner, request['conversation'], request['schedule'], reason='owner')
            # The cancel stands even when the relay already ended or
            # never existed; ending it is the same idempotent end as schedule_cancel.
            self.rooms.end_relay(request['schedule'], 'canceled', now=self.wall())
            result = {'state': 'ended'}
        else:
            result = self.rooms.relay_decision(owner['tenant'], owner['subject'], request['schedule'],
                                               request['decision'], request.get('digest'), now=self.wall())
        self.changed(owner, request['conversation'])
        return result

    def room_share(self, action, request, owner, content, store):
        """ADR 0133, 2026-10-10: one finished answer of the member's own
        conversation, shared to a room they are in after they saw the exact
        text and the room's current members. The bot never shares on its own."""
        cs = _cs()
        if self.rooms is None:
            raise cs.ProviderDenied('Rooms unavailable.')
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise cs.ProviderDenied('Rooms are unavailable in this profile.')
        cs.identifier(request['room'])
        cs.identifier(request['conversation'])
        cs.identifier(request['message'])
        default = (self.default_bot(owner) if self.bots is not None and self.platform_bot_version is not None else None)
        if not store.active(owner['subject'], request['conversation'], default_bot=default):
            raise cs.ProviderDenied('Conversation not found.')
        record = store.history_turn(owner['subject'], request['conversation'], request['message'],
                                    include_details=False, required=False)
        from ..conversations import published_answer  # An internal issue.
        text = published_answer(record) if record else ''
        if not text or record['outcome'] not in ('completed', 'unverified'):
            raise cs.ProviderDenied('Only a finished answer can be shared.')
        if len(text.encode('utf-8')) > 8000:
            raise cs.ProviderDenied('This answer is longer than a room post (8,000 bytes); ask the agent for a shorter one.')
        bot_name = 'an agent'
        if self.bots is not None:
            try:
                bot = self.turn_bot_version(owner, request['conversation'])
                bot_name = bot.get('name') or (self.bots.name_of(owner['tenant'], bot['bot']) if bot.get('bot') else None) or bot_name
            except cs.ProviderDenied:
                pass
        if action == 'room_share_preview':
            result = {**self.rooms.share_preview(owner['tenant'], owner['subject'], request['room'], text),
                      'bot_name': bot_name}
        else:
            cs.identifier(request['request'])
            result = self.rooms.share(owner['tenant'], owner['subject'], request['room'], request['request'], text,
                                      bot_name, request['digest'], now=self.wall())
            if result.get('posted'):
                self.room_changed(owner['tenant'], request['room'])
            elif result.get('changed'):
                # The refreshed preview still names the bot it is shared from.
                result['bot_name'] = bot_name
        self.consumer.check(content)
        return result

    def room_turns(self, action, request):
        """Room turns (ADR 0133). ``room.standing`` and ``room.bind`` are the
        publisher's: every unanswered turn gets an authority in the control
        plane, published like a schedule's, and the content service learns
        the digest and the fresh workspace it runs in. ``room.due`` and
        ``room.wake`` are the host's: a bound turn is written as one turn of a
        new conversation of the bot's owner, attributed to the room, and the
        host of that fresh workspace enqueues it under the authority.
        ``room.turn`` names the room turn of a message and the member who asked it (ADR 0178)."""
        cs = _cs()
        if action == 'room.turn':
            if set(request) != {'action', 'conversation', 'message'}:
                raise cs.ProviderDenied('Content operation denied.')
            cs.identifier(request['conversation'])
            cs.identifier(request['message'])
            turn = (self.rooms.turn_for(request['conversation'], request['message'])
                    if self.rooms is not None else None)
            # ADR 0178: and the room turn, so its rounds count for that answer.
            asker, room_turn = (turn['asker'], turn['id']) if turn is not None else (None, None)
            return {'asker': asker, 'turn': room_turn}
        if self.rooms is None:
            raise cs.ProviderDenied('Rooms unavailable.')
        if action == 'room.standing':
            if set(request) != {'action'}:
                raise cs.ProviderDenied('Content operation denied.')
            # ADR 0133, 2026-10-10: a due room routine run becomes a room turn
            # here, so it gets its authority in the cycle that asks.
            for run in self.rooms.fire_due(self.wall()):
                self.room_changed(run['tenant'], run['room'])
            return self.rooms.standing(self.wall())
        if action == 'room.bind':
            if set(request) != {'action', 'turn', 'authority_digest', 'workspace'}:
                raise cs.ProviderDenied('Content operation denied.')
            return self.rooms.bind(request['turn'], request['authority_digest'], request['workspace'])
        if action == 'room.ended':
            # The host's dispatch failed before the model finished: the turn is
            # closed as unanswered, and the room learns only that.
            if set(request) != {'action', 'message', 'failure'} or type(request['failure']) is not str:
                raise cs.ProviderDenied('Content operation denied.')
            turn = self.rooms.turn_by_message(request['message'])
            if turn is None or turn['state'] not in ('running', 'consent'):
                return {'closed': False}
            self.rooms.failed(turn['id'], request['failure'][:64], now=self.wall())
            self.room_changed(turn['tenant'], turn['room'], owner=turn['owner'] if turn['state'] == 'consent' else None)
            return {'closed': True}
        if action == 'room.due':
            if set(request) != {'action'}:
                raise cs.ProviderDenied('Content operation denied.')
            due = []
            for turn in self.rooms.due():
                found = self.access(turn['authority_digest'])
                if found is None:
                    continue
                payload = found[0]['payload']
                if (payload['owner']['subject'] != turn['owner'] or payload['owner']['tenant'] != turn['tenant']
                        or payload['owner']['workspace'] != turn['workspace']):
                    continue
                # ADR 0292: a turn whose profile names a skill may run its helper, so its host boots
                # the room computer up front instead of at the helper's first call.
                from ..room_store import skill_names
                due.append({'id': turn['id'], 'owner': payload['owner'], 'session_digest': turn['authority_digest'],
                            'permission_revision': payload['permission_revision'], 'created': turn['created'],
                            **({'runs_helpers': True} if skill_names(turn['profile']) else {})})
            return due
        if action == 'room.finished':
            # The room store binds each turn to its fresh workspace, so this
            # names only room workspaces; the host deletes one only if it remains.
            if set(request) != {'action'}:
                raise cs.ProviderDenied('Content operation denied.')
            return [{'turn': turn['id'], 'owner': {'tenant': turn['tenant'], 'subject': turn['owner'],
                                                   'workspace': turn['workspace']}}
                    for turn in self.rooms.finished_workspaces(self.wall())]
        if set(request) != {'action', 'turn', 'request'}:
            raise cs.ProviderDenied('Content operation denied.')
        cs.identifier(request['request'])
        turn = self.rooms.turn(request['turn'])
        if turn is None or turn['state'] != 'bound' or turn['authority_digest'] is None:
            raise cs.ProviderDenied('Room turn not due.')
        found = self.access(turn['authority_digest'])
        if found is None:
            raise cs.ProviderDenied('Room turn authority unavailable.')
        content, access = found
        owner = content['payload']['owner']
        if (owner['subject'] != turn['owner'] or owner['tenant'] != turn['tenant']
                or owner['workspace'] != turn['workspace']):
            raise cs.ProviderDenied('Room turn owner conflicts.')
        # The host asks again every 5 seconds. A refused prompt writes nothing, and an
        # earlier attempt that stored its message is that wake's turn, so no attempt adds a conversation.
        prompt = self.rooms.prompt(turn)
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            earlier = store.submitted(owner['subject'], request['request'])
            if earlier is not None:
                conversation, message = earlier
            else:
                conversation = store.create(owner['subject'], bot=turn['bot'], active=False)
                message = store.submit(owner['subject'], conversation, request['request'], prompt, origin='room')
        finally:
            store.close()
        self.rooms.woken(turn['id'], conversation, message)
        self.changed(owner, conversation)
        self.room_changed(turn['tenant'], turn['room'])
        self.consumer.check(content)
        bot_version = None
        if self.bots is not None:
            try:
                bot_version = self.turn_bot_version(owner, conversation)['bot_version']
            except cs.ProviderDenied:
                bot_version = None
        return {'message': message, 'conversation': conversation, 'owner': owner,
                'session_digest': turn['authority_digest'],
                'permission_revision': content['payload']['permission_revision'], 'bot_version': bot_version}

    def named_bots(self, tenant, room, *, labels=None):
        """The room's bots with their names, the content service's record, and (ADR 0178)
        each bot's model, icon and its owner's room turns of the last day against the bound."""
        from ..room_store import TURNS_PER_ROOM_PER_DAY
        used = self.rooms.turns_used(room['id'], self.wall()) if self.rooms is not None else {}
        if labels is None:
            bot_ids = sorted({bot['bot'] for bot in room['bots'] if bot.get('bot')})
            labels = self.bots.activity_labels(tenant, bot_ids) if (self.bots is not None and bot_ids) else {}
        room['bots'] = [{**bot, **({'name': (labels.get(bot.get('bot')) or {}).get('name') or f"{bot['owner_name']}'s agent"}
                                   if self.bots is not None else {}),
                         'model': (labels.get(bot.get('bot')) or {}).get('model'),
                         'icon': (labels.get(bot.get('bot')) or {}).get('icon') or '',
                         'turns_used': used.get(bot['owner'], 0), 'turns_limit': TURNS_PER_ROOM_PER_DAY}
                        for bot in room['bots']]
        return room

    def room_changed(self, tenant, room, owner=None):
        """``owner`` names a subject whose review queue changed (ADR 0225)."""
        cs = _cs()
        if self.stream_wake is not None:
            self.stream_wake.mark(cs.room_key(tenant, room))
            if owner is not None:
                self.stream_wake.mark(cs.owner_key({'tenant': tenant, 'subject': owner}))
        with self.versions_lock:
            key = (tenant, room)
            self.room_versions[key] = self.room_versions.get(key, 0) + 1
            if len(self.room_versions) > 4096:
                self.room_versions = dict(list(self.room_versions.items())[-2048:])

    def _handle_room_sync(self, request):
        # ADR 0133: the publisher's copy of a company's rooms and members.
        # ADR 0178: and the company's activity history reach, sent with them.
        cs = _cs()
        if set(request) - {'activity_reach_days'} != {'action', 'tenant', 'rooms'}:
            raise cs.ProviderDenied('Room publication unavailable.')
        if 'activity_reach_days' in request:
            if request['activity_reach_days'] not in cs.REACH_DAYS:
                raise cs.ProviderDenied('Invalid activity reach.')
            self.activity_reach[cs.identifier(request['tenant'])] = request['activity_reach_days']
        if self.rooms is None:
            if request['rooms']:
                raise cs.ProviderDenied('Room publication unavailable.')
            return {'rooms': 0}
        result = self.rooms.sync(request['tenant'], request['rooms'], now=self.wall())
        # An open room re-reads its members and its routines' states (ADR 0133, 2026-10-10).
        for room in request['rooms']:
            self.room_changed(request['tenant'], room['id'])
        return result

    def alerts_since(self, request):
        """ADR 0097: finished turns past a cursor, for the notifier only. With
        ``source: routines``, the tenant's routine pause alerts (ADR 0133, 2026-10-11)."""
        cs = _cs()
        if (self.role != 'content' or set(request) - {'source'} != {'action', 'tenant', 'after'}
                or request['action'] != 'alerts.since' or request.get('source', 'turns') not in ('turns', 'routines')
                or not (request['after'] is None or (type(request['after']) is int and request['after'] >= 0))):
            raise cs.ProviderDenied('Invalid alert read.')
        tenant = cs.identifier(request['tenant'])
        if not isinstance(self.consumer.authority(tenant), dict):
            raise cs.ProviderDenied('Alert tenant unavailable.')
        if request.get('source') == 'routines':
            if self.rooms is None:
                return {'latest': 0, 'rows': []}
            return self.rooms.alert_rows(tenant, request['after'])
        try:
            store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
        except FileNotFoundError:
            # ADR 0097 amendment 2026-10-12: a served company whose store its
            # first chat has not created yet has no rows; the notifier starts
            # it at row 0, so that first chat's alerts are not skipped. This
            # read never creates the store (ADR 0107).
            return {'latest': 0, 'rows': []}
        except OSError:
            raise cs.ProviderDenied('Alert tenant unavailable.') from None
        try:
            return store.alert_rows(request['after'])
        finally:
            store.close()

    def _handle_alerts_request(self, action, request):
        cs = _cs()
        if action == 'alerts.changes':
            return cs.alert_changes(self.role == 'content', request)
        return self.alerts_since(request)

    def activity_signal(self, owner, conversation, run, *, tool=None, finished=False):
        """ADR 0178: a running turn's broker action is a signal for the activity view.
        It never fails the turn."""
        try:
            self.live_runs.signal(owner['tenant'], owner['subject'], conversation, run, tool=tool, finished=finished)
        except Exception:
            pass

    def turn_waiting(self, owner, conversation, message):
        """ADR 0316 amendment of 2026-12-28: whether ``message`` is waiting for its AI provider to continue."""
        with self.activity_lock:
            entry = self.__dict__.get('waiting_turns', {}).get(message)
        return (entry is not None
                and entry[:3] == (owner['tenant'], owner['subject'], conversation)
                and entry[3] > getattr(self, 'wall', time.time)())

    def clear_waiting(self, message):
        """Clear a turn's provider-wait marker once it finishes, fails, or is canceled."""
        with self.activity_lock:
            self.__dict__.get('waiting_turns', {}).pop(message, None)

    def run_paused(self, action, request):
        """ADR 0316 amendment of 2026-12-28: an attempt paused to wait for its AI provider.
        End its live run entry so Activity does not show it as lost, and mark the turn as waiting to continue."""
        cs = _cs()
        from ..admission_owner import owner_checked
        required = {'action', 'owner', 'conversation', 'run', 'message', 'session_digest', 'until'}
        if not required <= set(request) <= required | {'kind'}:
            raise cs.ProviderDenied('Content operation denied.')
        kind = request.get('kind', 'provider')
        if kind not in ('provider', 'answer'):
            raise cs.ProviderDenied('Invalid provider wait.')
        owner_checked(request['owner'])
        for field in ('conversation', 'run', 'message'):
            cs.identifier(request[field])
        until = request['until']
        if type(until) not in (int, float) or not 0 < until < 2**40:
            raise cs.ProviderDenied('Invalid provider wait.')
        owner = request['owner']
        found = self.access(request['session_digest'])
        if found is None:
            return {'ok': False}
        content, _access = found
        session_owner = content['payload']['owner']
        if (session_owner['tenant'] != owner['tenant']
                or session_owner['subject'] != owner['subject']
                or session_owner['workspace'] != owner['workspace']):
            raise cs.ProviderDenied('Run owner conflicts.')
        self.activity_signal(owner, request['conversation'], request['run'], finished=True)
        if kind == 'provider':
            with self.activity_lock:
                waiting = self.__dict__.setdefault('waiting_turns', {})
                waiting[request['message']] = (owner['tenant'], owner['subject'], request['conversation'], until)
                if len(waiting) > 4096:
                    for key in sorted(waiting, key=lambda item: waiting[item][3])[:-2048]:
                        del waiting[key]
        return {'ok': True}

    def run_failed(self, action, request):
        """ADR 0316 amendment of 2026-12-28: a paused turn that the queue refused another attempt.
        Write its failed ending with the refusal code so Activity shows Failed with a reason instead of Lost."""
        cs = _cs()
        from ..admission_owner import owner_checked
        from ..denials import CATALOG
        if set(request) != {'action', 'owner', 'conversation', 'run', 'message', 'session_digest', 'failure'}:
            raise cs.ProviderDenied('Content operation denied.')
        owner_checked(request['owner'])
        for field in ('conversation', 'run', 'message'):
            cs.identifier(request[field])
        if request['failure'] not in CATALOG:
            raise cs.ProviderDenied('Invalid failure code.')
        owner = request['owner']
        found = self.access(request['session_digest'])
        if found is None:
            return {'finished': False}
        content, access = found
        session_owner = content['payload']['owner']
        if (session_owner['tenant'] != owner['tenant']
                or session_owner['subject'] != owner['subject']
                or session_owner['workspace'] != owner['workspace']):
            raise cs.ProviderDenied('Run owner conflicts.')
        self.activity_signal(owner, request['conversation'], request['run'], finished=True)
        self.clear_waiting(request['message'])
        def authorize(tenant, subject, operation, conversation, message=None):
            if (tenant != owner['tenant'] or subject != owner['subject']
                    or conversation != request['conversation']):
                return False
            if operation == 'finish':
                if message != request['message']:
                    return False
                operation = 'submit'
            return access.authorize(tenant, subject, operation, conversation, message)

        store = self.open_conversation(owner['tenant'], authorize=authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            if (store.history_turn(owner['subject'], request['conversation'], request['message'],
                                   include_details=False, required=False) is None
                    or store.terminal_exists(owner['subject'], request['conversation'], request['message'])):
                return {'finished': False}
            store.finish(owner['subject'], request['conversation'], request['message'], 'failed',
                         failure=request['failure'])
            self.consumer.check(content)
        finally:
            store.close()
        self.changed(owner, request['conversation'])
        return {'finished': True}

    def activity_read(self, request):
        """ADR 0178: the company activity view. Metadata only: the state of each bot,
        its runs over the last hour, its latest tool name, and its next routine;
        never a message, tool argument, result, file, or screen. The login's
        session must carry the activity view standing; the tenant is the login's
        own. Nothing is written, and the viewed members are not told."""
        cs = _cs()
        content = self.consumer.lookup(request['cookie'])
        value = self.consumer.check(content)
        if value.get('activity_view') is not True:
            raise cs.ProviderDenied('Activity view read denied.')
        tenant = value['owner']['tenant']
        # ADR 0178: a history range up to the company's reach. The publisher sends a
        # reach that is not the default; until it could have, only the last hour shows.
        now = self.wall()
        started = self.__dict__.setdefault('activity_reach_since', now)
        reach = self.activity_reach.get(tenant, cs.DEFAULT_REACH_DAYS if now - started >= cs.REACH_WARMUP_SECONDS else None)
        wanted = request.get('range', cs.WINDOW_SECONDS)
        if wanted not in cs.RANGES:
            raise cs.ProviderDenied('Invalid activity range.')
        window = min(wanted, max(cs.WINDOW_SECONDS, (reach or 0) * 86400))
        with self.activity_lock:
            cached = self.activity_cache.get((tenant, window))
            if cached is None or now - cached[0] >= cs.CACHE_SECONDS * (1 if window == cs.WINDOW_SECONDS else 20):
                cached = self.activity_cache[(tenant, window)] = (now, self.activity_snapshot(tenant, now, window))
            result = cs.json_copy(cached[1])
        self.consumer.check(content)
        # ADR 0195: the page shows Stop only to a login that may use it; the edge checks again.
        return {**result, 'reach_days': reach, **({'can_stop': True} if value.get('activity_stop') is True else {})}

    def run_usage(self, request):
        """docs/editions.md decision 2g: the tokens and the cost of the login's own runs, for the line under each
        answer in the open edition. The owner comes from the login, so a run of another member or company names
        nothing. Metadata only; no key and no content."""
        content = self.consumer.lookup(request['cookie'])
        owner = self.consumer.check(content)['owner']
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            runs = store.run_usage(owner['subject'], request['runs'])
        finally:
            store.close()
        self.consumer.check(content)
        return {'schema': 1, 'runs': runs}

    def activity_ack(self, request):
        """ADR 0178: an Activity viewer acknowledges one failed run of the own company.
        The bot keeps its failed state; the run leaves Needs attention for every viewer."""
        cs = _cs()
        content = self.consumer.lookup(request['cookie'])
        value = self.consumer.check(content)
        if value.get('activity_view') is not True:
            raise cs.ProviderDenied('Activity view read denied.')
        owner, bot, at = request['owner'], request['bot'], request['at']
        if (type(at) not in (int, float) or not 0 < at < 2**40 or not isinstance(owner, str)
                or not (bot is None or isinstance(bot, str))):
            raise cs.ProviderDenied('Invalid activity acknowledgement.')
        tenant = value['owner']['tenant']
        store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            store.acknowledge_failure(owner, bot, at, self.wall() - cs.WINDOW_SECONDS)
        finally:
            store.close()
        with self.activity_lock:
            for key in [key for key in self.activity_cache if key[0] == tenant]:
                del self.activity_cache[key]
        self.consumer.check(content)
        return {'acknowledged': True}

    def activity_stop_target(self, request):
        """ADR 0195: the one unfinished live run of a member's bot that an administrator
        saw start at ``since``, in the login's own tenant. The login's session must carry
        the stop standing. Nothing is written; the edge cancels. Another company's member, bot, or run is not found."""
        cs = _cs()
        content = self.consumer.lookup(request['cookie'])
        value = self.consumer.check(content)
        if value.get('activity_view') is not True or value.get('activity_stop') is not True:
            raise cs.ProviderDenied('Activity stop denied.')
        owner, bot, since = request['owner'], request['bot'], request['since']
        cs.identifier(owner)
        if bot is not None:
            cs.identifier(bot)
        if type(since) not in (int, float) or not 0 < since < 2**40:
            raise cs.ProviderDenied('Invalid activity stop.')
        tenant = value['owner']['tenant']
        running = [run for run in self.live_runs.snapshot(tenant)
                   if run['subject'] == owner and abs(run['started'] - since) < cs.STOP_SINCE_TOLERANCE]
        if running:
            store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
            try:
                bots = store.bots_of([(run['subject'], run['conversation']) for run in running])
            finally:
                store.close()
            running = [run for run in running if bots.get((run['subject'], run['conversation'])) == bot]
        if len(running) != 1:
            raise cs.ProviderDenied('Run not found.')
        self.consumer.check(content)
        return {'run': running[0]['run'], 'conversation': running[0]['conversation']}

    def activity_snapshot(self, tenant, now, window=WINDOW_SECONDS):
        cs = _cs()
        store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            history = store.activity_window(now - window)
            running = self.live_runs.snapshot(tenant)
            bots = store.bots_of([(run['subject'], run['conversation']) for run in running])
            live = [dict(run, bot=bots[(run['subject'], run['conversation'])]) for run in running]
            acknowledged = store.acknowledged(now - cs.WINDOW_SECONDS)
        finally:
            store.close()
        scheduled = self.schedules.next_due(tenant, now, now + cs.WINDOW_SECONDS) if self.schedules is not None else {}
        bots = cs.bot_states(now, history['rows'], live, scheduled, window)
        named = sorted({item['bot'] for item in bots if item['bot']})
        labels = self.bots.activity_labels(tenant, named) if self.bots else {}
        # docs/editions.md: an extension may add fields of its own to the view, which its edge hook of
        # the read (``activity.reading``) takes off again; the open edition adds none.
        from ..extensions import contribute
        added = contribute('activity.snapshot', service=self, tenant=tenant, bots=named)
        for item in bots:
            item['acknowledged'] = (item['state'] == 'failed'
                                    and (item['owner'], item['bot'], item['since']) in acknowledged)
            label = labels.get(item['bot']) if item['bot'] else None
            item['name'] = label['name'] if label else ('Assistant' if item['bot'] is None else None)
            item['model'] = label['model'] if label else None
        return {'schema': 1, 'at': now, 'window_seconds': window, 'step_seconds': cs.STEP_SECONDS if window == cs.WINDOW_SECONDS else window // 60,
                'lost_after_seconds': cs.LOST_SECONDS, 'rules': dict(cs.RULES), 'bots': bots,
                'history_limit': history['limit'], 'history_truncated': history['truncated'], **added}
