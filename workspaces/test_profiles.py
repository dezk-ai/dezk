"""Test doubles for model profiles after ADR 0200 removed the platform's pinned residents.

A registered `ollama` endpoint is the only Ollama model a worker serves. These
helpers build one with the bounds the former pinned resident had, so broker
and transport tests keep their numbers. `TextProfileV1` is a test double for
the broker's protocol 1 path, which no worker serves now (ADR 0200 amendment
2026-10-21); its removal from the broker is a separate item.
"""
import json

from .conversations import bounded_text
from .denials import DiagnosticDenied
from .firecracker import ProviderDenied

MODEL = 'qwen3.8:27b-mtp-q4_K_M'
DIGEST = '22130167c4c20e20c7b71454612966ca8e8171e9b3cc8ab6ce8aa6cbfec79643'
# The former resident's context; broker tests size their ledgers from it.
CAPACITY = 73728


def ollama_endpoint(**changes):
    """A registry answer for a loopback `ollama` endpoint."""
    return {'revision': 1, 'label': 'fixture-ollama', 'kind': 'ollama', 'base_url': 'http://127.0.0.1:11434',
            'model': MODEL, 'context_tokens': CAPACITY, 'max_output_tokens': 1024, 'digest': DIGEST,
            'key': None, **changes}


def ollama_profile(**changes):
    """The registered endpoint's v2 profile; `context_tokens=65536,
    max_output_tokens=512` gives the former interactive bounds."""
    from .model_endpoint_transport import EndpointOllamaProfileV2
    return EndpointOllamaProfileV2(ollama_endpoint(**changes))


class TextProfileV1:
    """The text-only protocol 1 request shape, for the broker's protocol 1 tests."""

    model, units = MODEL, 'tokens'
    version = 'ollama-qwen38-synthetic-v1'
    context_tokens = CAPACITY
    max_output_tokens = 1024

    def charge(self, usage):
        return usage['input_tokens'] + usage['output_tokens']

    def request(self, context):
        if not isinstance(context, dict) or set(context) != {'instructions', 'messages'}:
            raise ProviderDenied('Invalid model context.')
        bounded_text(context['instructions'], 65536)
        messages = context['messages']
        if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
            raise ProviderDenied('Invalid model message count.')
        for message in messages:
            if (not isinstance(message, dict) or set(message) != {'role', 'content'}
                    or message['role'] not in ('user', 'assistant')):
                raise ProviderDenied('Invalid model message.')
            bounded_text(message['content'], 65536)
        if messages[-1]['role'] != 'user':
            raise ProviderDenied('An admitted user turn must end the context.')
        if len(json.dumps(context, ensure_ascii=False).encode()) > 65536:
            raise DiagnosticDenied('model-context-size-limit')
        messages = [{'role': 'system', 'content': context['instructions']}] + [dict(m) for m in messages]
        bound = sum(len(m['content'].encode()) + 128 for m in messages) + 1024
        if bound + self.max_output_tokens > self.context_tokens:
            raise DiagnosticDenied('model-context-limit')
        payload = {'model': self.model, 'messages': messages, 'stream': True, 'think': False, 'tools': [],
                   'options': {'num_ctx': self.context_tokens, 'num_predict': self.max_output_tokens}}
        return payload, bound, bound + self.max_output_tokens
