"""Current per-call destination authority for host browser tool calls.

The resolver reads the host's own generation stores: the pinned hostname
policy and the current window binding. Nothing here comes from the guest or
the model. This is an application guard; the generation packet rules and the
DNS proxy remain the operating-system boundary for reachability.
"""
import time

from .firecracker import ProviderDenied
from .hostname_egress_generation_policy import GenerationHostnamePolicyStore
from .hostname_policy import HostnamePolicyError, decide
from .hostname_policy_binding import HostnamePolicyBindingError, HostnamePolicyBindingStore


class GenerationDestinations:
    """Admit one exact route against a generation's current policy and binding."""

    def __init__(self, policies, bindings, *, wall=time.time):
        if (not isinstance(policies, GenerationHostnamePolicyStore)
                or not isinstance(bindings, HostnamePolicyBindingStore)
                or not callable(wall)):
            raise ProviderDenied("Browser destination authority unavailable.")
        self.policies, self.bindings, self.wall = policies, bindings, wall

    def available(self, *, owner, generation):
        """Whether the generation has a current, non-empty policy and binding.

        Without one no browser tool is declared, as well as none executed.
        """
        try:
            now = int(self.wall())
            matches = [context for context in self.policies.tenant_contexts(owner["tenant"])
                       if context["owner"] == owner and context["generation"] == generation]
            if len(matches) != 1:
                return False
            policy = self.policies.require(matches[0], now=now)
            if policy["mode"] == "none":
                return False
            binding = self.bindings.current(policy, owner=owner, generation=generation, now=now)
            return now < binding["expires_at"]
        except (ProviderDenied, HostnamePolicyError, HostnamePolicyBindingError,
                KeyError, TypeError, ValueError, OverflowError):
            return False

    def resolve(self, *, owner, generation, scheme, hostname, port):
        """Return the admitted route's identity, or deny.

        The record binds the canonical route, the pinned policy digest, and the
        window of the generation's current binding. It is valid only now; a
        caller re-resolves immediately before each relay command.
        """
        try:
            now = self.wall()
            if type(now) not in (int, float) or now != now or now < 0:
                raise ValueError
            now = int(now)
            if type(owner) is not dict or type(generation) is not int or generation < 1:
                raise ValueError
            matches = [context for context in self.policies.tenant_contexts(owner["tenant"])
                       if context["owner"] == owner and context["generation"] == generation]
            if len(matches) != 1:
                raise ValueError
            policy = self.policies.require(matches[0], now=now)
            if policy["mode"] == "none":
                raise ValueError
            binding = self.bindings.current(policy, owner=owner, generation=generation, now=now)
            decision = decide(policy, hostname=hostname, protocol=scheme, port=port, at=now)
            if (decision["decision"] != "allow"
                    or decision["policy_digest"] != binding["policy_digest"]
                    or not now < binding["expires_at"]):
                raise ValueError
            return {"scheme": decision["protocol"], "hostname": decision["hostname"],
                    "port": decision["port"], "policy_digest": binding["policy_digest"],
                    "binding_window": binding["window"], "expires_at": binding["expires_at"]}
        except (ProviderDenied, HostnamePolicyError, HostnamePolicyBindingError,
                KeyError, TypeError, ValueError) as exc:
            raise ProviderDenied("Browser destination not admitted.") from exc
