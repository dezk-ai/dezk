"""Deterministic policy admission for opening one desktop window.

This host application guard does not review raw RFB input or website semantics.
The desktop gateway remains the broker boundary for window and RFB authority.
"""
from copy import deepcopy
import hashlib
import math
from uuid import UUID, uuid5

from .desktop_authority import canonical_bytes
from .firecracker import ProviderDenied
from .policy_decision import (PolicyDecisionStore, compile_policy_input,
                              compile_terminal_outcome)


POLICY_CONTEXT_FIELDS = {
    'ceiling', 'required_capability', 'restriction_revision',
    'current_restriction_revision', 'current_policy_revisions',
    'policy_effect', 'evaluated_at', 'expires_at', 'reevaluate_at',
}


def _digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


class DesktopWindowPolicyBroker:
    """Retain one exact decision and terminal window-open outcome."""

    def __init__(self, store, adapter, *, wall):
        if (not isinstance(store, PolicyDecisionStore) or not callable(adapter)
                or not callable(wall)):
            raise ProviderDenied('Trusted desktop window policy is unavailable.')
        self.store, self.adapter, self.wall = store, adapter, wall

    @staticmethod
    def request(claim):
        return str(uuid5(UUID(claim['slot']), 'desktop.window.open'))

    @staticmethod
    def _arguments(binding, claim):
        return {
            'slot': claim['slot'],
            'window_request': DesktopWindowPolicyBroker.request(claim),
            'session_digest': binding['session_digest'],
            'login_epoch': binding['epoch'],
            'mode': 'user-interactive',
        }

    def admit(self, binding, claim):
        request = self.request(claim)
        arguments = self._arguments(binding, claim)
        destination = {
            'kind': 'desktop-window',
            'workspace': claim['owner']['workspace'],
            'generation': claim['generation'],
            'request': request,
        }
        audience = {
            'kind': 'private', 'tenant': claim['owner']['tenant'],
            'subject': claim['owner']['subject'],
        }
        metadata = {
            'request': request, 'operation': 'desktop.window.open',
            'arguments_digest': _digest(arguments),
            'destination_digest': _digest(destination),
            'audience_digest': _digest(audience),
        }
        try:
            context = self.adapter(
                deepcopy(binding), deepcopy(claim), deepcopy(metadata))
        except Exception as exc:
            raise ProviderDenied('Trusted desktop window policy is unavailable.') from exc
        if not isinstance(context, dict) or set(context) != POLICY_CONTEXT_FIELDS:
            raise ProviderDenied('Trusted desktop window policy is unavailable.')
        retained = self.store.find_policy_input(request)
        if retained is None:
            value = compile_policy_input(
                owner=claim['owner'], generation=claim['generation'],
                run=claim['slot'], dispatch=claim['slot'], request=request,
                operation_class='computer-use', operation='desktop.window.open',
                arguments=arguments, destination=destination, audience=audience,
                ceiling=context['ceiling'],
                required_capability=context['required_capability'],
                restriction_revision=context['restriction_revision'],
                current_restriction_revision=context['current_restriction_revision'],
                policy_revisions=binding['policy_revisions'],
                current_policy_revisions=context['current_policy_revisions'],
                policy_effect=context['policy_effect'], obligations=(),
                evaluated_at=context['evaluated_at'], expires_at=context['expires_at'],
                reevaluate_at=context['reevaluate_at'])
        else:
            expected = {
                'owner': claim['owner'], 'generation': claim['generation'],
                'run': claim['slot'], 'dispatch': claim['slot'], 'request': request,
                'operation_class': 'computer-use',
                'operation': 'desktop.window.open',
                'arguments_digest': metadata['arguments_digest'],
                'destination_digest': metadata['destination_digest'],
                'audience_digest': metadata['audience_digest'],
                'ceiling': context['ceiling'],
                'required_capability': context['required_capability'],
                'restriction_revision': max(binding['policy_revisions'].values()),
                'policy_revisions': binding['policy_revisions'],
            }
            if any(retained[name] != item for name, item in expected.items()):
                raise ProviderDenied('Retained desktop window policy conflicts.')
            value = retained
        record = self.store.decide(request, value)
        if record['state'] == 'finished':
            raise ProviderDenied('Retained desktop window outcome prevents replay.')
        decision = record['decision']
        try:
            now = self.wall()
        except Exception:
            now = None
        current = (context['policy_effect'] == 'allow'
                   and context['current_restriction_revision'] == value['restriction_revision']
                   and context['current_policy_revisions'] == value['policy_revisions'])
        timely = (type(now) in (int, float) and math.isfinite(now)
                  and now < decision['expires_at'] and now < decision['reevaluate_at'])
        if decision['decision'] != 'allow' or not current or not timely:
            self.finish(request, value, 'denied', None, {
                'request': request,
                'reason': ('policy-denied' if decision['decision'] == 'deny'
                           else 'policy-stale-or-expired'),
            })
            raise ProviderDenied('Desktop window policy denied.')
        return {'request': request, 'input': value,
                'policy_input_digest': record['policy_input_digest'],
                'policy_result_digest': decision['result_digest']}

    def finish(self, request, value, state, result, evidence):
        return self.store.finish(request, value, compile_terminal_outcome(
            state=state, result=result, evidence=evidence))

    def recover(self, claim):
        """Record uncertainty for an interrupted slot before proven retirement."""
        request = self.request(claim)
        value = self.store.find_policy_input(request)
        if value is None:
            return None
        expected = {
            'owner': claim['owner'], 'generation': claim['generation'],
            'run': claim['slot'], 'dispatch': claim['slot'],
            'request': request, 'operation': 'desktop.window.open',
            'operation_class': 'computer-use',
        }
        if any(value[name] != item for name, item in expected.items()):
            raise ProviderDenied('Retained desktop window policy conflicts.')
        record = self.store.inspect(request)
        if record['state'] == 'finished':
            return record
        return self.finish(request, value, 'unknown', None, {
            'request': request, 'reason': 'interrupted-window-retired',
        })
