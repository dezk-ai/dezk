"""Member-requested host maintenance through an owner-bound trusted adapter.

The web client supplies no owner or generation.  A trusted web session resolves
the owner before calling this service through the private gateway socket.
"""

from contextlib import closing
import json
import logging
from pathlib import Path
import threading
import time
from uuid import UUID, uuid5

from .edition import COMMERCIAL, OPEN, audit_accepted, audit_sink, open_tree
from .dispatch_queue import WorkspaceAdmission
from .admission_owner import owner_checked
from .controller_selection import admission_records
from .firecracker import LocalWorkspaceStore, ProviderDenied
from .workspace_repair import WorkspaceRepairCoordinator


# ADR 0231: the host, not the member, starts the move onto a new guest base series.
HOST_ACTOR = {'kind': 'host', 'id': '4f1c2a8e-0231-4b5e-9c1d-5a2e7f3b0231'}
# One base-series move at a time in this process; the open per-host limit is 1 for now.
MOVE_SLOTS = threading.BoundedSemaphore(1)
# A reset that the host refuses before its disk retirement starts ends as failed after this many
# seconds of refusals, so that its claim does not hold the computer's repair slot for ever.
RESET_REFUSAL_LIMIT = 120
_RESET_REFUSED = {}


def maintenance_audit(host, request):
    """The maintenance audit of a host, through the AuditSink of this tree (docs/editions.md decision 5): an open
    tree uses NullAudit, which keeps no record and never calls a socket; a commercial tree uses the host's audit
    service whatever edition the launcher names, and refuses without one."""
    return audit_sink(getattr(host, 'audit_socket', None), edition=OPEN if open_tree() else COMMERCIAL)(request)


def checked_command(value):
    if not isinstance(value, dict) or set(value) != {'mode', 'command', 'confirmation'}:
        raise ProviderDenied('Invalid VM recovery command.')
    try:
        command = str(UUID(value['command']))
    except (TypeError, ValueError, AttributeError):
        raise ProviderDenied('Invalid VM recovery command.') from None
    if command != value['command'] or value['mode'] not in ('repair', 'reset', 'restart'):
        raise ProviderDenied('Invalid VM recovery command.')
    expected = value['mode'].upper()
    if value['confirmation'] != expected:
        raise ProviderDenied('Explicit VM recovery confirmation required.')
    return value['mode'], command


def system_update(store, owner):
    """ADR 0231: what the member is told about a base-series move.

    `pending` until the move runs, then `completed` or `failed` for the host's
    last move, with its command so a client shows each result once; else None.
    """
    state = store.inspect(owner)
    repair = state.get('repair') or {}
    if (repair.get('binding', {}).get('actor') == HOST_ACTOR
            and repair.get('phase') in ('completed', 'failed')):
        return {'status': repair['phase'], 'command': repair['command_id']}
    if callable(getattr(store, 'base_series_move', None)) and store.base_series_move(owner) is not None:
        return {'status': 'pending', 'command': None}
    return None


_LOW_SPACE_LOGGED = {}


def low_space_for(store, state):
    """Low-space mode defers a host-started base-series move; the member can still repair.

    The move clones the whole used disk, so it waits until the disk volume has 15 percent free
    again. The deferral is logged once an hour for each computer."""
    disk = getattr(getattr(store, 'backend', None), 'disk', None)
    if not callable(disk):
        return False
    from .volume_space import low_space
    path = disk(state).parent
    if not low_space(path):
        return False
    import logging
    import time
    key = state['owner']['workspace']
    if time.monotonic() - _LOW_SPACE_LOGGED.get(key, -3600) >= 3600:
        _LOW_SPACE_LOGGED[key] = time.monotonic()
        logging.getLogger(__name__).warning('Base-series move deferred: the disk volume %s is in low-space mode.', path)
    return True


