"""Authority and provisioning for the tenant's model key.

The authority admits the tenant's current registered binding from the
model-key registry (ADR 0070). ADR 0200 removed the launcher's frozen
manifest key, so no other binding exists. Creates and retires for the tenant
are admitted so the control plane can rotate; resolves are admitted only
for the current key: for a model round under its admitted dispatch, or for
the Models tab's Test (reason `model.test`, ADR 0076) without one. This host
service grants no guest authority and never stores provider key bytes.

ADR 0070 amendment 2026-10-12: in a world that serves several companies
(ADR 0107) the authority also admits another company served by this world,
each against that company's own registered binding and its own dispatch.
Which companies are served comes from the node, never from the request.
"""

import os
import resource
from uuid import UUID

from .service_rpc import rpc, serve
from .key_protocol import ADMIN_KEY_REASON, ADMIN_ROUND_FIELDS, REGISTRY_KEY_REASONS, REVIEW_KEY_REASON, REVIEW_ROUND_FIELDS, admin_round_checked, binding_checked, review_round_checked
from .firecracker import ProviderDenied
from .model_protocol import MAX_ROUNDS
from .model_key_registry import configured_registry

# A dispatch check refused by a lapse of published freshness (the next node
# document being installed after an approval changed policy: the product
# owner's turn on iteration 93, 2026-09-21, ended in round 5 for one such
# instant) is asked again this long, inside the key store's own wait on this
# authority (ADR 0073).
DISPATCH_HOLD_SECONDS = 6
DISPATCH_HOLD_INTERVAL = .25
# A review must answer inside the reviewer transport deadline, so its key
# resolution waits for a freshness lapse only this long (ADR 0083 amendment
# 2026-10-02); past it the review holds rather than ending later.
REVIEW_DISPATCH_HOLD_SECONDS = 1


class ModelProviderKeyAuthority:
    """Admit the tenant's current key binding only while its bot dispatch is current.

    `registry(tenant)` returns the control plane's current handle and binding,
    or None when the tenant has registered no key; it is consulted per call so
    a rotation takes effect on the next round.

    `served(tenant)` returns True for a company this world serves and raises
    otherwise (ADR 0070 amendment 2026-10-12). Without it only the launch
    tenant is admitted. Each company is admitted only against its own
    registered binding.
    """

    def __init__(self, dispatch, *, allowed_uid, registry, tenant, served=None, current_for=None):
        if not callable(registry):
            raise ProviderDenied("Invalid model-key authority configuration.")
        if served is not None and not callable(served):
            raise ProviderDenied("Invalid model-key authority configuration.")
        if not callable(dispatch) or type(allowed_uid) is not int or allowed_uid < 0:
            raise ProviderDenied("Invalid model-key authority configuration.")
        self.tenant = tenant
        try:
            if str(UUID(self.tenant)) != self.tenant:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied("Invalid model-key authority configuration.") from None
        self.dispatch = dispatch
        self.registry = registry
        # ADR 0199: with `current_for`, a resolve may name the current version of
        # any named key of the company; without it, only the default key's.
        if current_for is not None and not callable(current_for):
            raise ProviderDenied("Invalid model-key authority configuration.")
        self.current_for = current_for
        self.served = served
        self.allowed_uid = allowed_uid

    def _tenant(self, binding):
        """The verified binding's company: the launch tenant, or another
        company the node says this world serves."""
        tenant = binding["owner"]["tenant"]
        if tenant == self.tenant:
            return tenant
        # An unserved company is refused like an unregistered one, so it
        # appears not to exist.
        try:
            served = self.served is not None and self.served(tenant) is True
        except ProviderDenied:
            served = False
        if not served:
            raise ProviderDenied("Model-key binding is unavailable.")
        return tenant

    def _current(self, tenant, provider="anthropic", key_version=None):
        """The registered binding a resolve must name, or None."""
        if self.current_for is not None and key_version is not None:
            from .model_key_registry import current_checked
            answer = current_checked(self.current_for(tenant, provider, key_version), tenant, provider)
            return (answer["binding"] if answer is not None else None), "registered"
        answer = (self.registry(tenant) if provider == "anthropic"
                  else self.registry(tenant, provider=provider))
        return (answer["binding"] if answer is not None else None), "registered"

    def handle(self, request, uid):
        if uid != self.allowed_uid or type(request) is not dict:
            raise ProviderDenied("Model-key authority caller denied.")
        action = request.get("operation")
        fields = {"operation", "binding"}
        # ADR 0305: a dictation clip reads the key as a Test does: no dispatch, the current binding only.
        test = action == "resolve" and request.get("reason") in REGISTRY_KEY_REASONS
        review = action == "resolve" and request.get("reason") == REVIEW_KEY_REASON
        admin = action == "resolve" and request.get("reason") == ADMIN_KEY_REASON
        if action == "resolve":
            fields |= ({"reason"} if test else set(REVIEW_ROUND_FIELDS) if review
                       else set(ADMIN_ROUND_FIELDS) if admin
                       else {"dispatch", "generation", "request", "round", "reason"})
        if set(request) != fields:
            raise ProviderDenied("Model-key binding is unavailable.")
        binding = binding_checked(request.get("binding"), "model-provider-key")
        tenant = self._tenant(binding)
        if action in {"create", "retire"}:
            # The control plane rotates: any version of this tenant's key may be
            # created or retired.
            return {"tenant": tenant, "profile": "registered"}
        current, profile = self._current(tenant, binding["provider"], binding["key_version"])
        if current is None or binding != current:
            raise ProviderDenied("Model-key binding is unavailable.")
        if test:
            # ADR 0076: the Models tab's Test reads the current key inside the
            # registry process to verify the model id; no dispatch is needed
            # and none is checked. The key store admits the reason to the registrar
            # identity only.
            return {"tenant": tenant, "profile": profile}
        if review:
            return self._review(request, tenant, profile)
        if admin:
            # ADR 0015 administrative round section: no dispatch exists. The key store
            # admits the reason to the administrative round service only; this
            # authority admits only the tenant's current binding.
            return {"tenant": tenant, "profile": profile, **admin_round_checked(request)}
        if action != "resolve" or request.get("reason") != "model.respond":
            raise ProviderDenied("Model-key operation denied.")
        try:
            dispatch = str(UUID(request["dispatch"]))
            request_id = str(UUID(request["request"]))
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied("Model-key round authority is invalid.") from None
        if (dispatch != request["dispatch"] or request_id != request["request"]
                or type(request["generation"]) is not int or request["generation"] < 1
                or type(request["round"]) is not int or not 1 <= request["round"] <= MAX_ROUNDS):
            raise ProviderDenied("Model-key round authority is invalid.")
        from .node_authority_runtime import held
        grant = held(lambda: self.dispatch(dispatch),
                     wait=DISPATCH_HOLD_SECONDS, interval=DISPATCH_HOLD_INTERVAL)
        if (type(grant) is not dict or grant.get("run") != dispatch
                or grant.get("generation") != request["generation"]
                or grant.get("owner", {}).get("tenant") != tenant):
            raise ProviderDenied("Model-key dispatch authority ended.")
        return {
            "tenant": tenant,
            "dispatch": dispatch,
            "generation": request["generation"],
            "sequence": grant.get("sequence"),
            "profile": profile,
        }

    def _review(self, request, tenant, profile):
        """ADR 0045 amendment 2026-10-02: one admitted review of this tenant's
        run. The key store admits the reason to the reviewer identity only; this
        authority admits it only while the run's current dispatch authority
        names the same tenant and generation."""
        scope = review_round_checked(request)
        from .node_authority_runtime import held
        grant = held(lambda: self.dispatch(scope["dispatch"]),
                     wait=REVIEW_DISPATCH_HOLD_SECONDS, interval=DISPATCH_HOLD_INTERVAL)
        if (type(grant) is not dict or grant.get("run") != scope["dispatch"]
                or grant.get("generation") != scope["generation"]
                or grant.get("owner", {}).get("tenant") != tenant):
            raise ProviderDenied("Model-key dispatch authority ended.")
        return {
            "tenant": tenant,
            "dispatch": scope["dispatch"],
            "generation": scope["generation"],
            "sequence": grant.get("sequence"),
            "profile": profile,
            "reason": REVIEW_KEY_REASON,
        }


