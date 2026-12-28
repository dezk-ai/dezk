"""Profiles and transports for a tenant-registered model endpoint (ADR 0076).

A worker whose turn names a registered endpoint builds its profile and
transport here, from the registry answer alone: an `ollama` endpoint is the
local Ollama transport pointed at the registered base URL with the registered
model, a `llama-server` endpoint the remote llama transport, an `anthropic`
endpoint the Anthropic transport posting to the registered origin with the
referenced key. Each keeps the closed request shape and the preflight of the
transport it extends; what the registration changes is the destination, the
model and the bounds.

The host model gate belongs to the host's own Ollama: an endpoint on the
loopback takes it, one on another host does not (a `NoGate` stands in whose
acquire and release do nothing, so the transport's bookkeeping is unchanged).
Nothing here reads guest fields or grants authority.
"""
import ipaddress
from urllib.parse import urlsplit

from .anthropic_model import AnthropicProfileV2, AnthropicTransport, thinking_required
from .errors import ProviderDenied
from .local_model import OllamaProfileV2, OllamaTransport, TEXT_BATCH_SECONDS, _validate_v2_transport_payload
from .model_endpoint import endpoint_checked, ollama_version_supported
from .model_family import with_sampling, with_turn_limits
from .remote_llama import RemoteLlamaProfileV2, RemoteLlamaTransport

SYSTEM_CA = '/etc/ssl/certs/ca-certificates.crt'


def endpoint_is_loopback(endpoint):
    """Whether the endpoint names this host's own loopback (the host model gate applies)."""
    hostname = urlsplit(endpoint['base_url']).hostname or ''
    if hostname == 'localhost':
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def profile_version(endpoint, suffix):
    return f"endpoint-r{endpoint['revision']}-{endpoint['kind']}-{suffix}"


class NoGate:
    """The gate of a model that is not this host's: nothing to hold or quarantine."""
    locked = False

    def acquire(self):
        pass

    def attempted(self):
        pass

    def terminal(self):
        pass

    def release(self):
        pass

    def idle(self):
        return True

    def close(self):
        pass


class EndpointOllamaProfileV2(OllamaProfileV2):
    """The tool-capable Ollama profile with the registered model and bounds.

    The input reservation is the Ollama profile's (`tool_context_bound`); the
    context and output bounds are the registration's, so one profile serves
    plain and interactive workers alike."""

    def __init__(self, endpoint):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != 'ollama':
            raise ProviderDenied('Endpoint profile kind mismatch.')
        super().__init__(self.endpoint['model'], version=profile_version(self.endpoint, 'v2-tools'),
                         context_tokens=self.endpoint['context_tokens'],
                         max_output_tokens=self.endpoint['max_output_tokens'])


class EndpointOllamaTransport(OllamaTransport):
    """The Ollama transport against a registered server.

    The preflight is the registration's: an Ollama version at or above the qualified one, and the
    named model present with the digest recorded by the first successful
    Test. No renderer, template or tokenizer pin applies to a model the
    tenant chose; the closed request shape and the stream checks still do."""

    def __init__(self, endpoint, *, gate=None, sock_read_timeout=30, text_batch_seconds=TEXT_BATCH_SECONDS):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != 'ollama':
            raise ProviderDenied('Endpoint transport kind mismatch.')
        self.on_this_host = endpoint_is_loopback(self.endpoint)
        if self.on_this_host:
            if gate is None:
                raise ProviderDenied('The host model gate is required for a loopback endpoint.')
        else:
            gate = NoGate()
        # The base sets the stream bookkeeping too; before ADR 0200 this
        # constructor did not, and every round of a registered Ollama
        # endpoint failed at its first stream count.
        super().__init__(gate, base_url=self.endpoint['base_url'], model=self.endpoint['model'],
                         context_length=self.endpoint['context_tokens'], sock_read_timeout=sock_read_timeout,
                         text_batch_seconds=text_batch_seconds)
        self._profiles = (EndpointOllamaProfileV2(self.endpoint), EndpointOllamaProfileV2(self.endpoint))

    def for_child(self):
        """An independent transport for a delegated child using the validated endpoint."""
        clone = type(self)(self.endpoint, gate=self.gate if endpoint_is_loopback(self.endpoint) else None,
                           sock_read_timeout=self.sock_read_timeout,
                           text_batch_seconds=self.text_batch_seconds)
        clone.stream_observer = self.stream_observer
        return clone

    async def preflight(self, session):
        version = await self.metadata(session, '/api/version')
        tags = await self.metadata(session, '/api/tags')
        if not ollama_version_supported(version.get('version')):
            raise ProviderDenied('Registered endpoint server version mismatch.')
        if len([m for m in tags.get('models', []) if m.get('name') == self.model
                and m.get('digest') == self.endpoint['digest']]) != 1:
            raise ProviderDenied('Registered endpoint model missing or its digest changed.')

    def _validate(self, payload):
        _validate_v2_transport_payload(payload, self._profiles)


