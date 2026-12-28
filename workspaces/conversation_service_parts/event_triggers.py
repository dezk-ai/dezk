"""ADR 0316 section 5: the receipt of a signed event, the start of its job, and the member's event triggers."""

import base64
import binascii
import json
import logging

from ..event_triggers import (APPROVAL_SECONDS, BODY_LIMIT, BURST_SECONDS, EVENT_LIMIT, MISSED_SECONDS, QUIET_SECONDS,
                              delivery_key, event_type, new_secret, signature_valid, trigger_checked)
from ..job_reports import JOB_LIMITS
from . import _cs


class EventTriggerMixin:
    """The trigger gives the owner, the agent, the instruction and the authority; the event gives only its text."""

    # Old deliveries and ended approvals leave at most this often. A receipt checks the approval itself.
    EVENT_SWEEP_SECONDS = 60
    _events_swept = None

    def _handle_event_receive(self, action, request):
        """One delivery that the chat edge took from outside. Nothing reads the body before its signature is valid.
        An unknown, a paused and a badly signed trigger give the same refusal."""
        cs = _cs()
        if (set(request) != {'action', 'trigger', 'delivery', 'timestamp', 'signature', 'body'}
                or any(type(value) is not str for value in request.values())
                or len(request['body']) > 4 * (BODY_LIMIT // 3 + 1)):
            raise cs.ProviderDenied('Content operation denied.')
        try:
            body = base64.b64decode(request['body'], validate=True)
        except (binascii.Error, ValueError):
            raise cs.ProviderDenied('Content operation denied.') from None
        now = self.wall()
        ready = self._event_trigger_ready(request['trigger'], now)
        content = store = trigger = None
        try:
            if ready is not None:
                row, content, access = ready
                store = self.open_conversation(row['tenant'], authorize=access.authorize,
                                               resolve_key=access.resolve_key, owner=content['payload']['owner'])
                trigger = store.event_trigger_content(row)
            if not signature_valid(None if trigger is None else trigger['secret'], request['delivery'],
                                   request['timestamp'], request['signature'], body, now):
                raise cs.ProviderDenied('Event refused.')
            try:
                text = body.decode('utf-8')
            except UnicodeDecodeError:
                text = ''
            if not text:
                return {'status': 'invalid'}  # Only the holder of the secret learns this.
            wanted = not trigger['types'] or event_type(body) in trigger['types']
            status = store.event_receive(row, delivery_key(request['delivery']),
                                         cs.fitted(text, EVENT_LIMIT) if wanted else None, now=now)
        finally:
            if store is not None:
                store.close()
        self.consumer.check(content)
        self.changed(content['payload']['owner'], row['conversation'])
        return {'status': status}

    def _event_trigger_ready(self, trigger, now):
        """The row, the session and the access of a trigger that can take an event now, or None. A suspended agent,
        an ended membership or approval, and a paused or deleted trigger each stop it here at once."""
        cs = _cs()
        if self.schedules is None or self.bots is None:
            return None
        try:
            cs.identifier(trigger)
            row = self.schedules.event_trigger(trigger)
            if (row is None or row['state'] != 'active' or row['authority_digest'] is None
                    or now >= row['approved'] + APPROVAL_SECONDS):
                return None
            found = self.access(row['authority_digest'])
            if found is None:
                return None
            owner = found[0]['payload']['owner']
            if (owner['tenant'], owner['subject']) != (row['tenant'], row['subject']):
                return None
            self.bots.current(owner, row['agent'])
        except cs.ProviderDenied:
            return None
        return row, *found

    def start_events(self, now):
        """Start one job for each burst that is over. A burst that cannot start now waits for the next pass, and one
        trigger's failure stops no other job."""
        cs = _cs()
        if self.bots is None:
            return
        if self._events_swept is None or not 0 <= now - self._events_swept < self.EVENT_SWEEP_SECONDS:
            self._events_swept = now
            self.schedules.event_triggers_expire(now)
        for delivery in self.schedules.event_deliveries_due(now):
            try:
                self._start_event(delivery, now)
            except cs.ProviderDenied as exc:
                logging.getLogger(__name__).warning('Event not started: trigger=%s reason=%s',
                                                    delivery['subscription'], exc)

    def _start_event(self, delivery, now):
        due = min(delivery['received'] + QUIET_SECONDS, delivery['first'] + BURST_SECONDS)
        if now >= due + MISSED_SECONDS:
            self.schedules.event_delivery_end(delivery, 'missed')
            return
        ready = self._event_trigger_ready(delivery['subscription'], now)
        if ready is None:
            return
        row, content, access = ready
        owner = content['payload']['owner']
        # The member's limit for this trigger, and never more than the agent's own limit for a job.
        spend = min(row['limits']['spend_micros'], self.bots.job_spend(owner, row['agent'])
                    or row['limits']['spend_micros'])
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            started = store.event_start(row, delivery, json.dumps(
                {**JOB_LIMITS, 'spend_micros': spend}, sort_keys=True, separators=(',', ':')), now=now)
        finally:
            store.close()
        if started == 'over-limit':
            self.schedules.event_delivery_end(delivery, 'over-limit')
        self.consumer.check(content)

    @staticmethod
    def event_turn(store, owner, row, request, default):
        """Write the turn of an event's job in the agent's current conversation, as an agent message is. The text is
        the member's instruction; the outside event is a field of its own."""
        subject, content = owner['subject'], store.event_job_content(row)
        conversation = next((item for current, item, _ in store.active_rows(subject, default_bot=default)
                             if current == row['agent']), None)
        if conversation is None:
            conversation = store.create(subject, bot=None if row['agent'] == default else row['agent'],
                                        default_bot=default)
        return conversation, store.submit(subject, conversation, request, content['instruction'], origin='event',
                                          routine=content['name'], event=content['event'])

    # The member's own actions. No model reaches one of them.
    def _event_triggers_available(self):
        cs = _cs()
        if self.schedules is None or self.bots is None:
            raise cs.ProviderDenied('Event triggers unavailable.')

    def _handle_store_event_triggers(self, store, owner, request):
        """The triggers of this conversation's agent, each with its latest delivery and what came of it. The secret
        is in no view."""
        cs = _cs()
        if self.schedules is None or self.bots is None:
            return []
        from ..denials import CATALOG
        shown = []
        for row in self.schedules.event_triggers_of(owner, self.conversation_bot(owner, request['conversation'])):
            try:
                content = store.event_trigger_content(row)
            except cs.ProviderDenied:
                content = {'name': None, 'instruction': None, 'types': []}  # It still shows, pauses and goes.
            last = row['last']
            shown.append({
                'id': row['id'], 'name': content['name'], 'instruction': content['instruction'],
                'types': content['types'], **row['limits'], 'state': row['state'], 'reason': row['reason'],
                # A new authority takes a few seconds; until then the trigger refuses each event.
                'ready': row['state'] == 'active' and row['authority_digest'] is not None,
                'approved_until': row['approved'] + APPROVAL_SECONDS,
                'last': None if last is None else {
                    'received': last['received'], 'state': last['state'], 'joined': last['joined'],
                    'job': last['job_state'], 'outcome': last['outcome'],
                    'detail': (CATALOG[last['outcome']][1] if last['job_state'] in ('failed', 'expired')
                               and last['outcome'] in CATALOG else None)}})
        return shown

    def _handle_store_event_trigger_create(self, store, owner, request):
        """Make one trigger for this conversation's agent. This action is the member's approval of its instruction
        and limits. The answer is the only one that holds the secret."""
        cs = _cs()
        self._event_triggers_available()
        try:
            content, limits = trigger_checked(request['trigger'])
        except cs.ScheduleRefused as exc:
            return {'refused': exc.member or str(exc)}
        agent = self.conversation_bot(owner, request['conversation'])
        self.bots.current(owner, agent)
        if self.bots.kind_of(owner, agent) is not None:
            return {'refused': 'An assistant cannot have event triggers.'}  # Its own tools act for the company.
        session, secret = self.consumer.lookup(request['cookie'])['payload'], new_secret()
        trigger = store.event_trigger_create(
            owner['subject'], request['conversation'], {**content, 'secret': secret}, limits, agent=agent,
            workspace=owner['workspace'], session_digest=session['session_digest'],
            permission_revision=session['permission_revision'], now=self.wall())
        if trigger is None:
            return {'refused': 'This agent or your account has too many event triggers. Delete one first.'}
        self.changed(owner, request['conversation'])
        return {'id': trigger, 'secret': secret}

    def _event_trigger_owned(self, owner, request):
        """The named trigger when it is this member's and this conversation's agent's; else it appears not to
        exist."""
        cs = _cs()
        self._event_triggers_available()
        cs.identifier(request['trigger'])
        row = self.schedules.event_trigger(request['trigger'])
        agent = None if row is None else self.conversation_bot(owner, request['conversation'])
        if row is None or (row['tenant'], row['subject'], row['agent']) != (owner['tenant'], owner['subject'], agent):
            raise cs.ProviderDenied('Event trigger not found.')
        return row

    def _handle_store_event_trigger_pause(self, store, owner, request):
        """Pause a trigger, which also drops the event that waits and stops its jobs, or resume it, which is a new
        approval. Return whether it changed."""
        cs = _cs()
        if type(request['paused']) is not bool:
            raise cs.ProviderDenied('Invalid event trigger.')
        row = self._event_trigger_owned(owner, request)
        if request['paused']:
            changed = self.schedules.event_trigger_pause(row['id'], 'paused-by-member', 'canceled-by-member')
        else:
            self.bots.current(owner, row['agent'])  # A suspended agent takes no event.
            session = self.consumer.lookup(request['cookie'])['payload']
            changed = self.schedules.event_trigger_resume(
                owner, row['id'], request['conversation'], session_digest=session['session_digest'],
                permission_revision=session['permission_revision'], now=self.wall())
        self.changed(owner, request['conversation'])
        return {'changed': changed}

    def _handle_store_event_trigger_delete(self, store, owner, request):
        row = self._event_trigger_owned(owner, request)
        changed = self.schedules.event_trigger_delete(owner, row['id'])
        self.changed(owner, request['conversation'])
        return {'changed': changed}
