"""A tenant-registered model endpoint: its closed shape, and the preflight probe.

ADR 0076 makes the model endpoint a tenant record: a security administrator
registers, from the Company drawer's Models tab, one model server a tenant's
bots may answer from (its kind, base URL, model name and bounds), and the
runtime serves bot turns from that registration. This module is what the
page and the runtime share without either importing the other's world: the
validation rules the page applies before storing anything, the closed answer
shape the model-selection registry carries to the worker, and the probe the
Test button runs through the registry.

The probe connects only to the registered base URL, follows no redirect,
verifies TLS against the system CA bundle, sends no prompt and takes no
model gate. It reports one of a fixed set of outcomes plus the server's
version and the model's digest or path; no other server text leaves it.
For an Anthropic endpoint registered with a key, the registry resolves the
key inside its own process and the probe verifies the model id with it; the
key is a request header and nothing else, never a result field.
"""
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from datetime import date
from urllib.parse import quote, urlsplit
from uuid import UUID

from .errors import ProviderDenied
from .local_model import VERSION as OLLAMA_VERSION
from .model_protocol import MODEL_CORRECTION_LIMIT as CORRECTION_LIMIT

KINDS = ('ollama', 'llama-server', 'anthropic', 'openai', 'bedrock')


def ollama_version_supported(version):
    """A company Ollama server at or above the version the endpoint transport was
    qualified on (the `think` and `tool_name` chat fields), not that exact version. The renderer and
    tokenizer pin of ADR 0022 applied only to the launcher's own model, which ADR 0200 removed."""
    def parts(text):
        numbers = text.split('-', 1)[0].split('+', 1)[0].split('.')
        if not 1 <= len(numbers) <= 4 or not all(number.isdigit() and len(number) <= 6 for number in numbers):
            return None
        return tuple(int(number) for number in numbers) + (0,) * (3 - min(len(numbers), 3))
    found = parts(version) if isinstance(version, str) else None
    return found is not None and found >= parts(OLLAMA_VERSION)
KINDS_WITH_KEY = ('anthropic', 'openai', 'bedrock')
# The OpenAI API origin. An `openai` endpoint registered at exactly this
# normalized base URL speaks the openai-api dialect (ADR 0111) and sends the
# tenant's `openai-api` key; every other `openai` endpoint sends the
# OpenAI-compatible `openai` key. An exact match, never a pattern.
OPENAI_API_BASE = 'https://api.openai.com'
# The only origin an `anthropic` endpoint names, because its key is the
# company's Anthropic key; another origin would receive that key.
ANTHROPIC_API_BASE = 'https://api.anthropic.com'
# A model's published window; 262,144 until the request bound rose. The compaction cap
# (conversation_compaction.THRESHOLD_CAP_TOKENS) limits what one request holds.
CONTEXT_TOKENS = (4096, 2_097_152)
# 32,768 tokens is about the 128 KiB final-answer limit (MAX_ANSWER_BYTES);
# Set 16,384 for the earlier 64 KiB.
OUTPUT_TOKENS = (128, 32768)
# Published output limits by model id, matched by the longest substring with dots read as
# hyphens, as pinned Hermes 0.21.5 matches them (agent/anthropic_adapter.py:110,
# _ANTHROPIC_OUTPUT_LIMITS). The Models form suggests the limit within OUTPUT_TOKENS and the context
# window; the administrator can change it. An unknown model gets no suggestion.
KNOWN_OUTPUT_LIMITS = {
    'claude-fable': 128000, 'claude-opus-5': 128000, 'claude-sonnet-5': 128000, 'claude-haiku-5-5': 128000,
    'claude-opus-4-8': 128000,
    'claude-opus-4-7': 128000, 'claude-opus-4-6': 128000, 'claude-sonnet-4-6': 64000,
    'claude-opus-4-5': 64000, 'claude-sonnet-4-5': 64000, 'claude-haiku-4-5': 64000,
    'claude-opus-4': 32000, 'claude-sonnet-4': 64000, 'claude-3-7-sonnet': 128000,
    'claude-3-5-sonnet': 8192, 'claude-3-5-haiku': 8192, 'claude-3-opus': 4096,
    'claude-3-sonnet': 4096, 'claude-3-haiku': 4096, 'minimax': 131072, 'qwen3': 65536,
}


LABEL_LIMIT = 64
MODEL_LIMIT = 128
MODEL_PATH_LIMIT = 512
BASE_URL_LIMIT = 253
OUTCOMES = ('reachable', 'unreachable', 'tls-refused', 'model-missing', 'digest-changed',
            'version-mismatch', 'key-refused', 'unsupported')
DISCOVER_OUTCOMES = ('ok', 'unsupported', 'key-refused', 'tls-refused', 'unreachable')
DISCOVER_MODEL_LIMIT = 1000
DISCOVER_BYTES_LIMIT = 200 * 1024
DISCOVER_TARGET_FIELDS = frozenset({'kind', 'base_url'})
DISCOVER_ENTRY_FIELDS = frozenset({'id', 'label', 'context_tokens', 'max_output_tokens'})
DISCOVER_OPTIONAL_FIELDS = frozenset({'lifecycle', 'retires_on', 'replacement'})
LIFECYCLE_STATES = ('active', 'legacy', 'retiring', 'retired')
_ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
PROBE_TIMEOUT = 10
PROBE_LIMIT = 2 * 1024 * 1024
ANSWER_FIELDS = frozenset({'revision', 'label', 'kind', 'base_url', 'model', 'context_tokens',
                           'max_output_tokens', 'digest', 'key'})
OPTIONAL_ANSWER_FIELDS = frozenset({'thinking', 'effort', 'prompt_cache', 'family', 'images', 'rounds',
                                    'run_seconds', 'sampling', 'strict_tools', 'skill_list', 'compact_at', 'cache_warmup',
                                    'check_ending', 'correction_limit', 'x_search'})
# ADR 0290: the range of a model's Compact at setting, in percent of its context window.
COMPACT_AT = (20, 95)
# ADR 0289: the kinds whose profile has a family presentation, which holds a turn's round limit and run time.
TURN_LIMIT_KINDS = frozenset({'anthropic', 'openai', 'llama-server', 'bedrock'})
KEY_FIELDS = frozenset({'handle', 'provider_workspace', 'key_id', 'key_version'})
TARGET_FIELDS = frozenset({'kind', 'base_url', 'model', 'digest', 'build'})
# Whether an Anthropic model refuses thinking disabled, as its connection test
# read the provider's model capabilities; '' when unknown.
THINKING = ('', 'required', 'optional')
# The reasoning effort ladder, low to high, as pinned Hermes orders it
# (agent/reasoning_effort.py EFFORT_LADDER) without `minimal` and `ultra`,
# which no wire this platform sends accepts. `none` turns thinking off.
EFFORTS = ('none', 'low', 'medium', 'high', 'xhigh', 'max')
ANTHROPIC_API_VERSION = '2023-06-01'


def endpoint_key_provider(kind, base_url):
    """The tenant key provider a registered endpoint sends, or None for a
    kind without a key. The endpoint's kind and exact base URL decide it;
    neither the guest nor the model chooses it (ADR 0076 amendment
    2026-09-26). This is an application guard: the key store still refuses a
    binding that names another provider than the key was created under."""
    if kind == 'anthropic':
        return 'anthropic' if base_url == ANTHROPIC_API_BASE else None
    if kind == 'openai':
        return 'openai-api' if base_url == OPENAI_API_BASE else 'openai'
    if kind == 'bedrock':
        try:
            bedrock_base_url_checked(base_url)
        except EndpointInvalid:
            return None
        return 'aws-bedrock'
    return None


