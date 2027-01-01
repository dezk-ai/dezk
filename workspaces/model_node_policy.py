"""Node-backed model policy application guard; no guest or network enforcement."""
from copy import deepcopy
from hashlib import sha256
import math
import time

from .desktop_authority import canonical_bytes, digest_checked, integer_checked, uuid_checked
from .admission_owner import owner_checked
from .errors import ProviderDenied
from .node_authority import NodeAuthorityBinding, _ordered
from .node_authority_runtime import held, read_node_authority

MODEL_CAPABILITY = 'model:respond'


class NodeModelPolicyAdapter:
    """One admitted run, using the existing broker policy callable contract."""
    FIELDS = ('owner', 'run', 'generation', 'bot_version', 'conversation', 'message',
              'statement_version', 'session_digest', 'session_epoch', 'permission_revision',
              'run_deadline')

    def __init__(self, path, *, binding, server_uid, admission, ceiling, wall=time.time, named=False):
        # ADR 0107: ``binding`` is the run owner's company binding; ``named``
        # marks a company other than the node's launch company.
        if (type(binding) is not NodeAuthorityBinding or type(server_uid) is not int
                or server_uid < 0 or not callable(wall) or type(named) is not bool):
            raise ProviderDenied('Trusted model node assignment required.')
        _ordered(ceiling)
        try:
            owner_checked(admission['owner'])
            uuid_checked(admission['run'])
            digest_checked(admission['session_digest'])
            integer_checked(admission['session_epoch'], 1)
            integer_checked(admission['permission_revision'])
            if admission['owner']['tenant'] != binding.tenant:
                raise ProviderDenied('Model node owner mismatch.')
            self.fields = self.FIELDS
            if admission.get('schema') == 2:
                from .bot_dispatch import grant_checked
                grant_checked(admission)
                if admission['node_binding'] != {'node': binding.node, 'tenant': binding.tenant, 'tenant_epoch': binding.tenant_epoch}:
                    raise ProviderDenied('Model node dispatch assignment conflicts.')
                self.fields += ('schema', 'node_binding', 'ceiling')
            self.admission = deepcopy({key: admission[key] for key in self.fields})
            self.deadline = admission['run_deadline']
            if type(self.deadline) not in (int, float) or not math.isfinite(self.deadline):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderDenied('Model node admission unavailable.') from exc
        self.path, self.binding, self.server_uid, self.named = path, binding, server_uid, named
        self.ceiling, self.wall = ceiling, wall

    def __call__(self, grant, metadata):
        try:
            if any(grant[key] != self.admission[key] for key in self.fields):
                raise ProviderDenied('Model node admission changed.')
            current = held(lambda: read_node_authority(self.path, binding=self.binding,
                server_uid=self.server_uid, session_digest=self.admission['session_digest'], named=self.named))
            applied, session, policy = (current[key] for key in ('applied', 'session', 'policy'))
            owner = self.admission['owner']
            if (session['subject'] != owner['subject'] or session['workspace'] != owner['workspace']
                    or session['session_epoch'] != self.admission['session_epoch']
                    or session['permission_revision'] != self.admission['permission_revision']):
                raise ProviderDenied('Model node session conflicts with admission.')
            if policy['obligations'] or policy['resource_ceilings']:
                raise ProviderDenied('Model node policy requirements unsupported.')
            now = self.wall()
            if type(now) not in (int, float) or not math.isfinite(now):
                raise ProviderDenied('Model node clock unavailable.')
            ceiling = sorted(set(self.ceiling).intersection(policy['operations']))
            if grant.get('schema') == 2:
                ceiling = sorted(set(ceiling).intersection(grant['ceiling']))
            deadline = min(self.deadline, grant['expires_at'], grant['run_deadline'],
                           session['expires_at_ms'] / 1000, applied['expires_at_ms'] / 1000)
            if now >= deadline:
                raise ProviderDenied('Model node admission expired.')
            # The document's revision moves with every publisher cycle; the
            # policy's revision is the restriction mark, which a round's
            # revalidation before its effect compares (a cycle between the
            # admission and the effect is the same policy).
            revisions = {'node': applied['restriction_high_water']}
            return {
                'dispatch': self.admission['run'],
                'destination': {'provider': 'host-local', 'model': metadata['model']},
                'ceiling': ceiling or ['policy:none'],
                'required_capability': MODEL_CAPABILITY,
                'restriction_revision': applied['restriction_high_water'],
                'current_restriction_revision': applied['restriction_high_water'],
                'policy_revisions': revisions, 'current_policy_revisions': revisions,
                'policy_effect': 'allow' if MODEL_CAPABILITY in ceiling else 'deny',
                'evaluated_at': now, 'expires_at': deadline, 'reevaluate_at': deadline,
            }
        except ProviderDenied:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderDenied('Model node policy unavailable.') from exc

    def revalidate(self, grant, metadata, admitted):
        # ADR 0067: an active run keeps its admitted ceiling intersected with
        # current restrictions. A restriction that leaves this run's effective
        # policy unchanged (another login's revocation, a sign-in on restart)
        # does not end the round; one that narrows it does, and the mark never
        # moves backwards. This reads the authority again and refuses an expired
        # grant, session or document, so the end of the admitted snapshot, at most
        # one grant after the round began, does not count: a model call that is
        # sent again later in the round would otherwise always be refused.
        current = self(grant, metadata)
        expected = {key: current[key] for key in (
            'dispatch', 'ceiling', 'required_capability', 'policy_effect')}
        expected['destination_digest'] = sha256(canonical_bytes(current['destination'])).hexdigest()
        admitted_mark = admitted.get('restriction_revision') if type(admitted) is dict else None
        if (type(admitted) is not dict or any(admitted.get(k) != v for k, v in expected.items())
                or type(admitted_mark) is not int
                or current['restriction_revision'] < admitted_mark
                or current['policy_effect'] != 'allow'):
            raise ProviderDenied('Model node policy changed before effect.')


def configured_node_policy(config):
    """Trusted launcher configuration; absence alone selects the legacy path."""
    from pathlib import Path
    if 'node_policy' not in config:
        return None
    value = config['node_policy']
    if ('managed_policy' in config or config.get('model_protocol_version') != 2
            or type(config.get('model_protocol_version')) is not int
            or type(value) is not dict
            or set(value) - {'named'} != {'socket', 'binding', 'server_uid', 'ceiling'}
            or type(value.get('named', False)) is not bool
            or type(value['socket']) is not str or not value['socket']
            or '\x00' in value['socket'] or not Path(value['socket']).is_absolute()
            or type(value['binding']) is not dict
            or set(value['binding']) != {'node', 'tenant', 'tenant_epoch'}
            or type(value['ceiling']) is not list):
        raise ProviderDenied('Invalid node model policy configuration.')
    try:
        return NodeModelPolicyAdapter(value['socket'],
            binding=NodeAuthorityBinding(**value['binding']), server_uid=value['server_uid'],
            admission=config['binding'], ceiling=tuple(value['ceiling']), named=value.get('named', False))
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderDenied('Invalid node model policy configuration.') from exc
