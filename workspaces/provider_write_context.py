"""The run context that a route proxy write's remembered approval binds (ADR 0230).

The context comes from the shared node, never from Django. This application guard
reads the current admitted run and its node authority. It does not resolve
credentials, approve effects, or send a write. ADR 0230 slice 5e-3 removed the
write tool context, with its turn input snapshot and its exact destination.
"""
from copy import deepcopy
import hashlib
import json
import time
from typing import Protocol

from .connector_service import _owner, _uuid
from .firecracker import ProviderDenied
from .node_authority import NodeAuthorityBinding
from .node_authority_runtime import company_binding, held, read_node_authority

AUTHORITY_HOLD_SECONDS = 6
AUTHORITY_HOLD_INTERVAL = .25


class CurrentWriteRun(Protocol):
    def __call__(self, owner: dict, run: str) -> dict:
        """Return the current admitted run from its trusted host channel."""
        ...


def _policy_digest(policy):
    """The member's effective policy, as a remembered approval binds it."""
    effective = {'operations': sorted(policy['operations']), 'destinations': sorted(policy['destinations'])}
    return hashlib.sha256(json.dumps(effective, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class NodeProviderWriteContext:
    def __init__(self, path, *, binding, server_uid, current_run: CurrentWriteRun, wall=time.time):
        if (type(binding) is not NodeAuthorityBinding or type(server_uid) is not int or server_uid < 0
                or not all(callable(value) for value in (current_run, wall))):
            raise ProviderDenied('Route write node dependencies unavailable.')
        self.path, self.binding, self.server_uid = path, binding, server_uid
        self.current_run, self.wall = current_run, wall

    def _run(self, owner, run):
        """The admitted run of `owner` and the node authority it was admitted under."""
        admitted = self.current_run(deepcopy(owner), run)
        if type(admitted) is not dict or admitted.get('schema') != 2 or admitted.get('owner') != owner or admitted.get('run') != run:
            raise ProviderDenied('Route write run unavailable.')
        # ADR 0107: the run's grant names its owner's company binding on this node.
        binding = company_binding(self.binding, admitted.get('node_binding'), owner['tenant'],
                                  'Route write node assignment changed.')
        # A lapse of published freshness (the next document being installed)
        # is held and retried as every other reader does; an approved connector
        # write was recorded failed on one such lapse (2026-09-21). A final denial is raised as it stands.
        current = held(lambda: read_node_authority(self.path, binding=binding, server_uid=self.server_uid,
                                                   session_digest=admitted['session_digest'],
                                                   named=binding.tenant != self.binding.tenant),
                       wait=AUTHORITY_HOLD_SECONDS, interval=AUTHORITY_HOLD_INTERVAL)
        session, policy = current['session'], current['policy']
        if (session['subject'] != owner['subject'] or session['workspace'] != owner['workspace']
                or session['session_epoch'] != admitted['session_epoch']
                or session['permission_revision'] != admitted['permission_revision']
                or policy['subject'] != owner['subject']):
            raise ProviderDenied('Route write session changed.')
        return admitted, policy

    def route_context(self, owner, run):
        """ADR 0230: the invocation and policy that a route proxy write's remembered approval binds.

        The route proxy has no turn input snapshot, so this is only the part of the write
        context that names the bot run and the member's effective policy.
        """
        admitted, policy = self._run(_owner(owner), _uuid(run, 'run'))
        if policy['obligations'] or policy['resource_ceilings'] or self.wall() >= admitted['run_deadline']:
            raise ProviderDenied('Route write authority unavailable.')
        return {'invocation': {**{key: admitted[key] for key in ('bot_version', 'conversation', 'message')},
                               'tenant_epoch': admitted['node_binding']['tenant_epoch']},
                'policy_digest': _policy_digest(policy), 'run_deadline': admitted['run_deadline'],
                **({'remembered_approvals': False} if policy.get('remembered_approvals') is False else {})}
