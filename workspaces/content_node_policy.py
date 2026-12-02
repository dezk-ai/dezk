"""Node-backed application guard for private content delivery."""
import math
from pathlib import Path
import time

from .desktop_authority import digest_checked, integer_checked
from .admission_owner import owner_checked
from .firecracker import ProviderDenied
from .node_authority import NodeAuthorityBinding, _ordered, unsupported_destinations
from .node_authority_runtime import REQUEST_FRESHNESS_WAIT_SECONDS, company_binding, held, read_node_authority


class NodeContentPolicyAdapter:
    def __init__(self, config, *, wall=time.time):
        try:
            if (type(config) is not dict
                    or set(config) != {'socket', 'binding', 'server_uid', 'ceiling'}
                    or type(config['socket']) is not str
                    or not Path(config['socket']).is_absolute() or '\x00' in config['socket']
                    or type(config['binding']) is not dict
                    or set(config['binding']) != {'node', 'tenant', 'tenant_epoch'}
                    or type(config['server_uid']) is not int or config['server_uid'] < 0
                    or type(config['ceiling']) is not list or not callable(wall)):
                raise ValueError
            self.binding = NodeAuthorityBinding(**config['binding'])
            self.ceiling = tuple(config['ceiling'])
            _ordered(self.ceiling)
            self.path, self.server_uid = config['socket'], config['server_uid']
            self.wall = wall
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderDenied('Invalid node content policy configuration.') from exc

    def __call__(self, grant, metadata):
        try:
            owner_checked(grant['owner'])
            digest_checked(grant['session_digest'])
            integer_checked(grant['session_epoch'], 1)
            integer_checked(grant['permission_revision'])
            # ADR 0107: a dispatched grant names its owner's company binding on
            # this node; any other grant is the launch company's.
            tenant = grant['owner']['tenant']
            if grant.get('schema') == 2:
                binding = company_binding(self.binding, grant['node_binding'], tenant,
                                          'Content node owner mismatch.')
            elif tenant != self.binding.tenant:
                raise ProviderDenied('Content node owner mismatch.')
            else:
                binding = self.binding
            # Wait out the install of a changed document; a final refusal is raised at once.
            current = held(lambda: read_node_authority(self.path, binding=binding, server_uid=self.server_uid,
                session_digest=grant['session_digest'], named=binding.tenant != self.binding.tenant),
                wait=REQUEST_FRESHNESS_WAIT_SECONDS)
            applied, session, policy = (current[key] for key in ('applied', 'session', 'policy'))
            owner = grant['owner']
            if (session['subject'] != owner['subject'] or session['workspace'] != owner['workspace']
                    or session['session_epoch'] != grant['session_epoch']
                    or session['permission_revision'] != grant['permission_revision']):
                raise ProviderDenied('Content node session conflicts with dispatch.')
            if unsupported_destinations(policy['destinations']) or policy['obligations'] or policy['resource_ceilings']:
                raise ProviderDenied('Content node policy requirements unsupported.')
            now = self.wall()
            times = (now, grant['expires_at'], grant['run_deadline'])
            if any(type(value) not in (int, float) or not math.isfinite(value) for value in times):
                raise ProviderDenied('Content node deadline unavailable.')
            deadline = min(grant['expires_at'], grant['run_deadline'],
                           session['expires_at_ms'] / 1000, applied['expires_at_ms'] / 1000)
            if now >= deadline:
                raise ProviderDenied('Content node dispatch expired.')
            ceiling = sorted(set(self.ceiling).intersection(policy['operations']))
            if grant.get('schema') == 2:
                from .bot_dispatch import grant_checked
                grant_checked(grant)
                ceiling = sorted(set(ceiling).intersection(grant['ceiling']))
            # The document's revision moves with every publisher cycle (a
            # refreshed login copy, a renewed expiry); the policy's revision is
            # the restriction mark, which moves only when the policy does. A
            # write whose admission straddled a cycle met "Current content
            # delivery policy changed" (seed 40 on iteration 54, 2026-09-19).
            revisions = {'node': applied['restriction_high_water']}
            return {
                'ceiling': ceiling or ['policy:none'],
                'required_capability': 'conversation:deliver',
                'restriction_revision': applied['restriction_high_water'],
                'current_restriction_revision': applied['restriction_high_water'],
                'policy_revisions': revisions, 'current_policy_revisions': revisions,
                'policy_effect': 'allow' if 'conversation:deliver' in ceiling else 'deny',
                'evaluated_at': now, 'expires_at': deadline, 'reevaluate_at': deadline,
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderDenied('Content node policy unavailable.') from exc
