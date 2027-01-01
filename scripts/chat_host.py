"""Controlled single-owner chat host for the accepted synthetic profile.

The durable queue and published grants retain their application guards.
The real desktop backend supplies guest placement and fencing evidence.
This fixture does not qualify a production scheduler or compute renewal.
"""
import hashlib
import json
import logging
import os  # noqa: F401  # patched by workspaces/test_chat_recovery.py
import socket
import sys
import threading
import time
import weakref
from copy import deepcopy
from functools import partial
from pathlib import Path
from uuid import UUID, uuid4, uuid5
from contextlib import closing, contextmanager

from control_plane import dezk_env
from workspaces.bot_dispatch import BotDispatcher, BOT_IDLE_SECONDS, BOT_SESSION_SECONDS
from workspaces.computer_density import GREEN, YELLOW, ORANGE, RED, NAMES

WAKE_CHECK_SECONDS = 5
# ADR 0287 rule 6: routines due at the same time start over this many seconds, so that they do not wake
# their computers together. The delay is fixed for one due time of one routine (start_spread).
START_SPREAD_SECONDS = 60


def start_spread(schedule, due):
    """The delay in [0, START_SPREAD_SECONDS) s of one due time of one routine, from its identifiers,
    so a host restart or a retry keeps it. An application guard on timing only."""
    return uuid5(UUID(schedule), 'start-spread-%d' % int(due)).int % (START_SPREAD_SECONDS * 1000) / 1000
# App edge calls run in the event loop's shared thread pool, so they wait for
# the host lock only this long: a check counts as still waking, and
# a wake request is refused and retried by the client.
APP_WAKE_CHECK_LOCK_SECONDS = 1
APP_WAKE_REQUEST_LOCK_SECONDS = WAKE_CHECK_SECONDS
# The bound of one wait for fresh tenant authority before a grant.
FRESH_WAIT_SECONDS = 60
# ADR 0243: how long a Cancel waits for its turn to end before it fences the computer.
CANCEL_IN_PLACE_SECONDS = 3
from workspaces.service_rpc import rpc
from workspaces.edition import COMMERCIAL, OPEN, audit_sink, open_tree
from workspaces.dispatch_queue import BOT_CONTEXT_FIELDS, STARTUP_CAPACITY, RetirementPending, WorkspaceAdmission
from workspaces.controller_selection import admission_records
from workspaces.errors import ProviderDenied, StartupCapacityUnavailable
from workspaces.model_broker import round_timing_checked
from workspaces.model_protocol import DEFAULT_RUN_SECONDS, MIN_RUN_SECONDS, run_seconds_checked
from workspaces.chat_phase_timing import PhaseTimeline


# The publisher prepares successor guardians one at a time under the provider
# lock, a few seconds each alone and up to a guardian's readiness bound in a
# boot storm; twenty owners stopping at once queue behind each other for
# minutes. A turn waits that long for its computer rather than failing.
PREPARED_WAIT_SECONDS = 180
# A dispatch whose boot finds the startup capacity busy waits this
# long for a slot before it fails. Room guests are deleted seconds after
# their turn, so concurrent room turns free capacity quickly.
STARTUP_CAPACITY_WAIT_SECONDS = 60
# A deferred turn (ADR 0243) waits this long for startup capacity before its boot is admitted. Its worker waits
# TURN_SECONDS for the computer, which also covers the bound above and the boot itself.
DEFERRED_CAPACITY_WAIT_SECONDS = 180
# A held generation's hostname policy is pinned at its start and expires
# (ADR 0011 freshness); the egress supervisor fences the generation then.
# The session ends this much earlier, and a turn with less than a default run's
# worth of policy life left starts a fresh generation instead of joining. A
# longer family run (ADR 0024 amendment 2026-10-04) that joins is bounded by
# the policy life left instead, never below the default run.
POLICY_HOLD_MARGIN_SECONDS = 15
# ADR 0316: the shortest run of a background job's attempt, also near the end of the job's run time.
JOB_ATTEMPT_FLOOR_SECONDS = 60
# ADR 0316 retention: how often the host deletes the controller jobs that ended 7 days ago.
JOB_REMOVAL_SECONDS = 3600
# ADR 0287 rules 2, 3 and 9: the rest bounds and the rest are density (docs/editions.md decision 2e). The
# backend's ComputerDensity gives the bounds, and the density extension point rests
# (``workspaces.extensions.provider``).
# ADR 0287 rule 9: the host's level, not a timer, stops an idle computer. At Green it stops after
# BOT_IDLE_SECONDS (60 minutes by default). Until turns record their class (rule 6), the order is idle
# time alone, the rule's fallback: each level stops computers that have been idle longer than its bound.
STOP_AFTER = {GREEN: BOT_IDLE_SECONDS, YELLOW: BOT_IDLE_SECONDS,
              ORANGE: min(300, BOT_IDLE_SECONDS), RED: min(60, BOT_IDLE_SECONDS)}
# ADR 0287 rules 6 and 9: after a background turn (a routine or an agent message) no member waits, so the
# computer's expected wait is zero and, under pressure, it stops at Orange at once.
# Without pressure it is treated as any idle computer (owner decision 14).
BACKGROUND_STOP_AFTER = {GREEN: BOT_IDLE_SECONDS, YELLOW: BOT_IDLE_SECONDS, ORANGE: 0, RED: 0}
# ADR 0287 rule 6: above Green a background turn does not start a stopped computer; it waits in the queue,
# and after this long it fails with a plain message. A member's turn goes first meanwhile.
BACKGROUND_WAIT_SECONDS = 15 * 60
# When a member's interactive turn hits a startup capacity refusal below Red, an idle computer on the
# same host can be stopped to make room instead of waiting for STOP_AFTER of the level. Background-idle
# computers have no member waiting and are eligible immediately (ADR 0287 rules 6 and 9).
MAKE_ROOM_MIN_IDLE_SECONDS = 60
MAKE_ROOM_MAX_EVICTIONS = 4
# The refusals of a wake whose start expired or that would restart a running computer (``ChatHost.wake_refusal``).
WAKE_REFUSALS = {'expired': 'The start of this wake expired.',
                 'restart': 'This wake cannot restart a running computer.'}


def round_timing_line(result):
    """One compact journal line of a turn's per-round wall-time split, or None.

    Closed keys and seconds only; no prompt, tool argument or result. A report
    without readable round timings yields no line rather than a failure.
    """
    rounds = result.get('round_timings') if isinstance(result, dict) else None
    if not isinstance(rounds, list) or not rounds:
        return None
    parts = []
    for item in rounds[:16]:
        if not isinstance(item, dict) or type(item.get('round')) is not int:
            return None
        try:
            values = round_timing_checked({key: value for key, value in item.items() if key != 'round'})
        except ProviderDenied:
            return None
        parts.append('r%d provider=%.2fs review=%.2fs alignment=%.2fs host=%.2fs' % (
            item['round'], values['provider_seconds'], values['review_seconds'],
            values['alignment_seconds'], values['host_seconds']))
    return time.strftime('%H:%M:%S') + ' Model turn rounds: ' + '; '.join(parts)


class _ReusedQueue:
    """A thread's admission queue for one action. ``close`` keeps the queue for the next action."""
    def __init__(self, queue):
        self._queue = queue

    def __getattr__(self, name):
        return getattr(self._queue, name)

    def close(self):
        pass


class HostTurn:
    """The host state of one admitted turn, keyed by its slot (ADR 0300 decision 3).

    ``ChatHost`` keeps the state of the workspace: the generation, the session and the queue.
    Everything a turn opens or holds is here, so a second turn cannot read or close it.
    """

    def __init__(self, slot):
        self.slot = slot
        self.run = None  # The turn's grant (NodeBotRun).
        self.channel = None  # The host end of the turn's guest channel.
        self.launch_lock = threading.Lock()  # Worker startup and channel cleanup for this turn.
        self.window = None  # The guest window this turn runs in.
        # ADR 0243: the record of a turn that has a claim and a grant but no computer yet.
        self.deferred = None
        # ADR 0041: the model run returned (or a proved timeout or cancel ended it), so stop()
        # may release the turn and keep its generation, instead of fencing compute.
        self.completed = False
        self.running = False  # The turn's model worker is running now.
        self.attach_canceled = False
        # ADR 0316: the queued turn this slot serves; a later attempt's slot is its own run.
        self.turn = None

    def close_channel(self):
        with self.launch_lock:
            if self.channel is not None:
                self.channel.close()
                self.channel = None


# ADR 0300 decision 2: the install's limit on agent turns at once in one workspace; empty is no limit.
MAX_AGENT_TURNS_ENV = 'DEZK_MAX_AGENT_TURNS'


def agent_turn_limit(value):
    """None (no limit) for an unset or empty value, else a positive count. A value that is not a count
    keeps one turn at a time, the behaviour before ADR 0300."""
    if value is None or value == '':
        return None
    try:
        limit = int(value)
    except ValueError:
        limit = 0
    if limit < 1:
        logging.getLogger(__name__).warning('Invalid %s; one agent turn at a time.', MAX_AGENT_TURNS_ENV)
        return 1
    return limit


def refusal_text(exc):
    """A refusal for a host log. A ProviderDenied text is a fixed sentence of this code, with the host
    service and action that refused; another exception gives only its type, since its text can hold values."""
    if not isinstance(exc, ProviderDenied):
        return type(exc).__name__
    where = ' '.join(f'{name}={value}' for name in ('rpc_service', 'rpc_action', 'rpc_phase', 'rpc_error_class')
                     if isinstance(value := getattr(exc, name, None), str))
    return f'{type(exc).__name__}: {str(exc)[:200]}' + (f' ({where})' if where else '')