def bedrock_base_url_checked(base_url):
    from .aws_sigv4 import parse_bedrock_host

    parts = urlsplit(base_url)
    if parts.scheme != 'https' or parts.path or parts.query or parts.fragment or parts.port is not None:
        raise EndpointInvalid('A Bedrock endpoint must use https with no path or custom port.')
    try:
        return parse_bedrock_host(parts.hostname)
    except ValueError as exc:
        raise EndpointInvalid('Enter a supported AWS Bedrock runtime host.') from exc


class EndpointInvalid(ValueError):
    """A field the registration rules refuse; the text names the rule."""


def _host_is_private(hostname):
    """Loopback or RFC 1918 (and the IPv6 unique-local range): the hosts a
    plain-http endpoint may name. 'localhost' is loopback by definition."""
    if hostname == 'localhost':
        return True
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


# The cloud metadata services, refused as an endpoint host whoever asks.
# Link-local covers 169.254.169.254; AWS also serves fd00:ec2::254.
METADATA_ADDRESSES = frozenset({ipaddress.ip_address('fd00:ec2::254')})


def _host_is_refused(hostname):
    """A link-local, metadata, multicast, reserved or unspecified address:
    never a model server, and the metadata service is one of them."""
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return not address.is_loopback and (address.is_link_local or address.is_multicast or address.is_reserved
                                        or address.is_unspecified or address in METADATA_ADDRESSES)


def normalized_base_url(value, *, operator=False, allow_path=False):
    """One base URL: scheme https, or http for a loopback or RFC 1918 host;
    a host and port; no query, fragment or userinfo. When ``allow_path`` is
    true (OpenAI-compatible providers such as OpenRouter, Qwen, or Gemini), an
    optional clean ASCII path prefix is kept and a bare ``/v1`` path collapses
    to the origin. An operator pin (the launcher's own environment) may name a
    plain-http host by DNS name: the operator chose it, and the launcher
    already serves it."""
    if not isinstance(value, str) or not value.strip():
        raise EndpointInvalid('Enter the endpoint as a URL, such as https://models.example.com:8443.')
    value = value.strip()
    if len(value) > BASE_URL_LIMIT:
        raise EndpointInvalid('The endpoint URL is too long.')
    try:
        parts = urlsplit(value)
        hostname, port = parts.hostname, parts.port
    except ValueError:
        raise EndpointInvalid('The endpoint is not a valid URL.') from None
    if parts.scheme not in ('http', 'https'):
        raise EndpointInvalid('The endpoint must use https, or http for a loopback or private (RFC 1918) address.')
    if parts.username is not None or parts.password is not None:
        raise EndpointInvalid('The endpoint must not carry a user name or password.')
    if parts.query or parts.fragment:
        raise EndpointInvalid('The endpoint is the scheme, host and port only: no path, query or fragment.')
    path = parts.path.rstrip('/')
    if path:
        if not allow_path:
            raise EndpointInvalid('The endpoint is the scheme, host and port only: no path, query or fragment.')
        if path == '/v1':
            path = ''
        else:
            segments = path.lstrip('/').split('/')
            if (not path.isascii() or '//' in path or '%' in path
                    or any(not seg or seg in ('.', '..') or not all(c.isalnum() or c in '._-' for c in seg)
                           for seg in segments)):
                raise EndpointInvalid('The endpoint path must use simple ASCII path segments without dot segments.')
    if not hostname:
        raise EndpointInvalid('The endpoint needs a host name or address.')
    if not hostname.isascii():
        raise EndpointInvalid('The endpoint host must be ASCII.')
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        labels = hostname.split('.')
        if any(not label or len(label) > 63 or label.startswith('-') or label.endswith('-')
               or not all(c.isalnum() or c == '-' for c in label) for label in labels):
            raise EndpointInvalid('The endpoint host is not a valid DNS name or IP address.') from None
    if _host_is_refused(hostname):
        raise EndpointInvalid('The endpoint cannot be a link-local, metadata, multicast or reserved address.')
    if parts.scheme == 'http' and not operator and not _host_is_private(hostname):
        raise EndpointInvalid('Plain http is allowed only for a loopback or private (RFC 1918) address; use https.')
    host = f'[{hostname}]' if ':' in hostname else hostname
    default = 443 if parts.scheme == 'https' else 80
    return f'{parts.scheme}://{host}' + (f':{port}' if port and port != default else '') + path


def openai_api_path(base_url, suffix):
    """Full HTTP request path for an OpenAI-compatible endpoint (keeps a custom path prefix, or defaults to /v1)."""
    prefix = urlsplit(base_url).path.rstrip('/') or '/v1'
    return prefix + '/' + suffix.lstrip('/')


def openai_relative_path(base_url, suffix):
    """Suffix appended to ``base_url`` by OpenAITransport (adds /v1 only when ``base_url`` has no path)."""
    return ('/' if urlsplit(base_url).path.rstrip('/') else '/v1/') + suffix.lstrip('/')


def normalized_label(value):
    value = value.strip() if isinstance(value, str) else ''
    if (not value or len(value) > LABEL_LIMIT
            or any(not c.isprintable() or (c.isspace() and c != ' ') for c in value)):
        raise EndpointInvalid(f'The label is one line of printable text, at most {LABEL_LIMIT} characters.')
    return value


def normalized_model(kind, value):
    """The model name (Ollama, Anthropic) or the model path or --alias a
    llama-server reports: one line, bounded, no control characters."""
    value = value.strip() if isinstance(value, str) else ''
    limit = MODEL_PATH_LIMIT if kind in ('llama-server', 'openai', 'bedrock') else MODEL_LIMIT
    if (not value or len(value) > limit or any(ord(c) < 33 or ord(c) > 126 for c in value)):
        raise EndpointInvalid(f'The model name is one word of printable ASCII without spaces, at most {limit} characters.')
    # ADR 0120 test 20: a dot segment is never a model, and an Anthropic model
    # id is one URL path segment (`/v1/models/<id>`), so it carries no
    # separator or percent-encoding. Other kinds keep dots and slashes in
    # names such as `qwen3.8:27b` and `/models/qwen.gguf`.
    if any(segment in ('.', '..') for segment in value.split('/')):
        raise EndpointInvalid('The model name is not a dot segment.')
    if kind == 'anthropic' and ('/' in value or '%' in value or '\\' in value):
        raise EndpointInvalid('An Anthropic model id has no path separator or percent-encoding.')
    if kind == 'bedrock' and ('%' in value or '\\' in value):
        raise EndpointInvalid('A Bedrock model id has no percent-encoding or backslash.')
    return value


# ADR 0045 refuses an aliased model: Anthropic answers these short names with a
# dated snapshot, so every turn would fail its response identity check.
ANTHROPIC_DATED = {
    'claude-haiku-4-5': 'claude-haiku-4-5-20251001',
    'claude-sonnet-4-5': 'claude-sonnet-4-5-20250929',
    'claude-opus-4-1': 'claude-opus-4-1-20250805',
    'claude-sonnet-4-0': 'claude-sonnet-4-20250514',
    'claude-opus-4-0': 'claude-opus-4-20250514',
}


def anthropic_alias_refusal(model):
    """Why an Anthropic model name cannot be registered, or None: a known short
    name or a `-latest` name is an alias the provider answers with another id."""
    if model in ANTHROPIC_DATED:
        return (f'{model} is a short name that Anthropic answers as {ANTHROPIC_DATED[model]}. '
                f'Register {ANTHROPIC_DATED[model]} instead.')
    if model.endswith('-latest'):
        return f'{model} is an alias that changes over time. Register the exact, dated model name instead.'
    return None


