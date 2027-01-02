"""Schedule wake, continuation, reconciliation, and agent-message handlers for ``ConversationService``."""

import logging
import uuid

from ..agent_goals import END_TEXT, resumable, run_spend, run_task
from ..background_questions import QUESTION_WAIT_SECONDS
from ..job_reports import JOB_LIMITS, SUMMARY_BYTES
from . import _cs

# ADR 0131: the host diagnostics that mean a turn stopped at its time or round
# limit. Since the amendment (2026-10-24) a paused scheduled turn is not
# continued; it alerts its owner once, and the member can press Continue.
SCHEDULE_LIMIT_FAILURES = frozenset({'turn-time-limit', 'tool-round-limit', 'model-answer-empty'})
# The host's codes for a scheduled turn whose computer did not start; the routine backs off.
SCHEDULE_START_FAILURES = frozenset({'computer-not-started', 'computer-start-timeout', 'computer-recovery-required'})
LIMITS_ALERT = 'A scheduled run paused at its limits: "{label}". Open the conversation to continue it.{relay}'
# ADR 0133, amendment: the member's Continue is an ordinary turn, so a
# routine's room does not get the continued answer.
LIMITS_RELAY_CLAUSE = ' Its room does not get the continued answer; you can share it there.'

# What the owner's edit form says beside a field whose bound has no wording of its own.
SCHEDULE_EDIT_REFUSALS = {'due': 'Enter a valid date and time.', 'until': 'Enter a valid end date and time.',
                          'every': 'Enter a valid interval.', 'calendar': 'Check the days and times.',
                          'prompt': 'Check the task.', 'name': 'Check the name.'}


def paused_alert_text(template, row, **values):
    """A paused alert with the routine's label cut to fit the alert text limits
    (200 characters and 400 UTF-8 bytes), so a long routine name or prompt never
    refuses the alert. A cut label ends with an ellipsis."""
    cs = _cs()
    keep = cs.LABEL_LIMIT
    while True:
        text = template.format(label=cs.routine_label(row['name'], row['prompt'], limit=keep), **values)
        if keep <= 1 or (len(text) <= 200 and len(text.encode('utf-8')) <= 400):
            return text
        keep -= 1