class ChatHost:
    """The chat host of one member's computer on this host.

    docs/editions.md: an extension can add the mixins of its own computers and of a lifecycle that it owns
    (``workspaces.computer_host.host_class``, role ``chat_host``); this document does not cover them.
    """
    node_dispatch = None
    turns = None
    # ADR 0300: a bare host (a test double) runs one turn at a time, inside its tick, as before.
    max_agent_turns = 1
    turn_threads = None
    admitting = None
    make_room = None

    def __new__(cls, *args, **kwargs):
        from workspaces.computer_host import host_class
        return object.__new__(host_class(cls, 'chat_host') if cls is ChatHost else cls)

    def admission_generation(self, owner):
        """The generation that admission binds a queued message to: the adapter's answer."""
        return self.adapter.admission_generation(owner)

    def wait_prepared(self, state, *, timeout):
        """The desktop enrollment check before a boot, which the adapter reads."""
        self.adapter.wait_prepared(self.owner, state, timeout=timeout)

    @staticmethod
    def guardian_rpc(path, request):
        """The guardian RPC of this host's own computers (`LocalComputerHost.window`)."""
        return rpc(path, request)

    @property
    def computer(self):
        """ADR 0246 slice 2: the member's computer, through the computer host interface only.
        This host calls its own provider store and backend (LocalComputerHost); it is made on first use."""
        found = self.__dict__.get('_computer')
        if found is None:
            from workspaces.computer_host import LocalComputerHost
            found = LocalComputerHost(self)
            self.__dict__['_computer'] = found
        return found
    # An idle host does not tick every 0.2 s; nudge() wakes it at
    # once for a new turn or wake. The runtime's one scan nudges a
    # host whose workspace has durable work, which bounds the delay of a change
    # that does not nudge.
    tick_idle = False
    wake_loop = wake_event = None
    # The coordinator's global due list flags this host; an idle
    # tick asks content for due work only then.
    due_pending = False

    def attach_wake(self, loop, event):
        self.wake_loop, self.wake_event = loop, event

    def wants_tick(self):
        """In-process work the coordinator's database scan cannot see."""
        return bool(self.due_pending or getattr(self, 'session', None) is not None
                    or (getattr(self, 'room_turn', False) and not getattr(self, 'retired', False)))

    def nudge(self):
        """Wake this host's dispatch loop now; safe from any thread."""
        if self.wake_loop is not None and self.wake_event is not None:
            try:
                self.wake_loop.call_soon_threadsafe(self.wake_event.set)
            except RuntimeError:
                pass  # The loop has closed; the host is stopping.

    def __init__(self, *, owner, backend, store, adapter, model, source, targets, key,
                 audit_socket, path, generations, policy_store, policy_context,
                 qualify_network=True, drain=None, controller=None, make_room=None, **composition):
        # docs/editions.md: a mixin of an extension takes its own options; an option that no mixin took is refused
        # unless it is None.
        if any(value is not None for value in composition.values()):
            raise ProviderDenied('This chat host option is not offered.')
        self.owner, self.backend, self.store, self.adapter = owner, backend, store, adapter
        self.audit_socket = audit_socket
        if make_room is not None and not callable(make_room):
            raise ProviderDenied('Invalid make-room hook.')
        self.make_room = make_room
        # A call that says the world drains before its stop (an extension's, scripts/chat_runtime.world_drain): while
        # it answers True this host dispatches no further turn and no wake; queued turns stay queued. None in the open
        # edition.
        if drain is not None and not callable(drain):
            raise ProviderDenied('Invalid drain reader.')
        self.drain = drain
        self.model, self.source, self.targets, self.key = model, source, targets, key
        self.check_composition()
        # ADR 0246 slice 2: the controller database is orchestration's own, given by the runtime;
        # it no longer comes through the provider store, which another host does not share.
        self.controller = controller if controller is not None else getattr(store, 'controller_source', None)
        if self.controller is None:
            # ADR 0198: dispatch permission decisions are in the controller database; no SQLite.
            raise ProviderDenied('Dispatch policy database required.')
        self.path, self.generations = path, generations
        self.qualify_network = qualify_network
        node_config = getattr(model, 'node_dispatch', None)
        if node_config is None:
            # The old non-node dispatch is retired.
            raise ProviderDenied('Node dispatch is required.')
        from workspaces.node_bot_runtime import configured_dispatch_client
        self.node_dispatch = configured_dispatch_client(node_config)
        policy_context = source.policy_context
        # docs/editions.md decision 2e: the activity around a launch is an extension's part; the open edition has none.
        from workspaces.extensions import provided
        activity = provided('node_groups')
        launch_activity = None if activity is None else activity.dispatcher_activity(model)
        self.lock = threading.RLock()
        # ADR 0138: queued wake entries by message id, each naming the app that asked.
        # A wake runs the bot admission, policy, audit, and preparation, holds the
        # generation as a session, and starts no model run.
        self.app_wakes = {}
        # ADR 0300: the turns this host has admitted, by slot, and the thread that runs each one.
        self.turns = {}
        self.turn_threads = {}
        # ADR 0316: the bot slots that this process dispatched. A held slot that is not here is from a process
        # that a restart ended, so its turn may continue.
        self.dispatched_slots = set()
        self.stopping = False  # ADR 0316: set by stop_serving.
        self.max_agent_turns = agent_turn_limit(dezk_env.get(MAX_AGENT_TURNS_ENV))
        self.completed = []
        self.failures = []
        # Turns whose login session the dispatcher's consumer has not received
        # yet (a revocation republishes the session; the page sends on the new
        # digest before every consumer holds it): first seen, by message.
        self.session_waits = {}
        # ADR 0041: a guest-tools bot keeps its generation between turns. The
        # session names that generation and its bounds; ``released`` records
        # turns whose authority was retired without fencing compute, the proof
        # the queue accepts for their slots. A turn whose model run returned
        # is ``completed``; only such a turn may stop() release.
        self.session = None
        self.released = {}
        self.wake_checked = 0.0  # Due schedules are asked for every few seconds, not every tick.
        # ADR 0133: this host serves a room turn's fresh workspace; its guest is
        # text-only, and the workspace is deleted once its turn is released.
        self.room_turn = False
        self.retired = False
        self.vm_recovery_checked = 0.0
        self.policy_path = str(policy_store.controller_path)
        policy_store.close()
        self.dispatcher_options = dict(controller=self.controller, generation=self.generation,
            fenced=self.fenced, launch=self.launch, stop=self.stop,
            # docs/editions.md decision 5: the dispatcher of an open tree gets NullAudit and calls no audit socket; a
            # commercial tree keeps its audit, whatever the launcher's edition says.
            audit=audit_sink(audit_socket, edition=OPEN if open_tree() else COMMERCIAL), prepare=self.prepare,
            previous_fenced=self.previous_fenced,
            policy_context=policy_context, wall=time.time,
            desktop_coexistence=self.desktop_coexistence,
            coexisting_use=self.record_coexisting_use,
            launch_activity=launch_activity,
            defer=self.defer, connect=self.connect_deferred, parallel=self.parallel_admissible)

    def host_turn(self, claim):
        """The host state of this claim's turn, made at its first use."""
        if self.turns is None:
            self.turns = {}
        return self.turns.setdefault(claim['slot'], HostTurn(claim['slot']))

    def restart_reason(self, slot):
        """ADR 0316: 'host-restart' for a held bot slot that an earlier process dispatched, else None."""
        return None if slot in getattr(self, 'dispatched_slots', ()) else 'host-restart'

    def later_attempt(self, slot):
        """The ``resume`` and ``until`` of ``reconcile`` for a held bot slot that no turn of this host runs: a turn that
        paused and whose first cleanup was refused still goes back to the queue."""
        paused = getattr(self, 'paused_slots', {}).get(slot)
        resume, until = paused if paused is not None else (self.restart_reason(slot), None)
        return {'resume': resume, 'until': until}

    def stop_serving(self):
        """ADR 0316: the service is stopping. Its cleanup stops the computers, which ends each running turn
        with a failure; a turn that this host dispatched then stays admitted, as a stopped process leaves it.
        The cleanup then ends the model workers (``stop_workers``), so that none records a round after its
        failed tool call."""
        self.stopping = True

    def left_for_restart(self, claim):
        """ADR 0316: True when a dispatched turn that failed stays admitted because this service is stopping.
        Its end is not recorded and its slot is not reconciled, so the next start resumes it (``restart_reason``)."""
        if claim is None or not getattr(self, 'stopping', False):
            return False
        logging.getLogger(__name__).info('Agent turn left for the next start: slot=%s', claim['slot'])
        return True

    def end_live_run(self, slot, message, context, until, *, kind='provider'):
        """ADR 0316 amendment of 2026-12-28: finish a paused attempt's live run entry in the content service
        so Activity does not show it as lost during or after its next attempt, and mark provider waits."""
        target = self.targets.get('content')
        if target is None or not isinstance(context, dict):
            return
        conversation, digest = context.get('conversation'), context.get('session_digest')
        if not conversation or not digest:
            return
        request = {'action': 'run.paused', 'owner': self.owner.fields(), 'conversation': conversation,
                   'run': slot, 'message': message, 'session_digest': digest, 'until': until}
        if kind != 'provider':
            request['kind'] = kind
        try:
            rpc(target['socket'], request, expected_uid=target['uid'])
        except (ProviderDenied, OSError, KeyError, ValueError) as exc:
            logging.getLogger(__name__).warning('Paused live run not ended: run=%s reason=%s',
                                                slot, type(exc).__name__)

    def fail_paused_turn(self, slot, message, failure, context):
        """ADR 0316 amendment of 2026-12-28: close a paused turn whose resume the queue refused, writing its
        failed ending in the content service so Activity shows Failed with a reason instead of Lost."""
        target = self.targets.get('content')
        if target is None or not isinstance(context, dict):
            return
        conversation, digest = context.get('conversation'), context.get('session_digest')
        if not conversation or not digest:
            return
        request = {'action': 'run.failed', 'owner': self.owner.fields(), 'conversation': conversation,
                   'run': slot, 'message': message, 'session_digest': digest, 'failure': failure}
        try:
            rpc(target['socket'], request, expected_uid=target['uid'])
        except (ProviderDenied, OSError, KeyError, ValueError) as exc:
            logging.getLogger(__name__).warning('Refused paused turn not closed: message=%s reason=%s',
                                                message, type(exc).__name__)

    def check_refused_pause(self, slot, message, resume, context):
        """ADR 0316 amendment of 2026-12-28: if the queue refused a paused turn's resume during reconcile,
        write its failed ending with the queue's refusal code."""
        try:
            with closing(self.queue()) as queue:
                record = queue.turn_record(self.owner.fields(), message)
                if record is None or record['state'] != 'retired':
                    return
                failure = queue.failure(self.owner.fields(), message)
        except (ProviderDenied, OSError):
            return
        self.fail_paused_turn(slot, message, (failure or {}).get('code') or resume, context)

    def _after_reconcile(self, slot, attempt):
        getattr(self, 'paused_slots', {}).pop(slot, None)
        saved = getattr(self, 'paused_contexts', {}).pop(slot, None)
        if attempt.get('until') is not None and saved is not None:
            self.check_refused_pause(slot, saved[0], attempt['resume'], saved[1])

    def provider_wait(self, claim, error, code):
        """ADR 0316 amendment of 2026-12-28: when the next attempt of this claim's turn may start, whose worker says
        that the turn waits for its model provider or its member, or None when the turn failed. The queue holds the
        bounds. A turn beside the member's desktop has no later attempt (section 2)."""
        wait = getattr(error, 'provider_wait', None)
        if wait is None or claim.get('channel_class') == 'coexisting' or getattr(self, 'room_turn', False):
            return None
        try:
            with closing(self.queue()) as queue:
                return queue.provider_wait(self.owner.fields(), self.served_turn(claim, claim['slot']), code, wait['until'])
        except (ProviderDenied, OSError):
            return None

    def served_turn(self, claim, fallback):
        """ADR 0316: the turn that this host read for the claim at dispatch, else its slot, else ``fallback``.
        No read: it is safe in failure handling."""
        if claim is None:
            return fallback
        return getattr(self.turn_of(claim), 'turn', None) or claim['slot']

    def claim_turn(self, claim, queue=None):
        """ADR 0316: the queued turn that this claim's slot serves: the slot itself on a first attempt."""
        state = self.turn_of(claim)
        if state is not None and state.turn is not None:
            return state.turn
        if queue is not None:
            return queue.slot_turn(claim['owner'], claim['slot'])
        with closing(self.queue()) as opened:
            return opened.slot_turn(claim['owner'], claim['slot'])

    def turn_of(self, claim):
        """The host state of this claim's turn, or None."""
        return (self.turns or {}).get(claim.get('slot')) if isinstance(claim, dict) else None

    def forget_turn(self, slot):
        turn = (self.turns or {}).pop(slot, None)
        if turn is not None:
            turn.close_channel()

    def concurrent(self):
        """ADR 0300: turns run on their own threads, so a turn of another conversation can start."""
        return self.max_agent_turns != 1

    def other_turns(self, slot):
        own = getattr((self.turns or {}).get(slot), 'turn', None) or slot
        return [other for other in (self.turn_threads or {}) if other != own]

    def running_slots(self):
        """The slots of the turns that this host runs. ADR 0316: a later attempt's slot is its own run, not its turn."""
        running = set(self.turn_threads or ())
        return running | {state.slot for state in (self.turns or {}).values() if state.turn in running}

    def background_jobs_offered(self):
        """ADR 0316 section 3: whether a turn of this host may start background jobs. A job runs in a parallel
        slot of its agent, so only a persistent host that runs several turns offers them, and only on an image
        whose runner serves several turns: on another image the member's turns would wait for the job. An operator
        can turn them off for a deployment (``DEZK_BACKGROUND_JOBS=0``)."""
        from workspaces.worker_assembly import parallel_turns_image
        return (dezk_env.get('DEZK_BACKGROUND_JOBS') != '0' and self.concurrent() and self.persistent
                and not getattr(self, 'room_turn', False)
                and parallel_turns_image(self.computer.inspect(self.owner).get('image')))

    def parallel_admissible(self, claim):
        """ADR 0300 step 4: whether this turn may run beside the turns of the workspace's held generation.

        Only a held automated generation of an image whose runner serves several turns, with no deferred
        turn and below the limit. prepare() would end a session that is stale for its tools, its policy
        expiry or a fenced network; a turn beside another never ends it, so it waits for the next one."""
        from workspaces.worker_assembly import parallel_turns_image
        if (not self.concurrent() or getattr(self, 'room_turn', False) or not self.persistent
                or claim.get('owner') != self.owner.fields() or claim.get('slot') in self.wakes()):
            return False
        if self.max_agent_turns is not None and len(self.other_turns(claim.get('slot'))) >= self.max_agent_turns:
            return False
        if any(turn.deferred is not None for turn in (self.turns or {}).values()):
            return False
        session = self.session
        if session is None or session['generation'] != claim.get('generation'):
            return False
        state = self.computer.inspect(self.owner)
        if (state.get('state') != 'running' or state.get('generation') != claim.get('generation')
                or state.get('boot_mode') != 'automated' or not parallel_turns_image(state.get('image'))):
            return False
        signature = (self.model.session_signature(self.owner.fields())
                     if callable(getattr(self.model, 'session_signature', None)) else None)
        if session.get('tools', signature) != signature:
            return False
        if session.get('policy_deadline') is not None and (
                session['policy_deadline'] - time.monotonic() < MIN_RUN_SECONDS + POLICY_HOLD_MARGIN_SECONDS):
            return False
        if session['started'] + BOT_SESSION_SECONDS - time.monotonic() < MIN_RUN_SECONDS + POLICY_HOLD_MARGIN_SECONDS:
            return False
        return not self.network_fenced(state)

    def beside_candidate(self, queue, row):
        """The queued turn to admit beside the running ones, or None (ADR 0300 step 4)."""
        if self.admitting is not None or self.draining():
            return None
        turn = queue.first_free_turn(self.owner.fields())
        if turn is None:
            return None
        provisional = {'owner': self.owner.fields(), 'generation': row['generation'], 'slot': turn['id'],
                       'kind': 'bot', 'channel_class': 'parallel'}
        return turn if self.parallel_admissible(provisional) else None

    def wake_beside(self):
        """Ask for due work while turns run, and return whether it asked. A background job is itself a turn that can
        run for a long time: its state and its stop, and the work of other conversations, do not wait for its end."""
        if not self.due_pending or self.admitting is not None or self.draining() or getattr(self, 'room_turn', False):
            return False
        self.wake_due()
        return True

    def reconcile_others(self, broker, queue):
        """Reconcile the held bot slots whose turn this host does not run: after a restart, all of them."""
        running = self.running_slots()
        for channel in queue.channels(self.owner.fields()).values():
            if channel['kind'] != 'bot' or channel['slot'] in running:
                continue
            try:
                attempt = self.later_attempt(channel['slot'])
                broker().reconcile(self.owner.fields(), slot=channel['slot'], **attempt)
                self._after_reconcile(channel['slot'], attempt)
            except ProviderDenied as exc:
                # Retry cleanup, never replay admitted work; a slot that stays
                # held is visible in the journal once a minute (iteration 846).
                if time.monotonic() - getattr(self, 'reconcile_warned', 0.0) >= 60:
                    self.reconcile_warned = time.monotonic()
                    logging.getLogger(__name__).warning(
                        'Bot slot cleanup refused; retrying: workspace=%s reason=%s',
                        str(self.owner.workspace)[:8], exc)

    def join_turns(self, timeout=None):
        """Wait for the turns this host runs on their own threads, as a tick waited for its turn."""
        for thread in list((self.turn_threads or {}).values()):
            thread.join(timeout)

    def check_composition(self):
        """Refuse a computer root that a part of another edition owns (``LocalWorkspaceStore``)."""
        from workspaces.firecracker import LocalWorkspaceStore
        store = getattr(self, 'store', None)
        if isinstance(store, LocalWorkspaceStore):
            store._managed_lifecycle()

    def external_lifecycle(self, *, for_start=False):
        """True when a part outside this host starts and fences this host's computer. Never here."""
        return False

    def boot_prepared(self, claim, state):
        return self.computer.boot(self.owner, self.preparation_command(claim), state['generation'],
                               boot_mode='automated')

    def placement_host(self):
        """The host that holds this computer; extensions with remote hosts override this."""
        return 'host-0'

    def idle_eviction_candidate(self, now, *, min_idle_seconds=MAKE_ROOM_MIN_IDLE_SECONDS):
        """Return (class_rank, idle_since) if this host holds an idle computer safe to stop, else None.

        Background-idle computers rank ahead of interactive-idle computers (ADR 0287 rules 6 and 9)
        and need no minimum idle wait; interactive-idle computers wait at least ``min_idle_seconds``.
        """
        session = getattr(self, 'session', None)
        if not isinstance(session, dict):
            return None
        idle_since = session.get('idle_since')
        if type(idle_since) not in (int, float):
            return None
        # A running turn holds its thread, as in ``tick``. ``dispatched_slots`` keeps the slots of ended turns.
        if getattr(self, 'admitting', None) is not None or self.turn_threads:
            return None
        if self.wake_holds_start():
            return None
        is_bg = session.get('background') is True
        idle = now - idle_since
        if idle < (0 if is_bg else min_idle_seconds):
            return None
        return (0 if is_bg else 1, idle_since)

    def evict_if_idle(self, *, min_idle_seconds=MAKE_ROOM_MIN_IDLE_SECONDS):
        """Stop this host's held session if it is still idle and no turn is active.

        Uses a non-blocking lock acquire so cross-host make-room calls cannot deadlock.
        """
        if not self.lock.acquire(blocking=False):
            return False
        try:
            now = time.monotonic()
            if self.idle_eviction_candidate(now, min_idle_seconds=min_idle_seconds) is None:
                return False
            try:
                if not self.idle():
                    return False
            except (ProviderDenied, OSError):
                return False
            session = self.session
            is_bg = session.get('background') is True
            idle_s = now - session['idle_since']
            try:
                self.end_session('make-room')
            except (ProviderDenied, OSError):
                return False
            workspace_tag = hashlib.sha256(str(self.owner.fields()['workspace']).encode()).hexdigest()[:12]
            logging.getLogger(__name__).warning(
                'Make-room idle stop: workspace=%s host=%s background=%s idle=%.0f',
                workspace_tag, self.placement_host(), is_bg, idle_s)
            return True
        finally:
            self.lock.release()

    def try_make_room(self, *, interactive, turn_id=None):
        """Ask the router to stop one idle computer on the same host when an interactive turn waits below Red.

        Refuses for background turns (ADR 0287 rule 6) and at Red, which refuses each start regardless of
        charges and already stops a computer after 60 s of idle time. Caps evictions per turn across retries
        so a single waiting turn cannot drain the host.
        """
        if not interactive:
            return False
        hook = getattr(self, 'make_room', None)
        if not callable(hook):
            return False
        if self.pressure() == RED:
            return False
        evictions = self.__dict__.setdefault('make_room_evictions', {})
        if turn_id is not None:
            if len(evictions) > 256:
                evictions.clear()
            if evictions.get(turn_id, 0) >= MAKE_ROOM_MAX_EVICTIONS:
                return False
        freed = bool(hook(self.placement_host(), exclude=str(self.owner.fields()['workspace'])))
        if freed:
            if turn_id is not None:
                evictions[turn_id] = evictions.get(turn_id, 0) + 1
            computer = self.__dict__.get('_computer')
            if computer is None:
                resolver = self.__dict__.get('computer_resolver')
                computer = None if resolver is None else resolver.remote(self.owner)
            if computer is not None and hasattr(computer, 'capacity_until'):
                computer.capacity_until = 0.0
        return freed

    def boot_prepared_waiting(self, claim, state):
        """Boot inside an admitted dispatch preparation. Its preparation policy
        is already admitted for this slot and cannot be replayed, so a busy
        startup capacity is waited for here, bounded, rather than refused.
        After the bound, the turn returns to the queue and its next attempt has its
        own slot (ADR 0316). A wake and a room turn are bound to their first slot and end."""
        deadline = time.monotonic() + STARTUP_CAPACITY_WAIT_SECONDS
        context = claim.get('context') if isinstance(claim, dict) else None
        interactive = not (isinstance(context, dict) and context.get('background') is True)
        turn_id = context.get('message') if isinstance(context, dict) else None
        evictions = 0
        while True:
            try:
                return self.boot_prepared(claim, state)
            except StartupCapacityUnavailable as exc:
                if evictions < MAKE_ROOM_MAX_EVICTIONS and self.try_make_room(
                        interactive=interactive, turn_id=turn_id):
                    evictions += 1
                    continue
                if time.monotonic() >= deadline:
                    from workspaces.denials import diagnostic
                    exc.diagnostic = diagnostic('computer-not-started')
                    if not getattr(self, 'room_turn', False) and claim['slot'] not in self.wakes():
                        exc.waiting_slot = claim['slot']
                    raise
                time.sleep(0.5)

    def waits_for_startup(self, turn, error):
        """ADR 0316: whether this dispatched turn is back in the queue because its computer found no capacity.
        A slot whose cleanup was not confirmed returns its turn at the cleanup of a later tick (``later_attempt``)."""
        slot = getattr(error, 'waiting_slot', None)
        if slot is None:
            return False
        with closing(self.queue()) as queue:
            record = queue.turn_record(self.owner.fields(), turn)
            if record is None or record['state'] not in ('queued', 'admitted'):
                error.diagnostic = queue.failure(self.owner.fields(), turn) or error.diagnostic
                return False
        if record['state'] == 'admitted':
            self.__dict__.setdefault('paused_slots', {})[slot] = (STARTUP_CAPACITY, None)
        # Its next attempt waits in the queue for its computer, also when it could begin with none (``deferral``).
        self.__dict__.setdefault('turn_waits', {}).setdefault(turn, {'seen': time.monotonic(), 'startup': 0})['boots'] = True
        logging.getLogger(__name__).warning('Agent turn waits for a computer: turn=%s', turn)
        return True

    def stop_generation(self, generation, *, wait=True):
        return self.computer.stop(self.owner, generation)

    def dispatch_broker(self):
        """Open policy evidence for one dispatch tick on its current thread."""
        return BotDispatcher(
            self.path, self.source,
            policy_store=self.controller.policy(self.policy_path),
            **self.dispatcher_options)

    def coexisting_bot(self, claim):
        """Recheck the stored bot context through the trusted policy authority."""
        dispatcher = self.dispatch_broker()
        try:
            return dispatcher._coexisting(claim)
        finally:
            self.close_dispatcher(dispatcher)

    @staticmethod
    def close_dispatcher(dispatcher):
        dispatcher.policy_store.close()

    @staticmethod
    def preparation_command(claim):
        # Authenticated lifecycle journal link survives a failed boot response
        # and the admission transaction rolling back its generation update.
        return uuid5(UUID(claim['slot']), 'chat-host-preparation')

    @property
    def guest_local_tools(self):
        """Enable local executors for real tools or the trusted scripted fixture.

        Room turns retain their text-only runtime. Scripted tools do not make
        the guest persistent between turns.
        """
        return (not getattr(self, 'room_turn', False)
                and bool(getattr(self.model, 'guest_tools', False)
                         or getattr(self.model, 'local_tools', False)))

    @property
    def persistent(self):
        """A guest-tools bot keeps its generation between turns (ADR 0041)."""
        return bool(getattr(self.model, 'guest_tools', False))

    def unbooted(self, proof, state):
        """Prove that a deferred turn's claimed generation never booted (ADR 0243).

        A stopped journal holds generation F+1 after it fenced F, and a boot
        takes F+2. While the journal stays stopped there, no guest of the
        claimed generation exists. This is an application guard over the
        signed journal. A computer whose starts a part outside this host owns
        never reaches this proof.
        """
        record = self.deferred_turn(proof)
        return (proof.get('kind') == 'bot' and proof.get('channel_class') != 'coexisting'
                and not (record is not None and record['attaching'])
                and state.get('state') == 'stopped'
                and proof.get('generation') == state.get('generation', 0) + 1
                and self.computer.retirement_confirmed(state, state.get('last_fenced_generation', 0)))

    def fenced(self, proof):
        if proof.get('kind') == 'bot' and self.released.get(proof.get('slot')) == proof.get('generation'):
            if proof.get('channel_class') == 'coexisting':
                return {**proof, 'scope': 'channel', 'fenced': True}
            return True  # The turn's authority is retired; its generation lives on.
        return self.fenced_state(proof, self.computer.inspect(self.owner))

    def fenced_state(self, proof, state):
        """The fence proof of ``proof`` from this host's journal ``state``."""
        if self.unbooted(proof, state):
            return {**proof, 'scope': 'unbooted', 'fenced': True,
                    'host_generation': state['last_fenced_generation']}
        if (proof.get('kind') == 'bot'
                and state.get('last_command') == str(self.preparation_command(proof))
                and state['generation'] > proof['generation']):
            if state.get('state') != 'stopped':
                return False
            if not self.computer.retirement_confirmed(state, state.get('last_fenced_generation', 0)):
                return False
        return self.computer.retirement_confirmed(state, proof['generation'])

    def previous_fenced(self, proof):
        """Prove only the superseded generation during a successful preparation."""
        return self.computer.retirement_confirmed(
            self.computer.inspect(self.owner), proof['generation'])

    def wakes(self):
        """Queued app wakes; a host built without __init__ (tests, recovery) has none."""
        return self.__dict__.setdefault('app_wakes', {})

    def prune_app_wakes(self):
        """Drop wakes whose queue entry has ended (refused, failed, retired); the caller holds the lock.

        A wake with no row yet is still being enqueued and stays; dropping it let
        concurrent requests queue one wake each, and the orphans ran as bot turns
        (iteration 657). A failed enqueue removes its own entry."""
        if self.app_wakes:
            with closing(self.queue()) as queue:
                for pending in list(self.app_wakes):
                    row = queue.turn_record(self.owner.fields(), pending)
                    wake = self.app_wakes[pending]
                    if row is not None and row['state'] == 'queued' and self.wake_expired(wake):
                        queue.reject_queued(self.owner.fields(), pending, json.loads(row['context']))
                        self.app_wakes.pop(pending, None)
                    elif row is not None and row['state'] not in ('queued', 'admitted'):
                        self.app_wakes.pop(pending, None)
        return bool(self.app_wakes)

    def app_wake_pending(self):
        """True while an app wake is still being prepared and held.

        A woken generation reports running before its preparation ends; an app
        request sent then can lose its connection (iteration 648). The tick
        dispatches, and so prepares and launches, every generation while it
        holds ``self.lock``; taking the lock here makes this answer wait for a
        preparation a chat turn started as well. The wait is bounded, and a
        lock still held means a preparation is still running."""
        if not self.lock.acquire(timeout=APP_WAKE_CHECK_LOCK_SECONDS):
            return True
        try:
            return self.prune_app_wakes()
        finally:
            self.lock.release()

    def request_app_wake(self, login, app):
        return self.request_admitted_wake(login, app, 'app-wake')

    def request_typing_warmup(self, source):
        """ADR 0183: a bounded hint, with no draft, model, or active-work change."""
        from workspaces.typing_warmup_contract import WARMUP_SECONDS, WARMUP_PURPOSE
        current = self.source.session(source['session_digest'])['payload']
        if (current['owner'] != self.owner.fields() or current['owner'] != source['owner']
                or current['permission_revision'] != source['permission_revision']):
            raise ProviderDenied('Warm-up sign-in unavailable.')
        if not self.persistent or not self.lock.acquire(blocking=False):
            return 'skipped'
        try:
            if self.prune_app_wakes():
                return 'pending'
            now = time.monotonic()
            if now - getattr(self, 'typing_warmup_at', -float('inf')) < WARMUP_SECONDS:
                return 'skipped'
            state = self.computer.inspect(self.owner)
            if state['state'] != 'stopped':
                return 'skipped'
            with closing(self.queue()) as queue:
                row = queue.workspace(self.owner.fields())
                queued = queue.queued_turn_record(self.owner.fields())
                if row is not None and row['slot'] is not None or queued is not None:
                    return 'skipped'
            self.typing_warmup_at = now
            return self.request_admitted_wake(current,
                {'purpose': WARMUP_PURPOSE, 'deadline': now + WARMUP_SECONDS}, WARMUP_PURPOSE)
        finally:
            self.lock.release()

    def request_files_start(self, login):
        """ADR 0185 amendment: start a stopped computer for Files with no desktop or model.

        One admitted wake with the closed ``files-start`` purpose. It takes no
        desktop control slot, never restarts a running computer, and never
        preempts or joins queued or active work: that work starts the computer
        itself. The result is ``queued``, ``pending``, or ``running``."""
        from workspaces.workspace_file_contract import FILES_START_PURPOSE, FILES_START_SECONDS
        current = self.source.session(login['session_digest'])['payload']
        def refused(message, reason):
            # The Files edge logs this closed class (an internal issue of 2026-10-21).
            denied = ProviderDenied(message)
            denied.reason = reason
            return denied
        if current['owner'] != self.owner.fields() or current['owner'] != login['owner']:
            raise refused('Files start sign-in unavailable.', 'start-sign-in')
        if not self.persistent:
            # Without a held session the woken generation would end at once.
            raise refused('Files start unavailable.', 'start-not-held')
        if not self.lock.acquire(timeout=APP_WAKE_REQUEST_LOCK_SECONDS):
            raise refused('Files start is busy.', 'start-busy')
        try:
            if self.prune_app_wakes():
                return 'pending'
            state = self.computer.inspect(self.owner)
            if state['state'] == 'running':
                return 'running'
            with closing(self.queue()) as queue:
                row = queue.workspace(self.owner.fields())
                queued = queue.queued_turn_record(self.owner.fields())
                if row is not None and row['slot'] is not None or queued is not None:
                    return 'pending'
            if state['state'] != 'stopped':
                raise refused('Files start requires a stopped computer.', 'start-not-stopped')
            return self.request_admitted_wake(current, {
                'purpose': FILES_START_PURPOSE, 'deadline': time.monotonic() + FILES_START_SECONDS},
                FILES_START_PURPOSE)
        finally:
            self.lock.release()

    def reject_expired_typing_warmup(self, turn, context):
        """A lost volatile wake marker must never become a model turn on recovery.

        This applies to a typing warm-up and to a Files start (ADR 0185 amendment)."""
        from workspaces.typing_warmup_contract import WARMUP_PURPOSE
        from workspaces.workspace_file_contract import FILES_START_PURPOSE
        workspace = UUID(self.owner.fields()['workspace'])
        purpose = next((each for each in (WARMUP_PURPOSE, FILES_START_PURPOSE)
                        if context['conversation'] == str(uuid5(workspace, each))), None)
        if purpose is None:
            return False
        with self.lock:
            wake = self.wakes().get(turn)
            if (isinstance(wake, dict) and wake.get('purpose') == purpose
                    and wake.get('deadline', 0) > time.monotonic()):
                return False
            with closing(self.queue()) as queue:
                queue.reject_queued(self.owner.fields(), turn, context)
            self.wakes().pop(turn, None)
            return True

    def wake_lease(self, wake):
        """The key of a start that ``wake`` holds, or None: a wake of this host holds none."""
        return None

    def wake_expired(self, wake):
        """Whether the start that ``wake`` holds has expired."""
        return False

    def wake_keeps_computer(self, wake):
        """Whether ``wake`` never restarts a running computer: a typing warm-up, and a Files start
        (ADR 0185 amendment)."""
        return isinstance(wake, dict) and wake.get('purpose') in ('typing-warmup', 'files-start')

    def wake_timeout(self, wake, timeout):
        """The preparation wait of ``wake``: ``timeout``, which a held start can shorten or refuse."""
        return timeout

    def wake_holds_start(self):
        """Whether a wake holds a start, which keeps an idle session."""
        return False

    def start_deadline(self, lease, warmup_deadline):
        """The deadline of a first start: the warm-up deadline of a wake, or None."""
        return warmup_deadline

    @staticmethod
    def wake_refusal(name):
        """The refusal text ``name`` (``expired``, ``restart``) of a wake."""
        return WAKE_REFUSALS[name]

    def release_wake(self, turn, lease):
        """End the start that the wake of ``turn`` holds (``wake_lease``) when it cannot start."""

    def end_waiting_wake(self, turn, context, lease):
        """A wake that waited while the member started the desktop; here it stays queued."""

    def request_admitted_wake(self, login, app, purpose):
        """Queue one wake under the owner's live sign-in; a pending wake is reused.

        ``login`` is the chat edge's last resolved sign-in for this owner. It is
        resolved again here, so a signed-out or changed login wakes nothing."""
        source = self.source.session(login['session_digest'])['payload']
        if source['owner'] != self.owner.fields():
            raise ProviderDenied('App wake sign-in unavailable.')
        if not self.lock.acquire(timeout=APP_WAKE_REQUEST_LOCK_SECONDS):
            raise ProviderDenied('App wake is busy.')
        try:
            if self.prune_app_wakes():
                return 'pending'
            message = str(uuid4())
            self.app_wakes[message] = app
        finally:
            self.lock.release()

        def eligible(owner, action, context, source=source):
            current = self.source.session(source['session_digest'])['payload']
            return current['owner'] == owner and (context is None or (
                context['session_digest'] == current['session_digest']
                and context['permission_revision'] == current['permission_revision']))
        try:
            with closing(WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path), eligible=eligible,
                                            generation=self.admission_generation,
                                            fenced=self.fenced)) as queue:
                queue.enqueue(source['owner'], message, dict(
                    conversation=str(uuid5(UUID(source['owner']['workspace']), purpose)), message=message,
                    bot_version=self.model.bot_version,
                    statement_version=self.model.statement_version(source['owner']),
                    session_digest=source['session_digest'],
                    permission_revision=source['permission_revision']))
        except Exception:
            with self.lock:
                self.app_wakes.pop(message, None)
            raise
        logging.getLogger(__name__).warning('Admitted wake queued: purpose=%s message=%s', purpose, message)
        self.nudge()
        return 'queued'

    def queue(self):
        """The admission queue of this thread. Opening one costs a records binding read, a fleet
        state read and a new connection, so each thread keeps one and reuses it. The controller selection
        marker is checked again on each use, so a changed selection still refuses; each transaction keeps
        its own fleet row check. The queue holds no connection between transactions."""
        local = self.__dict__.setdefault('_thread_queues', threading.local())
        cached = getattr(local, 'queue', None)
        if cached is not None and cached[0] is self.controller and cached[1] == self.path:
            self.controller.check_selection()
            return _ReusedQueue(cached[2])
        queue = WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path), eligible=lambda *args: False,
            generation=self.admission_generation, fenced=self.fenced)
        local.queue = (self.controller, self.path, queue)
        return _ReusedQueue(queue)

    def desktop_coexistence(self, claim):
        """Observe one active user desktop before admitting a safe bot channel."""
        if (claim.get('owner') != self.owner.fields()
                or claim.get('kind') != 'bot'
                or claim.get('channel_class') != 'coexisting'):
            return False
        try:
            state = self.computer.inspect(self.owner)
            if (state.get('state') != 'running'
                    or state.get('boot_mode', 'desktop') != 'desktop'
                    or state.get('generation') != claim.get('generation')):
                return False
            status = self.computer.window(state, 'status')
        except (ProviderDenied, OSError):
            return False
        return (status.get('active') is True
                and status.get('mode') == 'user-interactive'
                and status.get('owner') == claim['owner']
                and status.get('generation') == claim['generation'])

    def record_coexisting_use(self, claim):
        """Retain coexisting bot use before its admission transaction commits."""
        if (claim.get('owner') != self.owner.fields()
                or claim.get('kind') != 'bot'
                or claim.get('channel_class') != 'coexisting'):
            raise ProviderDenied('Invalid bot participation binding.')
        return self.computer.record_joined_run(
            self.owner, claim['generation'], claim['slot'])

    def current(self, claim):
        record = self.deferred_turn(claim)
        deferred = record is not None
        if deferred and record['attaching']:
            # This host boots the generation of this claim now, and the boot holds the lock of the computer's
            # journal. A grant renewal that waited for it could outlive the grant when the boot takes long.
            # The queue still decides below, and the boot itself refuses a generation that changed before it.
            state = {'state': 'starting', 'generation': claim['generation']}
        else:
            state = self.computer.inspect(self.owner)
        window = getattr(self.turn_of(claim), 'window', None)
        if window is None or (not deferred and (
                state['state'] != 'running' or state['generation'] != claim['generation'])) or (
                deferred and claim['generation'] not in (state['generation'], state['generation'] + 1)):
            logging.getLogger(__name__).warning(
                'Bot placement changed: generation=%s current_generation=%s state=%s window_present=%s',
                claim['generation'], state['generation'], state['state'], window is not None)
            return False
        try:
            with closing(self.queue()) as queue:
                row = queue.bot_channel(claim['owner'], claim['slot'])
                turn = queue.turn_record(claim['owner'], self.claim_turn(claim, queue))
                if (row is None or row['slot'] != claim['slot']
                        or turn is None or turn['state'] != 'admitted'):
                    logging.getLogger(__name__).warning(
                        'Bot admission changed: generation=%s', claim['generation'])
                    return False
            if deferred:
                return True
            if claim.get('channel_class') == 'coexisting':
                return window.get('channel_class') == 'coexisting'
            status = self.computer.window(state, 'status')
            return status['active'] is True and status['window'] == window['window']
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning(
                'Bot current authority unavailable: generation=%s reason=%s',
                claim['generation'], type(exc).__name__)
            return False

    def browser_turn(self, claim):
        """The generation a run's browser tool service binds to (ADR 0030).

        Only trusted host state: the guardian socket, the jail's vsock, the
        generation hostname stores and the current window. Absent any of them
        the fixture offers no browser tool.
        """
        window = getattr(self.turn_of(claim), 'window', None)
        if (not getattr(self.model, 'browser_tools', False) or window is None
                or self.deferred_turn(claim) is not None):
            return {}
        sources = self.browser_sources(claim)
        if sources is None:
            return {}
        state = self.computer.inspect(self.owner)
        # ADR 0110 (2026-11-14): a run beside the member's desktop shares its browser under the input lock.
        # A desktop boot may record no boot mode; desktop_coexistence reads it the same way.
        shared = (claim.get('channel_class') == 'coexisting' and window.get('channel_class') == 'coexisting'
                  and state.get('boot_mode', 'desktop') == 'desktop')
        if state.get('generation') != claim['generation'] or (state.get('boot_mode') != 'automated' and not shared):
            return {}
        browser_state = {'owner': state['owner'], 'generation': state['generation']}
        if isinstance(state.get('image'), str):
            # The authenticated image label names the guest relay's browser
            # features; without it the run gets the original five tools.
            browser_state['image'] = state['image']
        computer = self.browser_computer(claim, state, window, sources)
        if computer is None:
            return {}
        return {'browser': {
            'state': browser_state, **computer,
            'window': window.get('window'), 'dispatch': 'fixture-dispatch',
            **({'shared': True} if shared else {}),
            # ADR 0239: the run's admission slot, which a tool kind can check for its own calls.
            **({'run_slot': claim['slot']} if isinstance(claim.get('slot'), str) else {})}}

    def browser_sources(self, claim):
        """The hostname stores of this host's computer that a run's browser tool service reads, or None."""
        egress = self.computer.hostname_egress
        lifecycle = getattr(egress, 'lifecycle', egress)
        policies = getattr(lifecycle, 'store', None)
        bindings = getattr(lifecycle, 'binding_store', None)
        records = getattr(lifecycle, 'hostname_records', None)
        if policies is None or bindings is None or records is None:
            return None
        return lifecycle, policies, bindings, records

    def browser_computer(self, claim, state, window, sources):
        """The computer fields of a run's browser tool service, from ``browser_sources``, or None."""
        from workspaces.hostname_egress_runtime import generation_context
        lifecycle, policies, bindings, records = sources
        return {'guard_socket': str(self.computer.guard_socket(state)),
                'vsock': str(self.computer.jail(state) / 'browser.vsock'),
                'hostname': {'policies': str(policies.path.resolve()), 'bindings': str(bindings.path.resolve())},
                # The service reads these stores through the world's protected channel.
                'hostname_records': records, 'hostname_context': generation_context(state, lifecycle.mode)}

    def defer(self, claim):
        """Return the generation a turn would boot, or None to prepare it now (ADR 0243).

        The model decides whether the turn can begin with no guest; the host
        decides whether the computer is stopped and has no other owner.
        """
        generation = self.deferral(claim)
        if generation is not None:
            self.host_turn(claim).deferred = {'slot': claim['slot'], 'generation': generation, 'attaching': False}
        return generation

    def deferral(self, claim):
        """The generation defer() would name for this claim, with no effect.

        The dispatch tick asks this before it waits for startup capacity.
        """
        defers = getattr(self.model, 'defers', None)
        # A room turn defers too; its fresh workspace was fenced unstarted at first use.
        # ADR 0292: a room turn that may run a skill helper boots its computer up front, on the
        # ordinary preparation path; the helper needs that computer anyway.
        if (getattr(self, 'room_turn_helpers', False) or not callable(defers)
                or any(turn.deferred is not None for turn in (self.turns or {}).values())
                or self.external_lifecycle()
                or claim.get('channel_class') == 'coexisting' or claim['slot'] in self.wakes()
                or self.__dict__.get('turn_waits', {}).get(
                    (claim.get('context') or {}).get('message'), {}).get('boots')):
            return None
        state = self.computer.inspect(self.owner)
        if state.get('state') != 'stopped' or state.get('last_fenced_generation', 0) < 1:
            return None
        from workspaces.image_tool_catalog import turn_tool_catalog
        try:
            # A deferred turn takes its tool table and its guest features from the pinned image. A backend
            # that selects a different image for the next boot (``boot_image_for``) starts its turn with the computer.
            selects = getattr(getattr(self.computer, 'backend', None), 'boot_image_for', None)
            if callable(selects):
                from workspaces.image_features import system_image
                if system_image(selects(state)) != system_image(self.computer.image_revision):
                    return None
            if turn_tool_catalog(self.computer.ROOT_SHA) is None or defers(claim) is not True:
                return None
        except Exception as exc:
            # This is an optimisation, so a failed check leaves an ordinary turn.
            logging.getLogger(__name__).warning('Turn deferral unavailable: %s', type(exc).__name__)
            return None
        return state['generation'] + 1

    def deferred_turn(self, claim):
        """The deferred record of exactly this claim, or None."""
        record = getattr(self.turn_of(claim), 'deferred', None)
        if (record is None or record['slot'] != claim.get('slot')
                or record['generation'] != claim.get('generation')):
            return None
        return record

    def canceled_by_member(self, queue, claim):
        """Whether a member canceled this turn. Stopping the run ends its worker as a failure,
        and that failure can be stored first, so the turn's end is the cancel."""
        turn = queue.turn_record(claim['owner'], self.claim_turn(claim, queue))
        return turn is not None and turn['state'] == 'canceling'

    def settle_failed_turn(self, claim, turn, detail, exc, *, context=None):
        """The end of a turn whose dispatch raised. A member's Stop retires the run, so the worker's
        next step is refused; that is the cancel, not a failure. The cancellation replaces the host's report
        as the turn's end, and no worker failure line, traceback or failure count is kept. Returns the code
        of the cancel's stored end, or None for a failure, which is logged with its traceback, as before."""
        canceled = None
        try:
            with closing(self.queue()) as queue:
                queue.record_failure(self.owner.fields(), turn, detail)
                if claim is None and context is not None:
                    # A turn that failed before broker().dispatch() acquired it (for example first_boot)
                    # must leave the queue with its diagnostic, instead of staying queued to retry on the next tick.
                    queue.reject_queued(self.owner.fields(), turn, context)
                turn_state = self.turn_of(claim)
                attach_canceled = turn_state is not None and turn_state.attach_canceled
                if turn_state is not None:
                    turn_state.attach_canceled = False
                if claim is not None and (attach_canceled or self.canceled_by_member(queue, claim)):
                    canceled = queue.confirm_cancellation(self.owner.fields(), turn) or 'canceled-by-member'
                    # The worker has exited, so release can keep the computer.
                    self.host_turn(claim).completed = True
        except Exception:
            logging.getLogger(__name__).exception('Could not record turn diagnostic.')
        if canceled is not None:
            logging.getLogger(__name__).info('Agent turn stopped: turn=%s end=%s', turn, canceled)
            return canceled
        line = getattr(exc, 'worker_failure', None)
        if isinstance(line, str):
            logging.getLogger(__name__).warning('%s', line)
        logging.getLogger(__name__).error('Agent dispatch failed.', exc_info=exc)
        self.failures.append(f'{type(exc).__name__}: {str(exc)[:256]}')
        self.failures[:] = self.failures[-32:]
        return None

    def connect_deferred(self, claim):
        """Open the window and guest channel after attach booted the computer."""
        state = self.computer.inspect(self.owner)
        if self.deferred_turn(claim) is None or state.get('generation') != claim['generation']:
            raise ProviderDenied('Deferred turn no longer owns the host slot.')
        turn = self.host_turn(claim)
        control = turn.channel  # The worker holds its own copy of this end.
        try:
            self.open_turn_window(claim, state, self.turn_run_seconds(claim))
        finally:
            # Only after the window is open: a grant renewal asks ``current`` at any moment, and one that found
            # neither the deferred record nor a window was refused and ended the renewals of the turn.
            turn.deferred = None
        # The worker declared the browser tools at its start. Their service needs this guest.
        bind_browser = getattr(turn.run, 'bind_browser', None)
        browser = self.browser_turn(claim).get('browser') if callable(bind_browser) else None
        if browser is not None:
            try:
                bound = bind_browser(browser)
            except ProviderDenied as exc:
                # A refused binding, as a missing one, leaves the run without browser
                # tools; the turn goes on, and the browser stays closed.
                logging.getLogger(__name__).warning('Deferred browser tools refused: generation=%s detail=%s',
                                                    claim['generation'], str(exc)[:160])
                bound = None
            if bound is None:
                # The run's browser calls answer that the browser is not available; the launcher logs why.
                logging.getLogger(__name__).warning(
                    'Deferred browser tools unavailable: generation=%s', claim['generation'])
        self.connect_guest(claim, state)
        control.close()

    def wait_deferred_capacity(self, claim):
        """Wait, bounded, until the computer of a deferred turn would fit, before its boot is admitted.
        No lock is held, so a member's Stop ends the wait. The boot's own checks decide after it."""
        check = getattr(self.computer, 'check_startup_capacity', None)
        context = claim.get('context') or {}
        deadline, evictions = time.monotonic() + DEFERRED_CAPACITY_WAIT_SECONDS, 0
        while callable(check) and time.monotonic() < deadline and not self.host_turn(claim).run.retired:
            try:
                check(self.owner)
                return
            except StartupCapacityUnavailable:
                if evictions < MAKE_ROOM_MAX_EVICTIONS and self.try_make_room(
                        interactive=context.get('background') is not True, turn_id=context.get('message')):
                    evictions += 1
                    continue
            with closing(self.queue()) as queue:
                turn = queue.turn_record(claim['owner'], self.claim_turn(claim, queue))
            if turn is None or turn['state'] != 'admitted':
                return
            time.sleep(0.5)

    def boot_deferred(self, claim):
        self.wait_deferred_capacity(claim)
        dispatcher = self.dispatch_broker()
        try:
            dispatcher.attach(deepcopy(claim))
            self.host_turn(claim).run.authorize()
        finally:
            self.close_dispatcher(dispatcher)

    def serve_attach(self, claim, control):
        """Answer a deferred turn's one request for a computer (ADR 0243).

        The worker sends one byte and names nothing. The claim comes from host
        memory, and stop() refuses while the boot runs, so a retired run cannot
        start a computer. The channel moves by descriptor: the host never
        relays guest bytes. The lock is not held during the boot.
        """
        with closing(control):
            try:
                if control.recv(1) != b'A':
                    return
                with self.lock:
                    record = self.deferred_turn(claim)
                    turn = self.turn_of(claim)
                    if record is None or record['attaching'] or turn.run is None or turn.run.retired:
                        raise ProviderDenied('Deferred turn no longer owns the host slot.')
                    record['attaching'] = True
                try:
                    self.boot_deferred(claim)
                    socket.send_fds(control, [b'K'], [turn.channel.fileno()])
                finally:
                    record['attaching'] = False
            except Exception as exc:
                # And a refusal's own text, which the host writes and which names no content (as an internal issue).
                logging.getLogger(__name__).warning(
                    'Deferred boot failed: generation=%s reason=%s detail=%s', claim['generation'], type(exc).__name__,
                    self.refusal_detail(exc))
                # The boot's own admission check is what stops a canceled turn.
                with closing(self.queue()) as queue:
                    turn = queue.turn_record(claim['owner'], self.claim_turn(claim, queue))
                self.host_turn(claim).attach_canceled = turn is not None and turn['state'] == 'canceling'
                try:
                    control.sendall(b'N')
                except OSError:
                    pass

    def generation(self, owner):
        if owner != self.owner.fields():
            raise ProviderDenied('Workspace not found.')
        # A deferred turn names the generation that its first guest call boots (ADR 0243).
        for turn in (self.turns or {}).values():
            if turn.deferred is not None:
                return turn.deferred['generation']
        state = self.computer.inspect(self.owner)
        return state.get('last_fenced_generation', 0) if state['state'] == 'stopped' else state['generation']

    def prepare(self, claim):
        started = time.monotonic()
        phases = {}

        def phase(name):
            phases[name] = round(time.monotonic() - started - sum(phases.values()), 3)
        state = self.computer.inspect(self.owner)
        # ADR 0243: the boot must produce the generation that the grant names.
        if self.deferred_turn(claim) is not None and (
                state.get('state') != 'stopped' or state['generation'] + 1 != claim['generation']):
            raise ProviderDenied('Deferred generation conflicts.')
        state, resumed = self.resumed_start(claim, state)
        wake = self.wakes().get(claim.get('slot'))
        keeps_computer = self.wake_keeps_computer(wake)
        typing = isinstance(wake, dict) and wake.get('purpose') == 'typing-warmup'
        def preparation_timeout():
            return self.wake_timeout(wake, PREPARED_WAIT_SECONDS)
        preparation_timeout()
        if (keeps_computer and state['state'] == 'running'
                and state.get('boot_mode', 'desktop') != 'automated'):
            raise ProviderDenied(self.wake_refusal('restart'))
        if state['state'] not in ('stopped', 'running'):
            from workspaces.denials import diagnostic
            denied = ProviderDenied('Workspace recovery is required before bot preparation.')
            denied.diagnostic = diagnostic('computer-recovery-required')
            raise denied
        coexisting = claim.get('channel_class') == 'coexisting'
        if coexisting:
            if not self.desktop_coexistence(claim):
                raise ProviderDenied('Coexisting desktop generation is unavailable.')
        elif state['state'] == 'running' and state.get('boot_mode', 'desktop') != 'automated':
            # The initial demo desktop can be running before any user attaches.
            # Only this exact admitted bot slot may retire its old generation.
            with closing(self.queue()) as queue:
                row = queue.workspace(self.owner.fields())
                turn = (queue.turn_record(self.owner.fields(), self.claim_turn(claim, queue))
                        if claim.get('slot') is not None else None)
                if (claim.get('owner') != self.owner.fields() or claim.get('kind') != 'bot'
                        or state['generation'] != claim.get('generation')
                        or state.get('boot_mode', 'desktop') != 'desktop'
                        or row is None or row['kind'] != 'bot'
                        or row['slot'] != claim.get('slot')
                        or row['generation'] != claim.get('generation')
                        or turn is None or turn['state'] != 'admitted'):
                    raise ProviderDenied('Incompatible generation is not owned by this bot admission.')
            previous = state['generation']
            self.stop_generation(previous)
            state = self.computer.inspect(self.owner)
            if (state['state'] != 'stopped'
                    or not self.computer.retirement_confirmed(state, previous)):
                raise ProviderDenied('Incompatible generation retirement remains unconfirmed.')
            phase('stop')
        if state['state'] == 'stopped':
            # Retirement includes the old 30-second lease plus its clock margin.
            # An immediate desktop-to-chat handoff must wait through that bound.
            self.wait_prepared(state, timeout=preparation_timeout())
            preparation_timeout()
            phase('prepared')
            state = self.boot_prepared_waiting(claim, state)
            phase('boot')
            self.generations.append(state)
            booted = True
        else:
            booted = resumed
        if not coexisting and state.get('boot_mode') != 'automated':
            raise ProviderDenied('Bot preparation requires an exclusive automated generation.')
        joined = (not coexisting and self.persistent and self.session is not None
                  and self.session['generation'] == state['generation'])
        # A model without a signature (a recovery attach, a fixture) declares no
        # tool-bearing state, and its held sessions are never ended for it.
        signature = (self.model.session_signature(self.owner.fields())
                     if self.persistent and callable(getattr(self.model, 'session_signature', None)) else None)
        if not booted:
            # ADR 0121: a pure hostname widening acknowledged since the last
            # turn takes effect here, at the dispatch boundary, in the same
            # generation. A failed adoption fences the network, which the
            # network-fenced check below then reads.
            self.adopt_network(state)
        stale = None
        if joined and self.session.get('tools', signature) != signature:
            stale = 'tools-changed'
        elif joined and self.session.get('policy_deadline') is not None and (
                self.session['policy_deadline'] - time.monotonic() < MIN_RUN_SECONDS + POLICY_HOLD_MARGIN_SECONDS):
            # The generation's pinned hostname policy expires before the shortest
            # run could finish; the supervisor would fence it mid-turn (four turns
            # died that way on 2026-09-18, each exactly ten minutes after its
            # session started).
            stale = 'policy-expiry'
        elif joined and (
                self.session['started'] + BOT_SESSION_SECONDS - time.monotonic()
                < MIN_RUN_SECONDS + POLICY_HOLD_MARGIN_SECONDS):
            # A turn that joins a held session near its 4-hour bound
            # would inherit only the remaining seconds; end the session and
            # boot a fresh generation instead.
            stale = 'session-bound'
        elif not coexisting and not booted and self.network_fenced(state):
            # The node fenced this generation's network after a policy change
            # (a widening or a restriction) and a fenced generation never
            # reopens (ADR 0067). Joining it would run the turn with no
            # egress at all (iterations 452 and 455, 2026-10-01); the turn
            # boots a fresh generation, whose network the node starts under
            # the current acknowledged policy or refuses.
            stale = 'network-fenced'
        if stale is not None and keeps_computer:
            raise ProviderDenied(self.wake_refusal('restart'))
        if stale is not None and (claim.get('channel_class') == 'parallel' or self.other_turns(claim.get('slot'))):
            # ADR 0300: ending the session would end the turns that run in it.
            raise ProviderDenied('Turns of other agents use this computer.')
        if stale is not None:
            # The held guest was declared with a tool table that no longer applies
            # (a connector grant revoked between turns, say), its policy is
            # about to expire, or its network was fenced. Dispatching into it ends in the guest refusing or
            # losing the turn; end the session first and boot a fresh generation
            # for this turn instead.
            logging.getLogger(__name__).warning(
                'Bot session ended: generation=%s reason=%s', state['generation'], stale)
            previous = state['generation']
            self.stop_generation(previous)
            self.session = None
            state = self.computer.inspect(self.owner)
            if state['state'] != 'stopped' or not self.computer.retirement_confirmed(state, previous):
                raise ProviderDenied('Bot session retirement remains unconfirmed.')
            phase(stale)
            self.wait_prepared(state, timeout=PREPARED_WAIT_SECONDS)
            state = self.boot_prepared_waiting(claim, state)
            phase('boot')
            self.generations.append(state)
            joined = False
        if not coexisting and self.persistent and not joined:
            # A running automated generation this host did not start (a restart)
            # is a session too, bounded from now.
            self.session = {'generation': state['generation'], 'started': time.monotonic(),
                            'idle_since': time.monotonic(), 'qualified': False, 'tools': signature,
                            'policy_deadline': self.policy_deadline(state)}
            if typing:
                from workspaces.typing_warmup_contract import WARMUP_SECONDS
                self.session['warmup_deadline'] = time.monotonic() + WARMUP_SECONDS
        if joined:
            self.wake_memory(state['generation'])  # Before the guest receives anything of this turn.
        if self.session is not None and not typing:
            self.session.pop('warmup_deadline', None)
        probe = None
        if self.qualify_network and not (joined and self.session['qualified']):
            probe = self.model.guest_network_probe()
        # ADR 0246 slice 2: the computer host runs the fixed preparation programs. Without guest
        # tools the bot is text-only: Hermes's local toolsets stay off and only host-served tools reach the
        # model. A room turn (ADR 0133) is text-only whatever the launcher offers.
        self.computer.prepare_guest(state, text_only=not self.guest_local_tools, network_probe=probe)
        if probe is not None and self.session is not None:
            self.session['qualified'] = True
        phase('hermes')
        logging.getLogger(__name__).warning(
            'Bot preparation ready: generation=%s seconds=%.3f network_qualification=%s session=%s phases=%s',
            state['generation'], time.monotonic() - started, self.qualify_network,
            'joined' if joined else 'started' if self.persistent else 'none',
            json.dumps(phases, separators=(',', ':')))
        if self.persistent and not joined:
            self.log_computer_use('started', 'boot')
        return state['generation']

    def turn_run_seconds(self, claim):
        """ADR 0024 amendment 2026-10-04: the run time of the model this turn
        resolves to, read once from the trusted model selection at admission.
        The default applies when the model or its answer is unavailable; the
        worker then reports any selection failure itself.

        ADR 0316 amendment of 2026-12-20: an attempt of a background job runs up to the platform maximum, and not
        past the job's run time; its worker pauses before that end when the job goes on."""
        job = self.turn_job(claim)
        if job is not None:
            from workspaces.dispatch_queue import job_deadline
            from workspaces.model_protocol import MAX_RUN_SECONDS
            return int(min(MAX_RUN_SECONDS, max(JOB_ATTEMPT_FLOOR_SECONDS,
                                                job_deadline(job, job['paused']) - time.time())))
        reader = getattr(self.model, 'turn_run_seconds', None)
        if not callable(reader):
            return DEFAULT_RUN_SECONDS
        try:
            return run_seconds_checked(reader(claim['owner']))
        except (ProviderDenied, OSError, KeyError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).warning(
                'Bot run seconds default: generation=%s reason=%s', claim.get('generation'), type(exc).__name__)
            return DEFAULT_RUN_SECONDS

    def turn_job(self, claim):
        """ADR 0316: the job record of the turn that ``claim`` serves, or None. The claim's message is its turn."""
        turn = (claim.get('context') or {}).get('message') if isinstance(claim, dict) else None
        if turn is None:
            return None
        try:
            with closing(self.queue()) as queue:
                return queue.turn_job(claim['owner'], turn)
        except ProviderDenied:
            return None

    def resumed_start(self, claim, state):
        """The journal ``state`` and whether a start that began elsewhere was resumed: never here."""
        return state, False

    def preparation_link(self, claim, state):
        """Whether a part outside this host owns the preparation of ``claim`` (never here), and whether the journal
        ``state`` links to it: its last command is the claim's preparation command."""
        return False, state.get('last_command') == str(self.preparation_command(claim))

    def check_started(self, state):
        """Check the journal ``state`` of the computer before a turn launches."""

    def refusal_detail(self, exc):
        """The detail of a refused deferred boot for the host log: the text of a ProviderDenied only."""
        return str(exc)[:160] if isinstance(exc, ProviderDenied) else ''

    def launch(self, claim):
        state = self.computer.inspect(self.owner)
        self.check_started(state)
        run_seconds = self.turn_run_seconds(claim)
        deferred = self.deferred_turn(claim) is not None
        turn = self.host_turn(claim)
        if deferred:
            # The grant needs a bound. The real window opens at attach.
            bound = time.monotonic() + run_seconds + 1
            turn.window = {'window': None, 'deadline': bound, 'window_deadline': bound}
        elif self.open_turn_window(claim, state, run_seconds):
            return {'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']}
        self.publish_run(claim, state, run_seconds)
        if deferred:
            turn.run.authorize()
            turn.run.deferred = True
            turn.channel, control = socket.socketpair()
            turn.run.deferred_image = self.computer.ROOT_SHA
            turn.run.deferred_revision = self.computer.image_revision
            self.model.serving_images[turn.channel] = self.computer.image_revision
            threading.Thread(target=self.serve_attach, args=(deepcopy(claim), control), daemon=True).start()
            return {'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']}
        return self.connect_guest(claim, state)

    def open_turn_window(self, claim, state, run_seconds):
        """Open the turn's guest window. True means that an app wake needs no run."""
        turn = self.host_turn(claim)
        if claim.get('channel_class') == 'coexisting':
            if not self.desktop_coexistence(claim):
                raise ProviderDenied('Coexisting desktop generation is unavailable.')
            bound = self.computer.window(state, 'bind', slot=claim['slot'], generation=claim['generation'])
            window = bound.get('window') if isinstance(bound, dict) else None
            if bound != {'bound': True, 'slot': claim['slot'], 'generation': claim['generation'],
                         'kind': 'bot', 'window': window} or type(window) is not str:
                raise ProviderDenied('Coexisting bot channel binding is unavailable.')
            # ADR 0110 (2026-11-14): the run shares the member's window, one browser step at a time.
            turn.window = {
                'window': window, 'deadline': time.monotonic() + run_seconds + 1,
                'window_deadline': time.monotonic() + run_seconds + 1,
                'channel_class': 'coexisting',
            }
        elif self.persistent:
            # The generation is held between turns and follows the owner's
            # leases up to the session bound. A configured hostname policy
            # gives this hold one generation-bound window; without it the
            # existing default-deny packet policy remains.
            if self.session is None or self.session['generation'] != state['generation']:
                raise ProviderDenied('Bot session is not prepared for this generation.')
            turn.window = self.computer.window(state, 'hold', seconds=max(
                0.0, self.session['started'] + BOT_SESSION_SECONDS - time.monotonic()))
            if claim['slot'] in self.wakes():
                # ADR 0138: the generation is held for an app; no run, grant, or guest channel.
                logging.getLogger(__name__).warning(
                    'App wake held: generation=%s app=%s', state['generation'], self.wakes()[claim['slot']])
                return True
        else:
            turn.window = self.computer.window(state, 'open', seconds=run_seconds + 45)
        logging.getLogger(__name__).warning(
            'Bot window %s: generation=%s remaining_seconds=%.3f',
            'held' if self.persistent else 'opened', state['generation'],
            turn.window['deadline'] - time.monotonic())
        return False

    def publish_run(self, claim, state, run_seconds):
        """Publish the turn's grant. A deferred turn does this before any guest exists."""
        started = time.monotonic()
        from workspaces.node_bot_runtime import NodeBotRun
        # The node dispatch claim is a closed shape without the channel
        # class; the host keeps that for its own coexistence decisions
        # (iteration 501: "Unsupported node authority shape.").
        node_claim = {key: claim[key] for key in ('owner', 'generation', 'slot', 'kind', 'context')}
        current = self.current
        if claim.get('channel_class') == 'coexisting':
            # The run checks placement with its closed claim; this host
            # judges it as the coexisting channel it admitted (iteration 502).
            current = lambda value: self.current({**value, 'channel_class': 'coexisting'})
        turn = self.host_turn(claim)
        turn.run = NodeBotRun(node_claim, client=self.node_dispatch, current=current)
        # The run deadline is fixed in the grant's binding for the whole turn: the
        # turn's own bound, within the window's requested cap. The live window
        # deadline opens at the current lease and follows renewals up to that cap,
        # and the grant's thirty-second renewals stop at the live window through
        # ``current``.
        window_cap = turn.window.get('window_deadline', turn.window['deadline']) - time.monotonic() - 1
        if (self.persistent and self.session is not None
                and self.session.get('policy_deadline') is not None and run_seconds > MIN_RUN_SECONDS):
            # A joined generation's pinned hostname policy bounds a longer run;
            # prepare() already left it at least the shortest run.
            run_seconds = min(run_seconds, max(
                MIN_RUN_SECONDS, self.session['policy_deadline'] - time.monotonic() - POLICY_HOLD_MARGIN_SECONDS))
        if run_seconds != DEFAULT_RUN_SECONDS:
            logging.getLogger(__name__).warning(
                'Bot run seconds: generation=%s seconds=%.0f', state['generation'], run_seconds)
        # A barrier that begins between the fresh wait and the last consumer's
        # grant is a lapse, not a denial: the run keeps its record and the
        # launch asks again within the same bound as the wait, so a new turn
        # is not canceled by a restriction landing in that second
        # (advice_drafting, seed 32 on iteration 45, 2026-09-19).
        grant_bound = time.monotonic() + max(0, min(
            FRESH_WAIT_SECONDS, turn.window['deadline'] - time.monotonic() - POLICY_HOLD_MARGIN_SECONDS))
        while True:
            try:
                turn.run.publish(run_deadline=time.time() + max(0, min(run_seconds, window_cap)))
                break
            except ProviderDenied as exc:
                if getattr(exc, 'retryable', False) is not True or time.monotonic() >= grant_bound:
                    raise
                logging.getLogger(__name__).warning('Bot grant waiting: generation=%s %s', state['generation'], exc)
                time.sleep(.5)
        logging.getLogger(__name__).warning(
            'Bot grant published: generation=%s seconds=%.3f remaining_seconds=%.3f',
            state['generation'], time.monotonic() - started,
            turn.window['deadline'] - time.monotonic())

    def connect_guest(self, claim, state):
        """Open the guest channel and hand it to the turn's worker."""
        # The computer host connects the guest worker, locally or as `guest.stream` over the link.
        turn = self.host_turn(claim)
        channel = turn.channel = self.computer.guest_channel(state, claim['slot'])
        # ADR 0230: the image this generation booted, not the current pin,
        # decides whether its guest takes the turn's `mcp_servers`.
        served = getattr(self.model, 'serving_images', None)
        if isinstance(served, weakref.WeakKeyDictionary):
            served[channel] = state.get('image')
        turn.run.authorize()
        return {'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']}

    def stop(self, claim):
        with self.lock:
            with closing(self.queue()) as queue:
                row = (queue.bot_channel(self.owner.fields(), claim['slot'])
                       if isinstance(claim.get('slot'), str) else None)
                if (claim.get('owner') != self.owner.fields() or row is None
                        or row['slot'] != claim.get('slot')
                        or row['generation'] != claim.get('generation')):
                    raise ProviderDenied('Bot no longer owns the host slot.')
            turn = self.turn_of(claim)
            if turn is not None:
                with turn.launch_lock:
                    if turn.run is not None:
                        turn.run.retired = True  # Close local authority without remote waits.
            record = self.deferred_turn(claim)
            if record is not None and record['attaching']:
                # A boot is in flight, so the journal cannot prove anything yet.
                # The claim stays until reconcile asks again.
                raise ProviderDenied('Deferred boot is still in progress.')
            if claim.get('channel_class') == 'coexisting':
                if not self.release(claim):
                    raise ProviderDenied('Coexisting bot channel cleanup remains unconfirmed.')
                return
            # ADR 0300: while other turns run, a turn that ended without completing is released when its
            # grant is retired and its own worker is quiescent; the guest closed its processes. Fencing the
            # generation would end the other turns too, so it is the fallback.
            if (self.session is not None and claim['generation'] == self.session['generation']
                    and (claim.get('channel_class') == 'parallel' or self.other_turns(claim['slot']))
                    and self.release(claim)):
                return
            if (self.session is not None and claim['generation'] == self.session['generation']
                    and turn is not None and turn.completed and self.release(claim)):
                return
            fencing_error, unbooted = None, False
            try:
                # The provider independently rejects this generation if the host
                # journal changes after the durable admission check above.
                current = self.computer.inspect(self.owner)
                target = claim['generation']
                owned, linked = self.preparation_link(claim, current)
                if current['generation'] > target and current.get('state') in ('starting', 'running', 'stopping'):
                    # The successor this run booted at start stands above a
                    # target the start already fenced (ADR 0043: a crashed
                    # run's generation is fenced before the initial boot); the
                    # slot is reconciled and that successor is left alone. Any
                    # other unbound successor is a workspace for recovery.
                    recovered = (self.generations and current['generation'] == self.generations[0]['generation']
                                 and current.get('last_fenced_generation', 0) >= target)
                    if not recovered and (not linked or current.get('last_fenced_generation', 0) < target):
                        raise ProviderDenied('Unbound successor requires workspace recovery.')
                    if linked:
                        target = current['generation']
                elif linked and current.get('state') == 'stopped':
                    target = max(target, current.get('last_fenced_generation', 0))
                unbooted = not owned and self.unbooted(claim, current)
                if not unbooted and (owned or current.get('last_fenced_generation', 0) < target):
                    self.stop_generation(target, wait=not owned)
                if self.session is not None and self.session['generation'] <= target:
                    self.session = None
                if not owned and target != claim['generation'] and not self.computer.retirement_confirmed(
                        self.computer.inspect(self.owner), target):
                    raise ProviderDenied('Prepared bot generation retirement remains unconfirmed.')
            except Exception as exc:
                fencing_error = exc
            # Replacement controllers have no in-memory node run.
            # Retire every durable grant even if host fencing failed. Conversely,
            # a lost consumer must never delay the emergency host fence above.
            retired = self.retire_consumers(claim['slot'])
            settled = self.model.quiescent(self.owner, run=claim['slot']) if fencing_error is None and retired else False
            if fencing_error is None and retired and settled and self.external_lifecycle():
                try:
                    self.stop_generation(target)
                except Exception as exc:
                    fencing_error = exc
            if fencing_error is not None or not retired or not settled:
                raise ProviderDenied('Bot effects or model cleanup remain unconfirmed.') from fencing_error
            if unbooted and getattr(self, 'room_turn', False):
                # A room turn that started no computer ends here, so its workspace can go.
                # It is not `released`: a released slot answers `fenced` without the unbooted receipt.
                self.room_turn_ended = True
            self.forget_turn(claim['slot'])

    def retirement_targets(self):
        return ({'socket': str(self.node_dispatch.path), 'uid': self.node_dispatch.server_uid},)

    def retire_consumers(self, slot):
        """Ask every consumer to retire ``slot``; true only if each one confirmed.

        Every consumer is asked even after one fails, so one lost consumer
        never leaves another holding the run's grant.
        """
        retired = True
        for target in self.retirement_targets():
            try:
                if rpc(target['socket'], {'action': 'retire', 'run': slot}, expected_uid=target['uid']) is not True:
                    retired = False
            except (ProviderDenied, OSError):
                retired = False
        return retired

    def release(self, claim):
        """Retire a completed turn's authority and keep its generation (ADR 0041).

        Every consumer must confirm the run retired and the model worker must be
        quiescent; otherwise the caller fences compute as for any other turn.
        """
        retired = True if claim['slot'] in self.wakes() else self.retire_consumers(claim['slot'])
        turn = self.turn_of(claim)
        if turn is not None:
            turn.close_channel()
        if not retired or not self.model.quiescent(self.owner, run=claim['slot']):
            logging.getLogger(__name__).warning(
                'Bot turn release unconfirmed; fencing the generation: generation=%s', claim['generation'])
            return False
        if claim.get('channel_class') == 'coexisting':
            state = self.computer.inspect(self.owner)
            try:
                closed = self.computer.window(state, 'close', slot=claim['slot'], generation=claim['generation'])
            except (ProviderDenied, OSError):
                return False
            if closed != {'slot': claim['slot'], 'generation': claim['generation'],
                    'kind': 'bot', 'fenced': True}:
                return False
        self.released[claim['slot']] = claim['generation']
        if len(self.released) > 256:
            self.released = dict(list(self.released.items())[-128:])
        if claim.get('channel_class') != 'coexisting' and not self.other_turns(claim['slot']):
            # ADR 0300: the computer is idle only when its last turn ends.
            self.session['idle_since'] = time.monotonic()
            self.session['background'] = self.turn_background(self.claim_turn(claim))
        self.forget_turn(claim['slot'])
        logging.getLogger(__name__).warning(
            'Bot turn released: generation=%s run=%s', claim['generation'], claim['slot'])
        return True

    def retain_provider_timeout(self, claim, error):
        """Offer a proved terminal model timeout to ordinary release checks."""
        from workspaces.denials import RecoverableProviderTimeout
        if (isinstance(error, RecoverableProviderTimeout) and claim is not None
                and self.persistent and self.session is not None
                and self.session['generation'] == claim['generation']):
            self.host_turn(claim).completed = True

    def policy_deadline(self, state):
        """The monotonic moment this generation's pinned hostname policy expires,
        or None without a configured egress policy."""
        lifecycle = self.computer.hostname_egress
        reader = getattr(lifecycle, 'policy_expiry', None) if lifecycle is not None else None
        if not callable(reader):
            return None
        try:
            expires = reader(state, now=int(time.time()))
        except ProviderDenied:
            return None
        if type(expires) is not int:
            return None
        return time.monotonic() + (expires - time.time())

    def adopt_network(self, state):
        """Ask the network owner to adopt a pending pure widening for this
        running generation before the dispatch (ADR 0121). A legacy owner has
        no adoption call. A refusal is logged; the owner fenced the network,
        and the caller's network-fenced check boots a fresh generation. This
        is an application guard; the node network decides and enforces."""
        lifecycle = self.computer.hostname_egress
        adopt = getattr(lifecycle, 'adopt', None) if lifecycle is not None else None
        if not callable(adopt):
            return None
        try:
            result = adopt(state)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                'Bot network adoption refused: generation=%s error=%s', state.get('generation'),
                type(exc).__name__)
            return None
        if result == 'adopted':
            logging.getLogger(__name__).warning(
                'Bot network widened in place: generation=%s', state.get('generation'))
        return result

    def network_fenced(self, state):
        """Whether the network owner reports this running generation's
        network as no longer tracked. The node world answers a policy expiry
        at or before ``now`` for a generation it fenced or never started; an
        offline, legacy, or unavailable answer is not a fence, and the
        generation's own boundary still enforces whatever it holds. This is
        an application guard that only chooses between joining and booting;
        it grants no network authority."""
        lifecycle = self.computer.hostname_egress
        reader = getattr(lifecycle, 'policy_expiry', None) if lifecycle is not None else None
        if not callable(reader):
            return False
        now = int(time.time())
        try:
            expires = reader(state, now=now)
        except ProviderDenied:
            return False
        return type(expires) is int and expires <= now

    def log_computer_use(self, event, reason):
        """One line for the idle timeout replay: it links a stop to the same workspace's next boot.
        The digest names no member, and a generation changes across a stop."""
        workspace = hashlib.sha256(self.owner.fields()['workspace'].encode()).hexdigest()[:12]
        logging.getLogger(__name__).warning('Computer use: workspace=%s event=%s reason=%s', workspace, event, reason)

    def end_session(self, reason, generation=None):
        """Retire the held bot generation: idle, absolute bound, or desktop request."""
        with self.lock:
            state = self.computer.inspect(self.owner)
            target = generation if generation is not None else (
                self.session['generation'] if self.session is not None else None)
            if target is None or state['state'] == 'stopped' or state['generation'] != target:
                if target is not None and state['state'] == 'stopped' and self.external_lifecycle():
                    self.stop_generation(target)
                self.session = None
                return
            if state.get('boot_mode') != 'automated':
                raise ProviderDenied('Only an automated generation is a bot session.')
            with closing(self.queue()) as queue:
                row = queue.workspace(self.owner.fields())
                if row is not None and row['slot'] and row['kind'] == 'bot':
                    raise ProviderDenied('An agent turn is in flight.')
            self.stop_generation(target)
            self.session = None
            if not self.computer.retirement_confirmed(self.computer.inspect(self.owner), target):
                raise ProviderDenied('Bot session retirement remains unconfirmed.')
            logging.getLogger(__name__).warning(
                'Bot session ended: generation=%s reason=%s', target, reason)
            self.log_computer_use('stopped', reason)
        release = getattr(self.model, 'release_idle_reviewers', None)
        if callable(release):
            # Off this thread: the end of a process can take seconds, and this tick may stop other computers.
            threading.Thread(target=release, args=(self.owner.fields()['workspace'],), daemon=True,
                             name='reviewer-release').start()

    def end_room_turn(self, message, failure):
        """ADR 0133: a room turn whose dispatch failed before the model finished
        is closed as unanswered, so the room does not wait for it forever.
        Its fresh workspace ends with it, as after an answered turn: the
        dispatch loop stops a running generation and deletes the disk once no
        slot is held, even when the content service did not close the turn."""
        self.room_turn_ended = True
        target = self.targets['content']
        try:
            rpc(target['socket'], {'action': 'room.ended', 'message': message, 'failure': str(failure)[:64]},
                expected_uid=target['uid'])
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Room turn not closed: message=%s reason=%s', message, exc)

    def retire_room_workspace(self):
        """ADR 0133: a room turn's fresh workspace ends with its turn. Once the
        turn is released and nothing is queued, the held generation is stopped
        and the disk deleted; no browser profile, file, or state of it is kept.
        Returns True once the workspace is gone, so the dispatch loop can end."""
        if (not getattr(self, 'room_turn', False) or getattr(self, 'retired', False)
                or not (self.released or getattr(self, 'room_turn_ended', False))):
            return False
        with self.lock:
            with closing(self.queue()) as queue:
                row = queue.workspace(self.owner.fields())
                if row is not None and row['slot']:
                    return False
            try:
                state = self.computer.inspect(self.owner)
                if state['state'] != 'stopped' or self.external_lifecycle():
                    target = state.get('last_fenced_generation', 0) if state['state'] == 'stopped' else state['generation']
                    self.stop_generation(target)
                    self.session = None
                    state = self.computer.inspect(self.owner)
                self.computer.delete(self.owner, uuid4(), state['generation'])
            except ProviderDenied as exc:
                logging.getLogger(__name__).warning('Room workspace not yet deleted: %s', exc)
                return False
        self.retired = True
        release = getattr(self.model, 'release_workspace', None)
        if callable(release):
            try:
                release(self.owner.fields()['workspace'])
            except Exception as exc:
                logging.getLogger(__name__).warning('Room workspace reviewer not released: %s', exc)
        logging.getLogger(__name__).warning('Room workspace deleted after its turn: workspace=%s',
                                            self.owner.fields()['workspace'][:8])
        return True

    def expire_session(self):
        """Host-enforced session bounds, checked from the dispatch tick."""
        if self.session is None:
            return
        state = self.computer.inspect(self.owner)
        if state['state'] != 'running' or state['generation'] != self.session['generation']:
            self.session = None  # Fenced elsewhere: authority end, recovery, or the desktop.
            return
        now = time.monotonic()
        if now >= self.session.get('warmup_deadline', float('inf')):
            self.end_session('unused-warmup')
        elif now - self.session['started'] >= BOT_SESSION_SECONDS:
            self.end_session('session-bound')
        elif (now - self.session['idle_since'] >= self.idle_bounds()[1]
                and not self.wake_holds_start()):
            logging.getLogger(__name__).warning('Idle stop: generation=%s idle=%.0f pressure=%s background=%s',
                                                self.session['generation'], now - self.session['idle_since'],
                                                NAMES[self.pressure()], self.session.get('background') is True)
            self.end_session('idle')
        elif (self.session.get('policy_deadline') is not None
                and now >= self.session['policy_deadline'] - POLICY_HOLD_MARGIN_SECONDS):
            # Ahead of the egress supervisor's fence at policy expiry: the
            # session ends between turns, with its reason, instead of mid-turn.
            self.end_session('policy-expiry')
        elif not self.held(state):
            # The guardian fenced the hold itself: the owner's authority ended
            # (suspension, logout, a company switch, a lost lease). The guest is
            # already gone; the journal and the session say so now, not at the
            # idle bound. This is asked first, because a fence also stops
            # the guest, and a stop that the owner's login caused is not a loss.
            self.end_session('authority-end')
        elif not self.computer.running(state):
            # The guardian does not see a computer die. Only its cgroup says so.
            self.record_memory_kill(state)
            self.end_session('computer-lost')
        else:
            # docs/editions.md decision 2e: the rest is density, the value of the density extension point. The
            # open edition registers none and never rests a computer.
            from workspaces.extensions import provider
            density = provider('density')
            if density is not None:
                density.rest_if_idle(self, state, now)

    def record_memory_kill(self, state):
        """ADR 0287 rule 4: a lost computer whose cgroup counted an out-of-memory kill is recorded
        with its generation and the host's level, so the operator can see that the kernel acted."""
        counted = self.computer.oom_kills
        kills = counted(state) if callable(counted) else None
        if type(kills) is int and kills > 0:
            logging.getLogger(__name__).error('Computer killed for memory: generation=%s kills=%d pressure=%s',
                                              state.get('generation'), kills, NAMES[self.pressure()])
        return kills

    def density(self):
        """docs/editions.md decision 2e: the backend's ComputerDensity. On a host whose backend names none, the
        density reading of the density extension point (``workspaces.computer_density.host_density``); a commercial
        edition without that value, or whose density lacks a member of ``ComputerDensity``, refuses, and the open
        edition, which registers none, gets ``DeclaredDensity`` with no budget (Green, no rest)."""
        from workspaces.desktop_provider import DesktopBackend
        backend = getattr(self, 'backend', None)
        if isinstance(backend, DesktopBackend):
            return backend.computer_density()
        from workspaces.computer_density import host_density
        return host_density(None, getattr(self, 'level_reader', None))

    def pressure(self):
        """ADR 0287 rule 9: this host's level, from its ComputerDensity; a host may supply its own reader."""
        reader = getattr(self, 'level_reader', None)
        return reader.current() if reader is not None else self.density().level()

    def idle_bounds(self):
        """ADR 0287 rules 6 and 9: the rest and stop bounds of the held session at this host's level.
        A session whose last turn was a background turn has no member waiting. The rest bound is density:
        the open edition's ComputerDensity rests nothing."""
        density = self.density()
        reader = getattr(self, 'level_reader', None)
        level = reader.current() if reader is not None else density.level()
        background = self.session is not None and self.session.get('background') is True
        return density.rest(level, background), (BACKGROUND_STOP_AFTER if background else STOP_AFTER)[level]

    def count_startup_wait(self, turn):
        """ADR 0287 rule 6 measurement: one more tick on which a full startup capacity kept this turn queued."""
        record = self.__dict__.setdefault('turn_waits', {}).get(turn)
        if record is not None:
            record['startup'] += 1

    def log_turn_wait(self, turn, context):
        """ADR 0287 rule 6 measurement: one line for each dispatched turn, with its class, its time
        in this host's queue, and the ticks on which startup capacity was full. Slice 4 (a reserved part for
        member turns) is built only if member turns wait here. Diagnostics only; host memory, so a restarted
        host counts from its first tick."""
        waits = self.__dict__.setdefault('turn_waits', {})
        record = waits.pop(turn, None)
        if len(waits) > 256:
            waits.clear()
        if record is None:
            return
        logging.getLogger(__name__).warning(
            'Turn queue wait: turn=%s class=%s waited=%.1f startup_full=%d', turn,
            'background' if isinstance(context, dict) and context.get('background') is True else 'interactive',
            time.monotonic() - record['seen'], record['startup'])

    def background_waits(self, turn, context):
        """ADR 0287 rule 6: True while a queued background turn waits for memory. Above Green it does not
        start a stopped computer; a running computer takes it at once. After BACKGROUND_WAIT_SECONDS the
        turn fails as computer-busy. The wait is kept in host memory; a restarted host waits again."""
        waiting = self.__dict__.setdefault('background_waiting', {})
        if not isinstance(context, dict) or context.get('background') is not True or self.pressure() == GREEN:
            waiting.pop(turn, None)
            return False
        try:
            if self.computer.inspect(self.owner)['state'] == 'running':
                waiting.pop(turn, None)
                return False
        except (ProviderDenied, OSError, KeyError):
            pass
        now = time.monotonic()
        since = waiting.setdefault(turn, now)
        if now - since < BACKGROUND_WAIT_SECONDS:
            if now - getattr(self, 'background_logged', 0.0) >= 60:
                self.background_logged = now
                logging.getLogger(__name__).warning('Background turn waits: turn=%s waited=%.0f pressure=%s',
                                                    turn, now - since, NAMES[self.pressure()])
            return True
        from workspaces.denials import diagnostic
        with self.lock, closing(self.queue()) as queue:
            queue.reject_queued(self.owner.fields(), turn, context)
            queue.record_failure(self.owner.fields(), turn, diagnostic('computer-busy'))
        waiting.pop(turn, None)
        self.__dict__.setdefault('turn_waits', {}).pop(turn, None)
        logging.getLogger(__name__).warning('Background turn failed: turn=%s reason=computer-busy', turn)
        return True

    def turn_background(self, turn):
        """ADR 0287 rule 6: the class that this host stored on the queued turn; a failed read is interactive."""
        try:
            with closing(self.queue()) as queue:
                return queue.background(self.owner.fields(), turn) is True
        except (ProviderDenied, OSError, KeyError, ValueError):
            return False

    def clear_lost_session(self):
        """A queued turn must not join a dead computer or a session whose
        hold has ended. A turn reaches admission before an idle tick can clear
        them, and end_session refuses after that. Only these two are checked here:
        the other bounds stay with the idle tick, and a warm session still serves
        its turn. False means that the session stays uncleared and the turn waits."""
        if self.session is None:
            return True
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if self.session is None:
                return True
            state = self.computer.inspect(self.owner)
            if state['state'] == 'running' and state['generation'] == self.session['generation']:
                if not self.held(state):
                    self.end_session('authority-end')
                elif not self.computer.running(state):
                    self.record_memory_kill(state)
                    self.end_session('computer-lost')
            return True
        finally:
            self.lock.release()

    def touch_session(self, generation):
        """ADR 0138: an answered app request is activity; the held session's idle
        bound restarts, while its absolute bound, policy expiry, and authority end
        still apply. A request for another generation changes nothing."""
        session = self.session
        if session is not None and session['generation'] == generation:
            session.pop('warmup_deadline', None)
            session['idle_since'] = time.monotonic()
            session['background'] = False  # A member uses the app.
            self.wake_memory(generation)
            return True
        return False

    def wake_memory(self, generation):
        """Ready a rested computer of ``generation`` before it works: the density extension point's answer
        (docs/editions.md decision 2e); without it nothing rested."""
        from workspaces.extensions import provider
        density = provider('density')
        if density is not None:
            density.wake_memory(self, generation)

    def held(self, state):
        """Whether the guardian still holds the generation. Only the guardian's
        own answer counts: a socket that cannot be reached or times out says
        nothing about the hold, and never ends a session by itself."""
        try:
            status = self.computer.window(state, 'status')
        except ProviderDenied as exc:
            return getattr(exc, 'rpc_error_class', None) != 'ProviderDenied'
        except OSError:
            return True
        return status.get('active') is True and status.get('mode') == 'held'

    def wake_due(self):
        """Scheduling: submit each due schedule as an ordinary turn.

        The content service names the schedules whose time has come under a
        login that still stands and writes the turn attributed to the schedule;
        this host enqueues it exactly as the chat edge enqueues a typed one,
        under that login's eligibility, so admission, grant, budget and audit
        are the user turn's. Nothing here wakes a guest directly.
        """
        if time.monotonic() - self.wake_checked < WAKE_CHECK_SECONDS:
            return
        self.wake_checked = time.monotonic()
        self.due_pending = False
        target = self.targets['content']
        try:
            due = rpc(target['socket'], {'action': 'schedule.due'}, expected_uid=target['uid'])
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Scheduled turns unavailable: %s', exc)
            return
        spread = False
        for item in due:
            if item['owner'] != self.owner.fields():
                continue  # Another workspace's schedule; its own host wakes it.
            if time.time() < item['due'] + start_spread(item['id'], item['due']):
                spread = True  # ADR 0287 rule 6: not yet; the host asks again on its next check.
                continue
            try:
                woken = rpc(target['socket'], {'action': 'schedule.wake', 'schedule': item['id'],
                                               'request': str(uuid5(UUID(item['id']), 'schedule-wake-%d' % int(item['due'])))},
                            expected_uid=target['uid'])
                self.queue_schedule_turn(woken, background=True)
                logging.getLogger(__name__).warning(
                    'Scheduled turn queued: schedule=%s message=%s', item['id'], woken['message'])
            except (ProviderDenied, OSError, KeyError, ValueError) as exc:
                logging.getLogger(__name__).warning('Scheduled turn not queued: schedule=%s reason=%s',
                                                    item.get('id'), type(exc).__name__)
        if spread:
            self.due_pending = True
        # ADR 0260: a message or a reply from a different agent of this member.
        try:
            due = rpc(target['socket'], {'action': 'message.due'}, expected_uid=target['uid'])
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Agent messages unavailable: %s', exc)
            due = []
        for item in due:
            if item['owner'] != self.owner.fields():
                continue
            try:
                woken = rpc(target['socket'], {'action': 'message.wake', 'id': item['id'],
                                               'request': str(uuid5(UUID(item['id']), 'agent-' + item['state']))},
                            expected_uid=target['uid'])
                self.queue_schedule_turn(woken, background=True)
                logging.getLogger(__name__).warning('Agent message queued: id=%s message=%s', item['id'], woken['message'])
            except (ProviderDenied, OSError, KeyError, ValueError) as exc:
                logging.getLogger(__name__).warning('Agent message not queued: id=%s reason=%s',
                                                    item.get('id'), type(exc).__name__)
        self.wake_jobs(target)
        # ADR 0133: a room turn, bound to this fresh workspace by its authority.
        try:
            due = rpc(target['socket'], {'action': 'room.due'}, expected_uid=target['uid'])
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Room turns unavailable: %s', exc)
            return
        for item in due:
            if item['owner'] != self.owner.fields():
                continue
            try:
                self.room_turn = True
                self.room_turn_helpers = item.get('runs_helpers') is True
                woken = rpc(target['socket'], {'action': 'room.wake', 'turn': item['id'],
                                               'request': str(uuid5(UUID(item['id']), 'room-wake'))},
                            expected_uid=target['uid'])
                self.queue_schedule_turn(woken)
                logging.getLogger(__name__).warning('Room turn queued: turn=%s message=%s', item['id'], woken['message'])
            except (ProviderDenied, OSError, KeyError, ValueError) as exc:
                # And a refusal's own text, which the host writes and which names no content.
                logging.getLogger(__name__).warning('Room turn not queued: turn=%s reason=%s detail=%s',
                                                    item.get('id'), type(exc).__name__,
                                                    str(exc)[:160] if isinstance(exc, ProviderDenied) else '')

    def wake_jobs(self, target):
        """ADR 0316 section 3: queue each pending background job of this owner as its own turn, then settle the
        owner's jobs from their turns and copy each changed state to the content service. The controller record is
        the source of the state; the content copy only serves the agent's reads."""
        self.remove_ended_jobs()
        try:
            due = rpc(target['socket'], {'action': 'job.due'}, expected_uid=target['uid'])
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Background jobs unavailable: %s', exc)
            return
        mine = [item for item in due if isinstance(item, dict) and item.get('owner') == self.owner.fields()]
        copies = {item['id']: item['state'] for item in mine}
        for item in mine:
            if item.get('stop') is not None:
                # A stop by the member or the agent, or a suspended or deleted agent: end the job here first, then
                # its running turn, then copy the end. A failed step copies nothing, so the next pass tries again.
                copies.pop(item['id'])
                try:
                    with closing(self.queue()) as queue:
                        # A job that ended before keeps its own end; one the host never took stops here.
                        state, outcome = queue.stop_job(self.owner.fields(), item['id'], item['stop']) or (
                            'stopped', item['stop'])
                        running = [turn for turn in list(self.turn_threads or {})
                                   if (queue.turn_job(self.owner.fields(), turn) or {}).get('id') == item['id']]
                    for turn in running:
                        self.cancel(self.owner.fields(), turn)
                    rpc(target['socket'], {'action': 'job.state', 'id': item['id'], 'state': state,
                                           **({'outcome': outcome} if outcome is not None else {})},
                        expected_uid=target['uid'])
                except (ProviderDenied, OSError) as exc:
                    logging.getLogger(__name__).warning('Background job not stopped: job=%s reason=%s',
                                                        item['id'], type(exc).__name__)
                continue
            if item['state'] != 'pending':
                continue
            try:
                woken = rpc(target['socket'], {'action': 'job.wake', 'id': item['id']}, expected_uid=target['uid'])
                if woken.get('job') != item['id']:
                    raise ProviderDenied('Background job conflicts.')
                self.queue_schedule_turn(woken, background=True, job=True)
                copies[item['id']] = None  # The copy below says queued.
                logging.getLogger(__name__).warning('Background job queued: job=%s message=%s', item['id'],
                                                    woken['message'])
            except (ProviderDenied, OSError, KeyError, ValueError, TypeError) as exc:
                logging.getLogger(__name__).warning('Background job not queued: job=%s reason=%s',
                                                    item.get('id'), type(exc).__name__)
        if mine:
            self.copy_job_states(target, copies)
        self.report_jobs(target)

    def report_jobs(self, target):
        """ADR 0316 section 4: queue the waiting reports of this owner's ended jobs, each origin conversation's as
        one background turn there. The queue keeps it behind a turn of the agent that runs; a retry queues the same
        turn again, which changes nothing."""
        try:
            due = rpc(target['socket'], {'action': 'job.reports'}, expected_uid=target['uid'])
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Background job reports unavailable: %s', exc)
            return
        for item in due:
            if not isinstance(item, dict) or item.get('owner') != self.owner.fields():
                continue
            try:
                woken = rpc(target['socket'], {'action': 'job.report', 'id': item['id']}, expected_uid=target['uid'])
                if 'undeliverable' in woken:
                    logging.getLogger(__name__).warning('Background job report undeliverable: job=%s', item['id'])
                    continue
                self.queue_schedule_turn(woken, background=True)
                logging.getLogger(__name__).warning('Background job report queued: job=%s message=%s', item['id'],
                                                    woken['message'])
            except (ProviderDenied, OSError, KeyError, ValueError, TypeError) as exc:
                logging.getLogger(__name__).warning('Background job report not queued: job=%s reason=%s',
                                                    item.get('id'), type(exc).__name__)

    def remove_ended_jobs(self):
        """ADR 0316 retention: at most once an hour, delete the controller jobs of the store that ended 7 days ago.
        A controller job holds no task or transcript (the content service removes those, ``remove_ended_jobs``
        there), so this bound applies to it also after an agent's deletion or a member's erase."""
        from workspaces.schedule_store import JOB_KEEP_SECONDS
        now = time.time()
        if now < getattr(self, 'jobs_removed_at', 0) + JOB_REMOVAL_SECONDS:
            return
        self.jobs_removed_at = now
        try:
            with closing(self.queue()) as queue:
                queue.delete_ended_jobs(now - JOB_KEEP_SECONDS)
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Ended background jobs not removed: %s', type(exc).__name__)

    def copy_job_states(self, target, copies=None):
        """Settle this owner's jobs and copy each job state that differs from the content service's copy.
        ``copies`` maps a job to its copied state; None copies only what the settlement changed."""
        owner = self.owner.fields()
        try:
            with closing(self.queue()) as queue:
                changed = {job: (state, outcome) for job, state, outcome in queue.settle_jobs(owner)}
                for job, copied in (copies or {}).items():
                    record = queue.job(owner, job)
                    if record is not None and record['state'] != copied:
                        changed[job] = (record['state'], record['outcome'])
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('Background jobs not settled: %s', type(exc).__name__)
            return
        for job, (state, outcome) in changed.items():
            request = {'action': 'job.state', 'id': job, 'state': state}
            if outcome is not None:
                request['outcome'] = outcome
            try:
                rpc(target['socket'], request, expected_uid=target['uid'])
            except (ProviderDenied, OSError) as exc:
                # The next wake check copies it again.
                logging.getLogger(__name__).warning('Background job state not copied: job=%s reason=%s', job,
                                                    type(exc).__name__)

    def turn_admitted(self, turn, context):
        """docs/editions.md: an extension may end a queued turn before its computer starts
        (``workspaces.schedule_store.schedule_stops``, ``queued_turn_admitted(host, turn, context, log=...)``); the
        part records an admitted turn in ``admitted_turn``, so a turn waiting beside a held desktop is checked once.
        The open edition has none and admits each turn. An application guard."""
        from workspaces.schedule_store import schedule_stops
        stops = schedule_stops()
        if stops is None or getattr(self, 'admitted_turn', None) == turn:
            return True
        return stops.queued_turn_admitted(self, turn, context, log=logging.getLogger(__name__))

    def queue_schedule_turn(self, woken, *, background=False, job=False):
        """Enqueue a turn the content service wrote for a schedule, an agent message, a room or a background job,
        under that login's eligibility. ``background`` (ADR 0287 rule 6) is set by this host from the wake
        source: a routine, an agent message or a job; a room turn answers a member and is interactive.
        ``job`` (ADR 0316 section 3): first record the job and bind its hidden conversation; each step repeats
        nothing, so a retry after a failure between them queues one turn."""
        source = self.source.session(woken['session_digest'])['payload']
        if source['owner'] != self.owner.fields():
            raise ProviderDenied('Schedule owner unavailable.')

        def eligible(owner, action, context, source=source):
            current = self.source.session(source['session_digest'])['payload']
            return current['owner'] == owner and (context is None or (
                context['session_digest'] == current['session_digest']
                and context['permission_revision'] == current['permission_revision']))
        with closing(WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path), eligible=eligible,
                                        generation=self.admission_generation, fenced=self.fenced)) as queue:
            if job:
                queue.create_job(source['owner'], woken['job'], agent=woken['agent'],
                                 origin_conversation=woken['origin_conversation'], kind=woken.get('kind', 'background'),
                                 limits=woken['limits'], created=woken['created'])
                record = queue.job(source['owner'], woken['job'])
                if record is None or record['state'] not in ('queued', 'running', 'resume_pending'):
                    raise ProviderDenied('Background job not queued.')
                if record['conversation'] is None:
                    queue.bind_job_conversation(source['owner'], woken['job'], woken['conversation'])
                elif record['conversation'] != woken['conversation']:
                    raise ProviderDenied('Conflicting background job.')
            queue.enqueue(source['owner'], woken['message'], dict(
                conversation=woken['conversation'], message=woken['message'],
                bot_version=woken.get('bot_version') or self.model.bot_version,
                statement_version=self.model.statement_version(source['owner']),
                session_digest=source['session_digest'],
                permission_revision=source['permission_revision']),
                read_only=woken.get('read_only') is True,  # ADR 0260 section 6
                background=background, job=woken['job'] if job else None)
        self.nudge()

    def continue_schedule(self, message, failure=None, **detail):
        """ADR 0131: after a turn ends, the content service alerts the owner once
        when a turn a schedule woke paused at its limits or at an extension's stop. ``detail`` holds the other
        fields of the turn's diagnostic (``workspaces.denials``). Since
        the amendment (2026-10-24) it never continues one; the member can
        press Continue. A turn no schedule woke is left alone. Never fails the
        finished turn."""
        target = self.targets.get('content')
        if target is None:
            return
        request = {'action': 'schedule.continue', 'message': message}
        # Computer-not-started lets the content service back the routine off.
        # docs/editions.md: an extension's stop adds its failures and their request fields.
        from workspaces.schedule_store import schedule_stops
        stops = schedule_stops()
        if (failure in ('turn-time-limit', 'tool-round-limit', 'model-answer-empty', 'computer-not-started',
                        'computer-start-timeout', 'computer-recovery-required')
                or stops is not None and failure in stops.FAILURES):
            request['failure'] = failure
        if stops is not None:
            request.update(stops.request_fields(failure, detail))
        try:
            rpc(target['socket'], request, expected_uid=target['uid'])
        except (ProviderDenied, OSError, KeyError, ValueError) as exc:
            logging.getLogger(__name__).warning('Scheduled pause not recorded: message=%s reason=%s',
                                                message, type(exc).__name__)

    def cancel(self, owner, run):
        if owner != self.owner.fields():
            raise ProviderDenied('Turn not found.')
        with closing(self.queue()) as queue:
            # ADR 0316: ``run`` names the turn; a later attempt holds its own slot.
            turn, run = run, queue.turn_slot(owner, run)
            row = queue.bot_channel(owner, run)
            if row is not None and row['channel_class'] in ('exclusive', 'parallel'):
                if self.canceled_in_place(queue, owner, run):
                    return
                try:
                    # The claim of dispatch and recovery, so a deferred turn with no boot gets its unbooted receipt.
                    self.stop({'owner': owner, 'slot': run, 'generation': row['generation'], 'kind': 'bot',
                               **({'channel_class': 'parallel'} if row['channel_class'] == 'parallel' else {})})
                except ProviderDenied:
                    state = queue.turn_record(owner, turn)
                    if state is None or state['state'] != 'retired':
                        raise
        # The execution thread retains the slot until its broker exits and
        # reconciliation confirms fencing. Never clear it from HTTP cancellation.

    def canceled_in_place(self, queue, owner, run):
        """ADR 0243: a Cancel ends the turn and keeps the computer. The worker's grant lives with
        the consumers, so they retire it. The worker sees that within a moment and sends
        `tool.cancel`, and the turn then releases as usual. A turn that does not end in time
        is fenced by the caller, as every Cancel was before."""
        turn = (self.turns or {}).get(run)
        if not self.persistent or turn is None:
            return False
        with turn.launch_lock:
            current = turn.run
            if current is None or current.grant is None or not turn.running:
                return False
            current.retired = True
        self.retire_consumers(run)
        deadline = time.monotonic() + CANCEL_IN_PLACE_SECONDS
        while time.monotonic() < deadline:
            if queue.bot_channel(owner, run) is None:
                return True
            time.sleep(.1)
        return False

    def start_options(self, turn, context):
        """The further options of the first start of the queued ``turn`` (``first_boot``): none here."""
        return {}

    def first_boot(self, *, lease=None, warmup_deadline=None, **options):
        """An owner's computer boots on first use: a provisioned workspace that
        has never booted gets its first desktop generation when its first turn
        is queued, exactly as the first owner's does at start. Every later rule
        (admission, policy, provenance) then sees a generation of one or more."""
        state = self.computer.inspect(self.owner)
        if warmup_deadline is not None and warmup_deadline <= time.monotonic():
            raise ProviderDenied('Typing warm-up startup expired.')
        self.first_start(state, lease=lease, warmup_deadline=warmup_deadline, **options)

    def first_start(self, state, *, lease=None, warmup_deadline=None, **options):
        """The first boot of a computer whose journal ``state`` has never booted (``first_boot``)."""
        if state['state'] == 'stopped' and state['generation'] == 0:
            with self.lock:
                deadline = self.start_deadline(lease, warmup_deadline)
                if deadline is not None:
                    if deadline <= time.monotonic():
                        raise ProviderDenied(self.wake_refusal('expired'))
                    # Initial generation has no running desktop to retire.
                    from demo_boot import boot_first
                    boot_first(self.computer, self.owner, 0, boot_mode='automated')
                elif getattr(self, 'room_turn', False):
                    # A room turn's fresh computer runs no desktop. Fence its first
                    # generation unstarted, so the turn's own preparation is the only boot.
                    # One command for each workspace, so a retry after a lost answer replays the fence.
                    self.computer.fence_unstarted(self.owner, uuid5(UUID(str(self.owner.workspace)), 'room-fence-unstarted'))
                    logging.getLogger(__name__).warning(
                        'Room workspace first generation fenced unstarted: workspace=%s', self.owner.workspace)
                    return
                else:
                    self.computer.boot_initial_desktop(self.owner)
            logging.getLogger(__name__).warning('First boot: workspace=%s', self.owner.workspace)

    def recover(self):
        """Startup recovery of this member's computer and slots; it fails closed."""
        return self._recover()

    def _recover(self):
        dispatcher = self.dispatch_broker()
        try:
            with closing(self.queue()) as queue:
                row = queue.workspace(self.owner.fields())
                channels = queue.channels(self.owner.fields())
                state = self.computer.inspect(self.owner)
                if (len(channels) > 1 and state.get('last_fenced_generation', 0)
                        >= next(iter(channels.values()))['generation']):
                    try:
                        queue.retire_generation(
                            self.owner.fields(), next(iter(channels.values()))['generation'])
                        row = queue.workspace(self.owner.fields())
                    except RetirementPending:
                        pass
                if row is not None and row['slot'] and row['kind'] == 'desktop':
                    # ADR 0043: a desktop the owner held when the controller died.
                    # Its generation was fenced by this start; the admission slot
                    # it held would otherwise make every bot turn wait for a
                    # release nobody can give. Retire it on the fence's proof.
                    if state.get('last_fenced_generation', 0) >= row['generation']:
                        try:
                            queue.retire(self.owner.fields(), row['slot'])
                            logging.getLogger(__name__).warning(
                                'Recovered desktop admission retired: generation=%s slot=%s', row['generation'], row['slot'])
                        except RetirementPending:
                            pass  # the next tick's recovery tries again
            if row is not None and row['slot'] and row['kind'] == 'bot':
                # ADR 0316: a member turn that this restart interrupted goes back to the queue to continue.
                dispatcher.reconcile(self.owner.fields(), **self.later_attempt(row['slot']))
        finally:
            self.close_dispatcher(dispatcher)

    @contextmanager
    def renewing(self, turn, *, interval=1, margin=15):
        """Renew the bot grant while the model runs; a grant lives 30 seconds.

        A multi-round turn (connector reads, ADR 0035) outlives one grant, and an
        unrenewed grant ends the turn at its first delivery past expiry. Renewal
        stops on the first denial: the run is then fenced by the ordinary path.
        A call that got no answer is not a denial, and the dispatcher answers a
        repeated renewal with the same grant, so that one is tried again too.
        """
        stop = threading.Event()

        def renew():
            while not stop.wait(interval):
                with turn.launch_lock:
                    run = turn.run
                    if run is None or run.retired:
                        return
                    grant = run.grant
                    if grant is None:
                        return
                    if time.time() + margin < grant['expires_at']:
                        continue
                try:
                    run.publish()
                except ProviderDenied as exc:
                    unanswered = (getattr(exc, 'rpc_phase', None) in ('connect', 'send', 'receive')
                                  and getattr(exc, 'rpc_error_class', None) != 'ProviderDenied')
                    if getattr(exc, 'retryable', False) is True or unanswered:
                        # The dispatcher's published freshness lapsed, or it did not
                        # answer in time; the grant stands until its own expiry and
                        # renewal is tried again next interval. The run's deadline and
                        # the grant's lifetime bound this, not this loop.
                        logging.getLogger(__name__).warning('Bot grant renewal waiting: %s', exc)
                        continue
                    logging.getLogger(__name__).warning('Bot grant renewal stopped: %s', exc)
                    return

        thread = threading.Thread(target=renew, name='bot-grant-renewal', daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=10)

    SESSION_PUBLICATION_WAIT = 45.0

    def dispatcher_holds_session(self, dispatcher, context):
        """Wait a bounded interval for both copies of the original authority."""
        message, digest = context['message'], context['session_digest']
        try:
            source = self.source.session(digest)['payload']
            if (source['owner'] != self.owner.fields()
                    or source['permission_revision'] != context['permission_revision']):
                raise ProviderDenied('Queued authority conflicts.')
        except ProviderDenied as exc:
            first = self.session_waits.setdefault(message, time.monotonic())
            if time.monotonic() - first < self.SESSION_PUBLICATION_WAIT:
                logging.getLogger(__name__).warning('Bot turn waiting for its published session: %s', exc)
                return False
            self.session_waits.pop(message, None)
            raise
        self.session_waits.pop(message, None)
        return True

    def draining(self):
        drain = getattr(self, 'drain', None)  # bare hosts in tests carry no drain
        return drain is not None and drain() is True

    def idle(self):
        """Wait for bot turns and exclusive computer maintenance.

        A desktop alone has no turn to finish. Normal world cleanup still
        fences its guest when the world stops.
        Held sessions also retain run objects between turns.
        """
        with closing(self.queue()) as queue, queue.transaction():
            owner = self.owner.fields()
            primary = queue.workspace(owner)
            if primary is not None and primary['slot'] is not None and primary['kind'] != 'desktop':
                return False
            return queue.channel(owner, 'bot') is None and not queue.parallel_channels(owner)

    def admit_turn(self, turn, context, *, desktop_held, beside, lease, warmup_deadline):
        """Admit, prepare and run one queued turn (the body of a tick before ADR 0300). ``beside`` is a turn
        that joins the turns of the held generation, so nothing here boots or ends that generation."""
        opened = []

        def broker():
            if not opened:
                opened.append(self.dispatch_broker())
            return opened[0]
        try:
            claim, kept, paused, resume, until = None, False, False, None, None
            phases = PhaseTimeline()
            phases.mark('admission_started')
            try:
                try:
                    if not self.dispatcher_holds_session(broker(), context):
                        return
                except ProviderDenied:
                    with closing(self.queue()) as queue:
                        from workspaces.denials import diagnostic
                        queue.record_failure(self.owner.fields(), turn['id'], diagnostic('session-unavailable'))
                        queue.reject_queued(self.owner.fields(), turn['id'], context)
                    logging.getLogger(__name__).warning('queued_session_unavailable')
                    self.release_wake(turn['id'], lease)
                    return
                phases.mark('session_ready')
                if not self.turn_admitted(turn['id'], context):
                    self.release_wake(turn['id'], lease)
                    return
                phases.mark('spend_ready')
                # ADR 0300: a turn beside running turns joins their running generation; it boots nothing.
                if not beside:
                    interactive = not (isinstance(context, dict) and context.get('background') is True)
                    turn_id = turn['id']
                    evictions = 0
                    while True:
                        try:
                            self.first_boot(lease=lease, warmup_deadline=warmup_deadline,
                                            **self.start_options(turn, context))
                            break
                        except StartupCapacityUnavailable:
                            if evictions < MAKE_ROOM_MAX_EVICTIONS and self.try_make_room(
                                    interactive=interactive, turn_id=turn_id):
                                evictions += 1
                                continue
                            # Retry before channel admission, with current authority.
                            self.__dict__.pop('admitted_turn', None)
                            phases.mark('startup_capacity_wait')
                            self.count_startup_wait(turn_id)
                            return
                    phases.mark('boot_ready')
                    check = self.computer.check_startup_capacity
                    if callable(check) and not self.external_lifecycle(for_start=True) and (
                            getattr(self, 'room_turn', False) or self.computer.inspect(self.owner)['state'] == 'stopped'):
                        provisional = {'owner': self.owner.fields(), 'generation': 0, 'slot': turn_id,
                                       'kind': 'bot', 'context': {
                                           key: context[key] for key in BOT_CONTEXT_FIELDS if key in context},
                                       **({'channel_class': 'coexisting'} if desktop_held else {})}
                        evictions = 0
                        while True:
                            try:
                                # Before any dispatch effect is admitted, so
                                # the turn stays queued like a full first boot above.
                                check(self.owner)
                                break
                            except StartupCapacityUnavailable:
                                if evictions < MAKE_ROOM_MAX_EVICTIONS and self.try_make_room(
                                        interactive=interactive, turn_id=turn_id):
                                    evictions += 1
                                    continue
                                # A turn that defer() starts with no computer boots at attach,
                                # which waits for capacity there (ADR 0243); it does not wait here.
                                if self.deferral(provisional) is not None:
                                    break
                                self.__dict__.pop('admitted_turn', None)
                                phases.mark('startup_capacity_wait')
                                self.count_startup_wait(turn_id)
                                return
                    evictions_map = self.__dict__.get('make_room_evictions')
                    if isinstance(evictions_map, dict):
                        evictions_map.pop(turn_id, None)
                with self.lock:
                    try:
                        phases.mark('dispatch_started')
                        claim = broker().dispatch(
                            self.owner.fields(), context['session_digest'])
                    except ProviderDenied as exc:
                        if beside and str(exc) == 'Workspace bot channel is busy.':
                            return  # ADR 0300: it may not run beside them now; it stays queued.
                        if desktop_held and str(exc) == 'Workspace busy; retirement required.':
                            # Not eligible to run beside this desktop: the turn stays queued until the member
                            # releases it or it expires, unless its wake ends here (``end_waiting_wake``).
                            self.end_waiting_wake(turn, context, lease)
                            return
                        raise
                phases.mark('dispatched')
                if claim is not None:
                    self.__dict__.setdefault('dispatched_slots', set()).add(claim['slot'])
                    # ADR 0316: while the slot is held, the turn it serves is read once for this turn's host state.
                    # The tick waits for it: until then, a later attempt's slot does not show as running.
                    with closing(self.queue()) as queue:
                        self.host_turn(claim).turn = queue.slot_turn(claim['owner'], claim['slot'])
                    self.log_turn_wait(self.served_turn(claim, turn['id']), context)
                if self.admitting == turn['id']:
                    self.admitting = None  # ADR 0300: the next turn may be admitted while this one runs.
                if claim is not None and claim['slot'] in self.wakes():
                    # ADR 0138: the woken generation stays held as a session for the app.
                    self.host_turn(claim).completed = True
                elif claim is not None:
                    running = self.host_turn(claim)
                    with self.renewing(running):
                        browser = self.browser_turn(claim)
                        phases.mark('browser_ready')
                        with running.launch_lock:
                            channel = running.channel
                            if channel is None:
                                from workspaces.denials import DiagnosticDenied
                                raise DiagnosticDenied('worker-unavailable')
                            running.running = True
                        try:
                            result = self.model.model(channel, running.run, launch_lock=running.launch_lock,
                                                      background_jobs=self.background_jobs_offered(), **browser)
                        finally:
                            with running.launch_lock:
                                running.running = False
                        phases.mark('model_returned')
                    line = round_timing_line(result)
                    if line is not None:
                        # stderr reaches the unit's journal; diagnostics only.
                        print(line, file=sys.stderr, flush=True)
                    self.completed.append({'run': claim['slot'], 'usage': result['usage']})
                    running.completed = True  # Eligible for release, not fencing.
                    self.continue_schedule(self.served_turn(claim, turn['id']))
            except Exception as exc:
                if claim is None and self.waits_for_startup(turn['id'], exc):
                    self.__dict__.pop('admitted_turn', None)
                    phases.mark('startup_capacity_wait')
                    self.count_startup_wait(turn['id'])
                    return
                phases.mark('admission_failed')
                kept = self.left_for_restart(claim)
                from workspaces.denials import diagnostic, from_exception
                # ADR 0316 amendment of 2026-12-20: a job attempt that paused at its run deadline is no failure.
                # Its turn goes back to the queue for the next attempt, or the queue records the job's end.
                # Amendment of 2026-12-28: neither is a turn that waits for its model provider.
                if not kept and claim is not None:
                    code = from_exception(exc).get('code')
                    until = self.provider_wait(claim, exc, code)
                    resume = code if code == 'run-deadline' or until is not None else None
                paused = resume is not None
                if until is not None:
                    logging.getLogger(__name__).warning('Agent turn waits: turn=%s code=%s seconds=%d',
                                                        turn['id'], resume, until - time.time())
                if paused:
                    served = self.served_turn(claim, turn['id'])
                    self.__dict__.setdefault('paused_slots', {})[claim['slot']] = (resume, until)
                    self.__dict__.setdefault('paused_contexts', {})[claim['slot']] = (served, context)
                    if until is not None:
                        self.end_live_run(claim['slot'], served, context, until,
                                          kind='answer' if resume == 'member-answer' else 'provider')
                    self.release_wake(turn['id'], lease)
                elif not kept:
                    detail = from_exception(exc)
                    if detail['code'] == 'member-answer':
                        detail = diagnostic('question-limit')  # The queue takes no other waiting turn.
                    # Release still requires every consumer retirement and model
                    # quiescence; otherwise stop() fences the generation.
                    self.retain_provider_timeout(claim, exc)
                    served = self.served_turn(claim, turn['id'])
                    canceled = self.settle_failed_turn(claim, served, detail, exc, context=context)
                    if canceled is not None:
                        detail = {'code': canceled}
                    elif claim is not None and getattr(exc, 'provider_wait', None) is not None:
                        self.fail_paused_turn(claim['slot'], served, detail.get('code') or code, context)
                    # ADR 0260: a turn that failed before its claim still ends its agent message.
                    self.continue_schedule(served, detail.get('code'),
                                           **{key: value for key, value in detail.items() if key not in ('code', 'stage')})
                    self.release_wake(turn['id'], lease)
                    if getattr(self, 'room_turn', False):
                        self.end_room_turn(served, detail.get('code') or type(exc).__name__)
            finally:
                phases.persist(Path(self.path).parent / 'turn-timings' / (turn['id'] + '.json'))
                if claim is not None:
                    try:
                        if not kept:
                            broker().reconcile(self.owner.fields(), slot=claim['slot'],
                                               resume=resume, until=until)
                            self._after_reconcile(claim['slot'], {'resume': resume, 'until': until})
                    except ProviderDenied:
                        pass  # Keep the slot and retry cleanup on the next tick.
                    left = self.turn_of(claim)
                    if left is not None:
                        left.completed = False
                        left.close_channel()
                    with self.lock:
                        self.wakes().pop(claim['slot'], None)
        finally:
            for dispatcher in opened:
                self.close_dispatcher(dispatcher)

    def turn_thread(self, turn, admit):
        try:
            admit()
        except Exception:
            logging.getLogger(__name__).exception('Agent turn thread failed.')
        finally:
            if self.admitting == turn:
                self.admitting = None
            (self.turn_threads or {}).pop(turn, None)
            self.nudge()

    def reconcile_vms(self):
        """Member VM recovery of this host's own store, at most once in 5 seconds (``tick``)."""
        self.vm_recovery_checked = time.monotonic()
        try:
            from workspaces.member_vm_recovery import MemberVmRecovery
            recovery = MemberVmRecovery({str(self.owner.workspace): self})
            recovery.reconcile(self)
            # ADR 0231: a stopped disk moves onto a new base series before it boots again.
            recovery.move_base_series(self)
        except Exception as exc:
            logging.getLogger(__name__).warning('VM recovery reconciliation pending: %s', refusal_text(exc))

    def tick(self):
        if time.monotonic() - getattr(self, 'vm_recovery_checked', time.monotonic()) >= 5:
            self.reconcile_vms()
        self.tick_idle = False
        # An idle tick opens no policy store; a new store per tick,
        # with its purge, was a tenth of idle runtime CPU.
        opened = []

        def broker():
            if not opened:
                opened.append(self.dispatch_broker())
            return opened[0]
        beside = None
        if self.admitting is not None:
            # ADR 0300 step 3: one admission at a time. Before the admitting thread's acquire writes the
            # workspace row, the queue still shows its turn as queued; a second admission of that turn was
            # refused as a busy channel and stored that refusal as the end of the running turn.
            return
        try:
            with closing(self.queue()) as queue:
                for observation in range(2):
                    state = queue.poll_state(self.owner.fields())
                    row = state['workspace']
                    desktop_held = False
                    if (self.concurrent() and self.turn_threads and row is not None
                            and row['slot'] is None and not self.draining()):
                        # ADR 0300: the workspace's bot slot ended while other turns run; the next turn
                        # joins them, and nothing here may end their session.
                        turn = self.beside_candidate(queue, row)
                        if turn is None:
                            if not observation and self.wake_beside():
                                continue
                            return
                        beside = turn
                        break
                    if row is not None and row['slot']:
                        if row['kind'] == 'bot' and self.concurrent():
                            # ADR 0300 step 4: reconcile only the slots whose turn this host does not
                            # run, then admit a turn of another conversation beside them.
                            self.reconcile_others(broker, queue)
                            turn = self.beside_candidate(queue, row)
                            if turn is None:
                                if not observation and self.wake_beside():
                                    continue
                                return
                            beside = turn
                            break
                        if row['kind'] == 'bot':
                            try:
                                attempt = self.later_attempt(row['slot'])
                                broker().reconcile(self.owner.fields(), **attempt)
                                self._after_reconcile(row['slot'], attempt)
                            except ProviderDenied as exc:
                                # Retry cleanup, never replay admitted work; a slot that stays
                                # held is visible in the journal once a minute (iteration 846).
                                if time.monotonic() - getattr(self, 'reconcile_warned', 0.0) >= 60:
                                    self.reconcile_warned = time.monotonic()
                                    logging.getLogger(__name__).warning(
                                        'Bot slot cleanup refused; retrying: workspace=%s reason=%s',
                                        str(self.owner.workspace)[:8], exc)
                            return
                        # A desktop can admit one eligible coexisting bot (ADR 0110).
                        if row['kind'] != 'desktop' or state['bot_channel'] is not None:
                            return
                        desktop_held = True
                    turn = state['turn']
                    if self.draining():
                        return  # An extension's drain holds the world; the turn stays queued.
                    if turn is not None or observation or not self.due_pending:
                        break
                    # The observation transaction ended before wake can change state.
                    self.wake_due()
            if turn is None:
                if self.turn_threads:
                    return  # ADR 0300: turns run on their own threads; the session is theirs.
                self.tick_idle = True
                if self.retire_room_workspace():
                    return
                try:
                    if self.lock.acquire(blocking=False):
                        try:
                            self.expire_session()
                        finally:
                            self.lock.release()
                except ProviderDenied as exc:
                    logging.getLogger(__name__).warning('Bot session expiry deferred: %s', exc)
                return
            context = json.loads(turn['context'])
            # ADR 0287 rule 6 measurement: when this host first saw the queued turn.
            self.__dict__.setdefault('turn_waits', {}).setdefault(
                turn['id'], {'seen': time.monotonic(), 'startup': 0})
            if self.reject_expired_typing_warmup(turn['id'], context):
                return
            if self.background_waits(turn['id'], context):
                return
            if not desktop_held and beside is None:
                try:
                    if not self.clear_lost_session():
                        return
                except ProviderDenied as exc:
                    logging.getLogger(__name__).warning('Lost bot session not cleared; retrying: %s', exc)
                    return
            wake = self.wakes().get(turn['id'])
            # A Files start has the same bounded startup deadline (ADR 0185 amendment).
            warmup_deadline = (wake['deadline'] if isinstance(wake, dict)
                               and wake.get('purpose') in ('typing-warmup', 'files-start') else None)
            lease = self.wake_lease(wake)
            if self.wake_expired(wake):
                with self.lock, closing(self.queue()) as queue:
                    queue.reject_queued(self.owner.fields(), turn['id'], context)
                    self.release_wake(turn['id'], lease)
                return
            admit = partial(self.admit_turn, turn, context, desktop_held=desktop_held, beside=beside is not None,
                            lease=lease, warmup_deadline=warmup_deadline)
            if not self.concurrent():
                admit()
                return
            # ADR 0300 step 3: each turn runs on its own thread, so the tick can admit a turn of another
            # conversation while it runs. One admission at a time; the thread ends the admission.
            self.admitting = turn['id']
            thread = threading.Thread(target=self.turn_thread, args=(turn['id'], admit), daemon=True,
                                      name='agent-turn-' + turn['id'][:8])
            self.turn_threads[turn['id']] = thread
            try:
                thread.start()
            except BaseException:
                self.turn_threads.pop(turn['id'], None)
                self.admitting = None
                raise
        finally:
            for dispatcher in opened:
                self.close_dispatcher(dispatcher)