class EndpointLlamaProfileV2(RemoteLlamaProfileV2):
    def __init__(self, endpoint):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != 'llama-server':
            raise ProviderDenied('Endpoint profile kind mismatch.')
        super().__init__(model=self.endpoint['model'], version=profile_version(self.endpoint, 'v3'),
                         context_tokens=self.endpoint['context_tokens'],
                         max_output_tokens=self.endpoint['max_output_tokens'], family=self.endpoint.get('family'))
        # ADR 0289: the administrator says whether this model reads the member's images.
        self.accepts_images = self.endpoint.get('images') is True
        if self.accepts_images:
            self.version += '+images'
        self.presentation, suffix = with_turn_limits(self.presentation, self.endpoint)
        self.version += suffix
        self.presentation, suffix = with_sampling(self.presentation, self.endpoint)
        self.version += suffix


def llama_transport(endpoint, profile, *, sock_read_timeout=60):
    """The remote llama transport for a registered endpoint: no bearer key,
    no pinned build; the model path and the registered context are checked."""
    endpoint = endpoint_checked(endpoint)
    if endpoint['kind'] != 'llama-server' or getattr(profile, 'model', None) != endpoint['model']:
        raise ProviderDenied('Endpoint transport kind mismatch.')
    config = {'base_url': endpoint['base_url'], 'api_key': '', 'model_path': endpoint['model'], 'build': None,
              'context_tokens': endpoint['context_tokens'], 'ca': SYSTEM_CA}
    return RemoteLlamaTransport(config, sock_read_timeout=sock_read_timeout, profile=profile)


class EndpointAnthropicProfileV2(AnthropicProfileV2):
    def __init__(self, endpoint):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != 'anthropic':
            raise ProviderDenied('Endpoint profile kind mismatch.')
        thinking, effort = self.endpoint.get('thinking'), self.endpoint.get('effort')
        on = effort not in (None, 'none') or (effort is None and thinking_required(self.endpoint['model'], thinking))
        version = ('v2-thinking' if on else 'v1') + (f'-effort-{effort}' if effort is not None else '')
        super().__init__(model=self.endpoint['model'], version=profile_version(self.endpoint, version),
                         context_tokens=self.endpoint['context_tokens'],
                         max_output_tokens=self.endpoint['max_output_tokens'], thinking=thinking, effort=effort,
                         family=self.endpoint.get('family'))
        self.presentation, suffix = with_turn_limits(self.presentation, self.endpoint)
        self.version += suffix


def anthropic_transport(endpoint, profile, *, sock_read_timeout=60):
    endpoint = endpoint_checked(endpoint)
    if endpoint['kind'] != 'anthropic' or getattr(profile, 'model', None) != endpoint['model']:
        raise ProviderDenied('Endpoint transport kind mismatch.')
    return AnthropicTransport(sock_read_timeout=sock_read_timeout, endpoint=endpoint['base_url'] + '/v1/messages',
                              profile=profile)


def select_endpoint_profile(endpoint):
    kind = endpoint_checked(endpoint)['kind']
    if kind == 'ollama':
        return EndpointOllamaProfileV2(endpoint)
    if kind == 'llama-server':
        return EndpointLlamaProfileV2(endpoint)
    if kind == 'openai':
        from .openai_model import OpenAIProfile
        return OpenAIProfile(endpoint)
    if kind == 'anthropic':
        return EndpointAnthropicProfileV2(endpoint)
    if kind == 'bedrock':
        from .bedrock_model import BedrockProfileV2
        return BedrockProfileV2(endpoint)
    raise ProviderDenied('Unsupported endpoint kind.')


def select_endpoint_transport(endpoint, profile, *, gate, sock_read_timeout):
    kind = endpoint_checked(endpoint)['kind']
    if kind == 'ollama':
        if getattr(profile, 'model', None) != endpoint['model']:
            raise ProviderDenied('Endpoint profile names another model.')
        return EndpointOllamaTransport(endpoint, gate=gate, sock_read_timeout=sock_read_timeout)
    if kind == 'llama-server':
        return llama_transport(endpoint, profile, sock_read_timeout=sock_read_timeout)
    if kind == 'openai':
        from .openai_model import OpenAITransport
        return OpenAITransport(endpoint, profile, sock_read_timeout=sock_read_timeout)
    if kind == 'anthropic':
        return anthropic_transport(endpoint, profile, sock_read_timeout=sock_read_timeout)
    if kind == 'bedrock':
        from .bedrock_model import BedrockTransport
        return BedrockTransport(endpoint, profile, sock_read_timeout=sock_read_timeout)
    raise ProviderDenied('Unsupported endpoint kind.')


__all__ = ['EndpointAnthropicProfileV2', 'EndpointLlamaProfileV2', 'EndpointOllamaProfileV2', 'EndpointOllamaTransport',
           'NoGate', 'endpoint_is_loopback', 'select_endpoint_profile', 'select_endpoint_transport']
