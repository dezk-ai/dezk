"""Turn context assembly, agent roster/messaging, clock/timezone, and conversation search."""

import json

from . import _be
from ..conversation_history_tools import RESULT_LIMIT
from ..conversation_validators import job_reports_quiet
from ..job_reports import JOB_LIMITS
from ..search_words import BEST, SearchWords
from ..work_log import work_text
from .transcript_notes import READ_CHARACTERS, SNIPPET_BEFORE, SNIPPET_CHARACTERS, date_text, ranked, searched_texts


class TurnContextMixin:
    """Domain mixin for turn context building, clock/notes caching, roster messaging, and search."""

    def agent_roster(self, owner, sender, *, fresh=False, whole=False):
        """ADR 0260 section 2: the agents that this member's ``sender`` can message: each of the
        member's own active agents, without assistants and shared agents. A sender outside that
        list has no roster, so an assistant or a shared agent cannot send. A failed read has no
        roster. ``fresh`` reads the agent store: the check of a send uses it, the prompt does not.
        ``whole`` keeps the agents past the roster limit, so the prompt can say how many it left out."""
        be = _be()
        bots = self.content.bots
        if bots is None:
            return []
        try:
            # Decision D: the member's own agents, kept until a write of the agent store commits.
            def read():
                return {item['id']: {'id': item['id'], 'name': item['name']} for item in bots.list(owner)
                        if not item['shared'] and not item['suspended'] and 'kind' not in item}

            own = read() if fresh else be.BotEffectsService._kept(
                self, '_kept_rosters', (owner['tenant'], owner['subject']), bots, read)
        except (be.ProviderDenied, OSError, ValueError, TypeError, KeyError):
            return []
        if sender['bot'] not in own:
            return []
        from ..agent_message_tools import ROSTER_LIMIT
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
            from ..edition import EditionRefused
            raise EditionRefused('The connector answers part is malformed.')
        return fields

    def _roster_context(self, owner, bot, *, fresh=False):
        """ADR 0260: the turn's roster, and how many agents it leaves out past the limit."""
        from ..agent_message_tools import ROSTER_LIMIT
        others = self.agent_roster(owner, bot, fresh=fresh, whole=True)
        if not others:
            return {}
        more = len(others) - ROSTER_LIMIT
        return {'agent_roster': others[:ROSTER_LIMIT], **({'agent_roster_more': more} if more > 0 else {})}

    def agent_message(self, grant, store, bot, request):
        """ADR 0260 sections 2, 5 and 8: one send. The sender, the owner and the company come from
        the grant. The host checks the target again here, and the delivery broker reserves the delivery
        before the store writes the message, so a reservation failure stores nothing."""
        from ..agent_message_tools import refused
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        turn = next((item for item in store.history(owner['subject'], conversation, include_details=False)
                     if item['message'] == message), None)
        # The check of the target reads the agent store; it does not use the prompt's kept roster.
        names = {item['id']: item['name'] for item in self.agent_roster(owner, bot, fresh=True)}
        if turn is None or not be.may_message(turn) or request['target'] not in names:
            return refused('not-allowed')
        if self.delivery_broker is None:
            return refused('unavailable')
        delivery = str(be.uuid5(be.UUID(grant['run']), request['call']))
        digest = be.hashlib.sha256(be.canonical_bytes({'sender': bot['bot'], 'target': request['target'],
                                                     'text': request['text']})).hexdigest()
        try:
            self.delivery_broker.record(
                grant, 'agent.message', request['round'], int(be.UUID(delivery)) >> 65, digest,
                ledger=store, effect=lambda: store.agent_message_send(
                    owner['subject'], conversation, message, delivery, bot['bot'], bot['bot_version'],
                    request['target'], request['text'], workspace=owner['workspace'], run=grant['run'],
                    session_digest=grant['session_digest'], permission_revision=grant['permission_revision'],
                    sender_name=bot['name'], target_name=names[request['target']]))
        except be.AgentMessageLimit:
            return refused('limit')  # The refusal names the limit.
        except be.AgentMessageBusy:
            return refused('busy')
        except be.ProviderDenied as exc:
            if be.lapsed(exc):
                raise
            be.logging.getLogger(__name__).warning('Agent message not stored: run=%s reason=%s', grant['run'], exc)
            return refused('unavailable')
        return {'status': 'queued', 'delivery': delivery}

    JOB_LIMITS = JOB_LIMITS

    def agent_job(self, grant, store, bot, request):
        """ADR 0316 section 3: start one background job for each task of a delegate_task call. The owner, the
        agent, the conversation and the run come from the grant; the tasks are the model's. The delivery broker
        reserves the delivery before the store writes the jobs, so a reservation failure stores nothing."""
        be = _be()
        from guest.hermes.protocol import delegated_tasks
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        tasks = delegated_tasks({'tasks': request['tasks']})
        if tasks is None or type(request['call']) is not str or not request['call'] or len(request['call']) > 256:
            raise be.ProviderDenied('Invalid background job request.')
        turn = next((item for item in store.history(owner['subject'], conversation, include_details=False)
                     if item['message'] == message), None)
        # A turn that may not message another agent may not start a job either: a room turn, a read-only turn
        # and a job's own turn.
        if turn is None or not be.may_message(turn):
            return {'status': 'refused', 'reason': 'background-unavailable'}
        if self.delivery_broker is None:
            return {'status': 'refused', 'reason': 'unavailable'}
        delivery = str(be.uuid5(be.UUID(grant['run']), 'job\0' + request['call']))
        digest = be.hashlib.sha256(be.canonical_bytes({'agent': bot['bot'], 'call': request['call'],
                                                     'tasks': tasks})).hexdigest()
        spend = None if self.content.bots is None else self.content.bots.job_spend(owner, bot['bot'])
        limits = be.json.dumps({**self.JOB_LIMITS, **({} if spend is None else {'spend_micros': spend})},
                               sort_keys=True, separators=(',', ':'))
        start = lambda: store.agent_job_start(
            owner['subject'], conversation, message, request['call'], tasks, agent=bot['bot'],
            workspace=owner['workspace'], run=grant['run'], session_digest=grant['session_digest'],
            permission_revision=grant['permission_revision'], limits=limits)
        jobs = []
        try:
            self.delivery_broker.record(grant, 'agent.job', request['round'], int(be.UUID(delivery)) >> 65, digest,
                                        ledger=store, effect=lambda: jobs.extend(start()))
        except be.AgentJobBusy:
            return {'status': 'refused', 'reason': 'busy'}
        except be.ProviderDenied as exc:
            if be.lapsed(exc):
                raise
            be.logging.getLogger(__name__).warning('Background job not stored: run=%s reason=%s', grant['run'], exc)
            return {'status': 'refused', 'reason': 'unavailable'}
        if not jobs:
            # The delivery was recorded before: the jobs are the ones that call stored.
            jobs = start()
        return {'status': 'queued',
                'jobs': [{'task_index': index, 'job': job, 'state': 'queued'} for index, job in enumerate(jobs)]}

    def agent_goal_propose(self, grant, store, bot, request):
        """ADR 0316 section 8: store a goal that waits for the member. The owner, the agent, the conversation and the
        run come from the grant; the texts and the limits are the model's, within the host's bounds. Only a turn that
        the member's own message started can propose. The delivery broker reserves the write before the store makes
        it. Nothing here starts a run. An application guard."""
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        content, limits = request['goal'], request['limits']
        if (type(request['call']) is not str or not 1 <= len(request['call']) <= 256
                or type(content) is not dict or set(content) != {'objective', 'check'}):
            raise be.ProviderDenied('Invalid goal request.')
        turn = next((item for item in store.history(owner['subject'], conversation, include_details=False)
                     if item['message'] == message), None)
        if turn is None or turn.get('origin') is not None or not be.may_message(turn):
            return {'status': 'refused', 'reason': 'not-a-member-turn'}
        if self.delivery_broker is None or self.content.schedules is None:
            return {'status': 'refused', 'reason': 'unavailable'}
        delivery = str(be.uuid5(be.UUID(grant['run']), 'goal\0' + request['call']))
        digest = be.hashlib.sha256(be.canonical_bytes({'agent': bot['bot'], 'call': request['call'], 'goal': content,
                                                     'limits': limits})).hexdigest()
        propose = lambda: store.agent_goal_propose(
            owner['subject'], conversation, message, request['call'], content, agent=bot['bot'],
            workspace=owner['workspace'], run=grant['run'], session_digest=grant['session_digest'],
            permission_revision=grant['permission_revision'], limits=limits)
        goals = []
        try:
            self.delivery_broker.record(grant, 'agent.goal', request['round'], int(be.UUID(delivery)) >> 65, digest,
                                        ledger=store, effect=lambda: goals.append(propose()))
        except be.AgentJobBusy:
            return {'status': 'refused', 'reason': 'busy'}
        except be.ProviderDenied as exc:
            if be.lapsed(exc):
                raise
            be.logging.getLogger(__name__).warning('Goal not stored: run=%s reason=%s', grant['run'], exc)
            return {'status': 'refused', 'reason': 'unavailable'}
        # A repeated call finds the goal that the first one stored.
        return {'status': 'proposed', 'goal': goals[0] if goals else propose()}

    JOBS_LISTED = 20
    JOB_TASK_CHARS = 200

    def agent_job_control(self, grant, store, bot, request, state):
        """ADR 0316 section 3: list, steer or stop the background jobs that this agent started for this owner. The
        owner and the agent come from the grant; the model names one job, and a job of another owner or agent appears
        not to exist. A stop is a request that the owner's host carries out; a note goes to the job's own turn. The
        delivery broker reserves each write before the store makes it. An application guard."""
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        operation, job, text = request['operation'], request['job'], request['text']
        refused = lambda reason: {'status': 'refused', 'reason': reason}
        if (operation not in ('list', 'steer', 'stop') or type(request['call']) is not str
                or not 1 <= len(request['call']) <= 256 or (job is None) != (operation == 'list')
                or (text is None) == (operation == 'steer')):
            raise be.ProviderDenied('Invalid background job request.')
        turn = next((item for item in store.history(owner['subject'], conversation, include_details=False)
                     if item['message'] == message), None)
        # The rule of ``agent_job``: a turn that may start no job controls none.
        if turn is None or not be.may_message(turn):
            return refused('background-unavailable')
        schedules = self.content.schedules
        if self.delivery_broker is None or schedules is None:
            return refused('unavailable')
        if operation == 'list':
            return {'status': 'listed', 'jobs': [
                self._job_listed(store, row, conversation)
                for row in schedules.agent_jobs_of(owner, bot['bot'], limit=self.JOBS_LISTED)]}
        row = schedules.agent_job(job) if type(job) is str else None
        if row is None or (row['tenant'], row['subject'], row['agent']) != (
                owner['tenant'], owner['subject'], bot['bot']):
            return refused('not-found')
        if row['ended'] is not None or operation == 'steer' and row['outcome'] is not None:
            return refused('ended')
        if operation == 'steer' and row['subscription'] is not None:
            # Section 5: that turn is in the member's conversation, where a note is the member's word.
            return refused('unavailable')
        delivery = str(be.uuid5(be.UUID(grant['run']), f"job-{operation}\0{request['call']}"))
        if operation == 'stop':
            effect = lambda: store.agent_job_stop(owner['subject'], bot['bot'], job, 'stopped-by-agent')
        elif row['job_turn'] is None:
            return refused('not-started')
        else:
            state['job_conversation'] = row['job_conversation']
            effect = lambda: store.append_steering(
                owner['subject'], row['job_conversation'], row['job_turn'], delivery, text)
        digest = be.hashlib.sha256(be.canonical_bytes({'agent': bot['bot'], 'call': request['call'], 'job': job,
                                                     'operation': operation, 'text': text})).hexdigest()
        try:
            self.delivery_broker.record(grant, 'agent.jobs', request['round'], int(be.UUID(delivery)) >> 65, digest,
                                        ledger=store, effect=effect)
        except be.ProviderDenied as exc:
            if be.lapsed(exc):
                raise
            code = (getattr(exc, 'diagnostic', None) or {}).get('code')
            be.logging.getLogger(__name__).warning('Background job not controlled: run=%s operation=%s reason=%s',
                                                   grant['run'], operation, exc)
            return refused({'turn-ended': 'ended', 'note-limit': 'note-limit'}.get(code, 'unavailable'))
        finally:
            state.pop('job_conversation', None)
        return {'status': 'steered' if operation == 'steer' else 'stopping'}

    def _job_listed(self, store, row, conversation):
        """One job for the agent's list. The start of its task shows only in the conversation that started it, so a
        list gives no text of another conversation."""
        now, limits = self.content.wall(), json.loads(row['limits'])
        task = store.agent_job_task(row) if row['conversation'] == conversation else None
        return {'job': row['id'], 'state': row['state'],
                'stopping': row['ended'] is None and row['outcome'] is not None,
                'outcome': row['outcome'] if row['ended'] is not None else None,
                'age_seconds': max(0, int(now - row['created'])), 'run_seconds': limits['run_seconds'],
                'task': None if task is None else task[:self.JOB_TASK_CHARS]}

    def session_zone(self, grant):
        """The person's IANA zone from their published content session (ADR 0071),
        or None when the session names none; never a reason to fail the turn."""
        be = _be()
        try:
            if getattr(self.consumer, 'node_sessions', False):
                return be.zone_name(self.consumer.timezone(grant['session_digest']))
            return be.zone_name(self.consumer.session(grant['session_digest'])['payload'].get('timezone'))
        except (be.ProviderDenied, KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def clock_text(now, zone_id):
        """The host's clock for the model, in the person's zone when it is known.
        The host's zone stands in (one host, its operator's zone) when it is not."""
        from datetime import datetime, timezone as tz
        utc = datetime.fromtimestamp(now, tz.utc)
        local = utc.astimezone(_be().zone(zone_id)) if zone_id is not None else datetime.fromtimestamp(now).astimezone()
        label = zone_id if zone_id is not None else local.strftime('%Z')
        # The local date leads. With the UTC date first, a room turn after 19:00 in
        # America/New_York dated its CRM records and its "yesterday" one day late.
        return ('\n\nCurrent date and time: ' + local.strftime('%A, %B %d, %Y %H:%M') + ' in ' + label
                + ' (' + utc.strftime('%Y-%m-%d %H:%M UTC') + '). '
                'The user\'s date today is ' + local.strftime('%Y-%m-%d') + '. '
                'The user\'s local time zone is ' + label + ' (' + local.strftime('UTC%z') + ').')

    def round_fields(self, grant, store, owner, conversation, message, bot, run, turn, read_only, notes_imported,
                     *, questions=None):
        """The fields of an agent context that do not come from the earlier turns: the agent on this turn
        and what the turn is offered. ``agent.context`` and ``agent.round`` give the same values."""
        from ..background_questions import waited
        from ..skill_store import hub_install_offered
        from ..connector_manifest import turn_answers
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
               if turn.get('origin') not in ('room', 'event') and not read_only
               and hub_install_offered(self.consumer, owner) else {}),
            # ADR 0260: the agents this turn can message, in the runtime block.
            **(self._roster_context(owner, bot) if _be().may_message(turn) else {}),
            # ADR 0243 section 5: the member's notes are on the host.
            **({'host_notes': True} if notes_imported else {}),
            # ADR 0313: structured problem reporting is offered only on scheduled turns.
            # ADR 0316 section 4: so is a report turn that may end silently.
            **({'scheduled_turn': True} if turn.get('origin') == 'schedule' or job_reports_quiet(turn) else {}),
            # Amendment of 2026-12-28: a routine's or a job's turn can ask its member a question and wait for the answer.
            **({'background_questions': True} if turn.get('origin') in ('job', 'schedule') else {}),
            # ADR 0316 amendment of 2026-12-22: a member's own message started this turn, so a member waits for it.
            **({'member_turn': True} if turn.get('origin') is None else {}),
            # ADR 0316 section 3: a background job's own turn, the end of the job's run time, by which its
            # attempts pause and go on (amendment of 2026-12-20), and the job's spend limit.
            **({'job_turn': True, **self._job_bounds(owner, message, waited(
                store.turn_questions(owner['subject'], conversation, message) if questions is None else questions,
                _be().time.time()))}
               if turn.get('origin') in ('job', 'event') else {}),
            # Section 5: an outside event started it, so the broker keeps the turn from the saved notes.
            **({'event_turn': True} if turn.get('origin') == 'event' else {}),
            # The turn context fields of the answers of a connector kind; none in the open edition.
            **self._answer_context(answers, turn, bot),
            # Every skill this turn may read, as metadata for the broker.
            # A room turn's index holds only the room-readable catalog skills.
            **({'skill_index': index} if (
                index := self.skill_index(owner, conversation, bot, run, memo, message,
                                          room=turn.get('origin') == 'room')) else {}),
            **({'steering': steering}
               if (steering := store.steering_notes(owner['subject'], conversation, message)) else {}),
            **self.attachment_hints(
                self.preload_hints(owner, conversation, message, store, bot, turn['text'], run,
                                   turn.get('origin'), memo),
                [] if turn.get('origin') == 'room' else turn.get('attachments') or []),
        }

    def _job_bounds(self, owner, message, paused=0):
        """ADR 0316: the end of a job turn's run time, counted from the job's creation, and the job's spend limit;
        none for a job that is gone. ``paused`` is the time that the turn waited for its member's answers."""
        row = self.content.schedules.agent_job_for_turn(message)
        if row is None or (row['tenant'], row['subject']) != (owner['tenant'], owner['subject']):
            return {}
        limits = json.loads(row['limits'])
        return {'job_deadline': row['created'] + limits['run_seconds'] + paused,
                **({} if limits['spend_micros'] is None else {'job_spend': limits['spend_micros']}),
                # Section 8: a goal's run reports how it ended.
                **({} if row['goal'] is None else {'goal_run': True})}

    @staticmethod
    def _question(asked):
        """The latest question that this turn asked its member, with its answer or whether its time passed, or None."""
        if not asked:
            return None
        item = asked[-1]
        return {'call': item['call'], 'questions': item['questions'], 'until': item['until'], 'answer': item['answer'],
                'state': ('answered' if item['answered'] is not None
                          else 'expired' if _be().time.time() >= item['until'] else 'open')}

    def turn_clock(self, subject, conversation, message, *, now=None):
        """The host time first read for this turn, kept for its later rounds."""
        return self._turn_value('_turn_clocks', (subject, conversation, message),
                                lambda: _be().time.time() if now is None else now)

    def _kept(self, name, key, store, read):
        """Decision D of the turn-statement review (owner, 2026-11-12): a value read from ``store``,
        kept until a write of that store commits in this process, and for at most ``KEPT_SECONDS``.
        A store with no write mark keeps nothing. The mark is taken before the read, so a write that
        commits during the read makes the next call read again. The time limit bounds a change that
        does not come through the store in this process. This is an application guard."""
        be = _be()
        mark = getattr(store, 'write_mark', None)
        if mark is None:
            return read()
        now = be.time.monotonic()
        with be._TURN_VALUES_LOCK:
            values = self.__dict__.setdefault(name, {})
            kept = values.get(key)
            if kept is not None and kept[0] == mark and now - kept[1] < be.KEPT_SECONDS:
                return kept[2]
        value = read()
        with be._TURN_VALUES_LOCK:
            if len(values) >= be.KEPT_LIMIT:
                values.clear()
            values[key] = (mark, now, value)
        return value

    def _turn_value(self, name, key, read):
        """The first value read for one turn, kept for its later rounds; the oldest turn is forgotten first.
        The read runs outside the lock, and the first value stored wins."""
        be = _be()
        with be._TURN_VALUES_LOCK:
            values = self.__dict__.setdefault(name, {})
            if key in values:
                return values[key]
        value = read()
        with be._TURN_VALUES_LOCK:
            if key not in values:
                while len(values) >= be.TURN_CLOCK_LIMIT:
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
        from ..connector_manifest import turn_answers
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
        be = _be()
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
            names = be.BotEffectsService._kept(self, '_kept_rooms', (owner['tenant'], owner['subject']), rooms,
                                               lambda: tuple(rooms.relay_rooms(owner['tenant'], owner['subject'])))
        except be.ProviderDenied:
            return ''
        if not names:
            return ''
        listed = ', '.join(be.json.dumps(name, ensure_ascii=False) for name in names[:32])
        from ..model_wording import wording
        return ('\n\nThe user is in these rooms on this platform: ' + listed + '. A room is a shared conversation '
                f'here with other members of their company, not {wording("chat_space")}. When the user wants a '
                'routine\'s results posted in one, name the room in the schedule proposal; the user approves the room '
                'and its members once before anything is posted, and each run\'s answer is then posted there as '
                'theirs. After setting one up, answer in one or two plain sentences: what will run, how often, '
                'which room it posts to, and that it starts once they approve it on the card below. Never show '
                'identifiers, tool names, tool arguments or how the tools work.')

    def _relay_run_note(self, rooms, message):
        be = _be()
        schedules = getattr(self.content, 'schedules', None)
        if schedules is None or message is None:
            return ''
        try:
            chain = schedules.chain(message)
        except be.ProviderDenied:
            return ''
        if chain is None:
            return ''
        name = rooms.relay_room_name(chain['schedule']['id'])
        if name is None:
            return ''
        from ..model_wording import wording
        return ('\n\nThis turn is a run of a routine whose answer the platform posts to the room '
                + be.json.dumps(name, ensure_ascii=False) + ' as the user\'s message when the turn finishes. '
                'Do the work the routine asks for and answer with the result only. Do not post it yourself, do not '
                f'look for the room in {wording("chat_services")}, and do not set up, change or cancel '
                'routines in this run.')

    def _kind_note_text(self, owner):
        """The host sentence of a tool kind for a turn of ``owner`` (its ``turn_note(service, owner)``), or empty.
        docs/editions.md: the open edition has none; a tree with extensions refuses a missing or malformed part
        (``EditionRefused``)."""
        from ..edition import EditionRefused, open_only
        from ..extensions import part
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

    def _effect_conversation_search(self, action, request, grant, bot, opts, store, current):
        be = _be()
        owner = grant['owner']
        query, limit = request['query'], request['limit']
        if (type(query) is not str or not query.strip() or len(query.encode('utf-8')) > 256
                or type(limit) is not int or not 1 <= limit <= 10):
            raise be.ProviderDenied('Invalid conversation history search.')
        words = SearchWords(query.strip())
        kind = opts['search_kind']
        # The texts with all the words, and those with only some of them, newest first. The second are the
        # answer only when no text has all the words, so they are not kept after the first text that does.
        full, some = [], []
        # The bot's own conversations, chosen in SQL, and a bound on
        # the turns decrypted: a search that found nothing decrypted
        # the whole history of up to 100 conversations.
        budget = be.SEARCH_TURN_LIMIT
        # ADR 0209 section 5: a held read closed these assistant conversations,
        # and their answers stay with the host. They are left out before the
        # limit, so they do not use up the search. Every bot's search applies
        # it, so an unbound conversation cannot reach another bot. An
        # application guard.
        closed = self.content.bots.assistant_closed(owner)

        def answer(truncated):
            current()
            found = full or some
            if found:
                # A conversation that a held read closed during the search
                # is dropped too, so the read-then-search race cannot leak.
                now_closed = self.content.bots.assistant_closed_among(owner, {item[0] for item in found})
                found = [item for item in found if item[0] not in now_closed]
            best = ranked(found, len(words.words))[:limit]
            dates = {}
            for conversation in {item[0] for item in best}:
                dates.update(store.turn_dates(owner['subject'], conversation,
                                              [item[1] for item in best if item[0] == conversation]))
            matches = []
            for conversation, message, role, before, match in best:
                snippet, _, offset = match.snippet(SNIPPET_BEFORE, SNIPPET_CHARACTERS)
                matches.append({'conversation': conversation, 'message': message, 'role': role,
                                'at': date_text(dates.get(message)), 'snippet': snippet,
                                **({} if role == 'work' else {'offset': before + offset})})
            return {'query': query.strip(), 'matched': 'some words' if some and not full else 'all words',
                    'matches': matches, 'truncated': truncated or len(found) > limit, 'untrusted': True}

        perfect = 0
        for row in store.subject_conversations(owner['subject'], limit=100, bot=bot['bot'],
                                               default_bot=self.content.default_bot(owner),
                                               exclude=closed):
            current()
            # Newest first, no later text can come before ``limit`` texts with the most points.
            if budget <= 0:
                return answer(True)
            if perfect >= limit:
                now_closed = self.content.bots.assistant_closed_among(owner, {item[0] for item in full})
                if now_closed:
                    full = [item for item in full if item[0] not in now_closed]
                    perfect = sum(item[-1].points == BEST for item in full)
                if perfect >= limit:
                    return answer(True)
            turns = store.history(owner['subject'], row['conversation'], include_details=False,
                                  include_work=kind != 'messages')
            turns, budget = turns[-budget:], budget - len(turns)
            for turn in reversed(turns):
                taken = 0
                for role, before, text in searched_texts(turn, kind):
                    if role == 'user' and turn['message'] == grant['message']:
                        # The request that the agent answers now has the words of its own search.
                        continue
                    match = words.match(text, every=bool(full))
                    have = 0 if match is None else 2 if match.complete else 1
                    # With `all`, the entry of a turn whose message or answer matched as well adds no second match.
                    if not have or role == 'work' and have <= taken:
                        continue
                    taken = max(taken, have)
                    if match.complete:
                        some.clear()
                        perfect += match.points == BEST
                    (full if match.complete else some).append(
                        (row['conversation'], turn['message'], role, before, match))
        return answer(budget < 0)

    def _effect_conversation_read(self, action, request, grant, bot, opts, store, current):
        """One turn that ``conversation.search`` can find, in parts (ADR 0204, proposed amendment of 2026-12-28).

        The model names the conversation and the turn, so they only choose among what the search reads: the
        conversations of the grant's owner with this agent that no held read closed. Any other is not found. An
        application guard."""
        be = _be()
        owner, conversation, message = grant['owner'], request['conversation'], request['message']
        subject, offset, absent = owner['subject'], request['offset'], {'found': False}
        if type(offset) is not int or offset < 0:
            raise be.ProviderDenied('Invalid conversation history read.')
        if (not store.owned(subject, conversation)
                or (store.bot_of(subject, conversation) or self.content.default_bot(owner)) != bot['bot']):
            return absent
        turn = store.history_turn(subject, conversation, message, include_details=False, required=False,
                                  include_work=offset == 0)
        # Checked after the read, so a held read that closes the conversation during it withholds the turn too.
        if turn is None or self.content.bots.assistant_closed_among(owner, {conversation}):
            return absent
        earlier, later = store.turn_neighbours(subject, conversation, turn['cursor'])
        parts, end, total = {}, offset + READ_CHARACTERS, 0
        for role, before, text in searched_texts(turn, 'messages'):
            total = max(total, before + len(text))
            if piece := text[max(0, offset - before):max(0, end - before)]:
                parts[role] = piece
        result = {'found': True, 'conversation': conversation, 'message': message,
                  'at': date_text(store.turn_dates(subject, conversation, [message]).get(message)),
                  'outcome': turn['outcome'], **parts,
                  'next_offset': end if end < total else None, 'previous': earlier, 'next': later, 'untrusted': True}
        if offset == 0 and 'work' in turn:
            work = work_text(turn['work'])
            room = RESULT_LIMIT - len(json.dumps(
                {**result, 'work': ''}, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))
            if len(json.dumps(work, ensure_ascii=False).encode('utf-8')) - 2 > room:
                low, high = 0, len(work)
                while low < high:
                    mid = (low + high + 1) // 2
                    if len(json.dumps(work[:mid] + '…', ensure_ascii=False).encode('utf-8')) - 2 <= room:
                        low = mid
                    else:
                        high = mid - 1
                work = (work[:low] + '…') if room >= 3 else ''
            result['work'] = work
        return result

    def _effect_agent_sources(self, action, request, grant, bot, opts, store, current):
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        return _be().bounded_agent_context(store.tool_source_snapshot(owner['subject'], conversation, message))

    def _effect_agent_round(self, action, request, grant, bot, opts, store, current):
        # ADR 0024 amendment of 2026-11-13 (owner): a round after the first of a turn.
        # The model worker keeps the prefix, the base cursor and the earlier-tools note of
        # the turn's agent.context; they come from the earlier turns, which this read does
        # not open. Each other field has the value that agent.context gives now.
        # Only the member's request, as agent.context reads the turn that it starts. The
        # answer pieces had one statement each: 85 statements in one round of a real turn.
        be = _be()
        owner, conversation, message, run = grant['owner'], grant['conversation'], grant['message'], request['run']
        round_start = opts['round_start']
        turn = store.history_turn(owner['subject'], conversation, message, include_details=False,
                                  required=False, prior=False)
        if turn is None:
            raise be.ProviderDenied('Admitted message not found.')
        # The turn's start row is read with its records: a turn with no agent.context refuses.
        # Only the records from ``start`` on, which the model worker does not hold.
        total, records = store.agent_records_after(owner['subject'], conversation, message, round_start)
        if self.delivery_broker is not None:
            # Each round keeps the turn open; a delegated child's rounds write nothing here.
            self.delivery_broker.keep_open(grant)
        read_only = turn.get('origin') in be.READ_ONLY_ORIGINS
        return be.bounded_agent_context({
            'host_clock': be.host_clock_checked(self.clock_text(
                self.turn_clock(owner['subject'], conversation, message), self.session_zone(grant))),
            'generation': grant['generation'],
            'records': records,
            'transcript_start': round_start,
            'transcript_end': total,
            'next_sequence': total,
            **self.round_fields(grant, store, owner, conversation, message, bot, run, turn,
                                read_only, store.notes_imported(owner['subject'])),
        })

    def _format_earlier_turn(self, action, store, owner, conversation, earlier, just_before, is_room, transcripts):
        be = _be()
        if earlier['outcome'] == 'incomplete':
            if self.turn_live(earlier['message']):
                raise be.ProviderDenied('Earlier conversation turn is incomplete.')
            if action == 'context':
                # The v1 path fixes no cursor, so the run may
                # have finished between the history read and the live
                # check. The one turn is read again for its final marks.
                earlier = be.stored_turn(store, owner, conversation, earlier['message']) or earlier
        # ADR 0131: Continue follows a turn that stopped at its limit.
        # A canceled turn is never continued; it is closed below, and
        # just before the next turn (a Retry or a new request) its
        # recorded calls follow the close (owner 2026-10-24).
        continued = just_before and earlier['outcome'] in ('round_limit', 'failed', 'incomplete')
        # ADR 0068 amendment 2026-10-14: text the bot wrote before the
        # host's correction round is not given back as its answer; an
        # invented report there was repeated on the next turn.
        answer = be.given_back_context(be.given_back_answer(earlier))
        # Owner decision 2026-10-24: just before the next turn,
        # a canceled turn (a Retry or a new request follows it) and a
        # completed turn that answered in its final round (Continue follows
        # it) are followed by the list of their recorded calls, so a listed
        # write is not sent again without a check. Guidance to the model.
        listed = just_before and (earlier['outcome'] == 'canceled' or (
            earlier['outcome'] == 'completed' and earlier.get('final_round') is True))
        # ADR 0024 amendment of 2026-11-20: a turn that stopped at a limit, failed, was
        # canceled or paused at its final round gives its condensed tool results to the turn after it.
        carried = []
        if (just_before and action == 'agent.context' and not is_room
                and (earlier['outcome'] in ('round_limit', 'failed', 'incomplete', 'canceled')
                     or earlier['outcome'] == 'completed' and earlier.get('final_round') is True)):
            from ..conversation_compaction import carried_tool_results
            carried = carried_tool_results(transcripts.of(earlier['message']))
        follows = just_before and bool(carried)
        calls = (be.stopped_turn_note(transcripts.of(earlier['message']),
                                      ended='listed', carried=follows) if listed else None)
        waiting = earlier['outcome'] == 'incomplete' and (
            earlier.get('waiting') == 'provider'
            or self.turn_waiting(owner, conversation, earlier['message']))
        if earlier['outcome'] == 'canceled':
            # A canceled draft never ran the completion checks,
            # so it is withheld; a canceled turn with no text is closed too.
            answer = be.CANCELED_REQUEST
        elif waiting:
            # ADR 0316 amendment of 2026-12-28: still waiting to retry for its AI provider.
            answer = be.WAITING_REQUEST
            if just_before:
                if note := be.stopped_turn_note(transcripts.of(earlier['message']), ended='listed', carried=follows):
                    answer += '\n\n' + note
        elif answer is None:
            # The owner still sees this text; the model does not get
            # it back as an answer. Qwen restated a GitLab review the
            # host had failed as unread, three turns running, until
            # the conversation was cleared (iteration 542, 2026-10-03).
            # The draft of a stopped run is withheld the same
            # way. Only just before the next turn (where Continue is), a
            # round-limit draft with no correction comes back marked, so
            # one transcript is read per context, as before.
            transcript = transcripts.of(earlier['message']) if just_before else []
            marked = be.given_back_context(be.paused_draft(earlier, transcript))
            answer = marked or be.UNCONFIRMED_REPLY
            ended = ('listed' if marked or earlier['outcome'] == 'unverified' else
                     'failed' if earlier['outcome'] == 'failed' else 'stopped')
            if note := be.stopped_turn_note(transcript, ended=ended, carried=follows):
                # The withheld text does not take the list of recorded calls.
                answer += '\n\n' + note
        elif not answer and continued:
            answer = be.stopped_turn_note(transcripts.of(earlier['message']), carried=follows) or ''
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
            answer = be.UNANSWERED_REQUEST
        if just_before and earlier['outcome'] in ('completed', 'unverified'):
            # Asked about a skill that it read, Haiku 5.5 said that it never read it;
            # the record in the runtime block was not enough. The fact sits beside its answer.
            try:
                transcript = transcripts.of(earlier['message'])
            except be.ProviderDenied:
                transcript = []
            # Then it said that it had not run the skill's helper, which it had: the calls go too.
            if skills := be.read_skills(transcript):
                ran, scripts = be.recorded_calls(transcript), be.command_scripts(transcript)
                answer += be.SKILLS_READ_NOTE.format(skills=', '.join(skills), calls=(
                    (f', and ran these tool calls: {ran}' if ran else '')
                    + (f'; its commands ran {", ".join(scripts)}' if scripts else '')))
        return answer, carried

    def _build_context_messages(self, action, store, owner, conversation, message, history, position,
                                transcripts, outcomes):
        be = _be()
        messages, shown, carried = [], [], []
        # ADR 0290: a stored summary stands for the turns through the one it covers, so only the turns
        # after it are sent. A room turn's conversation has one turn and never a summary.
        covered, summary = -1, None
        is_room = position is not None and history[position].get('origin') == 'room'
        if action == 'agent.context' and position and not is_room:
            summary = store.summary(owner['subject'], conversation)
            earlier_ids = [item['message'] for item in history[:position]]
            if summary is not None and summary['through'] in earlier_ids:
                from ..conversation_compaction import summary_messages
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
            if turn.get('origin') in be.READ_ONLY_ORIGINS:
                text = be.message_prompt(turn)  # ADR 0260 section 3: never shown as the owner typing.
            elif turn.get('origin') == 'job-report':
                from ..job_reports import report_prompt
                text = report_prompt(turn)  # ADR 0316 section 4: the jobs' own output, framed as data.
            elif turn.get('origin') == 'event':
                from ..event_triggers import event_prompt
                text = event_prompt(turn)  # Section 5: the outside event, in the untrusted-content frame.
            if turn.get('attachments'):
                # ADR 0141: the files are named, never quoted; the bot fetches them.
                from ..chat_attachments import attachment_note
                text += attachment_note(turn['attachments'])
            if turn['message'] != message and turn.get('steering'):
                text += '\n\n' + '\n\n'.join(
                    '[Member steering note during this turn: ' + item['text'] + ']'
                    for item in turn['steering'])
            if turn.get('origin') == 'schedule':
                text += be.SILENT_RUN_NOTE  # On each scheduled turn of the history, so the cached prefix holds.
            if turn.get('spoken'):
                text += be.SPOKEN_NOTE
            note = be.proposal_outcome_note(outcomes.get(turn['message'], ()))
            messages.append({'role': 'user', 'content': note + '\n\n' + text if note else text})
            if turn['message'] == message:
                return messages, turn, shown, summary, carried
            just_before = position is not None and index == position - 1
            answer, turn_carried = self._format_earlier_turn(
                action, store, owner, conversation, turn, just_before, is_room, transcripts)
            if turn_carried:
                carried = turn_carried
            messages.append({'role': 'assistant', 'content': answer})
        raise be.ProviderDenied('Admitted message not found.')

    def _effect_context(self, action, request, grant, bot, opts, store, current):
        be = _be()
        owner, conversation, message, run = grant['owner'], grant['conversation'], grant['message'], request['run']
        base_cursor = (store.begin_agent_turn(owner['subject'], conversation, message, live=self.turn_live)
                       if action == 'agent.context' else None)
        history = store.history(owner['subject'], conversation, cursor=base_cursor, include_details=False)
        position = next((index for index, item in enumerate(history) if item['message'] == message), None)
        # A room turn gets no earlier-tools note, so only the turn before it can be read.
        recorded = position and (1 if history[position].get('origin') == 'room' else be.EARLIER_TURNS_RECORDED)
        transcripts = be.EarlierTranscripts(store, owner, conversation, [
            item['message'] for item in history[:position][-recorded:]] if recorded else [])
        # A proposal decided from its card is news for the bot's next turn.
        # It is bound to that turn before its first round, so every later
        # round and turn replays the same note (prompt-cache stable).
        # The turn's records are read once here and used again for the context below.
        records = None if action == 'context' else store.agent_records(owner['subject'], conversation, message)
        outcomes = ({} if self.content.bots is None else self.content.bots.proposal_outcomes(
            owner, conversation, message, announce=action == 'context' or not records))
        messages, turn, shown, summary, carried = self._build_context_messages(
            action, store, owner, conversation, message, history, position, transcripts, outcomes)
        # The host's clock, not the guest's: the model needs the date for
        # anything scheduled or relative, and the guest has no clock authority.
        # It is read once per turn: a minute-precise time that changed
        # between rounds changed the system prefix and every Claude Sonnet 5
        # prompt-cache entry with it (iteration 642).
        now = self.turn_clock(owner['subject'], conversation, message)
        host_clock = be.host_clock_checked(self.clock_text(now, self.session_zone(grant)))
        read_only = turn.get('origin') in be.READ_ONLY_ORIGINS
        # The finish of this turn reads its room turn or schedule chain only for that origin.
        self._turn_value('_turn_origins', (owner['subject'], conversation, message),
                         lambda: turn.get('origin'))
        # v2 carries trusted clock metadata separately. The broker places
        # it in its existing runtime notice after the static cache prefix.
        prefix = {'instructions': self.assemble_instructions(bot)
            + (host_clock + be.clock_rules() if action == 'context' else '') + self.kind_note(owner, owner['subject'], conversation, message)
            + (self.shared_notes(store, owner, bot, conversation, message) if turn.get('origin') == 'room'
               else self.rooms_note(owner, conversation, message, turn.get('origin'))
               + self.accounts_note(owner, conversation, message, bot=bot['bot'], text=turn.get('text'),
                                    write=not read_only, store=store)),
            'messages': messages}
        if action == 'context':
            return prefix
        notes_imported = store.notes_imported(owner['subject'])  # Read once for both uses
        questions = (store.turn_questions(owner['subject'], conversation, message)
                     if turn.get('origin') in ('job', 'schedule') else [])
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
                                read_only, notes_imported, questions=questions),
            # ADR 0290: the message of each earlier turn in the history, and whether it starts with a
            # summary, so the broker can name the last turn that a new summary covers.
            'compaction': {'turns': shown[:-1], 'summary': summary is not None},
            # The condensed tool results of the unfinished turn just before; the broker puts
            # them after the new message, so the cached history does not change.
            **({'carried': carried} if carried else {}),
            # What the latest earlier turns ran. Not in `prefix`: the broker
            # puts it in the runtime block, so the cached history does not change.
            **({'earlier_tools': note} if turn.get('origin') != 'room' and (
                note := be.earlier_tools_note(store, owner, conversation, history[:position], transcripts.of)) else {}),
            # dezk-ai/dezk#363: the open plan that an earlier turn of this conversation kept for this agent. Not in `prefix`:
            # the broker puts it in the runtime block and starts the turn's todo_list with it.
            **({'plan': plan} if turn.get('origin') != 'room' and (
                plan := store.plan(owner['subject'], conversation, bot['bot'])) else {}),
            # ADR 0317: the broker asks for a batch of the member's messages after the answer.
            **({'memory_capture': True} if notes_imported and self.captures_memory(
                store, owner, bot, turn.get('origin')) else {}),
            # ADR 0316 amendment of 2026-12-28: the latest question of background work, for its next attempt.
            **({'question': asked} if turn.get('origin') in ('job', 'schedule') and (
                asked := self._question(questions)) else {}),
        }
        return be.bounded_history_context(result, 2 if summary is not None else 0)
