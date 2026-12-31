"""ADR 0021 durable workspace admission application guard.

Trusted adapters provide owner, eligibility, current host generation, and fence
proof. This is not dispatch authority, a guest channel, or a provider executor.
Content remains in the separate encrypted conversation service.
"""

from contextlib import contextmanager
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import random
import stat
import time
from uuid import UUID, uuid4, uuid5
from typing import Protocol

from .admission_owner import owner_checked
from .background_questions import QUESTION_WAIT_SECONDS
from .conversations import identifier
from .errors import ProviderDenied
from .controller_records import AdmissionOperation
from .denials import PROVIDER_WAIT_CODES, WAIT_CODES
from .fleet_admission import FleetAdmissionMixin
from .stream_wake import owner_key


class RestartStarted(Protocol):
    """Trusted proof of the exact running restart successor, not client input."""

    def __call__(self, claim: dict) -> int: ...


class MaintenanceStopped(Protocol):
    """Trusted exact stopped maintenance and predecessor fencing proof.

    Return the idle admission generation, not a provider journal revision.
    """

    def __call__(self, claim: dict) -> int: ...


BOT_CONTEXT_FIELDS = frozenset({
    'conversation', 'message', 'bot_version', 'statement_version',
    'session_digest', 'permission_revision',
})
# The flags a queued bot turn may carry besides its context: ADR 0260 read_only and ADR 0287 background.
QUEUED_FLAG_SETS = (frozenset(), frozenset({'read_only'}), frozenset({'background'}),
                    frozenset({'read_only', 'background'}), frozenset({'background', 'job'}))


# ADR 0316 phase 1: a turn that a restart interrupted goes back to the queue for its next attempt, within these
# limits. Each attempt after the first runs under its own run identifier, derived from the turn; the turn row keeps
# the turn's own identifier, the member's message. These are application guards.
# The amendment of 2026-12-20 adds ``run-deadline``: a background job's attempt that reached its run deadline. The
# job's run time bounds its chain of attempts, and at most JOB_ATTEMPTS attempts; RESUME_ATTEMPTS and RESUME_SECONDS
# bound only the crash reasons, counted in the record's ``crashes`` for a job's turn.
# The amendment of 2026-12-28 (Proposed) adds the codes of a model provider that refuses for a time
# (``denials.PROVIDER_WAIT_CODES``): a background job's or a routine's turn waits in the queue, with no slot, until the
# record's ``until``. ``waits`` counts these waits.
# Its part on questions adds ``member-answer``: the turn waits the same way for its member's answer. ``paused`` is the
# time that the turn waited, and still waits, for answers. The clocks of the turn and of its job do not count it.
# ``startup-capacity``: the computer of a dispatched turn did not start, because the host had no memory or preparation
# slot for it. The turn had no guest and no model round, so its next attempt is its first run. It waits in the queue
# until the host has capacity, as a turn does before its dispatch. Only JOB_ATTEMPTS and a job's run time bound it.
CRASH_REASONS = ('host-restart',)
STARTUP_CAPACITY = 'startup-capacity'
RESUME_REASONS = (*CRASH_REASONS, 'run-deadline', STARTUP_CAPACITY, *WAIT_CODES)
RESUME_ATTEMPTS = 3
RESUME_SECONDS = 3600
JOB_ATTEMPTS = 32
# A job attempt starts only with at least this much of the job's run time left.
JOB_ATTEMPT_MIN_SECONDS = 60
# The first wait for a model provider that names no reset time; each next wait is twice as long, up to the most. A job
# waits within its run time. A routine waits for at most this long after its first interruption, because the authority
# of a routine that ran once stands for 30 minutes (``schedule_store.FIRED_GRACE_SECONDS``).
PROVIDER_WAIT_FIRST_SECONDS = 60
PROVIDER_WAIT_MOST_SECONDS = 600
ROUTINE_WAIT_SECONDS = 1500
# At most this many routine turns of a workspace wait, so that its queue of 8 turns keeps places for its member. A turn
# waits for an answer only while fewer than this many turns wait: routine turns, and job turns that wait for an answer.
ROUTINE_WAITS = 4
RESUME_RUN_NAMESPACE = UUID('4f1c6a0e-9d2b-5e47-8c31-0316a7e0b5d2')


def attempt_run(turn, attempt):
    """The run identifier of ``attempt`` of ``turn``: the turn itself first, then uuid5(namespace, turn/attempt-n)."""
    identifier(turn)
    if type(attempt) is not int or not 1 <= attempt <= JOB_ATTEMPTS:
        raise ProviderDenied('Invalid turn attempt.')
    return turn if attempt == 1 else str(uuid5(RESUME_RUN_NAMESPACE, f'{turn}/attempt-{attempt}'))


def run_attempt(turn, run):
    """ADR 0316: the attempt of ``turn`` that ``run`` is, or 1 for a run that no later attempt derives."""
    for attempt in range(2, JOB_ATTEMPTS + 1):
        if run == attempt_run(turn, attempt):
            return attempt
    return 1


def resume_record(value):
    """The closed resume record of a turn row, or None for a turn that nothing interrupted. A job's turn, and a turn
    that waited, add ``crashes``, the count of its crash resumes."""
    if value is None:
        return None
    try:
        record = json.loads(value)
        if (not isinstance(record, dict)
                or set(record) - {'crashes', 'waits', 'until', 'paused'} != {'attempt', 'reason', 'since'}
                or type(record['attempt']) is not int or not 2 <= record['attempt'] <= JOB_ATTEMPTS
                or record['reason'] not in RESUME_REASONS
                or type(record['since']) not in (int, float) or not 0 < record['since'] < 2**40
                or 'crashes' in record and (type(record['crashes']) is not int
                                            or not 0 <= record['crashes'] < RESUME_ATTEMPTS)
                or 'waits' in record and (type(record['waits']) is not int or 'crashes' not in record
                                          or not 1 <= record['waits'] < JOB_ATTEMPTS)
                or 'paused' in record and (type(record['paused']) not in (int, float) or 'crashes' not in record
                                           or not 0 <= record['paused'] <= QUESTION_WAIT_SECONDS)
                or (record['reason'] in WAIT_CODES) != ('until' in record)
                or 'until' in record and (('waits' if record['reason'] in PROVIDER_WAIT_CODES else 'paused') not in record
                                          or type(record['until']) not in (int, float)
                                          or not 0 < record['until'] < 2**40)
                or 'crashes' not in record and (record['attempt'] > RESUME_ATTEMPTS
                                                or record['reason'] not in CRASH_REASONS)):
            raise ValueError
    except (TypeError, ValueError):
        raise ProviderDenied('Invalid turn resume record.') from None
    return record


def job_deadline(job, paused=0):
    """ADR 0316: the end of a job's run time, from its creation, as the content service counts it. ``paused`` is the
    time that its turn waited for its member's answers, which is no run time."""
    limits = job['limits'] if isinstance(job['limits'], dict) else json.loads(job['limits'])
    return job['created'] + limits['run_seconds'] + paused


# ADR 0316 phase 2: the closed kinds and states of a job, and the state changes that the host can make.
# A job that ended keeps its state; the controller's trigger also refuses a change to it.
JOB_KINDS = ('turn', 'background', 'event', 'goal')
JOB_STATES = ('queued', 'running', 'resume_pending', 'finished', 'failed', 'stopped', 'expired')
JOB_ENDED = frozenset({'finished', 'failed', 'stopped', 'expired'})
JOB_TRANSITIONS = {
    'queued': frozenset({'running', 'failed', 'stopped', 'expired'}),
    # A job attempt that reaches its run deadline goes back to the queue for its next attempt (amendment of
    # 2026-12-20); a crash sets resume_pending (section 2).
    'running': frozenset({'queued', 'resume_pending', 'finished', 'failed', 'stopped', 'expired'}),
    'resume_pending': frozenset({'running', 'queued', 'failed', 'stopped', 'expired'}),
}
# The limits of one job: the run time of all its attempts, its spend limit in millionths of a US dollar (None for a
# model with no price), and the round limit of each attempt. These are application guards.
JOB_RUN_SECONDS = (60, 7200)
JOB_SPEND_MICROS = 20_000_000
JOB_LIST_LIMIT = 100


def job_limits(limits):
    """The canonical text of a job's closed limits, or ProviderDenied."""
    from .model_protocol import MAX_ROUNDS, MIN_ROUND_LIMIT
    if (not isinstance(limits, dict) or set(limits) != {'run_seconds', 'spend_micros', 'rounds'}
            or type(limits['run_seconds']) is not int
            or not JOB_RUN_SECONDS[0] <= limits['run_seconds'] <= JOB_RUN_SECONDS[1]
            or limits['spend_micros'] is not None and (
                type(limits['spend_micros']) is not int or not 1 <= limits['spend_micros'] <= JOB_SPEND_MICROS)
            or type(limits['rounds']) is not int or not MIN_ROUND_LIMIT <= limits['rounds'] <= MAX_ROUNDS):
        raise ProviderDenied('Invalid job limits.')
    return json.dumps(limits, sort_keys=True, separators=(',', ':'))


class RetirementPending(ProviderDenied):
    """The exact admitted generation is not yet independently fenced."""


# ADR 0195: the diagnostic code of a turn that an administrator's Stop run ended.
STOPPED_BY_ADMINISTRATOR = 'stopped-by-administrator'
# The ends a person named: the member's own Cancel and an administrator's Stop run (ADR 0195).
STOP_CODES = ('canceled-by-member', STOPPED_BY_ADMINISTRATOR)


