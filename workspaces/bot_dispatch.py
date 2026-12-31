"""ADR 0021 bounded bot grants and durable dispatch coordination.

These are application guards. Host callbacks must implement actual guest/channel
fencing. No callback acknowledgment alone qualifies a microVM or model effect.
"""
import hashlib
import math
from contextlib import nullcontext
from .identifiers import json_copy
from uuid import UUID, uuid5

from .desktop_authority import (canonical_bytes, digest_checked, integer_checked,
                                identity_checked, uuid_checked)
from .denials import WAIT_CODES
from .dispatch_queue import STARTUP_CAPACITY, WorkspaceAdmission
from .admission_owner import owner_checked
from .controller_selection import admission_records
from .edition import audit_accepted
from .errors import ProviderDenied, StartupCapacityUnavailable
from .model_protocol import DEFAULT_RUN_SECONDS, MAX_RUN_SECONDS
from .policy_decision import (PolicyDecisionStore, compile_policy_input,
                              compile_terminal_outcome)
from . import env as dezk_env

ROLES = {'dispatcher', 'broker', 'content', 'custody'}
BINDING = {'owner', 'generation', 'run', 'bot_version', 'statement_version', 'conversation', 'message',
           'session_digest', 'session_epoch', 'permission_revision', 'consumers'}
FIELDS = BINDING | {'kind', 'schema', 'issuer_incarnation', 'sequence', 'issued_at', 'expires_at',
                    'run_deadline', 'eligibility_revision', 'manifest_revision', 'restriction_hwm'}
POLICY_CONTEXT_FIELDS = {
    'ceiling', 'required_capability', 'restriction_revision',
    'current_restriction_revision', 'policy_revisions',
    'current_policy_revisions', 'policy_effect', 'evaluated_at',
    'expires_at', 'reevaluate_at',
}
COEXISTING_CAPABILITIES = frozenset({
    'bot:dispatch', 'model:invoke', 'tool:terminal', 'tool:file', 'tool:code',
    'tool:memory', 'tool:skill', 'tool:todo', 'connector:read',
})


# One admitted turn: the channel's deadline across all rounds (ADR 0024).
RUN_SECONDS = DEFAULT_RUN_SECONDS  # A multi-round tool turn on a slow provider (2026-09-18: 7 rounds at 18-28 s each)
# ADR 0024 amendment 2026-10-04: a model family may bind a longer run, up to
# MAX_RUN_SECONDS; every check that bounds a run deadline uses the maximum.

# A bot session (ADR 0041): the generation a guest-tools bot keeps between
# turns is retired by the host after this long without an admitted turn, and
# regardless of activity after the absolute bound. ADR 0287 rule 9 and owner
# decision 14: this is the stop of a host that has enough free memory, 60 minutes by
# default; a host that is short of memory stops an idle computer sooner (scripts/chat_host.py).
def _idle_seconds(default=3600, ceiling=3600):
    """A held bot session's idle bound on a host with enough free memory; an install may set 30 to 3600 s."""
    try:
        value = int(dezk_env.get('DEZK_BOT_IDLE_SECONDS', default))
    except ValueError:
        return default
    return min(ceiling, max(30, value))


BOT_IDLE_SECONDS = _idle_seconds()
BOT_SESSION_SECONDS = 4 * 3600


def grant_binding_fields(value):
    return BINDING | {'run_deadline'} | ({'node_binding', 'ceiling'} if value.get('schema') == 2 else set())