def checked_kind(value):
    if not isinstance(value, str) or value not in KINDS:
        raise EndpointInvalid('Choose one of the listed endpoint kinds.')
    return value


def checked_tokens(value, bounds, what):
    try:
        number = int(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        raise EndpointInvalid(f'{what} must be a whole number between {bounds[0]} and {bounds[1]}.') from None
    if not bounds[0] <= number <= bounds[1]:
        raise EndpointInvalid(f'{what} must be between {bounds[0]} and {bounds[1]} tokens.')
    return number


def endpoint_checked(value):
    """A registry answer's endpoint: the closed shape the worker builds its
    transport from, or a denial. `digest` is the Ollama manifest digest
    recorded by the first successful test (None for other kinds); `key` is
    the ADR 0070 key reference for a kind that needs one, else None.
    `thinking` is the recorded thinking capability of an Anthropic model, or
    None; an answer published before an internal issue has no such field. `effort` is the
    administrator's reasoning effort for an Anthropic or OpenAI endpoint, or
    None for the family default.
    `prompt_cache` is True when an administrator keeps Anthropic prompt caching on (ADR 0289).
    `family` is the presentation an administrator chose for a model name that the family table does not
    list (ADR 0289); a listed name never carries one. `images`, `rounds` and `run_seconds` are the
    administrator's image input, round limit and run time of the model, and `sampling` the sampling of a
    self-hosted model (ADR 0289)."""
    if type(value) is not dict or set(value) - OPTIONAL_ANSWER_FIELDS != ANSWER_FIELDS:
        raise ProviderDenied('Invalid model endpoint.')
    # ADR 0289: the administrator's round limit and run time, within the platform bounds, for a kind whose
    # profile has a family presentation.
    from .model_protocol import DEFAULT_RUN_SECONDS, MAX_ROUNDS, MAX_RUN_SECONDS, MIN_ROUND_LIMIT
    rounds, seconds = value.get('rounds'), value.get('run_seconds')
    for name, number, low, high in (('rounds', rounds, MIN_ROUND_LIMIT, MAX_ROUNDS),
                                    ('run_seconds', seconds, DEFAULT_RUN_SECONDS, MAX_RUN_SECONDS)):
        if name in value and (type(number) is not int or not low <= number <= high or value['kind'] not in TURN_LIMIT_KINDS):
            raise ProviderDenied('Invalid model endpoint.')
    # ADR 0289: present only as False, when an administrator turned Strict tool rules off.
    if 'strict_tools' in value and value['strict_tools'] is not False:
        raise ProviderDenied('Invalid model endpoint.')
    # ADR 0289: present only when an administrator chose names plus matches.
    # ADR 0289 section 8: present only as True, for a self-hosted model whose administrator turned it on.
    if 'cache_warmup' in value and (value['cache_warmup'] is not True or not sampling_kind(value['kind'], value['base_url'])):
        raise ProviderDenied('Invalid model endpoint.')
    # Present only as True, when an administrator turned on the check before a turn ends early.
    if 'check_ending' in value and value['check_ending'] is not True:
        raise ProviderDenied('Invalid model endpoint.')
    if 'x_search' in value and (value['x_search'] is not True
                                or not x_search_capable(value.get('kind'), value.get('base_url'), value.get('model'))):
        raise ProviderDenied('Invalid model endpoint.')
    # Present only when an administrator set a limit on corrections in one turn.
    if 'correction_limit' in value and (type(value['correction_limit']) is not int
                                        or not CORRECTION_LIMIT[0] <= value['correction_limit'] <= CORRECTION_LIMIT[1]):
        raise ProviderDenied('Invalid model endpoint.')
    # ADR 0290: present only when an administrator chose a share of the context window.
    if 'compact_at' in value and (type(value['compact_at']) is not int
                                  or not COMPACT_AT[0] <= value['compact_at'] <= COMPACT_AT[1]):
        raise ProviderDenied('Invalid model endpoint.')
    if 'skill_list' in value and value['skill_list'] != 'matches':
        raise ProviderDenied('Invalid model endpoint.')
    # ADR 0289: the sampling of a self-hosted model, in the bounds a family presentation has.
    chosen = value.get('sampling')
    if 'sampling' in value:
        from .model_family import SAMPLING_FIELDS, Presentation
        if (type(chosen) is not dict or not chosen or set(chosen) - set(SAMPLING_FIELDS)
                or not sampling_kind(value.get('kind'), value.get('base_url'))):
            raise ProviderDenied('Invalid model endpoint.')
        Presentation('sampling', 1, **chosen)
        chosen = {key: chosen[key] for key in SAMPLING_FIELDS if key in chosen}
    # ADR 0289: present only as True, for a kind whose profile encodes images on the OpenAI chat or Bedrock wire.
    images = value.get('images')
    if 'images' in value and (images is not True or value['kind'] not in ('openai', 'llama-server', 'bedrock')):
        raise ProviderDenied('Invalid model endpoint.')
    # ADR 0289: the presentation an administrator chose for a model name the family table does not list.
    family = value.get('family')
    if 'family' in value:
        from .model_family import MEMBERS, chosen_family
        dialect = endpoint_dialect(value.get('kind'), value.get('base_url'))
        if (dialect is None or not isinstance(family, str) or value.get('model') in MEMBERS.get(dialect, {})
                or chosen_family(dialect, value.get('model'), family) != family):
            raise ProviderDenied('Invalid model endpoint.')
    thinking, effort = value.get('thinking'), value.get('effort')
    # ADR 0289: present only as True, and only for an Anthropic or Bedrock model.
    prompt_cache = value.get('prompt_cache')
    if 'prompt_cache' in value and (prompt_cache is not True or value['kind'] not in ('anthropic', 'bedrock')):
        raise ProviderDenied('Invalid model endpoint.')
    if thinking is not None and (thinking not in THINKING[1:] or value['kind'] != 'anthropic'):
        raise ProviderDenied('Invalid model endpoint.')
    if effort is not None and (effort not in EFFORTS or value['kind'] not in ('anthropic', 'openai')):
        raise ProviderDenied('Invalid model endpoint.')
    if type(value['revision']) is not int or value['revision'] < 1:
        raise ProviderDenied('Invalid model endpoint.')
    try:
        label = normalized_label(value['label'])
        kind = checked_kind(value['kind'])
        base_url = normalized_base_url(value['base_url'], allow_path=kind == 'openai')
        if kind == 'bedrock':
            bedrock_base_url_checked(base_url)
        model = normalized_model(kind, value['model'])
        context = checked_tokens(value['context_tokens'], CONTEXT_TOKENS, 'Context')
        output = checked_tokens(value['max_output_tokens'], OUTPUT_TOKENS, 'Output')
    except EndpointInvalid:
        raise ProviderDenied('Invalid model endpoint.') from None
    if (type(value['context_tokens']) is not int or type(value['max_output_tokens']) is not int
            or base_url != value['base_url'] or output >= context):
        raise ProviderDenied('Invalid model endpoint.')
    digest = value['digest']
    if kind == 'ollama':
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ProviderDenied('Invalid model endpoint.')
    elif digest is not None:
        raise ProviderDenied('Invalid model endpoint.')
    key = value['key']
    if kind in KINDS_WITH_KEY:
        if kind == 'anthropic' and (key is None or base_url != ANTHROPIC_API_BASE):
            raise ProviderDenied('Invalid model endpoint.')
        if kind == 'bedrock' and key is None:
            raise ProviderDenied('Invalid model endpoint.')
        key = key_reference_checked(key) if key is not None else None
    elif key is not None:
        raise ProviderDenied('Invalid model endpoint.')
    return {'revision': value['revision'], 'label': label, 'kind': kind, 'base_url': base_url, 'model': model,
            'context_tokens': context, 'max_output_tokens': output, 'digest': digest, 'key': key,
            **({'thinking': thinking} if thinking is not None else {}),
            **({'effort': effort} if effort is not None else {}),
            **({'prompt_cache': True} if prompt_cache is True else {}),
            **({'family': family} if family is not None else {}),
            **({'images': True} if images is True else {}),
            **({'rounds': rounds} if rounds is not None else {}),
            **({'run_seconds': seconds} if seconds is not None else {}),
            **({'sampling': chosen} if chosen is not None else {}),
            **({'strict_tools': False} if value.get('strict_tools') is False else {}),
            **({'skill_list': 'matches'} if value.get('skill_list') == 'matches' else {}),
            **({'compact_at': value['compact_at']} if 'compact_at' in value else {}),
            **({'cache_warmup': True} if value.get('cache_warmup') is True else {}),
            **({'check_ending': True} if value.get('check_ending') is True else {}),
            **({'x_search': True} if value.get('x_search') is True else {}),
            **({'correction_limit': value['correction_limit']} if 'correction_limit' in value else {})}


def x_search_capable(kind, base_url, model=''):
    """Whether an endpoint may opt in to Grok's native server-side x_search tool:
    an OpenAI-compatible server (never the OpenAI API itself) serving a Grok model."""
    return kind == 'openai' and base_url != OPENAI_API_BASE and 'grok' in (model or '').lower()


def sampling_kind(kind, base_url):
    """ADR 0289: whether an administrator may set the sampling of this model: a self-hosted server on the
    OpenAI chat wire, which takes the five fields. The OpenAI API refuses most of them."""
    return kind == 'llama-server' or (kind == 'openai' and base_url != OPENAI_API_BASE)


def endpoint_dialect(kind, base_url):
    """The family dialect (workspaces.model_family) that a model of this kind and address runs with,
    or None for a kind with no family choice (ADR 0289)."""
    if kind == 'anthropic':
        return 'anthropic-messages'
    if kind == 'openai':
        return 'openai-api' if base_url == OPENAI_API_BASE else 'openai-chat'
    if kind == 'llama-server':
        return 'openai-chat'
    if kind == 'bedrock':
        return 'bedrock-converse'
    return None


def efforts_checked(text):
    """The effort levels in a recorded capability, in ladder order: a comma list
    of thinking levels (never `none`), or '' when unknown."""
    levels = text.split(',') if isinstance(text, str) and text else []
    if len(set(levels)) != len(levels) or any(level not in EFFORTS[1:] for level in levels):
        raise ProviderDenied('Invalid model effort capability.')
    return tuple(level for level in EFFORTS if level in levels)


def clamp_effort(effort, supported):
    """Pinned Hermes's rule (agent/reasoning_effort.py clamp_effort): a supported
    level as it is, else the nearest weaker supported level, else the weakest
    one, so a clamp never raises cost; None when nothing is supported."""
    supported = [level for level in EFFORTS if level in supported]
    if not supported or effort not in EFFORTS:
        return None
    if effort in supported:
        return effort
    weaker = [level for level in supported if EFFORTS.index(level) < EFFORTS.index(effort)]
    return weaker[-1] if weaker else supported[0]


def key_reference_checked(key):
    """An ADR 0070 key reference: the key store handle and the binding fields
    the endpoint was registered with. Never a secret."""
    if (type(key) is not dict or set(key) != KEY_FIELDS
            or any(not isinstance(key[f], str) or not key[f] for f in ('handle', 'provider_workspace', 'key_id'))
            or type(key['key_version']) is not int or key['key_version'] < 1):
        raise ProviderDenied('Invalid model endpoint.')
    try:
        if str(UUID(key['handle'])) != key['handle']:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied('Invalid model endpoint.') from None
    return dict(key)


def probe_target_checked(value, *, operator=False):
    """What the probe needs: the kind, the base URL, the model, and the digest
    or build to compare against (None when nothing is recorded yet); for an
    Anthropic endpoint registered with a key (ADR 0076), the key reference
    the registry resolves inside its own process. The launcher's pins pass
    ``operator`` (a plain-http LAN name refused the fixture's own built-in pin
    at startup, 2026-09-18)."""
    if type(value) is not dict or set(value) - {'key'} != TARGET_FIELDS:
        raise ProviderDenied('Invalid model endpoint probe target.')
    try:
        kind = checked_kind(value['kind'])
        base_url = normalized_base_url(value['base_url'], operator=operator, allow_path=kind == 'openai')
        if kind == 'bedrock':
            bedrock_base_url_checked(base_url)
        model = normalized_model(kind, value['model'])
    except EndpointInvalid:
        raise ProviderDenied('Invalid model endpoint probe target.') from None
    for field in ('digest', 'build'):
        if value[field] is not None and (not isinstance(value[field], str) or not 1 <= len(value[field]) <= 128):
            raise ProviderDenied('Invalid model endpoint probe target.')
    target = {'kind': kind, 'base_url': base_url, 'model': model, 'digest': value['digest'], 'build': value['build']}
    key = value.get('key')
    if key is not None:
        if kind not in KINDS_WITH_KEY:
            raise ProviderDenied('Invalid model endpoint probe target.')
        target['key'] = key_reference_checked(key)
    return target


def probe_target(endpoint):
    """The probe target for a checked registry endpoint."""
    target = {'kind': endpoint['kind'], 'base_url': endpoint['base_url'], 'model': endpoint['model'],
              'digest': endpoint['digest'], 'build': None}
    if endpoint['key'] is not None:
        target['key'] = dict(endpoint['key'])
    return target


def _result(outcome, *, server_version='', model_digest='', model_path='', thinking='', efforts=''):
    return {'outcome': outcome, 'server_version': str(server_version)[:64],
            'model_digest': str(model_digest)[:128], 'model_path': str(model_path)[:MODEL_PATH_LIMIT],
            **({'thinking': thinking} if thinking in THINKING[1:] else {}),
            **({'efforts': efforts} if efforts else {})}


def result_checked(value):
    """A probe result as the registry returns it: fixed outcome, bounded fields."""
    fields = {'outcome', 'server_version', 'model_digest', 'model_path'}
    if (type(value) is not dict or set(value) - {'thinking', 'efforts', 'credential_unavailable', 'model_unverified'} != fields
            or value['outcome'] not in OUTCOMES or any(not isinstance(value[f], str) for f in fields)
            or value.get('thinking', '') not in THINKING
            or ','.join(efforts_checked(value.get('efforts', ''))) != value.get('efforts', '')):
        raise ProviderDenied('Invalid model endpoint test result.')
    if 'credential_unavailable' in value and (value['credential_unavailable'] is not True or value['outcome'] != 'key-refused'):
        raise ProviderDenied('Invalid model endpoint test result.')
    if 'model_unverified' in value and (value['model_unverified'] is not True or value['outcome'] != 'reachable'):
        raise ProviderDenied('Invalid model endpoint test result.')
    result = _result(value['outcome'], server_version=value['server_version'],
                     model_digest=value['model_digest'], model_path=value['model_path'],
                     thinking=value.get('thinking', ''), efforts=value.get('efforts', ''))
    if value.get('credential_unavailable'):
        result['credential_unavailable'] = True
    if value.get('model_unverified'):
        result['model_unverified'] = True
    return result


class _Probe:
    def __init__(self, base_url, timeout):
        parts = urlsplit(base_url)
        self.https = parts.scheme == 'https'
        self.host, self.port = parts.hostname, parts.port or (443 if self.https else 80)
        self.deadline = time.monotonic() + timeout
        self.context = ssl.create_default_context() if self.https else None

    def get(self, path, headers=None):
        return self.send('GET', path, None, headers)

    def send(self, method, path, body, headers=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('probe deadline')
        if self.https:
            connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=remaining)
        else:
            connection = http.client.HTTPConnection(self.host, self.port, timeout=remaining)
        try:
            connection.request(method, path, body, {'Accept': 'application/json', **(headers or {})})
            response = connection.getresponse()
            data = response.read(PROBE_LIMIT + 1)
        finally:
            connection.close()
        if len(data) > PROBE_LIMIT:
            raise ValueError('oversized')
        return response.status, data


def _json(data):
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError('not an object')
    return value


def _checked_probe_credential(kind, credential, message):
    if credential is None:
        return None
    if kind not in KINDS_WITH_KEY:
        raise ProviderDenied(message)
    if kind == 'bedrock':
        from .aws_sigv4 import parse_bedrock_credential
        try:
            parse_bedrock_credential(credential)
        except ValueError:
            raise ProviderDenied(message) from None
        return credential
    if (not isinstance(credential, str) or not credential or len(credential.encode()) > 4096
            or any(ord(c) < 33 or ord(c) > 126 for c in credential)):
        raise ProviderDenied(message)
    return credential


def _bedrock_control_host(base_url):
    """Return the derived AWS Bedrock control hostname when ``base_url`` is a
    checked HTTPS Bedrock runtime host on the default port, or None otherwise."""
    from .aws_sigv4 import parse_bedrock_host

    parts = urlsplit(base_url)
    if parts.scheme != 'https' or parts.port is not None:
        return None
    try:
        _, control_host = parse_bedrock_host(parts.hostname)
    except ValueError:
        return None
    return control_host


def _bedrock_catalog_rows(control_host, timeout, headers_for, *, chat_completions=False):
    """Read streaming inference profiles and on-demand foundation models from
    an AWS Bedrock control host, returning ``(rows, statuses, complete)``.

    With ``chat_completions``, leave out each model that the catalog says the
    OpenAI-compatible route does not serve, and the profiles of such a model."""
    control = _Probe(f'https://{control_host}', timeout)
    rows = []
    not_served = set()
    statuses = []
    complete = True
    for path, key in (('/inference-profiles', 'inferenceProfileSummaries'),
                      ('/foundation-models', 'modelSummaries')):
        next_token = None
        seen_tokens = set()
        endpoint_complete = False
        for _ in range(10):
            query = {'nextToken': next_token} if next_token else ''
            req_path = f"{path}?nextToken={quote(next_token, safe='')}" if next_token else path
            status, data = control.get(req_path, headers_for(path, query))
            statuses.append(status)
            if status != 200:
                break
            body = _json(data)
            items = body.get(key)
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    apis = item.get('inferenceAPIsSupported')
                    if chat_completions and isinstance(apis, dict) and apis.get('openAiChatCompletions') is False:
                        not_served.add(str(item.get('modelId')))
                        continue
                    if item.get('responseStreamingSupported') is False:
                        continue
                    if path == '/foundation-models' and 'inferenceTypesSupported' in item:
                        types = item.get('inferenceTypesSupported')
                        if not isinstance(types, list) or 'ON_DEMAND' not in types:
                            continue
                    rows.append(item)
            token = body.get('nextToken')
            if not isinstance(token, str) or not token:
                endpoint_complete = True
                break
            if token in seen_tokens:
                break
            seen_tokens.add(token)
            next_token = token
        if not endpoint_complete:
            complete = False
    return [row for row in rows if not not_served & _bedrock_profile_models(row)], statuses, complete


def _bedrock_profile_models(row):
    """The IDs of the foundation models behind an inference profile."""
    models = row.get('models')
    arns = [model.get('modelArn') for model in models if isinstance(model, dict)] if isinstance(models, list) else []
    return {arn.rsplit('/', 1)[-1] for arn in arns if isinstance(arn, str)}


def _bedrock_catalog_ids(rows):
    ids = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_id = row.get('inferenceProfileId') or row.get('modelId') or row.get('id')
        try:
            ids.add(normalized_model('bedrock', raw_id))
        except EndpointInvalid:
            pass
        raw_arn = row.get('inferenceProfileArn')
        if isinstance(raw_arn, str):
            try:
                ids.add(normalized_model('bedrock', raw_arn))
            except EndpointInvalid:
                pass
    return ids


def _probe_bedrock_openai(target, client, control_host, timeout, credential):
    """Probe an OpenAI-compatible Bedrock runtime host using a bearer API key.

    Sends the key only to the control host derived by ``parse_bedrock_host``
    to verify the model against the catalog when permitted, and always checks
    the runtime ``chat/completions`` route with an empty messages list."""
    auth_header = {'Authorization': 'Bearer ' + credential}
    try:
        rows, statuses, complete = _bedrock_catalog_rows(
            control_host, timeout, headers_for=lambda _path, _query: auth_header, chat_completions=True)
    except ssl.SSLError:
        raise
    except (OSError, http.client.HTTPException, ValueError, TimeoutError, socket.timeout):
        rows, statuses, complete = [], [], False
    if any(status == 401 for status in statuses):
        return _result('key-refused')
    catalog_verified = False
    if 200 in statuses:
        try:
            lookup_model = normalized_model('bedrock', target['model'])
        except EndpointInvalid:
            lookup_model = None
        if lookup_model is not None and lookup_model in _bedrock_catalog_ids(rows):
            catalog_verified = True
        elif complete and lookup_model is not None and not lookup_model.startswith('arn:'):
            return _result('model-missing')
    body = json.dumps({'model': target['model'], 'messages': []}).encode()
    status, _ = client.send('POST', openai_api_path(target['base_url'], 'chat/completions'),
                            body, {'Content-Type': 'application/json', **auth_header})
    if status == 403 and catalog_verified:
        # The key read the catalog, so the refusal is about this model: AWS has not opened it to the account.
        return _result('model-missing')
    if status in (401, 403):
        return _result('key-refused')
    if status in (200, 400, 422):
        return _result('reachable') if catalog_verified else {**_result('reachable'), 'model_unverified': True}
    return _result('unreachable')


def _bedrock_signing_creds(base_url, credential, timeout):
    from .aws_sigv4 import assume_role_sync, parse_bedrock_credential, parse_bedrock_host, sts_host_for_bedrock_host
    host = urlsplit(base_url).hostname
    region, control_host = parse_bedrock_host(host)
    sts_host = sts_host_for_bedrock_host(host)
    parsed = parse_bedrock_credential(credential)
    try:
        if parsed['role_arn'] is not None:
            assumed = assume_role_sync(
                parsed['access_key_id'],
                parsed['secret_access_key'],
                region=region,
                role_arn=parsed['role_arn'],
                external_id=parsed['external_id'],
                session_token=parsed['session_token'],
                sts_host=sts_host,
                timeout=timeout,
            )
            return region, control_host, host, {
                'access_key_id': assumed['access_key_id'],
                'secret_access_key': assumed['secret_access_key'],
                'session_token': assumed['session_token'],
            }
        return region, control_host, host, {
            'access_key_id': parsed['access_key_id'],
            'secret_access_key': parsed['secret_access_key'],
            'session_token': parsed['session_token'],
        }
    finally:
        parsed.clear()


def _probe_bedrock(target, client, timeout, credential):
    from .aws_sigv4 import sign_request
    if credential is None:
        return _result('key-refused')
    creds = None
    try:
        try:
            region, control_host, runtime_host, creds = _bedrock_signing_creds(target['base_url'], credential, timeout)
        except ssl.SSLError:
            return _result('tls-refused')
        except (ValueError, OSError, http.client.HTTPException, TimeoutError, socket.timeout):
            return _result('key-refused')
        model = target['model']
        control = _Probe(f'https://{control_host}', timeout)
        path = f"/inference-profiles/{quote(model, safe='')}"
        headers = sign_request(
            'GET', control_host, path, '', {}, b'',
            region=region, service='bedrock',
            access_key_id=creds['access_key_id'],
            secret_access_key=creds['secret_access_key'],
            session_token=creds.get('session_token'),
        )
        status, data = control.get(path, headers)
        if status == 404 and not model.startswith('arn:'):
            path = f"/foundation-models/{quote(model, safe='')}"
            headers = sign_request(
                'GET', control_host, path, '', {}, b'',
                region=region, service='bedrock',
                access_key_id=creds['access_key_id'],
                secret_access_key=creds['secret_access_key'],
                session_token=creds.get('session_token'),
            )
            status, data = control.get(path, headers)
        if status == 200:
            _json(data)
            return _result('reachable')
        if status == 401:
            return _result('key-refused')
        if status in (403, 404):
            converse_path = f"/model/{quote(model, safe='')}/converse"
            body = b'{"messages":[]}'
            post_headers = sign_request(
                'POST', runtime_host, converse_path, '',
                {'Content-Type': 'application/json'}, body,
                region=region, service='bedrock',
                access_key_id=creds['access_key_id'],
                secret_access_key=creds['secret_access_key'],
                session_token=creds.get('session_token'),
            )
            status, resp_data = client.send('POST', converse_path, body, post_headers)
            if status in (200, 422):
                return {**_result('reachable'), 'model_unverified': True}
            if status == 400:
                try:
                    msg = _json(resp_data).get('message')
                except (ValueError, UnicodeError, RecursionError):
                    msg = None
                if isinstance(msg, str) and any(phrase in msg.lower() for phrase in (
                        'model identifier', 'model id', 'invalid model', 'does not exist', 'not found')):
                    return _result('model-missing')
                return {**_result('reachable'), 'model_unverified': True}
            if status in (401, 403):
                return _result('key-refused')
            if status == 404:
                return _result('model-missing')
            return _result('unreachable')
        return _result('unreachable')
    finally:
        if isinstance(creds, dict):
            creds.clear()


def probe(target, *, timeout=PROBE_TIMEOUT, credential=None):
    """Run the connection preflight without member content or a model gate.

    The OpenAI API compatibility check can send its small fixed protocol
    request. The explicit response test runs in the administrative
    service instead.

    Reachable and the model present is the only success; each failure names
    the check that failed. Every exception the connection can raise ends as
    `unreachable` or `tls-refused`; nothing the server sent is carried out
    beyond the fixed fields.

    `credential` is the Anthropic key's text when the registry resolved the
    target's key reference (ADR 0076): the probe then asks the API for the
    named model and the key goes into the request header only. Without one the probe checks only that the
    API answers, as a launcher pin is tested."""
    target = probe_target_checked(target, operator=True)  # already checked at registration or as a pin
    if type(timeout) not in (int, float) or not 1 <= timeout <= 60:
        raise ProviderDenied('Invalid model endpoint probe timeout.')
    credential = _checked_probe_credential(target['kind'], credential, 'Invalid model endpoint probe credential.')
    kind, model = target['kind'], target['model']
    client = _Probe(target['base_url'], timeout)
    try:
        if kind == 'bedrock':
            return _probe_bedrock(target, client, timeout, credential)
        if kind == 'ollama':
            status, data = client.get('/api/version')
            if status != 200:
                return _result('unreachable')
            version = _json(data).get('version')
            if not isinstance(version, str):
                return _result('unreachable')
            if not ollama_version_supported(version):
                return _result('version-mismatch', server_version=version)
            status, data = client.get('/api/tags')
            if status != 200:
                return _result('unreachable')
            models = _json(data).get('models')
            found = [m for m in (models if isinstance(models, list) else []) if isinstance(m, dict) and m.get('name') == model]
            if len(found) != 1 or not isinstance(found[0].get('digest'), str) or not found[0]['digest']:
                return _result('model-missing', server_version=version)
            digest = found[0]['digest']
            if target['digest'] is not None and digest != target['digest']:
                return _result('digest-changed', server_version=version, model_digest=digest)
            return _result('reachable', server_version=version, model_digest=digest)
        if kind == 'llama-server':
            status, data = client.get('/props')
            if status in (401, 403):
                return _result('unsupported')
            if status != 200:
                return _result('unreachable')
            props = _json(data)
            build = props.get('build_info') if isinstance(props.get('build_info'), str) else ''
            path = props.get('model_path')
            path = path if isinstance(path, str) else ''
            # A registered endpoint (no pinned build) may name the server's
            # --alias; the server then lists only that name.
            names = (path,) if target['build'] is not None else (path, props.get('model_alias'))
            if not path or model not in names:
                return _result('model-missing', server_version=build, model_path=path)
            if target['build'] is None:
                status, data = client.get('/v1/models')
                if status != 200:
                    return _result('unreachable')
                rows = _json(data).get('data')
                ids = [row.get('id') for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
                if ids != [model]:
                    return _result('model-missing', server_version=build, model_path=path)
            if target['build'] is not None and build != target['build']:
                return _result('version-mismatch', server_version=build, model_path=path)
            return _result('reachable', server_version=build, model_path=path)
        if kind == 'openai':
            control_host = _bedrock_control_host(target['base_url'])
            if control_host is not None and credential:
                return _probe_bedrock_openai(target, client, control_host, timeout, credential)
            headers = {'Authorization': 'Bearer ' + credential} if credential else {}
            status, data = client.get(openai_api_path(target['base_url'], 'models'), headers)
            if status in (401, 403):
                return _result('key-refused')
            if status in (404, 405):
                # Some OpenAI-compatible servers (for example AWS Bedrock Runtime /openai/v1)
                # serve /chat/completions without implementing GET /models. Send an empty
                # messages list (no prompt, zero tokens) to verify the route and bearer key.
                # Such a server rejects the empty list whether or not it serves the model, so
                # the result says that the model ID is not verified; a prompt test verifies it.
                body = json.dumps({'model': model, 'messages': []}).encode()
                status, _ = client.send('POST', openai_api_path(target['base_url'], 'chat/completions'),
                                        body, {'Content-Type': 'application/json', **headers})
                if status in (401, 403):
                    return _result('key-refused')
                if status in (200, 400, 422):
                    return {**_result('reachable'), 'model_unverified': True}
                return _result('unreachable')
            if status != 200:
                return _result('unreachable')
            if not listed_model(_json(data), model):
                return _result('model-missing')
            return _result('reachable')
        if credential is not None:
            # Anthropic with the registered key: retrieve the named model, the
            # cheapest request that proves the model id (no prompt, no tokens).
            # The key is in the header only; the answer is read for its id.
            status, data = client.get('/v1/models/' + quote(model, safe=''),
                                      {'anthropic-version': ANTHROPIC_API_VERSION, 'x-api-key': credential})
            if status == 200:
                answer = _json(data)
                if answer.get('id') != model:
                    return _result('model-missing')
                return _result('reachable', thinking=_thinking(answer), efforts=_efforts(answer))
            if status == 404:
                return _result('model-missing')
            if status in (401, 403):
                return _result('key-refused')
            return _result('unreachable')
        # Anthropic without a key (a launcher pin): the API answers a models
        # request; without a key it answers 401 with its own error shape,
        # which is the API answering.
        status, data = client.get('/v1/models', {'anthropic-version': ANTHROPIC_API_VERSION})
        if status in (200, 401):
            return _result('reachable')
        return _result('unreachable')
    except ssl.SSLError:
        return _result('tls-refused')
    except (OSError, http.client.HTTPException, ValueError, TimeoutError, socket.timeout):
        return _result('unreachable')
    finally:
        del credential


def _thinking(answer):
    """'required' when the model refuses thinking disabled, 'optional' when it
    accepts it, '' when the provider's capabilities do not say. Only this one
    boolean is read; additive capability fields have no authority."""
    found = answer.get('capabilities')
    for key in ('thinking', 'types', 'disabled'):
        found = found.get(key) if isinstance(found, dict) else None
    supported = found.get('supported') if isinstance(found, dict) else None
    return {True: 'optional', False: 'required'}.get(supported, '') if type(supported) is bool else ''


def _efforts(answer):
    """The effort levels the provider's capabilities mark supported, as a comma
    list in ladder order, or '' when they do not say."""
    found = answer.get('capabilities')
    found = found.get('effort') if isinstance(found, dict) else None
    if not isinstance(found, dict) or found.get('supported') is not True:
        return ''
    return ','.join(level for level in EFFORTS[1:]
                    if isinstance(found.get(level), dict) and found[level].get('supported') is True)


def listed_model(value, model):
    """Read only IDs (and closed retired lifecycle) from provider metadata."""
    data = value.get('data') if isinstance(value, dict) else None
    return isinstance(data, list) and any(
        isinstance(row, dict) and row.get('id') == model and row.get('lifecycle') != 'retired'
        for row in data
    )


def cache_write_priced(value, model):
    """Whether a list that ``listed_model`` accepts has a price for a cache write of ``model``, as OpenRouter's list has.

    It only decides whether requests carry cache marks. It sets no price."""
    row = next(row for row in value['data'] if isinstance(row, dict) and row.get('id') == model)
    pricing = row.get('pricing')
    try:
        return isinstance(pricing, dict) and float(pricing.get('input_cache_write') or 0) > 0
    except (TypeError, ValueError):
        return False


def discover_target_checked(value):
    """Closed target for listing a provider's models: kind, base URL, and optional key reference."""
    if type(value) is not dict or set(value) - {'key'} != DISCOVER_TARGET_FIELDS:
        raise ProviderDenied('Invalid model discovery target.')
    try:
        kind = checked_kind(value['kind'])
        base_url = normalized_base_url(value['base_url'], allow_path=kind == 'openai')
        if kind == 'bedrock':
            bedrock_base_url_checked(base_url)
    except EndpointInvalid:
        raise ProviderDenied('Invalid model discovery target.') from None
    if kind == 'anthropic' and base_url != ANTHROPIC_API_BASE:
        raise ProviderDenied('Invalid model discovery target.')
    target = {'kind': kind, 'base_url': base_url}
    key = value.get('key')
    if key is not None:
        if kind not in KINDS_WITH_KEY:
            raise ProviderDenied('Invalid model discovery target.')
        target['key'] = key_reference_checked(key)
    return target


def _positive_int(value):
    return value if type(value) is int and value > 0 else None


def _clean_label(value):
    if not isinstance(value, str):
        return ''
    text = ' '.join(value.split())
    text = ''.join(ch for ch in text if ch.isprintable())
    return text[:LABEL_LIMIT].strip()


def _valid_iso_date(value):
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return ''
    try:
        date.fromisoformat(value)
    except ValueError:
        return ''
    return value


def _lifecycle_fields(row, kind, model_id):
    """Extract only closed, validated lifecycle fields from a provider model row.

    Raw provider prose never crosses this boundary."""
    lifecycle = ''
    retires_on = ''
    replacement = ''
    if kind == 'bedrock':
        meta = row.get('modelLifecycle')
        raw_status = meta.get('status') if isinstance(meta, dict) else None
        if raw_status == 'LEGACY':
            lifecycle = 'legacy'
        elif raw_status == 'ACTIVE':
            lifecycle = 'active'
    elif kind == 'openai':
        raw_lifecycle = row.get('lifecycle')
        if raw_lifecycle in LIFECYCLE_STATES:
            lifecycle = raw_lifecycle
        retires_on = _valid_iso_date(row.get('retires_on'))
        raw_rep = row.get('replacement')
        if isinstance(raw_rep, str) and raw_rep:
            try:
                checked_rep = normalized_model(kind, raw_rep)
            except EndpointInvalid:
                checked_rep = ''
            if checked_rep and checked_rep != model_id:
                replacement = checked_rep
    if lifecycle == 'retiring' and not retires_on:
        lifecycle = 'legacy'
    if not lifecycle and (retires_on or replacement):
        lifecycle = 'legacy'
    if lifecycle == 'active' and not retires_on and not replacement:
        return {}
    out = {}
    if lifecycle:
        out['lifecycle'] = lifecycle
    if retires_on:
        out['retires_on'] = retires_on
    if replacement:
        out['replacement'] = replacement
    return out


def discover_result_checked(value):
    """Closed answer for listing a provider's models: fixed outcome and bounded closed entries."""
    if (type(value) is not dict or set(value) != {'outcome', 'models'}
            or value['outcome'] not in DISCOVER_OUTCOMES
            or not isinstance(value['models'], list)
            or len(value['models']) > DISCOVER_MODEL_LIMIT):
        raise ProviderDenied('Invalid model discovery result.')
    models = []
    for entry in value['models']:
        if type(entry) is not dict:
            raise ProviderDenied('Invalid model discovery result.')
        keys = set(entry)
        if not DISCOVER_ENTRY_FIELDS <= keys or keys - DISCOVER_ENTRY_FIELDS - DISCOVER_OPTIONAL_FIELDS:
            raise ProviderDenied('Invalid model discovery result.')
        if (not isinstance(entry['id'], str) or not 1 <= len(entry['id']) <= MODEL_PATH_LIMIT
                or any(ord(c) < 33 or ord(c) > 126 for c in entry['id'])
                or not isinstance(entry['label'], str) or len(entry['label']) > LABEL_LIMIT
                or (entry['context_tokens'] is not None and (type(entry['context_tokens']) is not int or entry['context_tokens'] <= 0))
                or (entry['max_output_tokens'] is not None and (type(entry['max_output_tokens']) is not int or entry['max_output_tokens'] <= 0))):
            raise ProviderDenied('Invalid model discovery result.')
        checked = {'id': entry['id'], 'label': entry['label'],
                   'context_tokens': entry['context_tokens'],
                   'max_output_tokens': entry['max_output_tokens']}
        if 'lifecycle' in entry:
            if entry['lifecycle'] not in LIFECYCLE_STATES:
                raise ProviderDenied('Invalid model discovery result.')
            checked['lifecycle'] = entry['lifecycle']
        if 'retires_on' in entry:
            if not _valid_iso_date(entry['retires_on']):
                raise ProviderDenied('Invalid model discovery result.')
            checked['retires_on'] = entry['retires_on']
        if 'replacement' in entry:
            rep = entry['replacement']
            if (not isinstance(rep, str) or not 1 <= len(rep) <= MODEL_PATH_LIMIT
                    or any(ord(c) < 33 or ord(c) > 126 for c in rep)
                    or rep == entry['id']):
                raise ProviderDenied('Invalid model discovery result.')
            checked['replacement'] = rep
        if checked.get('lifecycle') == 'retiring' and not checked.get('retires_on'):
            raise ProviderDenied('Invalid model discovery result.')
        models.append(checked)
    return {'outcome': value['outcome'], 'models': models}


def _discover_entries(kind, rows):
    models, seen, used_bytes = [], set(), 64
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        raw_id = (row.get('name') if kind == 'ollama'
                  else (row.get('inferenceProfileId') or row.get('modelId') or row.get('id')) if kind == 'bedrock'
                  else row.get('id'))
        try:
            model_id = normalized_model(kind, raw_id)
        except EndpointInvalid:
            continue
        if model_id in seen:
            continue
        if kind == 'anthropic':
            label = _clean_label(row.get('display_name'))
            context = _positive_int(row.get('max_input_tokens'))
            output = _positive_int(row.get('max_tokens'))
        elif kind == 'openai':
            label = _clean_label(row.get('name'))
            context = _positive_int(row.get('context_length')) or _positive_int(row.get('context_window'))
            top = row.get('top_provider') if isinstance(row.get('top_provider'), dict) else {}
            output = _positive_int(top.get('max_completion_tokens')) or _positive_int(row.get('max_output_tokens'))
        elif kind == 'bedrock':
            label = _clean_label(row.get('inferenceProfileName') or row.get('modelName') or row.get('name'))
            context = _positive_int(row.get('context_tokens'))
            output = _positive_int(row.get('max_output_tokens'))
        else:
            label, context, output = '', None, None
        entry = {'id': model_id, 'label': label, 'context_tokens': context, 'max_output_tokens': output,
                 **_lifecycle_fields(row, kind, model_id)}
        size = len(json.dumps(entry)) + 2
        if len(models) >= DISCOVER_MODEL_LIMIT or used_bytes + size > DISCOVER_BYTES_LIMIT:
            break
        seen.add(model_id)
        models.append(entry)
        used_bytes += size
    return models


def _discover_bedrock(target, timeout, credential):
    from .aws_sigv4 import sign_request
    if credential is None:
        return {'outcome': 'key-refused', 'models': []}
    creds = None
    try:
        try:
            region, control_host, _, creds = _bedrock_signing_creds(target['base_url'], credential, timeout)
        except ssl.SSLError:
            return {'outcome': 'tls-refused', 'models': []}
        except (ValueError, OSError, http.client.HTTPException, TimeoutError, socket.timeout):
            return {'outcome': 'key-refused', 'models': []}
        rows, statuses, _ = _bedrock_catalog_rows(
            control_host,
            timeout,
            headers_for=lambda path, query: sign_request(
                'GET', control_host, path, query, {}, b'',
                region=region, service='bedrock',
                access_key_id=creds['access_key_id'],
                secret_access_key=creds['secret_access_key'],
                session_token=creds.get('session_token'),
            ),
        )
        if 200 in statuses:
            return {'outcome': 'ok', 'models': _discover_entries('bedrock', rows)}
        if all(status in (401, 403) for status in statuses):
            return {'outcome': 'key-refused', 'models': []}
        if any(status in (404, 405) for status in statuses):
            return {'outcome': 'unsupported', 'models': []}
        return {'outcome': 'unreachable', 'models': []}
    finally:
        if isinstance(creds, dict):
            creds.clear()


def _discover_bedrock_openai(control_host, timeout, credential):
    auth_header = {'Authorization': 'Bearer ' + credential}
    rows, statuses, _ = _bedrock_catalog_rows(
        control_host, timeout, headers_for=lambda _path, _query: auth_header, chat_completions=True)
    if 200 in statuses:
        return {'outcome': 'ok', 'models': _discover_entries('bedrock', rows)}
    if any(status == 401 for status in statuses):
        return {'outcome': 'key-refused', 'models': []}
    if statuses and all(status in (403, 404, 405) for status in statuses):
        return {'outcome': 'unsupported', 'models': []}
    return {'outcome': 'unreachable', 'models': []}


def discover_models(target, *, timeout=PROBE_TIMEOUT, credential=None):
    """Read a provider's model list without member content or a model gate.

    Returns only closed fields (id, optional display label, optional context and
    output bounds); additive provider metadata has no authority."""
    target = discover_target_checked(target)
    if type(timeout) not in (int, float) or not 1 <= timeout <= 60:
        raise ProviderDenied('Invalid model discovery timeout.')
    credential = _checked_probe_credential(target['kind'], credential, 'Invalid model discovery credential.')
    kind = target['kind']
    client = _Probe(target['base_url'], timeout)
    try:
        if kind == 'bedrock':
            return _discover_bedrock(target, timeout, credential)
        if kind == 'anthropic':
            if credential is None:
                return {'outcome': 'key-refused', 'models': []}
            rows, seen_cursors, after_id = [], set(), None
            for _ in range(10):
                path = '/v1/models?limit=1000' + ('' if after_id is None else '&after_id=' + quote(after_id, safe=''))
                status, data = client.get(path, {'anthropic-version': ANTHROPIC_API_VERSION, 'x-api-key': credential})
                if status in (401, 403):
                    return {'outcome': 'key-refused', 'models': []}
                if status in (404, 405):
                    return {'outcome': 'unsupported', 'models': []}
                if status != 200:
                    return {'outcome': 'unreachable', 'models': []}
                payload = _json(data)
                page_rows = payload.get('data')
                if not isinstance(page_rows, list):
                    return {'outcome': 'unsupported', 'models': []}
                rows.extend(page_rows)
                if len(rows) >= DISCOVER_MODEL_LIMIT or payload.get('has_more') is not True:
                    break
                last_id = payload.get('last_id')
                if not isinstance(last_id, str) or not last_id or last_id in seen_cursors:
                    break
                seen_cursors.add(last_id)
                after_id = last_id
            return {'outcome': 'ok', 'models': _discover_entries(kind, rows)}
        if kind == 'openai':
            control_host = _bedrock_control_host(target['base_url'])
            if control_host is not None and credential:
                return _discover_bedrock_openai(control_host, timeout, credential)
            headers = {'Authorization': 'Bearer ' + credential} if credential else {}
            status, data = client.get(openai_api_path(target['base_url'], 'models'), headers)
            if status in (401, 403):
                return {'outcome': 'key-refused', 'models': []}
            if status in (404, 405):
                return {'outcome': 'unsupported', 'models': []}
            if status != 200:
                return {'outcome': 'unreachable', 'models': []}
            rows = _json(data).get('data')
            if not isinstance(rows, list):
                return {'outcome': 'unsupported', 'models': []}
            return {'outcome': 'ok', 'models': _discover_entries(kind, rows)}
        if kind == 'ollama':
            status, data = client.get('/api/tags')
            if status in (404, 405):
                return {'outcome': 'unsupported', 'models': []}
            if status != 200:
                return {'outcome': 'unreachable', 'models': []}
            rows = _json(data).get('models')
            if not isinstance(rows, list):
                return {'outcome': 'unsupported', 'models': []}
            return {'outcome': 'ok', 'models': _discover_entries(kind, rows)}
        status, data = client.get('/v1/models')
        if status in (401, 403, 404, 405):
            return {'outcome': 'unsupported', 'models': []}
        if status != 200:
            return {'outcome': 'unreachable', 'models': []}
        return {'outcome': 'ok', 'models': _discover_entries(kind, _json(data).get('data'))}
    except ssl.SSLError:
        return {'outcome': 'tls-refused', 'models': []}
    except (OSError, http.client.HTTPException, ValueError, TimeoutError, socket.timeout):
        return {'outcome': 'unreachable', 'models': []}
    finally:
        del credential