class ScheduleAndMessageMixin:
    """Host scheduling, schedule editing, and agent-to-agent message delivery."""

    def wake(self, action, request):
        return _cs().ConversationService._wake(self, action, request)

    def _wake(self, action, request):
        """Host-side scheduling: ``schedule.due`` names the schedules whose
        time has come under a login that still stands, expiring the rest;
        ``schedule.wake`` submits one as a turn of its conversation, attributed to
        the schedule, and re-arms or retires it."""
        cs = _cs()
        if self.schedules is None:
            raise cs.ProviderDenied('Scheduling unavailable.')
        if action == 'schedule.standing':
            if set(request) != {'action'}:
                raise cs.ProviderDenied('Content operation denied.')
            self.reconcile_schedules()
            return (self.schedules.standing(self.wall()) + self.schedules.agent_messages_standing(self.wall())
                    + self.schedules.agent_jobs_standing(self.wall())
                    + self.schedules.agent_goals_standing(self.wall()))
        if action == 'schedule.bind':
            if set(request) != {'action', 'schedule', 'authority_digest', 'conversation'}:
                raise cs.ProviderDenied('Content operation denied.')
            if self.schedules.agent_message(request['schedule']) is not None:
                return self.schedules.agent_message_bind(request['schedule'], request['authority_digest'])
            if self.schedules.agent_job(request['schedule']) is not None:
                return self.schedules.agent_job_bind(request['schedule'], request['authority_digest'])
            if self.schedules.agent_goal_authority(request['schedule']):
                return self.schedules.agent_goal_bind(request['schedule'], request['authority_digest'])
            return self.schedules.bind(request['schedule'], request['authority_digest'], request['conversation'])
        if action == 'schedule.continue':
            stops = cs.schedule_stops()
            failures, fields = (frozenset(), frozenset()) if stops is None else (stops.FAILURES, stops.FIELDS)
            if (not {'action', 'message'} <= set(request) <= {'action', 'message', 'failure'} | fields
                    or request.get('failure', 'turn-time-limit') not in (
                        cs.SCHEDULE_LIMIT_FAILURES | failures | cs.SCHEDULE_START_FAILURES)
                    or fields & set(request) and request.get('failure') not in failures):
                raise cs.ProviderDenied('Content operation denied.')
            cs.identifier(request['message'])
            self.agent_message_ended(request['message'])
            self.schedules.agent_jobs_reported(request['message'])  # ADR 0316 section 4
            return self.continue_schedule(request['message'], request.get('failure'),
                                          **{name: request.get(name) for name in sorted(fields)})
        if action == 'schedule.due':
            if set(request) != {'action'}:
                raise cs.ProviderDenied('Content operation denied.')
            # The 5 s poll repairs at most every REPAIR_SECONDS while nothing is
            # due; a due schedule is repaired before it is offered.
            now = self.wall()
            rows = self.schedules.due(now)
            if rows:
                self.reconcile_schedules()
                rows = self.schedules.due(now)
            else:
                # Repair can rebind a routine, but cannot make an empty poll due.
                self.reconcile_schedules(throttled=True)
            due = []
            for row in rows:
                run_now_at = row['run_now_at']
                immediate = run_now_at is not None and run_now_at <= now
                effective_due = min(row['due'], run_now_at) if immediate else row['due']
                # ADR 0133, 2026-10-11: a routine that posts to a room runs only
                # while its owner's approval of the room and its members stands.
                held = self.rooms.relay_state(row['id']) if self.rooms is not None else None
                if held == 'ended':
                    self.schedules.expire(row['id'], 'room-gone')
                    continue
                if held not in (None, 'active') and not (row['every'] is None and now - row['due'] > cs.LATE_SECONDS):
                    self.schedules.skip(row['id'], now)
                    continue
                if immediate and now - run_now_at > cs.LATE_SECONDS:
                    if now - row['due'] > cs.LATE_SECONDS:
                        self.schedules.expire(row['id'], 'missed')
                    else:
                        self.schedules.clear_run_now(row['id'])
                    continue
                if not immediate and now - row['due'] > cs.LATE_SECONDS:
                    # A one-time routine still awaiting its room's
                    # approval expires on time too, not when approved late.
                    self.schedules.expire(row['id'], 'missed')
                    continue
                # ADR 0053: the schedule's standing authority, published by the
                # control plane; a schedule the publisher has not yet bound, or
                # whose authority is between eligibilities (a permission change),
                # simply waits. Only a schedule past its window expires here.
                if row['authority_digest'] is None:
                    continue
                found = self.access(row['authority_digest'])
                if found is None or found[0]['payload']['owner']['subject'] != row['subject']:
                    continue
                payload = found[0]['payload']
                due.append({'id': row['id'], 'conversation': row['conversation'], 'due': effective_due,
                            'owner': payload['owner'], 'session_digest': row['authority_digest'],
                            'permission_revision': payload['permission_revision']})
            self.end_finished_relays(now)
            return due
        if set(request) != {'action', 'schedule', 'request'}:
            raise cs.ProviderDenied('Content operation denied.')
        self.reconcile_schedules()
        cs.identifier(request['schedule'])
        cs.identifier(request['request'])
        # ADR 0042, 2026-10-12: a wake that races the owner's pause is not due.
        now = self.wall()
        row = self.schedules.pending_one(request['schedule'])
        effective_due = None if row is None else (
            min(row['due'], row['run_now_at']) if row['run_now_at'] is not None else row['due'])
        if row is None or effective_due > now:
            raise cs.ProviderDenied('Schedule not due.')
        if self.rooms is not None and self.rooms.relay_state(row['id']) not in (None, 'active'):
            raise cs.ProviderDenied('Schedule not due.')
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is None:
            raise cs.ProviderDenied('Schedule authority unavailable.')
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise cs.ProviderDenied('Schedule owner conflicts.')
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            message = store.submit(owner['subject'], row['conversation'], request['request'], row['prompt'],
                                   origin='schedule', preload_tools=cs.json.loads(row['preload_tools']),
                                   routine=row['name'])
        finally:
            store.close()
        self.changed(owner, row['conversation'])
        self.schedules.fired(row['id'], message, now=now)
        self.consumer.check(content)
        # ADR 0052: the wake runs under the conversation's bot, current at the wake.
        bot_version = None
        if self.bots is not None:
            try:
                bot_version = self.turn_bot_version({**owner, 'workspace': owner.get('workspace')}, row['conversation'])['bot_version']
            except cs.ProviderDenied:
                bot_version = None
        return {'message': message, 'conversation': row['conversation'], 'owner': owner,
                'session_digest': row['authority_digest'],
                'permission_revision': content['payload']['permission_revision'], 'bot_version': bot_version}

    def agent_message_failed(self, row, state):
        """ADR 0260 section 4: a fixed note in the sender's conversation, and no model turn."""
        cs = _cs()
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is not None:
            content, access = found
            store = self.open_conversation(row['tenant'], authorize=access.authorize, resolve_key=access.resolve_key)
            try:
                store.record_paused_alert(row['subject'], row['conversation'], row['message'], cs.FAILED_NOTE,
                                          cause='agent-message')
            except cs.ProviderDenied:
                pass  # The message still ends: a lost note must not start a turn.
            finally:
                store.close()
        return self.schedules.agent_message_state(row['id'], row['state'], state)

    def agent_message_ended(self, message):
        """A delivered turn ended: the target's answer becomes one reply, and a reply ends the chain."""
        cs = _cs()
        row = self.schedules.agent_message_for_turn(message)
        if row is None:
            return
        if row['reply_turn'] == message:
            self.schedules.agent_message_state(row['id'], 'replying', 'done')
            return
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is None:
            self.agent_message_failed(row, 'failed')
            return
        store = self.open_conversation(row['tenant'], authorize=found[1].authorize, resolve_key=found[1].resolve_key)
        try:
            turn = store.history_turn(row['subject'], row['target_conversation'], message, required=False,
                                      include_requests=False)
            answer = cs.delivered_answer(turn) if turn is not None else None
            finished = bool(answer)
            if finished:
                store.agent_message_answered(row, answer)
        finally:
            store.close()
        if finished:
            self.changed({'tenant': row['tenant'], 'subject': row['subject'], 'workspace': row['workspace']},
                         row['conversation'])
        else:
            self.agent_message_failed(row, 'failed')

    def agent_messages_due(self):
        """ADR 0260: the messages and replies that can start, each under its own bound authority.
        A message past its 24 hours ends with the fixed note instead."""
        cs = _cs()
        due, now = [], self.wall()
        for row in self.schedules.agent_message_rows():
            if now >= row['created'] + cs.AGENT_MESSAGE_SECONDS:
                self.agent_message_failed(row, 'expired')
                continue
            if row['state'] not in ('pending', 'answered') or row['authority_digest'] is None:
                continue
            found = self.access(row['authority_digest'])
            if found is None:
                continue
            owner = found[0]['payload']['owner']
            if owner['subject'] == row['subject'] and owner['tenant'] == row['tenant']:
                due.append({'id': row['id'], 'state': row['state'], 'owner': owner})
        return due

    def agent_message_wake(self, request):
        """Write one delivered turn in the current conversation of the agent that takes it, and
        queue nothing here: the host queues it as read-only. A retry of the request repeats nothing."""
        cs = _cs()
        row = self.schedules.agent_message(request['id'])
        if row is None or row['state'] not in ('pending', 'answered') or row['authority_digest'] is None:
            raise cs.ProviderDenied('Agent message not due.')
        reply = row['state'] == 'answered'
        found = self.access(row['authority_digest'])
        if found is None:
            raise cs.ProviderDenied('Agent message authority unavailable.')
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise cs.ProviderDenied('Agent message owner conflicts.')
        bot = row['sender_bot'] if reply else row['target_bot']
        default = self.default_bot(owner)
        try:
            version = self.bots.current(owner, bot)['bot_version']
        except cs.ProviderDenied:
            self.agent_message_failed(row, 'failed')  # A suspended agent takes no turn.
            raise
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            conversation = next((item for current, item, _ in store.active_rows(owner['subject'], default_bot=default)
                                 if current == bot), None)
            if conversation is None:
                conversation = store.create(owner['subject'], bot=None if bot == default else bot, default_bot=default)
            text = cs.fitted(store.agent_message_text(row, reply=reply), cs.MESSAGE_LIMIT)
            hop = None
            if reply:
                # ADR 0260 amendment 2026-11-12: a message sent from a reply turn adds one to its count.
                sent = store.history_turn(owner['subject'], row['conversation'], row['message'], required=False,
                                          include_requests=False)
                hop = min((sent or {}).get('hop', 0) + 1, cs.AGENT_MESSAGE_HOPS)
            message = store.submit(owner['subject'], conversation, request['request'], text,
                                   origin='agent-reply' if reply else 'agent-message',
                                   agent=row['target_name'] if reply else row['sender_name'], hop=hop)
        finally:
            store.close()
        if reply:
            self.schedules.agent_message_reply_woken(row['id'], message)
        else:
            self.schedules.agent_message_woken(row['id'], conversation, message)
        self.changed(owner, conversation)
        self.consumer.check(content)
        return {'message': message, 'conversation': conversation, 'owner': owner, 'read_only': True,
                'session_digest': row['authority_digest'], 'bot_version': version,
                'permission_revision': content['payload']['permission_revision']}

    def end_finished_relays(self, now):
        """A routine that will never run or post again (its one run
        fired and finished, or it was missed, expired or removed) ends its room
        relay through the same end that a cancel uses, so it stops counting
        against the owner's relay limit and resolves any pause alert."""
        if self.rooms is None:
            return
        relays = self.rooms.open_relays()
        if relays:
            for schedule, reason in self.schedules.finished(relays, now).items():
                self.rooms.end_relay(schedule, reason, now=now)

    def continue_schedule(self, message, failure=None, **fields):
        return _cs().ConversationService._continue_schedule(self, message, failure, **fields)

    def _continue_schedule(self, message, failure=None, **fields):
        """ADR 0131: record one turn-paused alert for a paused scheduled turn.
        The amendment (2026-10-24) ended the automatic continuation; the
        member can press Continue. ``failure`` is the host's diagnostic code for
        a turn that ended without a terminal answer. The reply keeps the
        ``continued`` field of the wire shape, now always False."""
        cs = _cs()
        chain = self.schedules.chain(message)
        if chain is None:
            return {'continued': False}
        row = chain['schedule']
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is None:
            return {'continued': False}
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise cs.ProviderDenied('Schedule owner conflicts.')
        if failure in cs.SCHEDULE_START_FAILURES:
            # A routine whose computer does not start backs off; the routine shows why.
            self.schedules.computer_not_started(message, now=self.wall())
            return {'continued': False}
        stops = cs.schedule_stops()
        if stops is not None and failure in stops.FAILURES:
            # docs/editions.md: an extension's stop records why the run stopped and alerts its owner.
            return stops.stop(self, message, failure, row, owner, access, **fields)
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            turn = store.history_turn(owner['subject'], row['conversation'], message, include_details=False,
                                      required=False)
            if turn is None:
                return {'continued': False}
            if row['stopped_reason'] is not None and turn.get('outcome') == 'completed':
                self.schedules.stopped(message, None)
            # A read without details names the ``stopped`` mark as ``final_round``.
            answered = bool(''.join(turn['chunks']))
            paused = (turn.get('final_round') is True or turn['outcome'] == 'round_limit'
                      or (failure in cs.SCHEDULE_LIMIT_FAILURES and not answered))
            if not paused:
                return {'continued': False}
            relay = (cs.LIMITS_RELAY_CLAUSE
                     if self.rooms is not None and self.rooms.relay_room_name(row['id']) is not None else '')
            alerted = store.record_paused_alert(owner['subject'], row['conversation'], message,
                                                cs.paused_alert_text(cs.LIMITS_ALERT, row, relay=relay))
        finally:
            store.close()
        if alerted:  # A repeated ask records nothing and moves no change counter.
            self.changed(owner, row['conversation'])
        return {'continued': False, 'alerted': alerted}

    def reconcile_schedules(self, owner=None, store=None, throttled=False):
        """Repair a reset interrupted between the content and schedule stores.

        A moved routine waits without an authority digest until the publisher
        enrolls its new conversation. This read is safe to repeat.
        """
        cs = _cs()
        if self.schedules is None:
            return
        if owner is None:
            now = cs.time.monotonic()
            if (throttled and self._repaired_at is not None
                    and now - self._repaired_at < self.REPAIR_SECONDS):
                return
            self._repaired_at = now
        rows_by_owner = {}
        for row in self.schedules.repairs():
            rows_by_owner.setdefault((row['tenant'], row['subject'], row['workspace']), []).append(row)
        owners = ([owner] if owner is not None else [
            {'tenant': tenant, 'subject': subject, 'workspace': workspace}
            for tenant, subject, workspace in rows_by_owner])
        for current_owner in owners:
            identity = (current_owner['tenant'], current_owner['subject'], current_owner['workspace'])
            current_store = store if owner is not None else self.open_conversation(
                current_owner['tenant'], authorize=lambda *args: False,
                resolve_key=lambda *args: None)
            try:
                default = (self.default_bot(current_owner)
                           if self.bots is not None and self.platform_bot_version is not None else None)
                active = {bot: conversation for bot, conversation, _ in current_store.active_rows(
                    current_owner['subject'], default_bot=default)}
                for row in rows_by_owner.get(identity, ()):
                    if not current_store.owned(current_owner['subject'], row['conversation']):
                        continue
                    bot = row['bot'] or current_store.bot_of(current_owner['subject'], row['conversation']) or default
                    target = active.get(bot)
                    if target and self.schedules.rebind(current_owner, row['id'], row['conversation'], target):
                        self.changed(current_owner, target)
            finally:
                if current_store is not store:
                    current_store.close()

    def _handle_message_due(self, action, request):
        cs = _cs()
        if set(request) != {'action'} or self.schedules is None:
            raise cs.ProviderDenied('Content operation denied.')
        return self.agent_messages_due()

    def _handle_message_wake(self, action, request):
        cs = _cs()
        if set(request) != {'action', 'id', 'request'} or self.schedules is None or self.bots is None:
            raise cs.ProviderDenied('Content operation denied.')
        cs.identifier(request['id'])
        cs.identifier(request['request'])
        return self.agent_message_wake(request)

    # ADR 0316 section 3: the states that the host copies to a job's row; ``pending`` is the content service's own.
    JOB_HOST_STATES = ('queued', 'running', 'resume_pending', 'finished', 'failed', 'stopped', 'expired')

    def _handle_job(self, action, request):
        """ADR 0316 section 3: ``job.due`` names each pending job under an authority that still stands, and each
        unended job whose row the host should check; ``job.wake`` gives the host what it needs to queue one job's
        turn and changes nothing; ``job.state`` copies the host's state of a job to its row. Section 4:
        ``job.reports`` names one waiting report of each origin conversation, and ``job.report`` writes the
        conversation's waiting reports as one turn for the host to queue."""
        cs = _cs()
        if self.schedules is None:
            raise cs.ProviderDenied('Content operation denied.')
        if action == 'job.due':
            if set(request) != {'action'}:
                raise cs.ProviderDenied('Content operation denied.')
            return self.agent_jobs_due()
        if action == 'job.reports':
            if set(request) != {'action'}:
                raise cs.ProviderDenied('Content operation denied.')
            return self.agent_job_reports_due()
        if action == 'job.report':
            if set(request) != {'action', 'id'} or self.bots is None:
                raise cs.ProviderDenied('Content operation denied.')
            cs.identifier(request['id'])
            return self.agent_job_report(request['id'])
        if action == 'job.wake':
            if set(request) != {'action', 'id'} or self.bots is None:
                raise cs.ProviderDenied('Content operation denied.')
            cs.identifier(request['id'])
            return self.agent_job_wake(request['id'])
        if (not {'action', 'id', 'state'} <= set(request) <= {'action', 'id', 'state', 'outcome'}
                or request['state'] not in self.JOB_HOST_STATES
                or request.get('outcome') is not None and (type(request['outcome']) is not str
                                                          or not 1 <= len(request['outcome']) <= 64)):
            raise cs.ProviderDenied('Content operation denied.')
        cs.identifier(request['id'])
        changed = self.schedules.agent_job_state(request['id'], request['state'], outcome=request.get('outcome'),
                                                 now=self.wall())
        if changed:
            self.close_job_question(request['id'])
            self.settle_goal(request['id'])
            self.remove_job_of_deleted_agent(request['id'])
        return {'changed': changed}

    def close_job_question(self, job):
        """ADR 0316 amendment of 2026-12-28: a job that ended waits for no answer, so its alert is done."""
        row = self.schedules.agent_job(job)
        if row is None or row['ended'] is None or row['job_turn'] is None:
            return
        store = self.open_conversation(row['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            store.close_question(row['subject'], row['conversation'], row['job_turn'])
        finally:
            store.close()

    def job_standing_ended(self, row, now):
        """Whether a job's standing time is past. A job that asked its member a question has the time that it could wait
        for the answers too."""
        ends = row['created'] + _cs().json.loads(row['limits'])['run_seconds'] + self.schedules.JOB_STANDING_GRACE
        if now < ends or row['job_turn'] is None or now >= ends + QUESTION_WAIT_SECONDS:
            return now >= ends
        store = self.open_conversation(row['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            return not store.asked_member(row['subject'], row['job_conversation'], row['job_turn'])
        finally:
            store.close()

    def agent_jobs_due(self):
        """The unended jobs, each with its owner: a ``pending`` one only under a bound authority that still
        stands. A pending job past its run time expires here; the host never saw it. A job that the host took
        and did not settle by the end of its authority fails here, so that no job wakes its owner's host forever."""
        cs = _cs()
        due, now = [], self.wall()
        self.remove_ended_jobs(now)
        self.advance_goals(now)
        for row in self.schedules.agent_job_rows():
            run_seconds = cs.json.loads(row['limits'])['run_seconds']
            owner = {'tenant': row['tenant'], 'subject': row['subject'], 'workspace': row['workspace']}
            if row['outcome'] is not None:
                # A stop request: the owner's host ends the job, also one that it has not taken. It goes first, and
                # no time limit ends the row here, so a host that comes back late still cancels the job's turn.
                due.append({'id': row['id'], 'state': row['state'], 'owner': owner, 'stop': row['outcome']})
                continue
            if row['state'] == 'pending' and now >= row['created'] + run_seconds:
                self.schedules.agent_job_state(row['id'], 'expired', outcome='job-time-limit', now=now)
                continue
            if self.job_standing_ended(row, now):
                self.schedules.agent_job_state(row['id'], 'failed', outcome='job-time-limit', now=now)
                self.close_job_question(row['id'])
                continue
            if row['state'] == 'pending':
                found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
                if found is None:
                    continue
                owner = found[0]['payload']['owner']
                if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
                    continue
            due.append({'id': row['id'], 'state': row['state'], 'owner': owner})
        return due

    def agent_job_reports_due(self):
        """ADR 0316 section 4: one waiting report of each origin conversation, with its owner, under a bound
        authority that still stands. A report past its job's standing time goes to no conversation."""
        due, seen, now = [], set(), self.wall()
        for row in self.schedules.agent_job_report_rows():
            if self.job_standing_ended(row, now):
                self.schedules.agent_job_report_end(row['id'], 'undeliverable')
                continue
            key = (row['tenant'], row['subject'], row['conversation'])
            if key in seen or row['authority_digest'] is None:
                continue
            found = self.access(row['authority_digest'])
            if found is None:
                continue
            owner = found[0]['payload']['owner']
            if owner['subject'] == row['subject'] and owner['tenant'] == row['tenant']:
                seen.add(key)
                due.append({'id': row['id'], 'owner': owner})
        return due

    def agent_job_report(self, job):
        """Write the waiting reports of one job's origin conversation as one turn there, under the job's bound
        authority, and return what the host needs to queue it. A report turn that is written and has not ended is
        returned again, so a retry queues one turn. Each written turn first links every report that it carries, from
        its own record: a write or a link that stopped part way repeats no report in another turn. When the origin
        conversation was deleted or has expired, the reports go to no other conversation and end as
        ``undeliverable``."""
        cs = _cs()
        from ..conversation_validators import GOAL_REPORT, JOB_REPORTS_PER_TURN
        from ..job_reports import report_text
        row = self.schedules.agent_job(job)
        if row is None or row['report'] != 'pending' or row['authority_digest'] is None:
            raise cs.ProviderDenied('Job report not due.')
        found = self.access(row['authority_digest'])
        if found is None:
            raise cs.ProviderDenied('Job report authority unavailable.')
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise cs.ProviderDenied('Job report owner conflicts.')
        conversation = row['conversation']
        # The agent's current version; a suspended agent takes no turn, and its reports wait.
        version = self.bots.current(owner, row['agent'])['bot_version']
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            rows = self.schedules.agent_job_reports(owner, conversation)
            if not store.owned(owner['subject'], conversation):
                for item in rows:
                    self.schedules.agent_job_report_end(item['id'], 'undeliverable')
                return {'undeliverable': len(rows)}
            for _ in range(len(rows) + 1):
                written = next((item['report_turn'] for item in rows if item['report_turn'] is not None), None)
                if written is None:
                    batch = [item for item in rows if item['report_turn'] is None][:JOB_REPORTS_PER_TURN]
                    if not batch:
                        break
                    request = str(uuid.uuid5(uuid.UUID(batch[0]['id']), 'report'))
                    earlier = store.submitted(owner['subject'], request)
                    if earlier is None:
                        items = [self._goal_report_item(store, owner, item) for item in batch]
                        written = store.submit(owner['subject'], conversation, request,
                                               cs.fitted(report_text(items), cs.MESSAGE_LIMIT), origin='job-report',
                                               reports=[[item['id'], item['state'] if item['goal'] is None else GOAL_REPORT]
                                                        for item in batch])
                    else:
                        written = earlier[1]
                carried = store.history_turn(owner['subject'], conversation, written, prior=False,
                                             include_details=False, include_requests=False)
                self.schedules.agent_job_report_turn([job for job, _ in carried.get('reports', ())], written)
                if not store.terminal_exists(owner['subject'], conversation, written):
                    break
                # The turn ended and its end was not recorded: its reports are delivered.
                self.schedules.agent_jobs_reported(written)
                rows, written = self.schedules.agent_job_reports(owner, conversation), None
            if written is None:
                raise cs.ProviderDenied('Job report not due.')
        finally:
            store.close()
        self.changed(owner, conversation)
        self.consumer.check(content)
        return {'message': written, 'conversation': conversation, 'owner': owner,
                'session_digest': row['authority_digest'], 'bot_version': version,
                'permission_revision': content['payload']['permission_revision']}

    @staticmethod
    def _job_report_item(store, owner, row):
        """One job's part of a report: the host's state and code, and the job turn's answer and written files."""
        from ..conversation_validators import published_answer
        turn = None
        if row['job_turn'] is not None:
            turn = store.history_turn(owner['subject'], row['job_conversation'], row['job_turn'], required=False,
                                      include_details=False, include_requests=False, include_work=True)
        answer = published_answer(turn) if turn is not None and turn['outcome'] != 'incomplete' else ''
        work = (turn or {}).get('work') or {'files': [], 'more_files': 0}
        return {'job': row['id'], 'state': row['state'], 'outcome': row['outcome'], 'summary': answer or None,
                'files': work['files'], 'more_files': work['more_files']}

    def _goal_report_item(self, store, owner, row):
        """``_job_report_item``, and why the goal of a goal's last run stopped."""
        item, goal = self._job_report_item(store, owner, row), None
        if row['goal'] is not None:
            goal = self.schedules.agent_goal(row['goal'])
        # A goal that the member changed since then reports as its run alone.
        return item if goal is None or goal['reason'] not in END_TEXT else {
            **item, 'goal': (goal['reason'], goal['runs'], resumable(goal))}

    def settle_goal(self, job):
        """ADR 0316 section 8: count the end of one job when it is the last run of a goal. ``advance_goals`` repeats
        this for a run whose end was copied and not counted."""
        row = self.schedules.agent_job(job)
        if row is None or row['goal'] is None or row['ended'] is None:
            return None
        goal = self.schedules.agent_goal(row['goal'])
        if goal is None or goal['job'] != job or goal['settled']:
            return None
        return self.schedules.agent_goal_settle(goal, row)

    def advance_goals(self, now):
        """ADR 0316 section 8: count each run that ended, and start each run that is due as a pending background job
        under its goal's own authority. The job then takes its own authority before it wakes, as each job does. A
        goal that cannot start now waits for the next pass, and one goal's failure stops no other job."""
        cs = _cs()
        for goal in self.schedules.agent_goals_open():
            try:
                if not goal['settled']:
                    self.settle_goal(goal['job'])
                    goal = self.schedules.agent_goal(goal['id'])
                if goal['state'] == 'active' and goal['settled'] and goal['next_run'] <= now:
                    self._start_goal_run(goal, now)
            except cs.ProviderDenied as exc:
                logging.getLogger(__name__).warning('Goal not advanced: goal=%s reason=%s', goal['id'], exc)

    def _start_goal_run(self, goal, now):
        cs = _cs()
        found = self.access(goal['authority_digest']) if goal['authority_digest'] is not None else None
        if found is None or self.bots is None:
            return  # The publisher has not bound the goal's authority, or it is between eligibilities.
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != goal['subject'] or owner['tenant'] != goal['tenant']:
            raise cs.ProviderDenied('Goal owner conflicts.')
        try:
            self.bots.current(owner, goal['agent'])
        except cs.ProviderDenied:
            # A suspended or deleted agent takes no run.
            self.schedules.agent_goal_end(goal['id'], 'paused', 'agent-unavailable', now)
            return
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            if not store.owned(owner['subject'], goal['conversation']):
                self.schedules.agent_goal_end(goal['id'], 'cleared', 'conversation-gone', now)
                return
            before = self.schedules.agent_job(goal['job']) if goal['job'] is not None else None
            summary = None if before is None else self._job_report_item(store, owner, before)['summary']
            summary = summary and cs.fitted(summary, SUMMARY_BYTES)
            limits = {**JOB_LIMITS}
            limits['spend_micros'] = run_spend(goal, self.bots.job_spend(owner, goal['agent'])
                                               or limits['spend_micros'])
            store.agent_goal_run(goal, run_task(store.agent_goal_content(goal), goal, summary),
                                 cs.json.dumps(limits, sort_keys=True, separators=(',', ':')), now=now)
        finally:
            store.close()
        self.consumer.check(content)

    def remove_ended_jobs(self, now):
        """ADR 0316 retention: remove the jobs that ended 7 days ago, each with its hidden turn and then its row, so
        that no task or transcript stays after the record. Each pass removes at most ``JOB_REMOVE_LIMIT`` jobs. A
        deleted agent's jobs go at once (``remove_deleted_agent_jobs``, ``remove_job_of_deleted_agent``); a pass
        also removes each ended job of a deleted agent, so it retries one of these removals that did not complete.
        A member's erase removes the member's jobs and turns on its own. An application guard."""
        from ..schedule_store import JOB_KEEP_SECONDS
        for row in self.schedules.agent_jobs_ended(now - JOB_KEEP_SECONDS):
            self._remove_job(row)
        self.schedules.remove_ended_goals(now - JOB_KEEP_SECONDS)

    def remove_deleted_agent_jobs(self, owner, agent):
        """At an agent's deletion: remove each of its ended jobs at once, also one that finished or failed before.
        Its unended jobs get a stop request, and each goes when the host's copy of its end arrives."""
        for row in self.schedules.agent_jobs_ended_of(owner, agent):
            self._remove_job(row)

    def remove_job_of_deleted_agent(self, job):
        """Remove one ended job at once when its agent is deleted; else it keeps its 7 days."""
        cs = _cs()
        row = self.schedules.agent_job(job)
        if row is None or row['ended'] is None or self.bots is None:
            return
        owner = {'tenant': row['tenant'], 'subject': row['subject'], 'workspace': row['workspace']}
        try:
            if self.bots.state(owner, row['agent']) != 'deleted':
                return
        except cs.ProviderDenied:
            return  # An unknown agent keeps the job for its 7 days.
        self._remove_job(row)

    def _remove_job(self, row):
        """The hidden turn first, then the row with its task: a removal that stops leaves a row that a later
        removal takes. A refusal leaves the job for the next pass; the host's due jobs still go out."""
        cs = _cs()
        try:
            if row['job_turn'] is not None:
                store = self.open_conversation(row['tenant'], authorize=lambda *args: False,
                                               resolve_key=lambda *args: None)
                try:
                    store.expire_job_turn(row['subject'], row['job_conversation'], row['job_turn'])
                finally:
                    store.close()
            self.schedules.remove_agent_job(row['id'])
        except cs.ProviderDenied:
            pass

    def agent_job_wake(self, job):
        """Write a pending job's task as the first turn of its own hidden conversation, under the job's bound
        authority, and return what the host needs to queue that turn: its owner and authority, the agent's current
        version and the job's limits. A retry writes nothing new and gives the same answer."""
        cs = _cs()
        row = self.schedules.agent_job(job)
        if (row is None or row['state'] != 'pending' or row['authority_digest'] is None
                or row['outcome'] is not None):
            raise cs.ProviderDenied('Background job not due.')
        found = self.access(row['authority_digest'])
        if found is None:
            raise cs.ProviderDenied('Background job authority unavailable.')
        content = found[0]
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise cs.ProviderDenied('Background job owner conflicts.')
        try:
            version = self.bots.current(owner, row['agent'])['bot_version']
        except cs.ProviderDenied:
            # A suspended or deleted agent takes no turn.
            self.schedules.agent_job_state(job, 'failed', outcome='agent-unavailable', now=self.wall())
            self.remove_job_of_deleted_agent(job)
            raise
        if row['job_turn'] is None:
            access, default = found[1], self.default_bot(owner)
            store = self.open_conversation(owner['tenant'], authorize=access.authorize,
                                           resolve_key=access.resolve_key, owner=owner)
            try:
                request = str(uuid.uuid5(uuid.UUID(job), 'task'))
                # An earlier attempt that stored the turn is this wake's turn, so no attempt adds a conversation.
                earlier = store.submitted(owner['subject'], request)
                if earlier is None:
                    hidden = store.create(owner['subject'], bot=None if row['agent'] == default else row['agent'],
                                          default_bot=default, active=False)
                    earlier = (hidden, store.submit(owner['subject'], hidden, request, store.agent_job_task(row),
                                                    origin='job'))
            finally:
                store.close()
            self.schedules.agent_job_woken(job, *earlier)
            row = self.schedules.agent_job(job)
            if row['job_turn'] != earlier[1]:
                raise cs.ProviderDenied('Background job conflicts.')
        self.consumer.check(content)
        return {'job': job, 'message': row['job_turn'], 'conversation': row['job_conversation'], 'owner': owner,
                'agent': row['agent'], 'origin_conversation': row['conversation'],
                'kind': 'background' if row['goal'] is None else 'goal',
                'limits': cs.json.loads(row['limits']), 'session_digest': row['authority_digest'],
                'created': row['created'],
                'permission_revision': content['payload']['permission_revision'], 'bot_version': version}

    def _handle_schedule_action(self, action, request, owner, content):
        # The owner's view of the bot's pending schedules (ADR 0042): host
        # records, no conversation key. A cancel moves the change counter so
        # an open page refreshes.
        cs = _cs()
        cs.identifier(request['conversation'])
        if self.schedules is None:
            raise cs.ProviderDenied('Scheduling unavailable.')
        # A foreign or missing conversation is refused as history refuses
        # it, not answered with an empty list.
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            default = self._default_bot_if_enabled(owner)
            if not store.active(owner['subject'], request['conversation'], default_bot=default):
                raise cs.ProviderDenied('Content access denied.')
            self.reconcile_schedules(owner, store)
            if action == 'schedules':
                result = self._list_schedules(store, owner, request['conversation'])
        finally:
            store.close()
        if action == 'schedules':
            pass
        elif action == 'schedule_room':
            result = self.schedule_room(owner, request)
        elif action in ('schedule_preview', 'schedule_edit'):
            result = self._edit_schedule(action, owner, request)
        elif action == 'schedule_create_paused':
            result = self._create_paused_schedule(owner, request, content)
        elif action == 'schedule_run_now':
            from ..schedule_store import ScheduleRefused
            room_approved = (self.rooms is None
                             or self.rooms.relay_state(request['schedule']) in (None, 'active'))
            try:
                result = self.schedules.run_now(
                    owner, request['conversation'], request['schedule'], now=self.wall(),
                    room_approved=room_approved)
            except ScheduleRefused as exc:
                result = {'refused': str(exc)}
            else:
                self.changed(owner, request['conversation'])
        elif action == 'schedule_pause':
            # ADR 0042, 2026-10-12: only the owner pauses or resumes a routine.
            result = self.schedules.pause(owner, request['conversation'], request['schedule'], request['paused'],
                                          now=self.wall())
            if result['state'] != 'pending' and self.rooms is not None:
                self.rooms.end_relay(request['schedule'], 'ended-while-paused', now=self.wall())
            self.changed(owner, request['conversation'])
        else:
            result = self.schedules.cancel(owner, request['conversation'], request['schedule'], reason='owner')
            if self.rooms is not None:
                self.rooms.end_relay(request['schedule'], 'canceled', now=self.wall())
            self.changed(owner, request['conversation'])
        self.consumer.check(content)
        return result

    def _list_schedules(self, store, owner, conversation):
        result = self.schedules.list(owner, conversation)
        fired = self.schedules.latest_messages(owner, conversation)
        if fired:
            problems = store.routine_problems(owner['subject'], conversation, list(fired.values()))
            quiet = store.quiet_routine_runs(owner['subject'], conversation, list(fired.values()))
            for item in result:
                message = fired.get(item['id'])
                if message is not None and message in problems:
                    item['problem'] = problems[message]
                if message is not None and message in quiet:
                    item['nothing_to_report'] = True  # ADR 0313 amendment
        if self.rooms is not None:
            # ADR 0133, 2026-10-11: where a routine posts, and whether its owner approved it.
            for item in result:
                if (room := self.rooms.relay_view(owner['tenant'], owner['subject'], item['id'])) is not None:
                    item['room'] = room
        return result

    def _edit_schedule(self, action, owner, request):
        # Only the owner's page edits a routine. A bound the
        # edit breaks is answered with its reason and field, for the form.
        cs = _cs()
        try:
            if action == 'schedule_preview':
                result = {'routine': self.schedules.preview(
                    owner, request['conversation'], request['schedule'], request['spec'],
                    request['timezone'], now=self.wall())}
            else:
                result = self.schedules.edit(
                    owner, request['conversation'], request['schedule'], request['revision'],
                    request['spec'], request['timezone'], now=self.wall())
        except cs.ScheduleRefused as exc:
            result = {'saved': False, 'refused': exc.member or cs.SCHEDULE_EDIT_REFUSALS.get(
                exc.field, 'Check the routine settings.'), 'field': exc.field}
        if result.get('saved'):
            if self.rooms is not None:
                # The room posts and alerts name the routine as its owner does.
                self.rooms.relay_named(request['schedule'], result['routine'].get('name'))
            self.changed(owner, request['conversation'])
        return result

    def _create_paused_schedule(self, owner, request, content):
        """Create a repeating starter routine already paused for an owned non-assistant agent."""
        cs = _cs()
        spec, timezone = request['spec'], request['timezone']
        if type(spec) is not dict or not set(spec) <= {'prompt', 'due', 'every', 'until', 'calendar', 'name'}:
            raise cs.ProviderDenied('Invalid schedule proposal.')
        bot = self.turn_bot_version(owner, request['conversation'])
        if not bot or not bot.get('bot'):
            raise cs.ProviderDenied('Only your own agent can receive starter routines.')
        bot_id = bot['bot']
        self.bots.require_owner(owner, bot_id)
        if self.bots.kind_of(owner, bot_id) is not None:
            raise cs.ProviderDenied('Only your own agent can receive starter routines.')
        try:
            routine = self.schedules.propose(
                owner, request['conversation'], session_digest=content['payload']['session_digest'],
                permission_revision=content['payload']['permission_revision'],
                run=str(uuid.uuid4()), spec=spec, now=self.wall(),
                bot=bot_id, timezone=timezone, paused=True)
        except cs.ScheduleRefused as exc:
            return {'saved': False, 'refused': exc.member or cs.SCHEDULE_EDIT_REFUSALS.get(
                exc.field, 'Check the routine settings.'), 'field': exc.field}
        self.changed(owner, request['conversation'])
        return {'saved': True, 'routine': routine}