def grant_checked(value):
    try:
        if type(value) is not dict:
            raise ValueError
        node_mode = value.get('schema') == 2
        fields = (BINDING | {'kind', 'schema', 'node_binding', 'node_revision', 'ceiling',
                            'sequence', 'issued_at', 'expires_at', 'run_deadline'}) if node_mode else FIELDS
        if (set(value) != fields or value['kind'] != 'bot-dispatch' or type(value['schema']) is not int
                or value['schema'] not in (1, 2)):
            raise ValueError
        owner_checked(value['owner'])
        for key in ('run', 'bot_version', 'conversation', 'message'):
            uuid_checked(value[key])
        digest_checked(value['session_digest'])
        if node_mode:
            from .node_authority import NodeAuthorityBinding, _ordered
            if type(value['node_binding']) is not dict or set(value['node_binding']) != {'node', 'tenant', 'tenant_epoch'}:
                raise ValueError
            binding = NodeAuthorityBinding(**value['node_binding'])
            if binding.tenant != value['owner']['tenant'] or type(value['ceiling']) is not list:
                raise ValueError
            _ordered(tuple(value['ceiling']))
            if 'bot:dispatch' not in value['ceiling']:
                raise ValueError
            integer_checked(value['node_revision'], 1)
        else:
            uuid_checked(value['issuer_incarnation'])
            integer_checked(value['eligibility_revision'], 1)
            for key in ('permission_revision', 'manifest_revision', 'restriction_hwm'):
                integer_checked(value[key])
        for key in ('generation', 'session_epoch', 'sequence'):
            integer_checked(value[key], 1)
        integer_checked(value['permission_revision'])
        integer_checked(value['statement_version'], 1)
        consumers = value['consumers']
        if not isinstance(consumers, dict) or set(consumers) != ROLES:
            raise ValueError
        for target in consumers.values():
            if not isinstance(target, dict) or set(target) != {'id', 'incarnation'}:
                raise ValueError
            identity_checked(target['id'])
            uuid_checked(target['incarnation'])
        if len({target['id'] for target in consumers.values()}) != len(ROLES):
            raise ValueError
        for key in ('issued_at', 'expires_at', 'run_deadline'):
            if type(value[key]) not in (float, int) or not math.isfinite(value[key]):
                raise ValueError
        if not (0 < value['expires_at'] - value['issued_at'] <= 30
                and value['expires_at'] <= value['run_deadline'] <= value['issued_at'] + MAX_RUN_SECONDS):
            raise ValueError
    except (KeyError, ValueError, TypeError) as exc:
        raise ProviderDenied('Invalid bot dispatch grant.') from exc
    return value


def activity_binding(claim):
    """The closed node claim of a dispatch; the channel class is the host's own (ADR 0300)."""
    return json_copy({key: value for key, value in claim.items() if key != 'channel_class'})


def reservation_records():
    """The record composer of the dispatch and maintenance reservations: None in an open tree, whose sink (NullAudit)
    takes the outcome fields and records nothing; in a commercial tree the named part of the launch records, which
    this call resolves, and refuses (``EditionRefused``) when the part is missing. The tree decides, not the
    environment. A dispatcher resolves it when it is built, before any effect. A
    commercial tree also refuses a part without a callable ``launch_record``, so a missing composer never reads as
    the open tree."""
    from .edition import COMMERCIAL, open_tree
    if open_tree():
        return None
    from .edition import EditionRefused
    from .extensions import provided
    records = provided('launch_event_records', {'DEZK_EDITION': COMMERCIAL})
    if not callable(getattr(records, 'launch_record', None)):
        raise EditionRefused('The launch record part is malformed.')
    return records


def reservation(records, kind, fields):
    """The reservation metadata of ``kind`` (``bot-preparation``, ``bot-dispatch``, ``workspace-reset`` or
    ``workspace-restart``) from its outcome ``fields``: the fields in an open tree, and the record that the
    composer ``records`` of :func:`reservation_records` composes in a commercial tree. The tree decides, not the
    composer: a commercial tree never sends the bare fields."""
    from .edition import open_tree
    if open_tree():
        return dict(fields)
    if records is None:
        from .edition import EditionRefused
        raise EditionRefused('The launch record part is malformed.')
    return records.launch_record(kind, fields)


