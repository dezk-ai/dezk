"""The tenant's current model-provider key, answered from the control plane.

ADR 0070 registers a tenant's Anthropic key from the web shell: the key store holds
the bytes, Django holds the handle and binding. This module lets the runtime
follow that registration instead of a frozen launcher manifest. The key
authority asks it which binding is current before admitting a resolve, and
the model broker asks it which handle to resolve for a round. Neither answer
carries a secret; a registration that the key store refused never appears here
because the row is saved only after the key store acknowledged the create.
"""
from uuid import UUID

from .service_rpc import rpc
from .key_protocol import MODEL_PROVIDERS, binding_checked
from .firecracker import ProviderDenied



def _tenant(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied("Invalid model-key registry tenant.") from None
    return value


def current_checked(value, tenant, provider="anthropic"):
    """A registry answer: None, or the tenant's current handle and binding."""
    if provider not in MODEL_PROVIDERS:
        raise ProviderDenied("Invalid model-key provider.")
    if value is None:
        return None
    if type(value) is not dict or set(value) != {"handle", "binding"}:
        raise ProviderDenied("Invalid model-key registry answer.")
    try:
        handle = str(UUID(value["handle"]))
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied("Invalid model-key registry answer.") from None
    if handle != value["handle"]:
        raise ProviderDenied("Invalid model-key registry answer.")
    binding = binding_checked(value["binding"], "model-provider-key")
    if binding["owner"]["tenant"] != tenant or binding["provider"] != provider:
        raise ProviderDenied("Model-key registry answer names another tenant or provider.")
    return {"handle": handle, "binding": binding}


def _version(value):
    if type(value) is not int or not 1 <= value < 2 ** 63:
        raise ProviderDenied("Invalid model-key version.")
    return value


class ModelKeyRegistry:
    """Answer `current` and `current-for` for one caller identity from trusted lookups."""

    def __init__(self, current, *, allowed_uid, current_for=None):
        if (not callable(current) or (current_for is not None and not callable(current_for))
                or type(allowed_uid) is not int or allowed_uid < 0):
            raise ProviderDenied("Invalid model-key registry configuration.")
        self.current, self.current_for, self.allowed_uid = current, current_for, allowed_uid

    def handle(self, request, uid):
        if uid != self.allowed_uid or type(request) is not dict:
            raise ProviderDenied("Model-key registry caller denied.")
        if request.get("action") == "current-for":
            if self.current_for is None or set(request) != {"action", "tenant", "provider", "key_version"}:
                raise ProviderDenied("Invalid model-key registry request.")
            tenant, provider = _tenant(request["tenant"]), request["provider"]
            if provider not in MODEL_PROVIDERS:
                raise ProviderDenied("Invalid model-key provider.")
            return current_checked(self.current_for(tenant, provider, _version(request["key_version"])), tenant, provider)
        if request.get("action") != "current" or set(request) - {"provider"} != {"action", "tenant"}:
            raise ProviderDenied("Invalid model-key registry request.")
        tenant = _tenant(request["tenant"])
        provider = request.get('provider', 'anthropic')
        if provider not in MODEL_PROVIDERS:
            raise ProviderDenied('Invalid model-key provider.')
        answer = self.current(tenant) if provider == 'anthropic' else self.current(tenant, provider=provider)
        return current_checked(answer, tenant, provider)


def registry_client(socket_path, expected_uid):
    """`current(tenant)` over the registry socket, validated on the way back."""
    if not isinstance(socket_path, str) or not socket_path:
        raise ProviderDenied("Invalid model-key registry socket.")
    if type(expected_uid) is not int or expected_uid < 0:
        raise ProviderDenied("Invalid model-key registry identity.")

    def current(tenant, provider="anthropic"):
        tenant = _tenant(tenant)
        if provider not in MODEL_PROVIDERS:
            raise ProviderDenied("Invalid model-key provider.")
        return current_checked(
            rpc(socket_path, {"action": "current", "tenant": tenant, **({"provider": provider} if provider != "anthropic" else {})}, expected_uid=expected_uid),
            tenant, provider)
    return current


def registry_current_for_client(socket_path, expected_uid):
    """`current_for(tenant, provider, key_version)` over the registry socket (ADR 0199)."""
    if not isinstance(socket_path, str) or not socket_path:
        raise ProviderDenied("Invalid model-key registry socket.")
    if type(expected_uid) is not int or expected_uid < 0:
        raise ProviderDenied("Invalid model-key registry identity.")

    def current_for(tenant, provider, key_version):
        tenant = _tenant(tenant)
        if provider not in MODEL_PROVIDERS:
            raise ProviderDenied("Invalid model-key provider.")
        return current_checked(rpc(socket_path, {"action": "current-for", "tenant": tenant, "provider": provider,
                                                 "key_version": _version(key_version)}, expected_uid=expected_uid),
                               tenant, provider)
    return current_for


def configured_current_for(config):
    """The `current_for` lookup matching `configured_registry(config)`."""
    if type(config) is dict and set(config) == {'node'}:
        from .node_model_registry import NodeModelRegistry
        return NodeModelRegistry(config['node']).key_for
    if type(config) is not dict or set(config) != {'socket', 'uid'}:
        raise ProviderDenied('Invalid model-key registry configuration.')
    return registry_current_for_client(config['socket'], config['uid'])


def configured_registry(config):
    if type(config) is dict and set(config) == {'node'}:
        from .node_model_registry import NodeModelRegistry
        return NodeModelRegistry(config['node']).key
    if type(config) is not dict or set(config) != {'socket', 'uid'}:
        raise ProviderDenied('Invalid model-key registry configuration.')
    return registry_client(config['socket'], config['uid'])


def django_current_model_key(provider="anthropic"):
    """The control plane's answer, imported lazily so runtime processes never load Django."""
    def current(tenant, provider=provider):
        if provider not in MODEL_PROVIDERS:
            raise ProviderDenied("Invalid model-key provider.")
        from tenancy.model_provider_keys import current_key, key_binding
        from tenancy.models import Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        record = current_key(organization, provider)
        if record is None:
            return None
        return {"handle": str(record.handle), "binding": key_binding(record)}
    return current


def django_current_model_key_for():
    """ADR 0199: the control plane's current version of the named key that holds
    one version, imported lazily so runtime processes never load Django."""
    def current_for(tenant, provider, key_version):
        if provider not in MODEL_PROVIDERS:
            raise ProviderDenied("Invalid model-key provider.")
        from tenancy.model_provider_keys import current_for as named_current, key_binding
        from tenancy.models import Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        record = named_current(organization, provider, _version(key_version))
        if record is None:
            return None
        return {"handle": str(record.handle), "binding": key_binding(record)}
    return current_for
