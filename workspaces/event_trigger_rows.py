"""ADR 0316 section 5: the host's rows of the event triggers and their deliveries, without their encrypted content.

``ScheduleStore`` takes these methods. The encrypted parts are in ``conversation_store/event_triggers.py``."""
import json
from uuid import uuid4

from .content_store_operation import stored_operation
from .errors import ProviderDenied
from .event_triggers import APPROVAL_SECONDS, BURST_SECONDS, KEEP_SECONDS, QUIET_SECONDS
from .schedule_records import ScheduleOperation


def stored(*, readonly=False):
    return stored_operation(readonly=readonly, label='Schedule')


class EventTriggerRows:
    @stored(readonly=True)
    def event_triggers_standing(self, now=None):
        """The active triggers, for the publisher that keeps their authority (ADR 0053)."""
        return [{'id': row['authority'],
                 'owner': {'tenant': row['tenant'], 'subject': row['subject'], 'workspace': row['workspace']},
                 'conversation': row['conversation'], 'proposer_session_digest': row['session_digest'],
                 # A member made it, so no run proposed it; the trigger names itself here.
                 'proposer_run': row['id'], 'permission_revision': row['permission_revision'],
                 'ends': row['approved'] + APPROVAL_SECONDS,
                 'authority_digest': row['authority_digest']}
                for row in self.records.execute(ScheduleOperation.EVENT_TRIGGER_STANDING_SELECT).fetchall()]

    @stored(readonly=True)
    def event_trigger_authority(self, identifier):
        """Whether ``identifier`` names the authority of an active trigger."""
        return self.records.execute(ScheduleOperation.EVENT_TRIGGER_AUTHORITY_SELECT,
                                    (identifier,)).fetchone() is not None

    @stored()
    def event_trigger_bind(self, identifier, authority_digest):
        if not isinstance(authority_digest, str) or len(authority_digest) != 64 or not all(
                character in '0123456789abcdef' for character in authority_digest):
            raise ProviderDenied('Invalid schedule authority digest.')
        with self.records.transaction():
            if self.records.execute(ScheduleOperation.EVENT_TRIGGER_BIND_UPDATE,
                                    (authority_digest, identifier)).rowcount != 1:
                raise ProviderDenied('Schedule not found.')
        return True

    @staticmethod
    def _trigger_row(row):
        return None if row is None else {**dict(row), 'limits': json.loads(row['limits'])}

    @stored(readonly=True)
    def event_trigger(self, trigger):
        return self._trigger_row(self.records.execute(
            ScheduleOperation.EVENT_TRIGGER_ROW_SELECT, (trigger,)).fetchone())

    @stored(readonly=True)
    def event_triggers_of(self, owner, agent):
        """The triggers of one agent of the owner, each with its latest delivery and the state of the job it made."""
        owner, last_keys, found = self._owner(owner), (
            'received', 'state', 'joined', 'job_state', 'outcome', 'job_turn'), []
        for row in self.records.execute(ScheduleOperation.EVENT_TRIGGERS_OF_SELECT,
                                        (owner['tenant'], owner['subject'], agent)).fetchall():
            data = dict(row)
            last = None if data['last_state'] is None else {key: data['last_' + key] for key in last_keys}
            for key in last_keys:
                data.pop('last_' + key)
            data['limits'] = json.loads(data['limits'])
            found.append({**data, 'last': last})
        return found

    def _event_stop(self, trigger, outcome):
        """Drop the event that waits, and ask the owner's host to stop the trigger's unended jobs."""
        self.records.execute(ScheduleOperation.EVENT_WAITING_DROP_UPDATE, (trigger,))
        self.records.execute(ScheduleOperation.EVENT_JOBS_STOP_UPDATE, (outcome, trigger))

    @stored()
    def event_trigger_pause(self, trigger, reason, outcome=None):
        """Pause an active trigger: from here it refuses each event. ``outcome`` also stops its jobs that run or
        wait; without it they finish. Return whether it changed."""
        with self.records.transaction():
            if self.records.execute(ScheduleOperation.EVENT_TRIGGER_PAUSE_UPDATE, (reason, trigger)).rowcount != 1:
                return False
            if outcome is None:
                self.records.execute(ScheduleOperation.EVENT_WAITING_DROP_UPDATE, (trigger,))
            else:
                self._event_stop(trigger, outcome)
        return True

    def _event_triggers_pause_agent(self, owner, agent):
        """Inside the transaction that suspends or deletes an agent. Its jobs get their stop request there too."""
        for row in self.records.execute(ScheduleOperation.EVENT_TRIGGERS_AGENT_SELECT, (
                owner['tenant'], owner['subject'], agent)).fetchall():
            self.records.execute(ScheduleOperation.EVENT_TRIGGER_PAUSE_UPDATE, ('agent-unavailable', row['id']))
            self.records.execute(ScheduleOperation.EVENT_WAITING_DROP_UPDATE, (row['id'],))

    @stored()
    def event_trigger_resume(self, owner, trigger, conversation, *, session_digest, permission_revision, now):
        """The member approves a paused trigger of their own again, from now. Stored content is encrypted under the
        (tenant, subject) key, so resuming from another conversation keeps it readable. An authority that ended never
        stands again, so the trigger gets a new one, which the publisher binds."""
        owner = self._owner(owner)
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.EVENT_TRIGGER_RESUME_UPDATE, (
                now, str(uuid4()), conversation, session_digest, permission_revision, trigger, owner['tenant'],
                owner['subject'])).rowcount == 1

    @stored()
    def event_trigger_delete(self, owner, trigger):
        """Remove a trigger of the owner with its secret and its deliveries, and stop its jobs."""
        owner = self._owner(owner)
        with self.records.transaction():
            if self.records.execute(ScheduleOperation.EVENT_TRIGGER_DELETE, (
                    trigger, owner['tenant'], owner['subject'])).rowcount != 1:
                return False
            self.records.execute(ScheduleOperation.EVENT_JOBS_STOP_UPDATE, ('canceled-by-member', trigger))
            self.records.execute(ScheduleOperation.EVENT_DELIVERIES_DELETE, (trigger,))
        return True

    @stored()
    def event_triggers_expire(self, now):
        """Pause each trigger whose approval ended, delete those of a deleted agent, and forget old deliveries."""
        with self.records.transaction():
            for row in self.records.execute(ScheduleOperation.EVENT_TRIGGERS_APPROVED_SELECT,
                                            (now - APPROVAL_SECONDS,)).fetchall():
                self.records.execute(ScheduleOperation.EVENT_TRIGGER_PAUSE_UPDATE, ('approval-ended', row['id']))
                self.records.execute(ScheduleOperation.EVENT_WAITING_DROP_UPDATE, (row['id'],))
            for row in self.records.execute(ScheduleOperation.EVENT_TRIGGERS_DELETED_AGENT_SELECT).fetchall():
                self.records.execute(ScheduleOperation.EVENT_TRIGGER_DELETE,
                                     (row['id'], row['tenant'], row['subject']))
                self.records.execute(ScheduleOperation.EVENT_DELIVERIES_DELETE, (row['id'],))
            self.records.execute(ScheduleOperation.EVENT_KEPT_DELETE, (now - KEEP_SECONDS,))

    @stored(readonly=True)
    def event_deliveries_due(self, now):
        """The latest event of each burst that is over, oldest burst first."""
        return [dict(row) for row in self.records.execute(
            ScheduleOperation.EVENT_DUE_SELECT, (now - QUIET_SECONDS, now - BURST_SECONDS)).fetchall()]

    @stored()
    def event_delivery_end(self, delivery, state):
        """End a waiting delivery that starts nothing, and forget its text."""
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.EVENT_END_UPDATE, (
                state, delivery['subscription'], delivery['delivery'])).rowcount == 1