class MemberVmRecovery:
    """Serialize idle maintenance against the same durable dispatch admission."""

    def __init__(self, hosts):
        from .bot_dispatch import reservation_records
        # Note: the composer of the reset and restart reservations, resolved before any command.
        self.hosts, self.records = hosts, reservation_records()

    def execute(self, owner, actor, command):
        owner_checked(owner)
        if (not isinstance(actor, dict) or set(actor) != {'kind', 'id'}
                or actor['kind'] != 'customer'):
            raise ProviderDenied('Invalid VM recovery actor.')
        try:
            if str(UUID(actor['id'])) != actor['id']:
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            raise ProviderDenied('Invalid VM recovery actor.') from None
        return self._run(owner, actor, command)

    def _run(self, owner, actor, command):
        """The checked command for a validated member, or for the host's own move."""
        mode, identifier = checked_command(command)
        if actor == HOST_ACTOR and mode != 'repair':
            raise ProviderDenied('Invalid VM recovery actor.')
        host = self.hosts.get(owner['workspace'])
        if host is None or host.owner.fields() != owner:
            raise ProviderDenied('Workspace not found.')
        if isinstance(host.store, LocalWorkspaceStore):
            host.store._require_unmanaged('maintenance')
        with host.lock:
            try:
                return self._execute(host, owner, actor, mode, identifier)
            except ProviderDenied as exc:
                if str(exc) in ('Workspace busy; retirement required.',
                                'Workspace must be stopped or idle before recovery.'):
                    return {'status': 'busy', 'mode': mode, 'command': identifier}
                raise

    def move_base_series(self, host):
        """ADR 0231: move a stopped workspace onto the pinned image's base series
        through Repair system before its next cold boot.

        The command is fixed per source disk, so a lost reply resumes it and a
        failed move is not retried by the host; the member can still repair it.
        An active bot turn or desktop defers the move, as it defers any repair.
        """
        if isinstance(host.store, LocalWorkspaceStore) and host.store._managed_lifecycle() is not None:
            return None
        if host.store.inspect(host.owner)['state'] != 'stopped':
            return None
        target = host.store.base_series_move(host.owner)
        if target is None:
            return None
        owner = host.owner.fields()
        state = host.store.inspect(host.owner)
        if low_space_for(host.store, state):
            return {'status': 'deferred', 'mode': 'repair', 'reason': 'low-space'}
        command = {'mode': 'repair', 'confirmation': 'REPAIR', 'command': str(uuid5(
            UUID(owner['workspace']), f"base-series-move/{target}/{state['disk_generation']}"))}
        if not MOVE_SLOTS.acquire(blocking=False):
            return {'status': 'busy', 'mode': 'repair', 'command': command['command']}
        try:
            return self._run(owner, HOST_ACTOR, command)
        finally:
            MOVE_SLOTS.release()

    def reconcile(self, host):
        """Resume one durable maintenance claim after a lost caller or restart."""
        owner = host.owner.fields()
        with closing(host.queue()) as queue:
            row = queue.workspace(owner)
            if row is None or row['kind'] != 'repair' or row['slot'] is None:
                return None
            claim = queue.repair_claim(owner, row['slot'])
            if claim is None:
                raise ProviderDenied('Recovery claim requires operator reconciliation.')
            context = json.loads(claim['context'])
            mode, actor = context.get('mode'), context.get('actor')
            if mode not in ('repair', 'reset', 'restart'):
                return None  # A different repair owner retains its own claim.
            command = {'mode': mode, 'command': row['slot'], 'confirmation': mode.upper()}
        if actor == HOST_ACTOR:
            return self._run(owner, actor, command)
        try:
            result = self.execute(owner, actor, command)
        except ProviderDenied:
            if mode == 'reset':
                failed = self._end_refused_reset(host, owner, actor, row['slot'], context)
                if failed is not None:
                    return failed
            raise
        _RESET_REFUSED.pop(row['slot'], None)
        return result

    def _end_refused_reset(self, host, owner, actor, identifier, context):
        """End a reset that the host keeps refusing before its disk retirement starts.

        After RESET_REFUSAL_LIMIT seconds of refusals the command ends as failed: its audit sink gets the
        outcome `failed`, its claim keeps a failed receipt, and the repair slot is free for a new command.
        A retirement that has started is never ended here; it only completes. None while the reset waits."""
        first = _RESET_REFUSED.setdefault(identifier, time.monotonic())
        if time.monotonic() - first < RESET_REFUSAL_LIMIT:
            return None
        with host.lock:
            state = host.store.inspect(host.owner)
            if ((state.get('retirement') or {}).get('command') == identifier or state['state'] != 'stopped'
                    or state['generation'] != context.get('target_generation')):
                return None
            event = self._reset_audit(host, owner, actor, identifier)
            if not audit_accepted(maintenance_audit(host, {'action': 'finish', 'event': event, 'outcome': 'failed'})):
                raise ProviderDenied('Reset audit outcome unconfirmed.')
            with closing(self._queue(host, owner, actor, 'reset', identifier)) as queue:
                queue.cancel_repair(owner, identifier, receipt={'context': context, 'status': 'failed'})
        _RESET_REFUSED.pop(identifier, None)
        logging.getLogger(__name__).warning('VM reset %s ended as failed after %d s of refusals.',
                                            identifier, RESET_REFUSAL_LIMIT)
        return {'status': 'failed', 'mode': 'reset', 'command': identifier}

    @staticmethod
    def _queue(host, owner, actor, mode, identifier):
        def fenced(proof):
            if proof.get('generation') == 0 and host.store.inspect(host.owner)['state'] == 'stopped':
                # Generation zero is provisioned storage that has never run a guest.
                return True
            if host.fenced(proof) is True:
                return True
            if mode != 'reset' or proof.get('kind') != 'repair' or proof.get('slot') != identifier:
                return False
            state = host.store.inspect(host.owner)
            retirement = state.get('retirement') or {}
            prior = state.get('last_fenced_generation', 0)
            # A stopped generation was never started. Its last running
            # predecessor still needs independent backend fencing proof.
            return (state['state'] == 'stopped' and retirement.get('command') == identifier
                    and retirement.get('action') == 'reset'
                    and retirement.get('expected') >= proof['generation']
                    and (prior == 0 or host.backend.retirement_confirmed(state, prior)))
        return WorkspaceAdmission(host.path, records=admission_records(getattr(host, 'controller', None), host.path),
            eligible=lambda candidate, action, context: (
                candidate == owner and action == 'repair'
                and isinstance(context, dict) and context.get('mode') == mode
                and context.get('actor') == actor),
            generation=lambda candidate: host.store.inspect(host.owner)['generation']
                if candidate == owner else None,
            fenced=fenced)

    def _reset_audit(self, host, owner, actor, identifier):
        from .bot_dispatch import reservation
        event = str(uuid5(UUID(identifier), 'member-vm-reset/v1'))
        metadata = reservation(self.records, 'workspace-reset', {'owner': owner, 'actor': actor, 'command': identifier})
        reserved = maintenance_audit(host, {'action': 'reserve', 'event': event,
                                            'metadata': metadata})
        if reserved != event:
            raise ProviderDenied('Reset audit reservation unavailable.')
        return event

    @staticmethod
    def _repair_audit(host):
        path = Path(host.backend.root) / 'member-repair-audit.sqlite3'
        source = getattr(host, 'controller', None)
        if source is None or source.path != Path(host.backend.root) / 'admission.db':
            raise ProviderDenied('Repair controller provider binding unavailable.')
        return source.repair_audit(path)

    def _execute(self, host, owner, actor, mode, identifier):
        with closing(self._queue(host, owner, actor, mode, identifier)) as queue:
            receipt = queue.repair_release(owner, identifier)
            if receipt is not None:
                prior = json.loads(receipt['result']).get('context', {})
                if prior.get('mode') == 'restart' and (mode != 'restart' or prior.get('actor') != actor):
                    raise ProviderDenied('Conflicting VM recovery command.')
                if prior.get('mode') == 'reset' and json.loads(receipt['result']).get('status') == 'failed':
                    # A reset that ended as failed before its retirement started never runs again.
                    if mode != 'reset' or prior.get('actor') != actor:
                        raise ProviderDenied('Conflicting VM recovery command.')
                    return {'status': 'failed', 'mode': mode, 'command': identifier}
        if mode == 'restart':
            return self._restart(host, owner, actor, identifier)
        state = host.store.inspect(host.owner)
        if mode == 'reset' and state.get('retirement', {}).get('command') == identifier:
            if state['retirement'].get('action') != 'reset':
                raise ProviderDenied('Conflicting VM recovery command.')
            event = self._reset_audit(host, owner, actor, identifier)
            if state['state'] == 'stopped':
                if not audit_accepted(maintenance_audit(host, {'action': 'finish', 'event': event, 'outcome': 'retired'})):
                    raise ProviderDenied('Reset audit outcome unconfirmed.')
                with closing(self._queue(host, owner, actor, mode, identifier)) as queue:
                    row = queue.workspace(owner)
                    if row is not None and row['slot'] == identifier and row['kind'] == 'repair':
                        self._complete_reset(host, owner, identifier, queue)
                return {'status': 'completed', 'mode': mode, 'command': identifier}
        if mode == 'repair' and state.get('repair', {}).get('command_id') == identifier:
            phase = state['repair'].get('phase')
            if phase in ('completed', 'failed'):
                if state['repair'].get('binding', {}).get('actor') != actor:
                    raise ProviderDenied('Conflicting VM recovery command.')
                with closing(self._queue(host, owner, actor, mode, identifier)) as queue:
                    row = queue.workspace(owner)
                    if row is not None and row['slot'] == identifier and row['kind'] == 'repair':
                        queue.release_repair(owner, identifier)
                return {'status': phase, 'mode': mode, 'command': identifier}
        if state['state'] not in ('stopped', 'running', 'resetting', 'repairing'):
            raise ProviderDenied('Workspace must be stopped or idle before recovery.')
        with closing(self._queue(host, owner, actor, mode, identifier)) as queue:
            row = queue.workspace(owner)
            if row is not None and row['slot'] == identifier and row['kind'] == 'repair':
                context = queue.repair_claim(owner, identifier)
                if context is None:
                    raise ProviderDenied('Recovery admission unavailable.')
                context = json.loads(context['context'])
                if context.get('mode') != mode or context.get('actor') != actor:
                    raise ProviderDenied('Conflicting VM recovery command.')
                source = context['source_generation']
                target = context['target_generation']
            else:
                source = state['generation']
                target = source + 1 if state['state'] == 'running' else source
                context = {'mode': mode, 'actor': actor, 'source_generation': source,
                           'target_generation': target}
                if mode == 'reset':
                    context['source_disk_generation'] = state['disk_generation']
                queue.reserve_repair(owner, identifier, source, context)

            if mode == 'reset':
                event = self._reset_audit(host, owner, actor, identifier)
            if target != source and state['state'] == 'running':
                host.store.stop(host.owner, source)
                host.session = None
                state = host.store.inspect(host.owner)
            if mode == 'repair' and target != source and state['state'] == 'stopped':
                # Resume after a lost reply between host fencing and slot advance.
                queue.advance_repair_after_fence(owner, identifier, source, target)
            if mode == 'reset':
                queue.require_repair({'owner': owner, 'generation': source,
                                      'slot': identifier, 'kind': 'repair', 'context': context})
                result = host.store.reset(host.owner, UUID(identifier), target)
                if result['state'] != 'stopped' or result['retirement']['command'] != identifier:
                    raise ProviderDenied('Reset outcome remains unresolved.')
                if not audit_accepted(maintenance_audit(host, {'action': 'finish', 'event': event, 'outcome': 'retired'})):
                    raise ProviderDenied('Reset audit outcome unconfirmed.')
                self._complete_reset(host, owner, identifier, queue)
                return {'status': 'completed', 'mode': mode, 'command': identifier}

            request = {'operation': 'workspace.repair', 'version': 1,
                       'command_id': identifier, 'expected_revision': source,
                       'reason': ('base-series-move' if actor == HOST_ACTOR
                                  else 'member-requested-system-repair'), 'preserve_home': True}
            with closing(self._repair_audit(host)) as audit:
                claim = {'owner': owner, 'generation': target, 'slot': identifier,
                         'kind': 'repair', 'context': context}
                state = host.store.repair(host.owner, request, target, actor=actor, audit=audit,
                                          exclusion=lambda _: queue.require_repair(claim))
                result = WorkspaceRepairCoordinator(host.store, queue, audit, actor=actor)._result(
                    host.owner, request, state)
            return {'status': result['status'], 'mode': mode, 'command': identifier}

    @staticmethod
    def _complete_reset(host, owner, identifier, queue):
        row = queue.workspace(owner)
        retained = queue.repair_claim(owner, identifier)
        if retained is None:
            raise ProviderDenied('Reset admission unavailable.')
        context = json.loads(retained['context'])
        claim = {'owner': owner, 'generation': row['generation'], 'slot': identifier,
                 'kind': 'repair', 'context': context}

        def stopped(_claim):
            current = host.store.inspect(host.owner)
            retirement = current.get('retirement', {})
            prior = current.get('last_fenced_generation', 0)
            if (current['state'] != 'stopped'
                    or retirement != {'action': 'reset', 'command': identifier,
                                      'expected': context['target_generation']}
                    or current['generation'] != context['target_generation'] + 1
                    or current['disk_generation'] <= context.get('source_disk_generation', 0)
                    or (prior and not host.backend.retirement_confirmed(current, prior))):
                raise ProviderDenied('Reset completion unconfirmed.')
            # Notify extensions while the repair claim is still held, before completion releases it.
            from .firecracker import _tree_contribution
            _tree_contribution('computer.reset', store=host.store, owner=host.owner, state=current)
            return prior

        return queue.complete_reset(claim, stopped)

    def _restart(self, host, owner, actor, identifier):
        """Keep exclusive admission while replacing only the running generation."""
        result = {'status': 'completed', 'mode': 'restart', 'command': identifier}
        boot_command = str(uuid5(UUID(identifier), 'member-vm-restart/boot/v1'))
        with closing(self._queue(host, owner, actor, 'restart', identifier)) as queue:
            receipt = queue.repair_release(owner, identifier)
            if receipt is not None:
                context = json.loads(receipt['result']).get('context', {})
                if (receipt['owner'] != owner_checked(owner)
                        or context.get('mode') != 'restart' or context.get('actor') != actor):
                    raise ProviderDenied('Conflicting VM recovery command.')
                return {**result, 'status': json.loads(receipt['result']).get('status', 'completed')}
            state = host.store.inspect(host.owner)
            host.store._require_not_held(state, 'restart')
            row = queue.workspace(owner)
            if row is not None and row['slot'] == identifier and row['kind'] == 'repair':
                retained = queue.repair_claim(owner, identifier)
                if retained is None:
                    raise ProviderDenied('Recovery admission unavailable.')
                context = json.loads(retained['context'])
                if context.get('mode') != 'restart' or context.get('actor') != actor:
                    raise ProviderDenied('Conflicting VM recovery command.')
            else:
                if state['state'] not in ('stopped', 'running'):
                    raise ProviderDenied('Workspace must be stopped or idle before recovery.')
                context = {'mode': 'restart', 'actor': actor,
                           'source_generation': state['generation'],
                           'source_state': state['state'],
                           'target_generation': state['generation'] + (state['state'] == 'running'),
                           'disk_generation': state['disk_generation']}
                queue.reserve_repair(owner, identifier, state['generation'], context)
            source, stopped = context['source_generation'], context['target_generation']
            claim = {'owner': owner, 'generation': source, 'slot': identifier,
                     'kind': 'repair', 'context': context}
            queue.require_repair(claim)
            event = str(uuid5(UUID(identifier), 'member-vm-restart/audit/v1'))
            from .bot_dispatch import reservation
            metadata = reservation(self.records, 'workspace-restart',
                                   {'owner': owner, 'actor': actor, 'command': identifier})
            if maintenance_audit(host, {'action': 'reserve', 'event': event,
                                        'metadata': metadata}) != event:
                raise ProviderDenied('Restart audit reservation unavailable.')
            if context['source_state'] == 'running' and state['generation'] == source:
                if state['state'] not in ('running', 'stopping'):
                    raise ProviderDenied('Restart source changed.')
                host.store.stop(host.owner, source)
                host.session = None
                state = host.store.inspect(host.owner)
            prior = source if context['source_state'] == 'running' else state.get('last_fenced_generation', 0)
            if prior and not host.backend.retirement_confirmed(state, prior):
                raise ProviderDenied('Restart retirement unconfirmed.')
            if state['state'] == 'stopped' and state['generation'] == stopped:
                host.adapter.wait_prepared(host.owner, state)
                queue.require_repair(claim)
                try:
                    state = host.store.boot(host.owner, UUID(boot_command), stopped, boot_mode='desktop')
                except Exception:
                    state = host.store.inspect(host.owner)
                    if (state['state'] != 'starting'
                            or state['generation'] != stopped + 1
                            or state.get('last_command') != boot_command):
                        raise
            if (state['state'] in ('starting', 'stopping') and state['generation'] == stopped + 1
                    and state.get('last_command') == boot_command
                    and state['disk_generation'] == context['disk_generation']):
                state = host.store.stop(host.owner, stopped + 1, expected_command=boot_command)

            if state['state'] == 'stopped' and state['generation'] == stopped + 2:
                def failed(_claim):
                    current = host.store.inspect(host.owner)
                    if (current['state'] != 'stopped' or current['generation'] != stopped + 2
                            or current.get('last_command') != boot_command
                            or current['disk_generation'] != context['disk_generation']
                            or current.get('last_fenced_generation') != stopped + 1
                            or not host.backend.retirement_confirmed(current, stopped + 1)
                            or (prior and not host.backend.retirement_confirmed(current, prior))):
                        raise ProviderDenied('Failed restart retirement unconfirmed.')
                    return stopped + 1

                failed(claim)
                if not audit_accepted(maintenance_audit(host, {'action': 'finish', 'event': event, 'outcome': 'failed'})):
                    raise ProviderDenied('Restart audit outcome unconfirmed.')
                queue.fail_restart(claim, failed)
                return {**result, 'status': 'failed'}

            def started(_claim):
                current = host.store.inspect(host.owner)
                if (current['state'] != 'running' or current['generation'] != stopped + 1
                        or current['last_command'] != boot_command
                        or current['disk_generation'] != context['disk_generation']
                        or not host.backend.running(current)
                        or (prior and not host.backend.retirement_confirmed(current, prior))):
                    raise ProviderDenied('Restart completion unconfirmed.')
                return current['generation']

            started(claim)
            if not audit_accepted(maintenance_audit(host, {'action': 'finish', 'event': event, 'outcome': 'created'})):
                raise ProviderDenied('Restart audit outcome unconfirmed.')
            queue.complete_restart(claim, started)
            return result
