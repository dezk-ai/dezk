"""Free a deleted member's computer (ADR 0150 slice 2).

The control plane names the owner after it has recorded the deletion; the
browser names nothing. The host deletes through the workspace store's own
delete, which requires a stopped computer at the expected generation and
retires the disk key. A member whose
computer the host never provisioned has nothing to free.
"""

from contextlib import nullcontext
import re
from uuid import UUID

from .admission_owner import owner_checked
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied

CONFIRMATION = 'DELETE'


def checked_command(value):
    if not isinstance(value, dict) or set(value) != {'command', 'confirmation'}:
        raise ProviderDenied('Invalid member deletion command.')
    try:
        command = str(UUID(value['command']))
    except (TypeError, ValueError, AttributeError):
        raise ProviderDenied('Invalid member deletion command.') from None
    if command != value['command'] or value['confirmation'] != CONFIRMATION:
        raise ProviderDenied('Explicit member deletion confirmation required.')
    return command


OPERATOR_NAME = re.compile(r'[A-Za-z0-9_.@+:-]{1,150}')  # for example operator:<name>
MODES = ('delete', 'reset')


def _operator(value):
    """An operator's retirement of a stopped computer: the account name that the control plane checked."""
    if (not isinstance(value, dict) or set(value) != {'kind', 'id'} or value['kind'] != 'operator'
            or type(value['id']) is not str or OPERATOR_NAME.fullmatch(value['id']) is None):
        raise ProviderDenied('Invalid computer retirement actor.')
    return value


def _mode(value):
    if value not in MODES:
        raise ProviderDenied('Invalid computer retirement mode.')
    return value


def _actor(value):
    if value == {'kind': 'system', 'id': 'directory'}:
        return value  # ADR 0150 slice 3: the directory's wait elapsed; the control plane recorded it.
    if not isinstance(value, dict) or set(value) != {'kind', 'id'} or value['kind'] != 'customer':
        raise ProviderDenied('Invalid member deletion actor.')
    try:
        if str(UUID(value['id'])) != value['id']:
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        raise ProviderDenied('Invalid member deletion actor.') from None
    return value


class MemberDeletion:
    """Retire one member's computer under the same lock its chat host uses."""

    def __init__(self, store, hosts):
        self.store, self.hosts = store, hosts

    def inspect(self, owner, actor, command, mode=None):
        """Read the original authenticated journal without performing an effect. ``mode`` is set only
        for an operator's retirement of a stopped computer: ``delete`` or ``reset`` (a new empty disk)."""
        owner_checked(owner)
        if mode is None:
            _actor(actor)
        else:
            _operator(actor), _mode(mode)
        command = checked_command(command)
        finished = 'stopped' if mode == 'reset' else 'deleted'
        subject = Owner(*(UUID(owner[name]) for name in ('tenant', 'subject', 'workspace')))
        host = self.hosts.get(owner['workspace'])
        if host is not None and host.owner.fields() != owner:
            raise ProviderDenied('Workspace not found.')
        if isinstance(self.store, LocalWorkspaceStore):
            self.store._require_unmanaged('deletion')
        with host.lock if host is not None else nullcontext():
            with self.store.workspace_locked(subject):
                if not self.store._path(subject).exists():
                    status = 'absent'
                else:
                    state = self.store._load(subject)
                    retirement = state.get('retirement')
                    status = ('completed' if state['state'] == finished and retirement
                              and retirement.get('command') == command and 'retiring_disk' not in state else
                              'ready' if state['state'] == 'stopped' and (not retirement
                                  or retirement.get('command') != command) and 'retiring_disk' not in state else 'busy')
                    if state.get('hold'):
                        status = 'busy'
                return {'status': status, 'command': command}

    def execute(self, owner, actor, command, mode=None):
        owner_checked(owner)
        if mode is None:
            actor = _actor(actor)
        else:
            actor, _ = _operator(actor), _mode(mode)
        command = checked_command(command)
        subject = Owner(*(UUID(owner[name]) for name in ('tenant', 'subject', 'workspace')))
        host = self.hosts.get(owner['workspace'])
        if host is not None and host.owner.fields() != owner:
            raise ProviderDenied('Workspace not found.')
        if host is None:
            return self._delete(subject, owner, actor, command, mode)
        with host.lock:
            result = self._delete(subject, owner, actor, command, mode)
            if result['status'] in ('completed', 'absent') and mode != 'reset':
                # Its dispatch loop ends and the router forgets it, as for a finished room turn.
                host.retired = True
            return result

    def _delete(self, subject, owner, actor, command, mode=None):
        if isinstance(self.store, LocalWorkspaceStore):
            self.store._require_unmanaged('deletion')
        if not self.store._path(subject).exists():
            return {'status': 'absent', 'command': command}
        state = self.store.inspect(subject)
        retirement = state.get('retirement') or {}
        if state['state'] == 'deleted' and retirement.get('command') != command:
            if mode == 'reset':
                return {'status': 'busy', 'command': command}  # A deleted computer has no disk to renew.
            return {'status': 'completed', 'command': command}  # Already freed by an earlier request.
        if retirement.get('command') == command:
            expected = retirement['expected']  # Replay after a lost reply or an interrupted retirement.
        elif state['state'] == 'stopped':
            expected = state['generation']
        else:
            # A running computer stops at the next publication after suspension; ask again then.
            return {'status': 'busy', 'command': command}
        if mode == 'reset':
            # An operator's retirement of a member's current computer: a new empty disk on the current
            # image, so the member's next turn starts as on a new computer.
            result = self.store.reset(subject, UUID(command), expected)
        else:
            result = self.store.delete(subject, UUID(command), expected)
        if (result['state'] != ('stopped' if mode == 'reset' else 'deleted')
                or result['retirement']['command'] != command):
            raise ProviderDenied('Member deletion outcome remains unresolved.')
        return {'status': 'completed', 'command': command}