def configured_world(registry, world):
    """The authority's registry and, in a world serving several companies,
    its served-company check (ADR 0070 amendment 2026-10-12).

    Only a node-mode world serves several companies. The node answers which,
    from the company journals it holds, so a company that is not ready in
    this world is refused.
    """
    if type(world) is not bool:
        raise ProviderDenied("Invalid model-key authority configuration.")
    if not world:
        from .model_key_registry import configured_current_for
        return {"registry": configured_registry(registry), "current_for": configured_current_for(registry)}
    if type(registry) is not dict or set(registry) != {"node"}:
        raise ProviderDenied("Invalid model-key authority configuration.")
    from .node_model_registry import NodeModelRegistry
    node = NodeModelRegistry(registry["node"])
    return {"registry": node.key, "served": node.serves, "current_for": node.key_for}


def authority_process(config, uid, gid):
    """Run the fixed authority as the model service identity."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)
    with serve(*_authority(config), gid) as server:
        server.serve_forever(poll_interval=0.1)


def authority_instance(stop, config, uid, gid):
    """The authority as an instance of the broker domain process (ADR 0068 amendment 2026-11-02,
    An internal issue), under the identity that the domain process already holds."""
    if os.getuid() != uid or os.geteuid() != uid or os.getegid() != gid:
        raise ProviderDenied("Domain instance identity conflicts with its process.")
    path, core = _authority(config)
    stop.run(lambda: serve(path, core, gid), poll_interval=0.1)


def _authority(config):
    if set(config) - {"socket", "dispatch", "tenant", "custody_uid", "registry", "world"}:
        raise ProviderDenied("Invalid model-key authority configuration.")
    target = config["dispatch"]
    registry = config.get("registry")
    core = ModelProviderKeyAuthority(
        lambda run: rpc(
            target["socket"], {"action": "check", "run": run},
            expected_uid=target["uid"],
        ),
        allowed_uid=config["custody_uid"],
        tenant=config.get("tenant"),
        **configured_world(registry, config.get("world", False)),
    )
    return config["socket"], core