class WorkspaceAdmission(FleetAdmissionMixin):
    def __init__(self, path, *, eligible, generation, fenced, coexisting=None,
                 coexisting_use=None, wall=time.time, records=None, parallel=None):
        """``records`` are the selected PostgreSQL controller admission records.

        No records refuse: there is no local admission file to fall back to.
        """
        self.records = records
        if records is None:
            raise ProviderDenied('Selected controller database capability required.')
        try:
            self._initialize_current(path, eligible=eligible, generation=generation,
                                     fenced=fenced, coexisting=coexisting,
                                     coexisting_use=coexisting_use, wall=wall)
            # ADR 0300 step 4: the host's answer whether a turn may run beside the workspace's bot turn.
            # Without it the workspace runs one bot turn at a time, as before.
            self.parallel = (lambda claim: False) if parallel is None else parallel
            if not callable(self.parallel):
                raise ProviderDenied('Trusted admission callbacks are unavailable.')
        except BaseException:
            records.close()
            raise

    def _initialize_current(self, path, *, eligible, generation, fenced,
                            coexisting, coexisting_use, wall):
        # The local locator names locks only. The checked records bind the database.
        self.path = Path(path)
        parent = self.path.parent.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
                or parent.st_mode & 0o077):
            raise ProviderDenied('Private admission directory required.')
        self.lock_root = self.path.with_name(self.path.name + '.workspace-locks')
        self.lock_root.mkdir(mode=0o700, exist_ok=True)
        info = self.lock_root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise ProviderDenied('Private workspace admission lock directory required.')
        self.database_binding = self.records.binding
        self.eligible, self.generation, self.fenced = eligible, generation, fenced
        self.coexisting = (lambda claim: False) if coexisting is None else coexisting
        self.coexisting_use, self.wall = coexisting_use, wall
        if not all(callable(value) for value in
                   (eligible, generation, fenced, self.coexisting, wall)):
            raise ProviderDenied('Trusted admission callbacks are unavailable.')
        self._fleet_state()

    def _execute(self, operation, values=()):
        return self.records.operation(operation, tuple(values))

    @staticmethod
    def _cancellation_operation(table, action):
        return {
            ('member_cancellations', 'read'): AdmissionOperation.MEMBER_CANCELLATION_READ_SELECT,
            ('member_cancellations', 'remove'): AdmissionOperation.MEMBER_CANCELLATION_REMOVE_DELETE,
            ('administrator_cancellations', 'read'): AdmissionOperation.ADMINISTRATOR_CANCELLATION_READ_SELECT,
            ('administrator_cancellations', 'remove'): AdmissionOperation.ADMINISTRATOR_CANCELLATION_REMOVE_DELETE,
        }[table, action]

    def turn_replay(self, owner, turn):
        """Check enqueue replay before a caller writes the separate content unit."""
        binding=owner_checked(owner)
        identifier(turn)
        row=self._execute(AdmissionOperation.ENQUEUE_SELECT,(turn,)).fetchone()
        if row is not None and row['owner']!=binding:
            raise ProviderDenied('Turn not found.')
        return row

    def turn_record(self, owner, turn):
        """Return an exact owned turn; a foreign turn is absent."""
        identifier(turn)
        return self._execute(AdmissionOperation.REJECT_QUEUED_SELECT,
                             (turn, owner_checked(owner))).fetchone()

    def first_free_turn(self, owner):
        """ADR 0300 step 4: the turn admission would take next, by the same rule; an observation only."""
        return self._free_turn(owner_checked(owner))

    def turn_job(self, owner, turn):
        """ADR 0316: the job record of this owner's turn, or None for a turn of no job. ``paused`` is the time that the
        turn waited for its member's answers."""
        binding = owner_checked(owner)
        identifier(turn)
        with self.records.transaction(readonly=True):
            row = self._execute(AdmissionOperation.TURN_RESUME_SELECT, (turn,)).fetchone()
            if row is None or row['owner'] != binding or row['job'] is None:
                return None
            job = self._execute(AdmissionOperation.JOB_SELECT, (row['job'],)).fetchone()
        return None if job is None or job['owner'] != binding else {
            **dict(job), 'limits': json.loads(job['limits']),
            'paused': (resume_record(row['resume']) or {}).get('paused', 0)}

    def first_queued_turn(self, owner):
        return self._execute(AdmissionOperation.FIRST_QUEUED_TURN_SELECT,
                             (owner_checked(owner), float(self.wall()))).fetchone()

    def active_owners(self):
        """Owner bindings with a held slot or a queued turn that may start now, in one read.
        The coordinator ticks only these hosts; admission still checks each one."""
        return {row['owner'] for row in self._execute(AdmissionOperation.ACTIVE_OWNERS_SELECT,
                                                      (float(self.wall()),)).fetchall()}

    def poll_state(self, owner):
        """Observe one owner's polling state; admission still checks it again."""
        context = self.records.transaction(readonly=True)
        with context:
            row = self.workspace(owner)
            bot_channel = turn = None
            if row is None or row['slot'] is None:
                turn = self.first_queued_turn(owner)
            elif row['kind'] == 'desktop':
                bot_channel = self.channel(owner, 'bot')
                if bot_channel is None:
                    turn = self.first_queued_turn(owner)
            return {'workspace': None if row is None else dict(row),
                    'bot_channel': None if bot_channel is None else dict(bot_channel),
                    'turn': None if turn is None else dict(turn)}

    def queued_turn_record(self, owner):
        """A named compatibility read for callers that distinguish absent rows."""
        return self._execute(AdmissionOperation.HAS_QUEUED_TURN_SELECT,
                             (owner_checked(owner), float(self.wall()))).fetchone()

    def member_turn_record(self, tenant, subject, turn):
        """Trusted controller read after the caller authorizes company Stop run."""
        identifier(tenant)
        identifier(subject)
        identifier(turn)
        row = self._execute(AdmissionOperation.ENQUEUE_SELECT, (turn,)).fetchone()
        if row is None:
            return None
        owner = json.loads(row['owner'])
        owner_checked(owner)
        return row if owner['tenant'] == tenant and owner['subject'] == subject else None

    def repair_claim(self, owner, command):
        binding = owner_checked(owner)
        identifier(command)
        row = self._execute(AdmissionOperation.RESERVE_REPAIR_SELECT,
                             (owner['workspace'], command)).fetchone()
        return row if row is not None and row['owner'] == binding else None

    def repair_release(self, owner, command):
        binding = owner_checked(owner)
        identifier(command)
        row = self._execute(AdmissionOperation.RELEASE_REPAIR_SELECT,
                             (owner['workspace'], command)).fetchone()
        return row if row is not None and row['owner'] == binding else None

    def has_queued_turn(self, owner):
        return self.queued_turn_record(owner) is not None

    def conversation_turns(self, owner, conversation):
        """This owner's turns of one conversation as (id, state) rows, oldest first."""
        owner = owner_checked(owner)
        identifier(conversation)
        return self._execute(AdmissionOperation.CONVERSATION_TURNS_SELECT, (owner, conversation)).fetchall()

    def record_failure(self, owner, turn, value):
        """Host-only metadata for an owned turn; does not advance admission."""
        from .denials import checked
        binding = owner_checked(owner)
        identifier(turn)
        with self.transaction(owner):
            if self._execute(AdmissionOperation.RECORD_FAILURE_SELECT_2,
                               (turn, binding)).fetchone() is None:
                raise ProviderDenied('Turn not found.')
            # The member's own cancellation names the turn's end; the host's
            # later report of the run it stopped does not replace it.
            kept = self._execute(AdmissionOperation.RECORD_FAILURE_SELECT,
                                   (turn, binding)).fetchone()
            if kept is not None and json.loads(kept['diagnostic']).get('code') in STOP_CODES:
                return
            self._execute(AdmissionOperation.DIAGNOSTIC_REPLACE_INSERT,
                            (turn, binding, json.dumps(checked(value))))

    def failure(self, owner, turn):
        owner = owner_checked(owner)
        return self._stored_end(owner, turn)

    def _stored_end(self, binding, turn):
        """The checked diagnostic that ends the turn, or None. The one read of a turn's
        end, for ``failure`` and inside ``confirm_cancellation``'s transaction."""
        from .denials import checked
        row = self._execute(AdmissionOperation.STORED_END_SELECT, (turn, binding)).fetchone()
        return checked(json.loads(row['diagnostic'])) if row else None

    @contextmanager
    def read_snapshot(self):
        """One read-only transaction for several current reads."""
        with self.records.transaction(readonly=True):
            yield

    def failures(self, owner, turns):
        """``failure`` for many turns of one owner in one query per 500 turns."""
        from .denials import checked
        owner = owner_checked(owner)
        turns = list(dict.fromkeys(turns))
        if not turns:
            return {}
        result = {}
        for start in range(0, len(turns), 500):
            part = turns[start:start + 500]
            for row in self._execute(AdmissionOperation.FAILURES_SELECT,
                    (owner, *part)):
                result[row['turn']] = checked(json.loads(row['diagnostic']))
        return result

    def tenant_failures(self, tenant, wanted):
        """ADR 0178: the closed failure of each named turn, for the company activity view.
        ``wanted`` is (subject, turn) pairs; a row counts only when its owner is that
        subject of that tenant, read from the owner record, never matched as text."""
        from .denials import checked
        identifier(tenant)
        pairs = {}
        for subject, turn in wanted:
            identifier(subject)
            identifier(turn)
            pairs[turn] = subject
        if not pairs:
            return {}
        result = {}
        turns = list(pairs)
        for start in range(0, len(turns), 500):
            part = turns[start:start + 500]
            for row in self._execute(AdmissionOperation.TENANT_FAILURES_SELECT, part):
                owner = json.loads(row['owner'])
                if owner.get('tenant') == tenant and owner.get('subject') == pairs[row['turn']]:
                    result[row['turn']] = checked(json.loads(row['diagnostic']))
        return result

    def states(self, owner, turns, *, resumed=None, waiting=None, asking=None):
        """Each named turn's state, for this owner's turns only, in one query per 500 turns.
        ADR 0316: ``resumed``, a set, receives the turns that a restart interrupted and the queue resumed;
        ``waiting``, a dict, receives the time until which a queued turn waits for its model provider, and
        ``asking``, a dict, the time until which one waits for its member's answer."""
        owner, now = owner_checked(owner), self.wall()
        turns = list(dict.fromkeys(turns))
        result = {}
        for start in range(0, len(turns), 500):
            part = turns[start:start + 500]
            for row in self._execute(AdmissionOperation.STATES_SELECT, (owner, *part)):
                result[row['id']] = row['state']
                record = resume_record(row['resume'])
                if record is None:
                    continue
                if resumed is not None and (record['reason'] in (*CRASH_REASONS, 'run-deadline') or record.get('crashes')):
                    resumed.add(row['id'])
                waits = asking if record['reason'] == 'member-answer' else waiting
                if waits is not None and row['state'] == 'queued' and record.get('until', 0) > now:
                    waits[row['id']] = record['until']
        return result

    def create_job(self, owner, job, *, agent, origin_conversation, kind, limits, trigger_key=None, created=None):
        """ADR 0316 phase 2: record a queued job of this owner. The same job again is no change;
        a job with the same identifier and other facts, or of another owner, is refused.
        ``created`` is the time the content service recorded the job, so that both count its run time from one
        start; it is not later than now."""
        binding = owner_checked(owner)
        now = float(self.wall())
        if created is not None and (type(created) not in (int, float) or not 0 < created <= now):
            raise ProviderDenied('Invalid job creation time.')
        for value in (job, agent, origin_conversation):
            identifier(value)
        if trigger_key is not None:
            identifier(trigger_key)
        if kind not in JOB_KINDS:
            raise ProviderDenied('Invalid job kind.')
        encoded = job_limits(limits)
        with self.transaction(owner):
            if self._execute(AdmissionOperation.JOB_INSERT, (job, binding, agent, origin_conversation, kind, encoded,
                                                             trigger_key, now if created is None else float(created))
                             ).rowcount == 1:
                return 'queued'
            # The insert did nothing: the job exists, also when a concurrent create committed it first.
            old = self._execute(AdmissionOperation.JOB_SELECT, (job,)).fetchone()
        if old is None or (old['owner'], old['agent'], old['origin_conversation'], old['kind'], old['limits'],
                           old['trigger_key']) != (binding, agent, origin_conversation, kind, encoded, trigger_key):
            raise ProviderDenied('Conflicting job.')
        return old['state']

    def job(self, owner, job):
        """This owner's job record as a dict, or None; a job of another owner appears not to exist."""
        binding = owner_checked(owner)
        identifier(job)
        row = self._execute(AdmissionOperation.JOB_SELECT, (job,)).fetchone()
        if row is None or row['owner'] != binding:
            return None
        return {**dict(row), 'limits': json.loads(row['limits'])}

    def move_job(self, owner, job, expected, state, *, outcome=None):
        """Change this owner's job from ``expected`` to ``state`` by one closed transition.
        Entering running sets its start once; an end sets its end and its closed outcome code."""
        binding = owner_checked(owner)
        identifier(job)
        if expected not in JOB_STATES or state not in JOB_TRANSITIONS.get(expected, ()):
            raise ProviderDenied('Invalid job state change.')
        if outcome is not None:
            from .denials import CATALOG
            if state not in JOB_ENDED or outcome not in CATALOG:
                raise ProviderDenied('Invalid job outcome.')
        now = float(self.wall())
        # The first start stays: the statement keeps a start that the job already has.
        started = now if state == 'running' else None
        ended = now if state in JOB_ENDED else None
        with self.transaction(owner):
            changed = self._execute(AdmissionOperation.JOB_STATE_UPDATE,
                                    (state, started, ended, outcome, job, binding, expected))
        if changed.rowcount != 1:
            raise ProviderDenied('Job state changed.')
        return state

    def count_job_attempt(self, owner, job):
        """Count one more attempt of this owner's unended job, and return the new count."""
        binding = owner_checked(owner)
        identifier(job)
        with self.transaction(owner):
            row = self._execute(AdmissionOperation.JOB_ATTEMPT_UPDATE, (job, binding)).fetchone()
        if row is None:
            raise ProviderDenied('Job not found.')
        return row['attempts']

    def bind_job_conversation(self, owner, job, conversation):
        """Name the hidden conversation of this owner's unended job once."""
        binding = owner_checked(owner)
        identifier(job)
        identifier(conversation)
        with self.transaction(owner):
            if self._execute(AdmissionOperation.JOB_CONVERSATION_UPDATE,
                             (conversation, job, binding)).rowcount == 1:
                return
            row = self._execute(AdmissionOperation.JOB_SELECT, (job,)).fetchone()
        if row is None or row['owner'] != binding or row['conversation'] != conversation:
            raise ProviderDenied('Conflicting job conversation.')

    def agent_jobs(self, owner, agent, *, limit=JOB_LIST_LIMIT):
        """This owner's jobs of one agent, newest first, at most ``limit``. ``waits_until`` is the time until which a
        job waits, or None, and ``waits_for`` is then the closed reason: a model provider's code or ``member-answer``.
        ``paused`` is the time that the job waited for its member's answers, with the rest of a wait that goes on."""
        binding, now = owner_checked(owner), self.wall()
        identifier(agent)
        if type(limit) is not int or not 1 <= limit <= JOB_LIST_LIMIT:
            raise ProviderDenied('Invalid job list limit.')
        return [{**dict(row), 'limits': json.loads(row['limits']),
                 **({} if (row['waits_until'] or 0) > now else {'waits_until': None, 'waits_for': None})} for row in
                self._execute(AdmissionOperation.AGENT_JOBS_SELECT, (binding, agent, limit)).fetchall()]

    def active_jobs(self, owner, agent):
        """The count of this owner's jobs of one agent that run or wait to resume."""
        binding = owner_checked(owner)
        identifier(agent)
        return self._execute(AdmissionOperation.ACTIVE_JOBS_SELECT, (binding, agent)).fetchone()[0]

    def delete_ended_jobs(self, before, *, limit=500):
        """Retention: delete at most ``limit`` jobs that ended before ``before``; return the count."""
        if type(before) not in (int, float) or not 0 < before < 2**40 or type(limit) is not int or not 1 <= limit <= 5000:
            raise ProviderDenied('Invalid job retention.')
        with self.transaction():
            return self._execute(AdmissionOperation.ENDED_JOBS_DELETE, (float(before), limit)).rowcount

    def close(self):
        (self.records).close()

    @contextmanager
    def transaction(self, owner=None, *, exclusive=False):
        """``owner``: a write that changes what the member's open pages show;
        their streams wake when it commits. ``exclusive``: the write changes the fleet row."""
        with self.records.transaction(exclusive=exclusive) if exclusive else self.records.transaction():
            if owner is not None:
                self.records.notify(owner_key(owner))
            yield

    @contextmanager
    def workspace_lock(self, owner, *, blocking=True):
        with self.fleet_lock(blocking=blocking) as held:
            if not held:
                yield False
                return
            with self._owner_lock(owner, blocking=blocking) as held:
                yield held

    @contextmanager
    def _owner_lock(self, owner, *, blocking=True):
        """Serialize one workspace across trusted host processes.

        This process-coordination lock is not workspace isolation or dispatch
        authority.  Durable state remains in the admission database.
        """
        owner_checked(owner)
        path = self.lock_root / owner['workspace']
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
                raise ProviderDenied('Private workspace admission lock required.')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                if blocking:
                    raise
                yield False
                return
            yield True
        finally:
            os.close(fd)

    def check(self, owner, action, context=None):
        owner_checked(owner)
        if action != 'cancel':
            self._admission_open()
        if self.eligible(owner, action, context) is not True:
            raise ProviderDenied('Admission authority denied.')

    def workspace(self, owner):
        binding = owner_checked(owner)
        row = self._execute(AdmissionOperation.WORKSPACE_SELECT, (owner['workspace'],)).fetchone()
        if row is not None and row['owner'] != binding:
            raise ProviderDenied('Workspace not found.')
        return row

    def channel(self, owner, kind):
        """Return one trusted channel row without treating its slot as authority."""
        if kind not in ('desktop', 'bot'):
            raise ProviderDenied('Invalid admission kind.')
        binding = owner_checked(owner)
        row = self.workspace(owner)
        if row is not None and row['slot'] is not None and row['kind'] == kind:
            return {
                'owner': dict(owner), 'generation': row['generation'],
                'slot': row['slot'], 'kind': kind, 'channel_class': 'exclusive',
            }
        if kind == 'bot':
            extra = self._execute(
                AdmissionOperation.CHANNEL_SELECT,
                (owner['workspace'],)).fetchone()
            if extra is not None:
                if extra['owner'] != binding:
                    raise ProviderDenied('Workspace not found.')
                return {
                    'owner': dict(owner), 'generation': extra['generation'],
                    'slot': extra['slot'], 'kind': 'bot',
                    'channel_class': 'coexisting',
                    'context': json.loads(extra['context']),
                }
        return None

    def parallel_channels(self, owner):
        """ADR 0300 step 4: the bot slots that run beside the workspace's bot slot, in slot order."""
        binding = owner_checked(owner)
        found = []
        for row in self._execute(AdmissionOperation.PARALLEL_SELECT, (owner['workspace'],)).fetchall():
            if row['owner'] != binding:
                raise ProviderDenied('Workspace not found.')
            found.append({'owner': dict(owner), 'generation': row['generation'], 'slot': row['slot'],
                          'kind': 'bot', 'channel_class': 'parallel', 'context': json.loads(row['context'])})
        return found

    def bot_channel(self, owner, slot):
        """The bot channel that holds this slot: the workspace's, the one beside a desktop, or a parallel one."""
        channel = self.channel(owner, 'bot')
        if channel is not None and channel['slot'] == slot:
            return channel
        return next((item for item in self.parallel_channels(owner) if item['slot'] == slot), None)

    def channels(self, owner):
        """Enumerate every channel locator for trusted lifecycle reconciliation.
        A parallel bot slot (ADR 0300) is keyed ``parallel:<slot>``."""
        found = {
            kind: value for kind in ('desktop', 'bot')
            if (value := self.channel(owner, kind)) is not None
        }
        found.update(('parallel:' + item['slot'], item) for item in self.parallel_channels(owner))
        return found

    def current_generation(self, owner):
        generation = self.generation(owner)
        if type(generation) is not int or generation < 1:
            raise ProviderDenied('Current host generation unavailable.')
        return generation

    def enqueue(self, owner, turn, context, *, manual_handoff=False, read_only=False, background=False, job=None):
        """``read_only`` (ADR 0260) is the flag the connector authority reads for the route
        proxy, which has no turn record. The caller also marks the turn's stored origin.
        ``background`` (ADR 0287 rule 6) marks a turn that a routine or an agent message
        started; only the host that wakes it sets it, and a member's turn never has it.
        ``job`` (ADR 0316 section 3) names the background job whose turn this is; such a turn is background."""
        identifier(turn)
        if (type(manual_handoff) is not bool or type(read_only) is not bool or type(background) is not bool
                or manual_handoff and (read_only or background)
                or job is not None and (read_only or not background)):
            raise ProviderDenied('Invalid desktop handoff request.')
        if job is not None:
            identifier(job)
        if not isinstance(context, dict) or set(context) != BOT_CONTEXT_FIELDS:
            raise ProviderDenied('Invalid queued context.')
        for name in ('conversation', 'message', 'bot_version'):
            identifier(context[name])
        digest = context['session_digest']
        if (not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest)
                or type(context['permission_revision']) is not int or context['permission_revision'] < 0
                or type(context['statement_version']) is not int
                or not 1 <= context['statement_version'] < 2**63):
            raise ProviderDenied('Invalid queued authority context.')
        self.check(owner, 'enqueue', context)
        binding = owner_checked(owner)
        with self.workspace_lock(owner), self.transaction(owner, exclusive=True):
            self._admission_open()
            self.workspace(owner)
            old = self._execute(AdmissionOperation.ENQUEUE_SELECT, (turn,)).fetchone()
            if old:
                retained = json.loads(old['context'])
                base = {key: retained.get(key) for key in context}
                if (old['owner'] != binding or base != context
                        or (not manual_handoff and 'manual_handoff' in retained)
                        or read_only != ('read_only' in retained)
                        or background != ('background' in retained)
                        or job != retained.get('job')):
                    raise ProviderDenied('Conflicting queued turn.')
                return old['state']
            count = self._execute(AdmissionOperation.ENQUEUE_SELECT_2, (binding,)).fetchone()[0]
            if count >= 8:
                raise ProviderDenied('Workspace queue full.')
            if manual_handoff:
                desktop = self.channel(owner, 'desktop')
                context = {**context, 'manual_handoff': (
                    {'generation': desktop['generation'], 'slot': desktop['slot']}
                    if desktop is not None else None)}
            if read_only:
                context = {**context, 'read_only': True}
            if background:
                context = {**context, 'background': True}
            if job is not None:
                context = {**context, 'job': job}
            encoded = json.dumps(context, sort_keys=True, separators=(',', ':'))
            self._execute(AdmissionOperation.ENQUEUE_INSERT, (turn, binding, encoded))
            self._execute(AdmissionOperation.ENQUEUE_INSERT_2,
                            (turn, binding, context['conversation']))
        return 'queued'

    def background(self, owner, turn):
        """ADR 0287 rule 6: True when this owner's stored turn was queued as background.
        A missing or foreign turn reads as interactive, so it never rests a computer early."""
        with self.records.transaction(readonly=True):
            row = self.turn_record(owner, turn)
        if row is None:
            return False
        try:
            retained = json.loads(row['context'])
        except (TypeError, ValueError):
            return False
        return isinstance(retained, dict) and retained.get('background') is True

    def acquire(self, owner, kind):
        if kind not in ('desktop', 'bot'):
            raise ProviderDenied('Invalid admission kind.')
        self.check(owner, 'acquire-' + kind)
        binding = owner_checked(owner)
        with self.workspace_lock(owner), self.transaction(owner):
            self._admission_open()
            row = self.workspace(owner)
            existing_bot = self.channel(owner, 'bot') if kind == 'bot' else None
            parallel = self.parallel_channels(owner)
            if kind == 'desktop' and parallel:
                raise ProviderDenied('Workspace busy; retirement required.')
            if existing_bot is not None:
                if existing_bot['channel_class'] != 'exclusive':
                    raise ProviderDenied('Workspace bot channel is busy.')
                return self._acquire_parallel(owner, binding, row, parallel)
            if (row is not None and row['slot'] is not None
                    and (kind == 'desktop' or row['kind'] != 'desktop')):
                raise ProviderDenied('Workspace busy; retirement required.')
            if kind == 'desktop' and existing_bot is None:
                existing_bot = self.channel(owner, 'bot')
            if kind == 'desktop' and existing_bot is not None:
                if self.coexisting(dict(existing_bot)) is not True:
                    raise ProviderDenied('Existing bot channel is not eligible to coexist.')
            if kind == 'bot':
                turn = self._free_turn(binding)
                if turn is None:
                    if row is not None and row['slot'] is not None:
                        raise ProviderDenied('Workspace busy; retirement required.')
                    return None
            generation = self.current_generation(owner)
            if row is not None and generation < row['generation']:
                raise ProviderDenied('Host generation regressed.')
            if any(item['generation'] != generation for item in parallel):
                # A parallel slot of another generation waits for its retirement.
                raise ProviderDenied('Workspace busy; retirement required.')
            held = None
            if kind == 'bot':
                context = self._queued_bot_context(owner, turn)
                slot = self._attempt_slot(turn['id'])
                # ADR 0316: a later attempt's slot is its own run; the channel row names the turn it serves.
                held = None if slot == turn['id'] else turn['id']
                if row is not None and row['slot'] is not None:
                    candidate = {
                        'owner': dict(owner), 'generation': generation,
                        'slot': slot, 'kind': 'bot', 'context': context,
                        'channel_class': 'coexisting',
                    }
                    # A job's turn never runs beside a desktop; it waits for the bot channel (ADR 0316).
                    if (row['kind'] != 'desktop' or turn['job'] is not None
                            or self.coexisting(candidate) is not True):
                        raise ProviderDenied('Workspace busy; retirement required.')
                    if (not callable(self.coexisting_use)
                            or self.coexisting_use(dict(candidate)) is not True):
                        raise ProviderDenied('The coexisting use was not retained.')
                    self._execute(
                        AdmissionOperation.ACQUIRE_INSERT_2,
                        (owner['workspace'], binding, generation, slot,
                         json.dumps(context, sort_keys=True, separators=(',', ':')), held))
                    self._execute(
                        AdmissionOperation.ACQUIRE_UPDATE,
                        (turn['id'],))
                    if self.current_generation(owner) != generation:
                        raise ProviderDenied('Host generation changed during admission.')
                    self.check(owner, 'acquire-bot')
                    return candidate
                self._execute(AdmissionOperation.ACQUIRE_UPDATE, (turn['id'],))
                self._job_admitted(binding, turn)
            else:
                if row is not None and row['slot'] is not None:
                    raise ProviderDenied('Workspace busy; retirement required.')
                context, slot = None, str(uuid4())
            # Both modes claim the same durable row before any guest effect.
            self._execute(AdmissionOperation.ACQUIRE_INSERT, (owner['workspace'], binding, generation, slot, kind, held))
            if self.current_generation(owner) != generation:
                raise ProviderDenied('Host generation changed during admission.')
            self.check(owner, 'acquire-' + kind)
            return {'owner': dict(owner), 'generation': generation, 'slot': slot, 'kind': kind, 'context': context}

    def _queued_bot_context(self, owner, turn):
        """The closed bot context of a queued turn, checked as dispatch authority."""
        retained = json.loads(turn['context'])
        extras = set(retained) - BOT_CONTEXT_FIELDS if isinstance(retained, dict) else None
        if (extras is None or not BOT_CONTEXT_FIELDS <= set(retained)
                or extras not in ({'manual_handoff'}, *QUEUED_FLAG_SETS)
                or retained.get('read_only', True) is not True
                or retained.get('background', True) is not True):
            raise ProviderDenied('Invalid queued context.')
        if 'job' in retained:
            identifier(retained['job'])
        if 'manual_handoff' in retained:
            desktop = retained['manual_handoff']
            if desktop is not None:
                if (not isinstance(desktop, dict)
                        or set(desktop) != {'generation', 'slot'}
                        or type(desktop['generation']) is not int
                        or desktop['generation'] < 1):
                    raise ProviderDenied('Invalid queued desktop handoff.')
                identifier(desktop['slot'])
        # The handoff receipt stays on the durable turn only.
        # Every bot authority consumer expects the original closed context.
        context = {field: retained[field] for field in BOT_CONTEXT_FIELDS}
        self.check(owner, 'dispatch', context)
        return context

    def _attempt_slot(self, turn):
        """ADR 0316: the slot, and run, of the turn's current attempt."""
        row = self._execute(AdmissionOperation.TURN_RESUME_SELECT, (turn,)).fetchone()
        record = resume_record(None if row is None else row['resume'])
        return attempt_run(turn, 1 if record is None else record['attempt'])

    def _slot_turn(self, owner, slot):
        """ADR 0316: the turn that the bot slot ``slot`` of this workspace serves; a first attempt's slot is its turn.
        The caller holds the transaction."""
        row = self.workspace(owner)
        if row is not None and row['slot'] == slot:
            return row['turn'] or slot
        extra = self._execute(AdmissionOperation.CHANNEL_SELECT, (owner['workspace'],)).fetchone()
        if extra is not None and extra['slot'] == slot:
            return extra['turn'] or slot
        for item in self._execute(AdmissionOperation.PARALLEL_SELECT, (owner['workspace'],)).fetchall():
            if item['slot'] == slot:
                return item['turn'] or slot
        return slot

    def slot_turn(self, owner, slot):
        """``_slot_turn`` in its own read: the turn of a bot slot, for a trusted host caller."""
        identifier(slot)
        with self.records.transaction(readonly=True):
            return self._slot_turn(owner, slot)

    def turn_slot(self, owner, turn):
        """ADR 0316: the bot slot that holds ``turn`` now, or the turn itself when no later attempt holds one."""
        identifier(turn)
        with self.records.transaction(readonly=True):
            row = self.workspace(owner)
            if row is not None and row['kind'] == 'bot' and row['turn'] == turn:
                return row['slot']
            extra = self._execute(AdmissionOperation.CHANNEL_SELECT, (owner['workspace'],)).fetchone()
            if extra is not None and extra['turn'] == turn:
                return extra['slot']
            for item in self._execute(AdmissionOperation.PARALLEL_SELECT, (owner['workspace'],)).fetchall():
                if item['turn'] == turn:
                    return item['slot']
        return turn

    def run_turn(self, run):
        """ADR 0316: the turn of a later attempt's run in any workspace, or the run itself. Not authorization:
        the caller reads the turn's owner record and checks it."""
        identifier(run)
        with self.records.transaction(readonly=True):
            rows = self._execute(AdmissionOperation.SLOT_TURN_SELECT, (run,)).fetchall()
        if len(rows) > 1:
            raise ProviderDenied('Run not found.')
        return rows[0]['turn'] if rows else run

    def _acquire_parallel(self, owner, binding, row, parallel):
        """ADR 0300 step 4: admit the oldest queued turn of a conversation with no admitted turn beside the
        bot slot of this workspace, at its generation, when the host says the turn may run beside it.
        The caller holds the workspace lock and the transaction."""
        turn = self._free_turn(binding)
        if turn is None:
            raise ProviderDenied('Workspace bot channel is busy.')
        generation = self.current_generation(owner)
        if generation != row['generation'] or any(item['generation'] != generation for item in parallel):
            raise ProviderDenied('Workspace bot channel is busy.')
        context = self._queued_bot_context(owner, turn)
        slot = self._attempt_slot(turn['id'])
        candidate = {'owner': dict(owner), 'generation': generation, 'slot': slot, 'kind': 'bot',
                     'context': context, 'channel_class': 'parallel'}
        if self.parallel(deepcopy(candidate)) is not True:
            raise ProviderDenied('Workspace bot channel is busy.')
        self._execute(AdmissionOperation.PARALLEL_INSERT,
                      (owner['workspace'], binding, generation, slot,
                       json.dumps(context, sort_keys=True, separators=(',', ':')),
                       None if slot == turn['id'] else turn['id']))
        self._execute(AdmissionOperation.ACQUIRE_UPDATE, (turn['id'],))
        self._job_admitted(binding, turn)
        if self.current_generation(owner) != generation:
            raise ProviderDenied('Host generation changed during admission.')
        self.check(owner, 'acquire-bot')
        return candidate

    def _free_turn(self, binding):
        """The next queued turn to admit. ADR 0316 section 3: a job's turn is never admitted past the job's run
        time, also after a host outage; it stays queued for the settlement, which expires the job and reports it."""
        return self._execute(AdmissionOperation.ACQUIRE_FREE_SELECT, (binding, float(self.wall()))).fetchone()

    def _job_admitted(self, binding, turn):
        """ADR 0316 section 3: an admitted job turn moves its job to running and counts one attempt, in the
        admission's own transaction. A later attempt of a crashed turn finds its job still running until the host
        settles it. An ended or foreign job refuses the admission."""
        if turn['job'] is None:
            return
        row = self._execute(AdmissionOperation.JOB_SELECT, (turn['job'],)).fetchone()
        if row is None or row['owner'] != binding or row['state'] not in ('queued', 'running', 'resume_pending'):
            raise ProviderDenied('Job state changed.')
        if row['state'] != 'running' and self._execute(AdmissionOperation.JOB_STATE_UPDATE, (
                'running', float(self.wall()), None, None, turn['job'], binding, row['state'])).rowcount != 1:
            raise ProviderDenied('Job state changed.')
        if self._execute(AdmissionOperation.JOB_ATTEMPT_UPDATE, (turn['job'], binding)).fetchone() is None:
            raise ProviderDenied('Job not found.')

    def stop_job(self, owner, job, outcome):
        """ADR 0316 section 3: cancel each queued or admitted turn of this owner's job and end the job as stopped
        with the closed ``outcome``, in one transaction. Trusted host recovery, as ``reject_queued`` is; the host
        stops an admitted turn's run, as for a cancel.
        Return the job's ``(state, outcome)``; a job that ended before keeps its end, and an unknown job gives None."""
        from .denials import CATALOG
        binding = owner_checked(owner)
        identifier(job)
        if outcome not in CATALOG:
            raise ProviderDenied('Invalid job stop.')
        with self.workspace_lock(owner), self.transaction(owner):
            # A turn that retired before the stop ended its job first: settle before the read.
            self._settle_jobs(binding, float(self.wall()))
            row = self._execute(AdmissionOperation.JOB_SELECT, (job,)).fetchone()
            if row is None or row['owner'] != binding:
                return None
            if row['state'] in JOB_ENDED:
                return row['state'], row['outcome']
            for turn in self._execute(AdmissionOperation.JOB_LIVE_TURNS_SELECT, (job, binding)).fetchall():
                self._cancel_in_transaction(owner, turn['id'], False, False)
            self._execute(AdmissionOperation.JOB_STATE_UPDATE, (
                'stopped', None, float(self.wall()), outcome, job, binding, row['state']))
        return 'stopped', outcome

    def settle_jobs(self, owner):
        """ADR 0316 section 3: move each unended job of this owner to what its latest turn shows, and return the
        changes as ``[(job, state, outcome)]`` for the content service's copy.

        A retired turn with no diagnostic finished its job; a member's or an administrator's stop stopped it; any
        other diagnostic failed it with that code. A crashed attempt waits as resume_pending. A job whose turn waits
        in the queue past the job's run time expires, and that turn is canceled. A job with no turn is left to its
        wake."""
        binding = owner_checked(owner)
        with self.workspace_lock(owner), self.transaction(owner):
            return self._settle_jobs(binding, float(self.wall()))

    def _settle_jobs(self, binding, now):
        """The settlement of ``settle_jobs`` in the caller's transaction."""
        from .denials import CATALOG
        changes, seen = [], set()
        for row in self._execute(AdmissionOperation.JOB_TURNS_SELECT, (binding,)).fetchall():
            if row['id'] in seen or row['turn'] is None:
                continue
            seen.add(row['id'])
            state, outcome = row['state'], None
            code = json.loads(row['diagnostic']).get('code') if row['diagnostic'] else None
            if row['turn_state'] in ('retired', 'canceled'):
                state = ('finished' if code is None and row['turn_state'] == 'retired'
                         else 'stopped' if code in STOP_CODES or code is None else 'failed')
                outcome = code if state == 'failed' else None
            elif row['turn_state'] == 'queued' and now >= job_deadline(
                    row, (record := resume_record(row['resume']) or {}).get('paused', 0)):
                # Past its run time, a job's queued turn never starts: a first or a later attempt.
                self._execute(AdmissionOperation.REJECT_QUEUED_UPDATE, (row['turn'],))
                # A turn that waited for its model provider keeps the provider's code.
                state, outcome = 'expired', (record['reason'] if record.get('reason') in PROVIDER_WAIT_CODES
                                             else 'job-time-limit')
            elif row['turn_state'] == 'queued' and row['state'] == 'running':
                state = 'resume_pending'
            if state == row['state']:
                continue
            if state not in JOB_TRANSITIONS[row['state']] or outcome is not None and outcome not in CATALOG:
                state, outcome = 'failed', 'turn-failed'
            self._execute(AdmissionOperation.JOB_STATE_UPDATE, (
                state, now if state == 'running' else None, now if state in JOB_ENDED else None, outcome,
                row['id'], binding, row['state']))
            changes.append((row['id'], state, outcome))
        return changes

    def reserve_repair(self, owner, command, expected_generation, context=None):
        """Reserve the workspace slot for a generation-bound repair command."""
        identifier(command)
        if type(expected_generation) is not int or expected_generation < 0:
            raise ProviderDenied('Invalid repair generation.')
        self.check(owner, 'repair', context)
        binding = owner_checked(owner)
        encoded_context = json.dumps(context, sort_keys=True, separators=(',', ':'))
        with self.workspace_lock(owner), self.transaction(owner):
            self._admission_open()
            row = self.workspace(owner)
            if self.channels(owner) and (row is None or row['kind'] != 'repair'):
                raise ProviderDenied('Workspace busy; retirement required.')
            if row is not None:
                if row['owner'] != binding:
                    raise ProviderDenied('Workspace not found.')
                if row['slot'] is not None:
                    if (row['slot'] != command or row['kind'] != 'repair'
                            or row['generation'] != expected_generation):
                        raise ProviderDenied('Workspace busy; retirement required.')
                    self.check(owner, 'repair', context)
                    claim = self._execute(
                        AdmissionOperation.RESERVE_REPAIR_SELECT,
                        (owner['workspace'], command)).fetchone()
                    if (claim is None or claim['owner'] != binding
                            or claim['generation'] != expected_generation
                            or claim['context'] != encoded_context):
                        raise ProviderDenied('Conflicting repair reservation.')
                    return {'owner': dict(owner), 'generation': expected_generation,
                            'slot': command, 'kind': 'repair', 'context': context}
            generation = self.generation(owner)
            if generation != expected_generation:
                raise ProviderDenied('Repair generation is stale.')
            self._execute(AdmissionOperation.ACQUIRE_INSERT,
                (owner['workspace'], binding, generation, command, 'repair', None))
            if self.generation(owner) != generation:
                raise ProviderDenied('Host generation changed during repair admission.')
            self.check(owner, 'repair', context)
            self._execute(AdmissionOperation.RESERVE_REPAIR_INSERT,
                            (owner['workspace'], command, binding, generation, encoded_context))
            return {'owner': dict(owner), 'generation': generation,
                    'slot': command, 'kind': 'repair', 'context': context}

    def advance_repair_after_fence(self, owner, command, source_generation, stopped_generation):
        """Keep an exclusive maintenance claim across fencing an idle guest."""
        identifier(command)
        if (type(source_generation) is not int or type(stopped_generation) is not int
                or stopped_generation != source_generation + 1):
            raise ProviderDenied('Invalid fenced repair generation.')
        binding = owner_checked(owner)
        with self.workspace_lock(owner), self.transaction():
            row = self.workspace(owner)
            claim = self._execute(
                AdmissionOperation.RESERVE_REPAIR_SELECT,
                (owner['workspace'], command)).fetchone()
            if (row is None or row['owner'] != binding or row['slot'] != command
                    or row['kind'] != 'repair' or claim is None or claim['owner'] != binding):
                raise ProviderDenied('Repair admission not found.')
            if row['generation'] == stopped_generation and claim['generation'] == stopped_generation:
                return True
            if (row['generation'] != source_generation or claim['generation'] != source_generation
                    or self.channels(owner) or self.current_generation(owner) != stopped_generation
                    or self.fenced({'owner': dict(owner), 'generation': source_generation,
                                    'slot': command, 'kind': 'repair'}) is not True):
                raise ProviderDenied('Idle generation fencing is unconfirmed.')
            self._execute(AdmissionOperation.ADVANCE_REPAIR_AFTER_FENCE_UPDATE,
                            (stopped_generation, owner['workspace'], command))
            self._execute(AdmissionOperation.ADVANCE_REPAIR_AFTER_FENCE_UPDATE_2,
                            (stopped_generation, owner['workspace'], command))
            return True

    def reject_queued(self, owner, turn, context):
        """Trusted host recovery only; never authorize or interrupt a dispatch."""
        identifier(turn)
        binding = owner_checked(owner)
        encoded = json.dumps(context, sort_keys=True, separators=(',', ':'))
        with self.workspace_lock(owner), self.transaction(owner):
            row = self._execute(AdmissionOperation.REJECT_QUEUED_SELECT,
                                  (turn, binding)).fetchone()
            if row is None or row['context'] != encoded:
                raise ProviderDenied('Queued turn not found.')
            if row['state'] != 'queued':
                return False
            self._execute(AdmissionOperation.REJECT_QUEUED_UPDATE, (turn,))
            return True

    def cancel(self, owner, turn, *, participant=False, administrator=False, attempting=None, committed=None):
        """``participant`` is the member's own Cancel; ``administrator`` an authorized
        administrator's Stop run of ADR 0195, whose eligibility the caller supplies.
        ``attempting`` runs after authorization and before the cancellation lock or transaction.
        Its absence is not evidence from an arbitrary or legacy implementation.
        ``committed``, when given, is called with ``(state, changed, names)`` right after
        the transaction commits and before the queue lock is released; ``changed`` says
        whether this call moved a queued or admitted turn to its canceled state, and
        ``names`` whether this administrator cancellation named a queued turn's end in
        the same transaction (false when the host recorded a reason first, and always
        false for an admitted turn, whose end is named only once its run stopped)."""
        identifier(turn)
        if type(participant) is not bool or type(administrator) is not bool or (participant and administrator):
            raise ProviderDenied('Invalid cancellation attribution.')
        if ((attempting is not None and not callable(attempting))
                or (committed is not None and not callable(committed))):
            raise ProviderDenied('Invalid cancellation report.')
        self.check(owner, 'cancel')
        if attempting is not None:
            attempting()
        with self.workspace_lock(owner):
            with self.transaction(owner):
                state, changed, names = self._cancel_in_transaction(owner, turn, participant, administrator)
            if committed is not None:
                committed(state, changed, names)
        return state  # Active cancellation never clears the workspace slot.

    def _cancel_in_transaction(self, owner, turn, participant, administrator):
        row = self._execute(AdmissionOperation.REJECT_QUEUED_SELECT, (turn, owner_checked(owner))).fetchone()
        if row is None:
            raise ProviderDenied('Turn not found.')
        state = {'queued': 'canceled', 'admitted': 'canceling'}.get(row['state'], row['state'])
        self._execute(AdmissionOperation.CANCEL_IN_TRANSACTION_UPDATE, (state, turn))
        names = False
        if administrator and row['state'] in ('queued', 'admitted'):
            # ADR 0195: named as the turn's end once the run is known to have
            # stopped, as the member's own Cancel is; a prior reason stays.
            binding = owner_checked(owner)
            prior = self._execute(AdmissionOperation.CANCEL_IN_TRANSACTION_SELECT,
                                    (turn, binding)).fetchone() is not None
            self._execute(AdmissionOperation.CANCEL_IN_TRANSACTION_INSERT,
                            (turn, binding, int(prior)))
            if row['state'] == 'queued':
                # A queued turn never ran, so this settlement names its end now. An
                # admitted turn's end is known only once its run stopped.
                names = self._settle_member_cancellation(
                    binding, turn, replace=False) == STOPPED_BY_ADMINISTRATOR
        if participant and row['state'] == 'queued':
            # A queued turn never ran, so its cancellation is complete now.
            self._name_member_cancellation(owner_checked(owner), turn, replace=False)
        elif participant and row['state'] == 'admitted':
            # An admitted run may still be running, so the
            # member's cancellation is named only once the run is known to
            # have stopped (``confirm_cancellation`` or retirement). A
            # reason the host already recorded stays the turn's reason.
            binding = owner_checked(owner)
            prior = self._execute(AdmissionOperation.CANCEL_IN_TRANSACTION_SELECT,
                                    (turn, binding)).fetchone() is not None
            self._execute(AdmissionOperation.CANCEL_IN_TRANSACTION_INSERT_2,
                            (turn, binding, int(prior)))
        return state, row['state'] in ('queued', 'admitted'), names

    def _name_member_cancellation(self, binding, turn, *, replace, code='canceled-by-member'):
        from .denials import diagnostic
        return self._execute((AdmissionOperation.DIAGNOSTIC_REPLACE_INSERT if replace else AdmissionOperation.DIAGNOSTIC_IGNORE_INSERT),
                               (turn, binding, json.dumps(diagnostic(code)))).rowcount == 1

    def _settle_member_cancellation(self, binding, turn, *, replace):
        """Settle the turn's pending member or administrator cancellation once its run
        stopped, and name the turn's end with it unless the host recorded a reason
        first. Returns the code that named the turn, or None when none did."""
        settled, named = False, None
        for table, code in (('member_cancellations', 'canceled-by-member'),
                            ('administrator_cancellations', STOPPED_BY_ADMINISTRATOR)):
            pending = self._execute(self._cancellation_operation(table, 'read'),
                                      (turn, binding)).fetchone()
            if pending is None:
                continue
            self._execute(self._cancellation_operation(table, 'remove'), (turn,))
            # The member's own Cancel, settled first, keeps its name.
            if (not pending['prior'] and not settled
                    and self._name_member_cancellation(binding, turn, replace=replace, code=code)):
                named = code
            settled = True
        return named

    def confirm_cancellation(self, owner, turn):
        """The host stopped the run of a canceled turn. A report the host made of that
        stop after the cancellation is replaced by the pending member or administrator
        cancellation; a reason recorded before it is kept. Returns the code of the turn's
        stored end after this settlement, read and checked in the same transaction (for
        example ``STOPPED_BY_ADMINISTRATOR``), or None when no end is stored. A read that
        fails rolls the settlement back."""
        identifier(turn)
        binding = owner_checked(owner)
        with self.transaction(owner):
            self._settle_member_cancellation(binding, turn, replace=True)
            end = self._stored_end(binding, turn)
            return end['code'] if end else None

    def _dispatch_activation_check(self, claim):
        if (type(claim) is not dict
                or not {'owner', 'generation', 'slot', 'kind', 'context'} <= set(claim)
                or set(claim) - {'owner', 'generation', 'slot', 'kind', 'context', 'channel_class'}
                or claim['kind'] != 'bot'
                or type(claim['generation']) is not int or claim['generation'] < 1
                or type(claim['context']) is not dict
                or set(claim['context']) != BOT_CONTEXT_FIELDS):
            raise ProviderDenied('Exact bot activation claim required.')
        identifier(claim['slot'])
        owner = owner_checked(claim['owner'])
        channel = self.bot_channel(claim['owner'], claim['slot'])
        turn = self._execute(AdmissionOperation.DISPATCH_ACTIVATION_CHECK_SELECT,
                               (self._slot_turn(claim['owner'], claim['slot']),)).fetchone()
        if (channel is None or channel['slot'] != claim['slot']
                or channel['generation'] != claim['generation']
                or channel['channel_class'] != claim.get('channel_class', 'exclusive')
                or turn is None or turn['state'] != 'admitted' or turn['owner'] != owner
                or {key: value for key, value in json.loads(turn['context']).items() if key in BOT_CONTEXT_FIELDS}
                != claim['context']
                or self.current_generation(claim['owner']) != claim['generation']):
            raise ProviderDenied('Bot activation no longer admitted.')
        self.check(claim['owner'], 'dispatch', claim['context'])

    @contextmanager
    def dispatch_activation(self, claim):
        """Exclude fleet drain through delivery without blocking cancellation.

        SQLite transactions cover only validation, never the launch callback.
        """
        claim = deepcopy(claim)
        with self.fleet_lock():
            with self.transaction():
                self._dispatch_activation_check(claim)
            yield
            with self.transaction():
                self._dispatch_activation_check(claim)

    def _claim_channel(self, claim):
        if claim['kind'] == 'bot' and isinstance(claim.get('slot'), str):
            return self.bot_channel(claim['owner'], claim['slot'])
        return self.channel(claim['owner'], claim['kind'])

    def prepare(self, claim, prepare, *, previous_fenced=None):
        """Prepare a claimed slot before any dispatch channel is granted.

        The host may boot a stopped workspace into its next generation.
        A changed generation requires proof that the previous one is fenced.
        The workspace lock excludes cancellation until preparation is recorded.
        No SQLite write transaction remains open during the host callback.
        """
        with self.workspace_lock(claim['owner']):
            with self.transaction():
                self.workspace(claim['owner'])
                turn = self._execute(AdmissionOperation.PREPARE_SELECT,
                                     (self._slot_turn(claim['owner'], claim['slot']),)).fetchone()
                channel = self._claim_channel(claim)
                if (channel is None or channel['slot'] != claim['slot']
                        or channel['generation'] != claim['generation']
                        or claim['kind'] not in ('bot', 'desktop')
                        or (claim['kind'] == 'bot' and (turn is None or turn['state'] != 'admitted'))):
                    raise ProviderDenied('Workspace preparation no longer admitted.')
                action = 'dispatch' if claim['kind'] == 'bot' else 'acquire-desktop'
                self.check(claim['owner'], action, claim['context'])
            generation = prepare(dict(claim))
            with self.transaction():
                self.workspace(claim['owner'])
                turn = self._execute(AdmissionOperation.PREPARE_SELECT,
                                     (self._slot_turn(claim['owner'], claim['slot']),)).fetchone()
                channel = self._claim_channel(claim)
                if (channel is None or channel['slot'] != claim['slot']
                        or channel['generation'] != claim['generation']
                        or (claim['kind'] == 'bot' and (turn is None or turn['state'] != 'admitted'))):
                    raise ProviderDenied('Workspace preparation no longer admitted.')
                if (type(generation) is not int or generation < claim['generation']
                        or generation != self.current_generation(claim['owner'])):
                    raise ProviderDenied('Prepared host generation conflicts.')
                proof = self.fenced if previous_fenced is None else previous_fenced
                if (generation != claim['generation']
                        and proof({key: claim[key] for key in ('owner', 'generation', 'slot', 'kind')}) is not True):
                    raise ProviderDenied('Previous host generation is not fenced.')
                if channel.get('channel_class') in ('coexisting', 'parallel'):
                    if generation != claim['generation']:
                        raise ProviderDenied('Coexisting channel cannot replace its workspace generation.')
                else:
                    self._execute(AdmissionOperation.ADVANCE_REPAIR_AFTER_FENCE_UPDATE,
                        (generation, claim['owner']['workspace'], claim['slot']))
                self.check(claim['owner'], action, claim['context'])
                return {**claim, 'generation': generation}

    def retire(self, owner, slot, *, requeue=False, resume=None):
        """Trusted controller cleanup; works after user authority is revoked.

        ADR 0316: ``resume`` is ``(reason, now)`` for a turn whose dispatch began and a restart interrupted. Such a
        turn goes back to the queue for its next attempt while it has fewer than RESUME_ATTEMPTS attempts and its
        first interruption is less than RESUME_SECONDS old; otherwise it retires as before. Returns True when the
        turn went back to the queue for its next attempt. ``(reason, now, until)``: the turn waits for its model
        provider or its member's answer, and its next attempt starts at ``until`` or later (``provider_wait``).

        The proof callback must verify actual host/channel fencing, not a caller
        boolean, clock expiry, canceled status, or a later journal number alone.
        ``requeue`` returns a bot turn to the queue instead of retiring it: for
        the controller's reconcile of a turn whose dispatch never began (a
        reminder wake admitted as the old world drained was retired with no run
        and no diagnostic, 2026-09-21). A turn whose dispatch began is never
        replayed.
        """
        identifier(slot)
        with self.workspace_lock(owner), self.transaction(owner):
            row = self.workspace(owner)
            parallel = next((item for item in self._execute(
                AdmissionOperation.PARALLEL_SELECT, (owner['workspace'],)).fetchall() if item['slot'] == slot), None)
            if parallel is not None:
                if parallel['owner'] != owner_checked(owner):
                    raise ProviderDenied('Workspace not found.')
                # ADR 0300 step 4: the proof of a bot slot; the host released the turn and kept its
                # generation, or the generation is fenced.
                proof = {'owner': dict(owner), 'generation': parallel['generation'], 'slot': slot, 'kind': 'bot'}
                if self.fenced(proof) is not True:
                    raise RetirementPending('Workspace retirement unconfirmed.')
                turn = parallel['turn'] or slot
                self._execute(AdmissionOperation.PARALLEL_DELETE, (owner['workspace'], slot))
                return self._end_bot_turn(turn, requeue=requeue, resume=resume)
            extra = self._execute(
                AdmissionOperation.RETIRE_SELECT,
                (owner['workspace'], slot)).fetchone()
            if extra is not None:
                if extra['owner'] != owner_checked(owner):
                    raise ProviderDenied('Admission not found.')
                proof = {
                    'owner': dict(owner), 'generation': extra['generation'],
                    'slot': slot, 'kind': 'bot', 'channel_class': 'coexisting',
                }
                expected = {**proof, 'scope': 'channel', 'fenced': True}
                if self.fenced(proof) != expected:
                    raise RetirementPending('Workspace retirement unconfirmed.')
                self._execute(
                    AdmissionOperation.RETIRE_DELETE,
                    (owner['workspace'], slot))
                # A turn beside a desktop is not resumed (ADR 0316 phase 1).
                self._retire_turn(extra['turn'] or slot)
                return False
            if row is None or row['slot'] != slot:
                raise ProviderDenied('Admission not found.')
            if row['kind'] == 'repair':
                raise ProviderDenied('Repair admission requires release_repair.')
            proof = {'owner': dict(owner), 'generation': row['generation'], 'slot': slot, 'kind': row['kind']}
            other = self.channel(owner, 'bot' if row['kind'] == 'desktop' else 'desktop')
            result = self.fenced(proof)
            expected = {**proof, 'scope': 'channel', 'fenced': True}
            if other is not None:
                confirmed = result == expected
            elif row['kind'] == 'desktop':
                # A closed viewer leaves its eligible guest running (ADR 0041), so the
                # guardian's exact channel receipt retires the desktop slot as it does
                # beside a bot (ADR 0047); a stopped generation still proves it too.
                # Without this the slot stayed reserved behind a closed desktop and
                # every later bot turn waited on it (2026-09-23).
                confirmed = result is True or result == expected
            else:
                confirmed = result is True
            host_generation = None
            if not confirmed and other is None and row['kind'] == 'bot':
                host_generation = self._unbooted_generation(proof, result)
                confirmed = host_generation is not None
            if not confirmed:
                raise RetirementPending('Workspace retirement unconfirmed.')
            if host_generation is None:
                self._execute(AdmissionOperation.RETIRE_UPDATE,
                                (owner['workspace'], slot))
            resumed = False
            if row['kind'] == 'bot':
                resumed = self._end_bot_turn(row['turn'] or slot, requeue=requeue, resume=resume)
            if host_generation is not None:
                # ADR 0243: the row returns to the host's generation, because the
                # next acquire compares the two. The database accepts this decrease
                # only after the turn row changed in this transaction.
                self._execute(AdmissionOperation.COMPLETE_STOPPED_MAINTENANCE_UPDATE,
                                (host_generation, owner['workspace'], slot))
            return resumed

    def _end_bot_turn(self, turn, *, requeue, resume):
        """Return an admitted bot turn to the queue or retire it; ADR 0316: or resume it. The caller holds the
        transaction and has proved its slot fenced. A job attempt that paused at its run deadline and cannot go on
        ends with the job's time limit, or as interrupted when its attempts ran out. A turn that can wait for its
        model provider no longer ends with the provider's code."""
        if resume is not None:
            refusal = self._resume_turn(turn, *resume)
            if refusal is None:
                return True
            row = self._execute(AdmissionOperation.TURN_RESUME_SELECT, (turn,)).fetchone()
            if resume[0] not in CRASH_REASONS and row['state'] == 'admitted' and row['diagnostic'] is None:
                from .denials import diagnostic
                self._execute(AdmissionOperation.DIAGNOSTIC_REPLACE_INSERT,
                              (turn, row['owner'], json.dumps(diagnostic(refusal))))
        self._execute(AdmissionOperation.RETIRE_UPDATE_2, ('queued' if requeue else 'retired', turn))
        self._retire_turn(turn, only_unfinished=True)
        return False

    def provider_wait(self, owner, turn, reason, until=None):
        """ADR 0316 amendment of 2026-12-28: when the next attempt of an admitted turn may start, whose model provider
        refused for the closed ``reason``, or None when the turn cannot wait.

        ``until`` is the provider's own reset time. Without one, the wait doubles with each wait of the turn. Each wait
        has jitter, so that the turns that one limit stopped do not all return at once. ``retire`` checks it again.
        A turn that asked its member a question (``member-answer``) waits exactly until ``until``, the end of its
        question; ``member_answered`` ends the wait before."""
        if reason not in WAIT_CODES or (until is None and reason not in PROVIDER_WAIT_CODES) or until is not None and (
                type(until) not in (int, float) or not 0 < until < 2**40):
            raise ProviderDenied('Invalid provider wait.')
        binding, now = owner_checked(owner), float(self.wall())
        identifier(turn)
        with self.records.transaction(readonly=True):
            row = self._execute(AdmissionOperation.TURN_RESUME_SELECT, (turn,)).fetchone()
            if row is None or row['owner'] != binding:
                return None
            if reason not in PROVIDER_WAIT_CODES:
                record = self._next_attempt(row, reason, now, until)
                return record['until'] if type(record) is dict else None  # The turn's own limit can be earlier.
            wait = 0
            if until is None or until < now + PROVIDER_WAIT_FIRST_SECONDS:
                # The retries of the model round itself already covered a reset within seconds.
                waits = (resume_record(row['resume']) or {}).get('waits', 0)
                wait = min(PROVIDER_WAIT_MOST_SECONDS, PROVIDER_WAIT_FIRST_SECONDS * 2**waits) * random.uniform(.5, 1)
            until = max(until or 0, now + wait) + random.uniform(1, 15)
            return until if type(self._next_attempt(row, reason, now, until)) is dict else None

    def _next_attempt(self, row, reason, now, until=None):
        """ADR 0316: the resume record of the turn's next attempt, or the code of the turn's end. A job's turn goes on
        until the job's run time and JOB_ATTEMPTS; a crash resume of any turn also stays within RESUME_ATTEMPTS. A
        turn's other crash resumes also stay within RESUME_SECONDS of its first interruption. Only a job's turn or
        another background turn waits for its model provider or for its member's answer. What it waits for answers,
        at most QUESTION_WAIT_SECONDS in all, does not count in these times."""
        waiting, asking = reason in PROVIDER_WAIT_CODES, reason == 'member-answer'
        # A turn with a stored end (a diagnostic) ended before the restart; it is not resumed.
        if row['state'] != 'admitted' or row['diagnostic'] is not None:
            return 'turn-interrupted'
        previous = resume_record(row['resume'])
        attempt = 1 if previous is None else previous['attempt']
        # A wait for the computer before the turn's first run is no interruption, so the time limits start after it.
        waited = previous is not None and previous['reason'] == STARTUP_CAPACITY and not (
            previous['crashes'] or previous.get('waits') or previous.get('paused'))
        since = now if previous is None or waited else previous['since']
        waits = (0 if previous is None else previous.get('waits', 0)) + waiting
        crashes = (0 if previous is None else previous.get('crashes', attempt - 1)) + (reason in CRASH_REASONS)
        paused = 0 if previous is None else previous.get('paused', 0)
        job = None if row['job'] is None else self._execute(AdmissionOperation.JOB_SELECT, (row['job'],)).fetchone()
        waits_now = (self._execute(AdmissionOperation.WAITS_SELECT, (row['owner'],)).fetchone()
                     if asking or waiting and job is None else None)
        if asking:
            if (job is None and not row['background'] or waits_now['routines'] + waits_now['questions'] >= ROUTINE_WAITS
                    or attempt >= JOB_ATTEMPTS or paused >= QUESTION_WAIT_SECONDS
                    or job is not None and now >= job_deadline(job, paused) - JOB_ATTEMPT_MIN_SECONDS):
                return 'question-limit'
            until = min(until, now + QUESTION_WAIT_SECONDS - paused)
            paused = min(QUESTION_WAIT_SECONDS, paused + max(0, until - now))
        elif reason == STARTUP_CAPACITY:
            if job is not None and now >= job_deadline(job, paused) - JOB_ATTEMPT_MIN_SECONDS:
                return 'job-time-limit'
            if attempt >= JOB_ATTEMPTS:
                return 'computer-not-started'
        elif job is None:
            if waiting:
                if (not row['background'] or attempt >= JOB_ATTEMPTS or until >= since + paused + ROUTINE_WAIT_SECONDS
                        or waits_now['routines'] >= ROUTINE_WAITS):
                    return reason
            elif (reason not in CRASH_REASONS or attempt >= JOB_ATTEMPTS or crashes >= RESUME_ATTEMPTS
                    or not 0 <= now - since - paused < RESUME_SECONDS):
                return 'turn-interrupted'
        else:
            if (until if waiting else now) >= job_deadline(job, paused) - JOB_ATTEMPT_MIN_SECONDS:
                return reason if waiting else 'job-time-limit'
            if attempt >= JOB_ATTEMPTS or crashes >= RESUME_ATTEMPTS:
                return reason if waiting else 'turn-interrupted'
        return {'attempt': attempt + 1, 'reason': reason, 'since': since,
                **({'crashes': crashes} if job is not None or waits or paused or asking or reason == STARTUP_CAPACITY
                   or 'crashes' in (previous or {}) else {}),
                **({'waits': waits} if waits else {}), **({'until': until} if waiting or asking else {}),
                **({'paused': paused} if paused or asking else {})}

    def answer_awaited(self, owner, turn):
        """ADR 0316 amendment of 2026-12-28: whether this owner's turn waits in the queue for its member's answer."""
        asking = {}
        self.states(owner, [turn], asking=asking)
        return turn in asking

    def member_answered(self, owner, turn):
        """ADR 0316 amendment of 2026-12-28: the member answered the question that this turn waits for. Its next
        attempt may start now, and the time that it did not wait counts again. The content service holds the answer;
        this row holds none. Again, or for a turn that does not wait for an answer, it changes nothing.
        Return whether the turn waited."""
        binding = owner_checked(owner)
        identifier(turn)
        with self.workspace_lock(owner), self.transaction(owner):
            row, now = self._execute(AdmissionOperation.TURN_RESUME_SELECT, (turn,)).fetchone(), float(self.wall())
            record = None if row is None or row['owner'] != binding or row['state'] != 'queued' else resume_record(
                row['resume'])
            if record is None or record['reason'] != 'member-answer' or record['until'] <= now:
                return False
            record.update(paused=max(0, record['paused'] - (record['until'] - now)), until=now)
            self._execute(AdmissionOperation.WAIT_END_UPDATE,
                          (json.dumps(record, sort_keys=True, separators=(',', ':')), turn))
            return True

    def _resume_turn(self, turn, reason, now, until=None):
        """ADR 0316: queue the turn's next attempt, within the limits of ``_next_attempt``. Return None when it went
        back to the queue, or the code of the turn's end."""
        if (reason not in RESUME_REASONS or type(now) not in (int, float) or not 0 < now < 2**40
                or (reason in WAIT_CODES) != (until is not None)
                or until is not None and (type(until) not in (int, float) or not 0 < until < 2**40)):
            raise ProviderDenied('Invalid turn resume.')
        row = self._execute(AdmissionOperation.TURN_RESUME_SELECT, (turn,)).fetchone()
        record = 'turn-interrupted' if row is None else self._next_attempt(row, reason, now, until)
        if type(record) is not dict:
            return record
        self._execute(AdmissionOperation.RESUME_UPDATE,
                      (json.dumps(record, sort_keys=True, separators=(',', ':')), turn))
        return None

    @staticmethod
    def _unbooted_generation(proof, result):
        """Return the host generation from an exact unbooted receipt, or None.

        ADR 0243: a deferred turn claims the generation that its first guest
        call would boot. Only the host can prove that the boot did not occur.
        """
        if not isinstance(result, dict):
            return None
        generation = result.get('host_generation')
        if (type(generation) is not int or generation < 1
                or generation != proof['generation'] - 2
                or result != {**proof, 'scope': 'unbooted', 'fenced': True,
                              'host_generation': generation}):
            return None
        return generation

    def _retire_turn(self, turn, *, only_unfinished=False):
        """Retire a fenced bot turn. A member's pending cancellation
        of it is now known to have stopped the run, unless the host recorded a
        reason first."""
        row = self._execute(AdmissionOperation.RETIRE_TURN_SELECT, (turn,)).fetchone()
        if row is None or (only_unfinished and row['state'] in ('queued', 'retired')):
            return
        if row['state'] == 'canceling':
            self._settle_member_cancellation(row['owner'], turn, replace=False)
        self._execute(AdmissionOperation.RETIRE_TURN_UPDATE, (turn,))

    def retire_generation(self, owner, generation):
        """Atomically clear both locators only after exact whole-generation fencing."""
        if type(generation) is not int or generation < 1:
            raise ProviderDenied('Invalid retirement generation.')
        with self.workspace_lock(owner), self.transaction(owner):
            channels = self.channels(owner)
            if not channels or any(item['generation'] != generation for item in channels.values()):
                raise ProviderDenied('Generation channel set is unavailable.')
            proof = {
                'owner': dict(owner), 'generation': generation,
                'kind': 'generation', 'slots': sorted(
                    item['slot'] for item in channels.values()),
            }
            if self.fenced(proof) is not True:
                raise RetirementPending('Workspace generation retirement unconfirmed.')
            for item in channels.values():
                if item['kind'] == 'bot':
                    self._retire_turn(self._slot_turn(owner, item['slot']))
            self._execute(
                AdmissionOperation.RETIRE_GENERATION_DELETE, (owner['workspace'],))
            self._execute(
                AdmissionOperation.PARALLEL_GENERATION_DELETE, (owner['workspace'],))
            self._execute(
                AdmissionOperation.RETIRE_GENERATION_UPDATE,
                (owner['workspace'],))

    def release_repair(self, owner, command):
        """Release a repair slot only after independent fencing confirmation."""
        identifier(command)
        binding = owner_checked(owner)
        with self.workspace_lock(owner), self.transaction(owner):
            row = self.workspace(owner)
            if row is None or row['slot'] != command or row['kind'] != 'repair':
                tombstone = self._execute(
                    AdmissionOperation.RELEASE_REPAIR_SELECT,
                    (owner['workspace'], command)).fetchone()
                if tombstone is not None and tombstone['owner'] == binding:
                    return json.loads(tombstone['result'])
                raise ProviderDenied('Repair admission not found.')
            proof = {'owner': dict(owner), 'generation': row['generation'],
                     'slot': command, 'kind': 'repair'}
            if self.fenced(proof) is not True:
                raise RetirementPending('Repair retirement unconfirmed.')
            result = {'released': True, 'generation': row['generation'], 'slot': command,
                      'kind': 'repair'}
            self._execute(AdmissionOperation.RELEASE_REPAIR_INSERT,
                            (owner['workspace'], command, binding,
                             json.dumps(result, sort_keys=True, separators=(',', ':'))))
            self._execute(AdmissionOperation.RELEASE_REPAIR_DELETE,
                            (owner['workspace'], command))
            self._execute(AdmissionOperation.RETIRE_UPDATE,
                            (owner['workspace'], command))
            return result

    def complete_reset(self, claim, stopped: MaintenanceStopped):
        return self._complete_stopped_maintenance(claim, stopped, 'reset', 'completed')

    def fail_restart(self, claim, stopped: MaintenanceStopped):
        return self._complete_stopped_maintenance(claim, stopped, 'restart', 'failed')

    def _complete_stopped_maintenance(self, claim, stopped, mode, status):
        """Retain a terminal receipt after exact, independently fenced cleanup."""
        self.require_repair(claim)
        owner, command = claim['owner'], claim['slot']
        binding = owner_checked(owner)
        with self.workspace_lock(owner), self.transaction(owner):
            row = self.workspace(owner)
            retained = self._execute(
                AdmissionOperation.COMPLETE_STOPPED_MAINTENANCE_SELECT,
                (owner['workspace'], command)).fetchone()
            if (row is None or row['owner'] != binding or row['slot'] != command
                    or row['kind'] != 'repair' or row['generation'] != claim['generation']
                    or retained is None or json.loads(retained['context']) != claim['context']
                    or claim['context'].get('mode') != mode or self.channels(owner)):
                raise ProviderDenied('Maintenance completion unavailable.')
            generation = stopped(claim)
            current = self.current_generation(owner)
            if (type(generation) is not int or not 0 <= generation < current
                    or current <= claim['generation']):
                raise ProviderDenied('Stopped maintenance completion unconfirmed.')
            result = {'released': True, 'generation': generation, 'slot': command,
                      'kind': 'repair', 'context': claim['context'], 'status': status}
            self._execute(AdmissionOperation.RELEASE_REPAIR_INSERT,
                (owner['workspace'], command, binding,
                 json.dumps(result, sort_keys=True, separators=(',', ':'))))
            self._execute(AdmissionOperation.RELEASE_REPAIR_DELETE,
                            (owner['workspace'], command))
            self._execute(AdmissionOperation.COMPLETE_STOPPED_MAINTENANCE_UPDATE,
                            (generation, owner['workspace'], command))
            return result

    def complete_restart(self, claim, started: RestartStarted):
        """Release exact maintenance only after trusted successor verification.

        ``started(claim)`` independently proves the running successor, unchanged
        disk, derived boot command and prior resource fencing. It returns its
        generation. The callback is trusted host code, never a client value.
        """
        self.require_repair(claim)
        owner, command = claim['owner'], claim['slot']
        binding = owner_checked(owner)
        with self.workspace_lock(owner), self.transaction(owner):
            row = self.workspace(owner)
            retained = self._execute(
                AdmissionOperation.COMPLETE_STOPPED_MAINTENANCE_SELECT,
                (owner['workspace'], command)).fetchone()
            if (row is None or row['owner'] != binding or row['slot'] != command
                    or row['kind'] != 'repair' or row['generation'] != claim['generation']
                    or retained is None or json.loads(retained['context']) != claim['context']
                    or claim['context'].get('mode') != 'restart' or self.channels(owner)):
                raise ProviderDenied('Restart admission unavailable.')
            generation = started(claim)
            if (type(generation) is not int or generation <= claim['generation']
                    or generation != self.current_generation(owner)):
                raise ProviderDenied('Restart completion unconfirmed.')
            result = {'released': True, 'generation': generation, 'slot': command,
                      'kind': 'repair', 'context': claim['context']}
            self._execute(AdmissionOperation.RELEASE_REPAIR_INSERT,
                (owner['workspace'], command, binding,
                 json.dumps(result, sort_keys=True, separators=(',', ':'))))
            self._execute(AdmissionOperation.RELEASE_REPAIR_DELETE,
                            (owner['workspace'], command))
            self._execute(AdmissionOperation.COMPLETE_STOPPED_MAINTENANCE_UPDATE,
                            (generation, owner['workspace'], command))
            return result

    def cancel_repair(self, owner, command, receipt=None):
        """Drop a reservation whose provider intent was never durably created.

        With ``receipt`` the command keeps that terminal result, so a replay of it reads its
        failure and never runs again."""
        identifier(command)
        with self.workspace_lock(owner), self.transaction(owner):
            row = self.workspace(owner)
            if row is None or row['slot'] != command or row['kind'] != 'repair':
                raise ProviderDenied('Repair admission not found.')
            if receipt is not None:
                self._execute(AdmissionOperation.RELEASE_REPAIR_INSERT,
                    (owner['workspace'], command, owner_checked(owner),
                     json.dumps({'released': True, 'generation': row['generation'], 'slot': command,
                                 'kind': 'repair', **receipt}, sort_keys=True, separators=(',', ':'))))
            self._execute(AdmissionOperation.RELEASE_REPAIR_DELETE,
                            (owner['workspace'], command))
            self._execute(AdmissionOperation.RETIRE_UPDATE,
                            (owner['workspace'], command))
            return {'released': True, 'generation': row['generation'], 'slot': command,
                    'kind': 'repair'}

    def resume_repair(self, owner, command, expected_generation, context=None):
        """Reopen an exact retained repair for cleanup after authority changes.

        This path proves the durable claim and deliberately skips current
        eligibility; forward commit still calls require_repair.
        """
        identifier(command)
        if type(expected_generation) is not int or expected_generation < 0:
            raise ProviderDenied('Invalid repair generation.')
        binding = owner_checked(owner)
        encoded_context = json.dumps(context, sort_keys=True, separators=(',', ':'))
        with self.workspace_lock(owner), self.transaction():
            row = self.workspace(owner)
            claim = self._execute(
                AdmissionOperation.RESERVE_REPAIR_SELECT,
                (owner['workspace'], command)).fetchone()
            if (row is None or row['owner'] != binding or row['slot'] != command
                    or row['kind'] != 'repair' or row['generation'] != expected_generation
                    or claim is None or claim['owner'] != binding
                    or claim['generation'] != expected_generation
                    or claim['context'] != encoded_context):
                raise ProviderDenied('Retained repair admission unavailable.')
            return {'owner': dict(owner), 'generation': expected_generation,
                    'slot': command, 'kind': 'repair', 'context': context}

    def require_repair(self, claim):
        """Revalidate one exact repair slot and its current trusted authority."""
        if (type(claim) is not dict
                or set(claim) != {'owner', 'generation', 'slot', 'kind', 'context'}
                or claim.get('kind') != 'repair'):
            raise ProviderDenied('Repair admission unavailable.')
        identifier(claim['slot'])
        with self.workspace_lock(claim['owner']), self.transaction():
            row = self.workspace(claim['owner'])
            if (row is None or row['slot'] != claim['slot'] or row['kind'] != 'repair'
                    or row['generation'] != claim['generation']):
                raise ProviderDenied('Repair admission unavailable.')
            self.check(claim['owner'], 'repair', claim['context'])
            return True
