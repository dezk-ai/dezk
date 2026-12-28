"""ADR 0316 section 5: the encrypted parts of the event triggers, and the receipt and the start of an event."""

import json
import uuid

from cryptography.exceptions import InvalidTag

from ..conversation_records import ConversationOperation as Op
from ..conversation_validators import identifier
from ..errors import ProviderDenied
from ..event_triggers import DELIVERIES_PER_HOUR, PER_AGENT, PER_OWNER
from . import _conv


class EventTriggersMixin:
    """A trigger's content and an event's text are encrypted under the key of the member, as a goal's content is."""

    def _event_aad(self, kind, subject, *names):
        return json.dumps([kind, 1, self.tenant, subject, *names], separators=(',', ':')).encode()

    def _event_sealed(self, subject, conversation, text, aad):
        # A standing authority submits turns; it does not append to one.
        cipher, nonce = self.key(subject, 'submit', conversation), _conv().os.urandom(12)
        return nonce, cipher.encrypt(nonce, text.encode('utf-8'), aad)

    def _event_opened(self, subject, conversation, row, aad):
        cipher = self.key(subject, 'history', conversation)
        try:
            return cipher.decrypt(bytes(row['nonce']), bytes(row['ciphertext']), aad).decode('utf-8')
        except (InvalidTag, ValueError, TypeError):
            raise ProviderDenied('Content authentication failed.') from None

    def event_trigger_create(self, subject, conversation, content, limits, *, agent, workspace, session_digest,
                             permission_revision, now):
        """Store one active trigger that the member made, and return its identifier, or None when the agent or the
        member has too many. ``content`` holds the name, the instruction, the event types and the secret."""
        for value in (subject, conversation, agent):
            identifier(value)
        trigger = str(uuid.uuid4())
        nonce, sealed = self._event_sealed(subject, conversation, json.dumps(content, ensure_ascii=False),
                                           self._event_aad('event-trigger', subject, trigger))
        with self.transaction():
            of_agent, of_owner = self.records.execute(Op.EVENT_TRIGGER_COUNTS, (subject, agent)).fetchone()
            if of_agent >= PER_AGENT or of_owner >= PER_OWNER:
                return None
            self.records.execute(Op.EVENT_TRIGGER_INSERT, (
                trigger, subject, workspace, agent, conversation, nonce, sealed,
                json.dumps(limits, sort_keys=True, separators=(',', ':')), session_digest, permission_revision, now,
                str(uuid.uuid4())))
        return trigger

    def event_trigger_content(self, row):
        """The name, the instruction, the event types and the secret of one stored trigger. Only the receipt of an
        event may use the secret; no view returns it."""
        return json.loads(self._event_opened(row['subject'], row['conversation'], row,
                                             self._event_aad('event-trigger', row['subject'], row['id'])))

    def event_receive(self, row, delivery, text, *, now):
        """Keep one verified delivery of an active trigger. ``text`` None is an event that the filter leaves out.
        The event joins the one that waits, which keeps the time of the burst's first event. Return ``accepted``,
        ``duplicate`` for a delivery that was kept before, or ``busy``. Refuse a trigger that is not active now."""
        subject, trigger, conversation = row['subject'], row['id'], row['conversation']
        sealed = (None, None) if text is None else self._event_sealed(
            subject, conversation, text, self._event_aad('event', subject, trigger, delivery))
        with self.transaction():
            if self.records.execute(Op.EVENT_TRIGGER_HOLD_UPDATE, (trigger, row['authority'])).rowcount != 1:
                raise ProviderDenied('Event refused.')
            if self.records.execute(Op.EVENT_DELIVERY_SELECT, (trigger, delivery)).fetchone() is not None:
                return 'duplicate'
            if self.records.execute(Op.EVENT_HOUR_COUNTS, (trigger, now - 3600)).fetchone()[0] >= DELIVERIES_PER_HOUR:
                return 'busy'
            first, joined = now, 0
            if text is not None:
                waiting = self.records.execute(Op.EVENT_WAITING_SELECT, (trigger,)).fetchone()
                if waiting is not None:
                    first, joined = waiting[1], waiting[2] + 1
                    self.records.execute(Op.EVENT_JOINED_UPDATE, (trigger, waiting[0]))
            self.records.execute(Op.EVENT_DELIVERY_INSERT, (
                trigger, delivery, subject, now, first, joined, 'filtered' if text is None else 'waiting', *sealed))
        return 'accepted'

    def event_start(self, row, delivery, limits, *, now):
        """Start the latest event of a burst as one pending background job of kind ``event``, once. Return ``started``,
        ``over-limit`` when the trigger used its jobs of the last hour, or None when it must wait or has changed."""
        subject, trigger, conversation = row['subject'], row['id'], row['conversation']
        content = self.event_trigger_content(row)
        text = self._event_opened(subject, conversation, delivery,
                                  self._event_aad('event', subject, trigger, delivery['delivery']))
        # The name comes from the delivery, so one delivery can never start two jobs.
        job = str(uuid.uuid5(uuid.UUID(trigger), 'event\0' + delivery['delivery']))
        nonce, sealed = self._event_sealed(subject, conversation, json.dumps(
            {'name': content['name'], 'instruction': content['instruction'],
             'event': {'text': text, 'joined': delivery['joined']}}, ensure_ascii=False), self._job_aad(subject, job))
        with self.transaction():
            if self.records.execute(Op.EVENT_TRIGGER_HOLD_UPDATE, (trigger, row['authority'])).rowcount != 1:
                return None
            if self.records.execute(Op.EVENT_HOUR_COUNTS, (
                    trigger, now - 3600)).fetchone()[1] >= row['limits']['runs_per_hour']:
                return 'over-limit'
            if self.records.execute(Op.AGENT_JOB_ACTIVE_COUNT, (subject, row['agent'])).fetchone()[0] >= (
                    self.AGENT_JOBS_UNENDED):
                return None  # The next pass tries again.
            if self.records.execute(Op.EVENT_STARTED_UPDATE, (
                    trigger, delivery['delivery'], now, job)).rowcount != 1:
                return None  # A newer event joined it, or the trigger was paused.
            self.records.execute(Op.EVENT_JOB_INSERT, (
                job, subject, row['workspace'], row['agent'], conversation, trigger, nonce, sealed, limits,
                row['session_digest'], row['permission_revision'], now))
        return 'started'

    def event_job_content(self, row):
        """The name, the instruction and the event of one stored job of kind ``event``, for the turn of its wake."""
        return json.loads(self._job_text(row))