class BotDispatcher:
    """Claim before launch; retain uncertain claims until host fencing succeeds.

    The host launch callback receives a trusted admission record, never browser
    ownership. A lost launch reply is never retried as a new guest invocation.
    """
    def __init__(self, path, authority, *, generation, fenced, launch, stop,
                 policy_store, policy_context, audit, wall, prepare=None, previous_fenced=None,
                 desktop_coexistence=None, coexisting_use=None, launch_activity=None, controller=None,
                 defer=None, connect=None, parallel=None):
        if (not isinstance(policy_store, PolicyDecisionStore)
                or not callable(policy_context) or not callable(wall)):
            raise ProviderDenied('Trusted bot dispatch policy is unavailable.')
        self.controller = controller
        self.path, self.authority = path, authority
        self.generation, self.fenced, self.launch, self.stop = generation, fenced, launch, stop
        self.audit, self.records = audit, reservation_records()
        self.policy_store, self.policy_context, self.wall = policy_store, policy_context, wall
        self.prepare, self.previous_fenced = prepare, previous_fenced
        self.desktop_coexistence = desktop_coexistence
        self.coexisting_use = coexisting_use
        self.launch_activity = launch_activity
        self.defer, self.connect = defer, connect
        # ADR 0300 step 4: the host's answer whether a turn may run beside the workspace's bot turn.
        self.parallel = parallel

    def _coexisting(self, claim):
        """Revalidate host policy and desktop mode before a second channel slot."""
        if not callable(self.desktop_coexistence):
            return False
        try:
            source = self.authority.session(claim['context']['session_digest'])['payload']
            if (source['owner'] != claim['owner']
                    or source['permission_revision'] != claim['context']['permission_revision']):
                return False
            context = self.policy_context(json_copy(claim), json_copy(source))
            if not isinstance(context, dict) or set(context) != POLICY_CONTEXT_FIELDS:
                return False
            ceiling = context['ceiling']
            if (type(ceiling) is not list or not ceiling
                    or any(type(item) is not str for item in ceiling)
                    or not set(ceiling) <= COEXISTING_CAPABILITIES
                    or context['required_capability'] not in ceiling
                    or context['policy_effect'] != 'allow'
                    or context['restriction_revision'] != context['current_restriction_revision']
                    or context['policy_revisions'] != context['current_policy_revisions']):
                return False
            now = self.wall()
            if (type(now) not in (int, float) or not math.isfinite(now)
                    or now >= context['expires_at'] or now >= context['reevaluate_at']):
                return False
            return self.desktop_coexistence(json_copy(claim)) is True
        except Exception:
            return False

    @staticmethod
    def _policy_arguments(claim):
        return {key: claim['context'][key] for key in (
            'bot_version', 'statement_version', 'conversation', 'message', 'session_digest',
            'permission_revision')}

    @staticmethod
    def _policy_destination(claim, operation):
        return {'kind': ('workspace-preparation' if operation == 'bot.prepare'
                         else 'workspace-guest'),
                'workspace': claim['owner']['workspace'],
                'generation': claim['generation']}

    @staticmethod
    def _policy_audience(claim):
        return {'kind': 'private', 'tenant': claim['owner']['tenant'],
                'subject': claim['owner']['subject']}

    @staticmethod
    def _policy_request(claim, operation):
        return (str(uuid5(UUID(claim['slot']), 'bot.prepare'))
                if operation == 'bot.prepare' else claim['slot'])

    def _policy_input(self, claim, operation):
        request = self._policy_request(claim, operation)
        source = self.authority.session(claim['context']['session_digest'])['payload']
        try:
            context = self.policy_context(json_copy(claim), json_copy(source))
        except Exception as exc:
            raise ProviderDenied('Trusted bot dispatch policy is unavailable.') from exc
        if not isinstance(context, dict) or set(context) != POLICY_CONTEXT_FIELDS:
            raise ProviderDenied('Trusted bot dispatch policy is unavailable.')
        arguments = self._policy_arguments(claim)
        destination = self._policy_destination(claim, operation)
        audience = self._policy_audience(claim)
        retained = self.policy_store.find_policy_input(request)
        expected = {
            'owner': claim['owner'], 'generation': claim['generation'],
            'run': claim['slot'], 'dispatch': claim['slot'], 'request': request,
            'operation_class': 'automation', 'operation': operation,
            'arguments_digest': hashlib.sha256(canonical_bytes(arguments)).hexdigest(),
            'destination_digest': hashlib.sha256(canonical_bytes(destination)).hexdigest(),
            'audience_digest': hashlib.sha256(canonical_bytes(audience)).hexdigest(),
            'ceiling': context['ceiling'],
            'required_capability': context['required_capability'],
        }
        if retained is not None:
            current = {
                'restriction_revision': context['restriction_revision'],
                'current_restriction_revision': context['current_restriction_revision'],
                'policy_revisions': context['policy_revisions'],
                'current_policy_revisions': context['current_policy_revisions'],
                'policy_effect': context['policy_effect'],
            }
            if (any(retained[name] != value for name, value in expected.items())
                    or any(retained[name] != value for name, value in current.items())):
                raise ProviderDenied('Retained bot dispatch policy conflicts.')
            return retained, True
        value = compile_policy_input(
            owner=claim['owner'], generation=claim['generation'],
            run=claim['slot'], dispatch=claim['slot'], request=request,
            operation_class='automation', operation=operation,
            arguments=arguments, destination=destination, audience=audience,
            ceiling=context['ceiling'],
            required_capability=context['required_capability'],
            restriction_revision=context['restriction_revision'],
            current_restriction_revision=context['current_restriction_revision'],
            policy_revisions=context['policy_revisions'],
            current_policy_revisions=context['current_policy_revisions'],
            policy_effect=context['policy_effect'], obligations=(),
            obligation_receipts=(), evaluated_at=context['evaluated_at'],
            expires_at=context['expires_at'], reevaluate_at=context['reevaluate_at'])
        return value, False

    def _admit_policy(self, claim, operation):
        request = self._policy_request(claim, operation)
        value, retained = self._policy_input(claim, operation)
        record = self.policy_store.decide(request, value)
        decision = record['decision']
        if record['state'] == 'finished':
            raise ProviderDenied('Retained bot dispatch policy is terminal.')
        try:
            now = self.wall()
        except Exception:
            now = None
        timely = (type(now) in (int, float) and math.isfinite(now)
                  and now < decision['expires_at']
                  and now < decision['reevaluate_at'])
        if decision['decision'] != 'allow' or not timely:
            self._finish_policy(request, value, 'denied', None,
                {'run': claim['slot'],
                 'reason': ('policy-denied' if decision['decision'] == 'deny'
                            else 'policy-expired')})
            raise ProviderDenied('Bot dispatch policy denied.')
        return value

    def _finish_policy(self, request, value, state, result, evidence):
        outcome = compile_terminal_outcome(state=state, result=result,
                                           evidence=evidence)
        return self.policy_store.finish(request, value, outcome)

    def queue(self, owner, session_digest):
        def eligible(candidate, action, context):
            if candidate != owner:
                return False
            source = self.authority.session(session_digest)['payload']
            if source['owner'] != candidate:
                return False
            if context is not None:
                if context['session_digest'] != session_digest:
                    source = self.authority.session(context['session_digest'])['payload']
                return (source['owner'] == candidate and context['permission_revision'] == source['permission_revision'])
            return action in ('acquire-bot', 'cancel')
        return WorkspaceAdmission(
            self.path, records=admission_records(self.controller, self.path), eligible=eligible, generation=self.generation,
            fenced=self.fenced, coexisting=self._coexisting,
            coexisting_use=self.coexisting_use, parallel=self.parallel)

    def dispatch(self, owner, session_digest):
        queue = self.queue(owner, session_digest)
        try:
            claim = queue.acquire(owner, 'bot')
            if claim is None:
                return None
            event, launched, recorded = None, False, False
            preparation, prepared = None, False
            preparation_policy = dispatch_policy = None
            preparing = False
            try:
                # ADR 0243: ``defer`` names the generation that the turn's first
                # guest call would boot, or None for an ordinary turn. attach()
                # admits that boot; here the claim only moves to the generation.
                deferred = None if self.defer is None else self.defer(json_copy(claim))
                if deferred is not None:
                    claim = queue.prepare(
                        claim, lambda current: deferred, previous_fenced=self.previous_fenced)
                elif self.prepare is not None:
                    preparation_policy = self._admit_policy(claim, 'bot.prepare')
                    preparation = self.audit({'action': 'reserve', 'metadata': reservation(self.records, 'bot-preparation', {
                        'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']})})
                    uuid_checked(preparation)
                    preparing = True
                    claim = queue.prepare(
                        claim, self.prepare, previous_fenced=self.previous_fenced)
                    if not audit_accepted(self.audit({'action': 'finish', 'event': preparation, 'outcome': 'prepared'})):
                        raise ProviderDenied('Preparation audit acknowledgment unavailable.')
                    prepared = True
                    self._finish_policy(
                        self._policy_request(claim, 'bot.prepare'), preparation_policy,
                        'confirmed', {'outcome': 'prepared'},
                        {'audit_event': preparation,
                         'prepared_generation': claim['generation']})
                with queue.dispatch_activation(claim):
                    dispatch_policy = self._admit_policy(claim, 'bot.dispatch')
                    event = self.audit({'action': 'reserve', 'metadata': reservation(self.records, 'bot-dispatch', {
                        'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']})})
                    uuid_checked(event)
                    activity = (nullcontext() if self.launch_activity is None else
                                self.launch_activity.effect(activity_binding(claim)))
                    with activity:
                        launched = True
                        result = self.launch(json_copy(claim))
                        if result != {'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']}:
                            raise ProviderDenied('Guest launch acknowledgment conflicts.')
                        # Catch revocation or host replacement during the launch call.
                        queue.check(owner, 'dispatch', claim['context'])
                        if self.generation(owner) != claim['generation']:
                            raise ProviderDenied('Host generation changed during dispatch.')
                # Both contexts can refuse on exit. Do not publish success
                # until activity completion and final admission are confirmed.
                outcome = 'dispatched' if deferred is None else 'deferred'
                if not audit_accepted(self.audit({'action': 'finish', 'event': event, 'outcome': outcome})):
                    raise ProviderDenied('Audit outcome acknowledgment unavailable.')
                recorded = True
                self._finish_policy(claim['slot'], dispatch_policy, 'confirmed',
                    {'outcome': outcome}, {'audit_event': event})
                return claim
            except Exception as exc:
                # ADR 0316: a turn whose computer found no capacity had no guest, so it waits in the queue again.
                waits = isinstance(exc, StartupCapacityUnavailable) and exc.waiting_slot == claim['slot']
                try:
                    self.stop(json_copy(claim))
                    queue.retire(owner, claim['slot'], resume=(STARTUP_CAPACITY, self.wall()) if waits else None)
                except Exception:
                    pass  # Durable slot remains quarantined for reconciliation.
                if preparation is not None and not prepared:
                    try:
                        self.audit({'action': 'finish', 'event': preparation, 'outcome': 'unknown'})
                    except Exception:
                        pass
                if event is not None and not recorded:
                    # A failed acknowledgment can follow a committed launch.
                    # Never classify that uncertainty as successful rollback.
                    try:
                        self.audit({'action': 'finish', 'event': event,
                                    'outcome': 'unknown' if launched else 'denied'})
                    except Exception:
                        pass  # Reservation remains for independent reconciliation.
                if preparation_policy is not None and not prepared:
                    try:
                        self._finish_policy(
                            self._policy_request(claim, 'bot.prepare'),
                            preparation_policy, 'unknown' if preparing else 'failed',
                            None if preparing else {'outcome': 'preparation-denied'},
                            {'audit_event': preparation, 'prepared': prepared})
                    except Exception:
                        pass  # Durable decision remains for independent reconciliation.
                if dispatch_policy is not None:
                    try:
                        self._finish_policy(
                            claim['slot'], dispatch_policy,
                            'unknown' if launched else 'failed',
                            None if launched else {'outcome': 'dispatch-failed'},
                            {'audit_event': event, 'prepared': prepared})
                    except Exception:
                        pass  # Durable decision remains for independent reconciliation.
                raise
        finally:
            queue.close()

    def attach(self, claim):
        """Boot the computer of a deferred turn at its first guest call (ADR 0243).

        This is the preparation that dispatch() left out: the same single-use
        policy, the audit sink reservation before the boot, and a fresh admission
        check. A failure leaves the claim for the turn's ordinary stop.
        """
        queue = self.queue(claim['owner'], claim['context']['session_digest'])
        policy = preparation = None
        preparing = prepared = False
        try:
            try:
                policy = self._admit_policy(claim, 'bot.prepare')
                preparation = self.audit({'action': 'reserve', 'metadata': reservation(self.records, 'bot-preparation', {
                    'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']})})
                uuid_checked(preparation)
                preparing = True
                result = queue.prepare(claim, self.prepare, previous_fenced=self.previous_fenced)
                if result['generation'] != claim['generation']:
                    raise ProviderDenied('Attached generation conflicts.')
                if not audit_accepted(self.audit({'action': 'finish', 'event': preparation, 'outcome': 'prepared'})):
                    raise ProviderDenied('Preparation audit acknowledgment unavailable.')
                prepared = True
                self._finish_policy(
                    self._policy_request(claim, 'bot.prepare'), policy, 'confirmed',
                    {'outcome': 'prepared'},
                    {'audit_event': preparation, 'prepared_generation': claim['generation']})
                with queue.dispatch_activation(claim):
                    activity = (nullcontext() if self.launch_activity is None else
                                self.launch_activity.effect(activity_binding(claim)))
                    with activity:
                        self.connect(json_copy(claim))
                return claim
            except Exception:
                if preparation is not None and not prepared:
                    try:
                        self.audit({'action': 'finish', 'event': preparation, 'outcome': 'unknown'})
                    except Exception:
                        pass
                if policy is not None and not prepared:
                    try:
                        self._finish_policy(
                            self._policy_request(claim, 'bot.prepare'), policy,
                            'unknown' if preparing else 'failed',
                            None if preparing else {'outcome': 'preparation-denied'},
                            {'audit_event': preparation, 'prepared': prepared})
                    except Exception:
                        pass  # Durable decision remains for independent reconciliation.
                raise
        finally:
            queue.close()

    def reconcile(self, owner, slot=None, *, resume=None, until=None):
        """Stop and retire the workspace's bot slot, or the bot slot ``slot`` (ADR 0300: a host reconciles
        only the slots whose turn it does not run).

        ADR 0316: ``resume`` is the closed reason (``RESUME_REASONS``) when the host knows that a restart, or a job
        attempt's run deadline, not the turn's end, stopped the run. A turn whose dispatch began then goes back to the queue for its next attempt,
        within the attempt and time limits; a turn beside a desktop retires as before. Returns True when the turn went back to the queue for its next attempt.
        Amendment of 2026-12-28: with ``until``, the code of a model provider that refused for a time or of a question
        to the member, the next attempt starts at that time or later."""
        from .dispatch_queue import CRASH_REASONS, RESUME_REASONS
        if (resume is not None and resume not in RESUME_REASONS
                or (resume in WAIT_CODES) != (until is not None)):
            raise ProviderDenied('Invalid turn resume.')
        queue = WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path), eligible=lambda *args: False,
                                   generation=self.generation, fenced=self.fenced)
        try:
            row = queue.channel(owner, 'bot') if slot is None else queue.bot_channel(owner, slot)
            if row is None:
                if slot is None and queue.channel(owner, 'desktop') is not None:
                    raise ProviderDenied('Bot recovery cannot retire desktop admission.')
                return True
            turn = queue.slot_turn(owner, row['slot'])
            claim = {
                'owner': owner, 'generation': row['generation'],
                'slot': row['slot'], 'kind': 'bot',
            }
            if row.get('channel_class') in ('coexisting', 'parallel'):
                claim['channel_class'] = row['channel_class']
            self.stop(json_copy(claim))
            attempted = interrupted = False
            for operation in ('bot.prepare', 'bot.dispatch'):
                request = self._policy_request(claim, operation)
                policy = self.policy_store.find_policy_input(request)
                if policy is not None:
                    attempted = True
                    record = self.policy_store.inspect(request)
                    if record['state'] != 'finished':
                        interrupted = True
                        self._finish_policy(request, policy, 'unknown', None,
                            {'run': row['slot'], 'operation': operation,
                             'reason': 'reconciled-interrupted-dispatch'})
            # A turn whose dispatch never began (no preparation or dispatch
            # policy was ever admitted) goes back to the queue and runs in
            # this world; one that began is retired, never replayed, and the
            # person is told why (a reminder wake vanished with no run and no
            # diagnostic across a restart, 2026-09-21).
            # ADR 0316: the host names a restart only for a slot that an earlier process dispatched. A turn with a
            # stored end and a turn beside a desktop retire as before; the ledger refuses a turn that finished.
            resumable = resume is not None and attempted and claim.get('channel_class') != 'coexisting'
            resumed = queue.retire(owner, row['slot'], requeue=not attempted,
                                   resume=(resume, self.wall(), until) if resumable else None)
            # Reconcile is also the ordinary cleanup after a finished turn; only
            # a dispatch left unfinished is an interruption (every completed
            # turn showed "send it again" for twenty minutes, 2026-09-21).
            # An attempt that paused and cannot go on has its end from the queue (``_end_bot_turn``).
            if (interrupted and not resumed and claim.get('channel_class') != 'coexisting'
                    and not (resumable and resume not in CRASH_REASONS)):
                from .denials import diagnostic
                try:
                    queue.record_failure(owner, turn, diagnostic('turn-interrupted'))
                except ProviderDenied:
                    pass
            return True
        finally:
            queue.close()
