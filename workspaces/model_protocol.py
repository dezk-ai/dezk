"""Bounded closed-JSON validation for the proposed model.respond v2 channel."""

import hashlib
import json
import math
import re
from uuid import UUID

from .denials import DiagnosticDenied
from .errors import ProviderDenied


class UndeclaredModelTool(ProviderDenied):
    """The trusted event validator rejected a name outside this round's table."""


# The host's name for a model call to a tool that the round does not have. The provider is
# never offered it; a transport that accepts closed tools reports such a call under this name, with
# no arguments, so the host can refuse it and the model can answer. The model's own name is dropped.
UNAVAILABLE_TOOL = 'tool_unavailable'
UNAVAILABLE_DECLARATION = {'type': 'function', 'function': {
    'name': UNAVAILABLE_TOOL, 'description': 'A tool that this agent does not have. It runs nothing.',
    'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}}}


MAX_FRAME_BYTES = 576 * 1024
# One assembled model request. With Hermes's compaction cap of 256,000 tokens (conversation_compaction,
# four bytes a token) the history fills about 1,000,000 bytes; the rest is room for instructions, tools and the
# rounds of one turn. The guest's frames keep MAX_FRAME_BYTES: the host assembles the context, not the guest.
MAX_CONTEXT_BYTES = 1280 * 1024
# The messages of one assembled request (the provider adapters' check); the host window keeps fewer.
MAX_CONTEXT_MESSAGES = 256
MAX_DEPTH = 16
MAX_NODES = 8192
MAX_STRING_BYTES = 64 * 1024
MAX_SEGMENT_RECORDS = 128
# One tool result or segment text record. Raised from 16 KiB to 32 KiB so frontier models
# read large files, command output, and web extracts in half as many slice rounds while staying
# below MAX_STRING_BYTES (64 KiB) and AGENT_RECORD_BYTE_LIMIT (128 KiB).
MAX_RECORD_BYTES = 32 * 1024
MAX_TOOLS = 16
MAX_TOOL_BYTES = 32 * 1024
# One tool or parameter description; a longer one refuses the whole catalog.
MAX_DESCRIPTION_BYTES = 2048
# The table a round is served with: the guest's own declarations (at most
# MAX_TOOLS) plus the host's lanes (connector reads, schedules). Each side stays
# within MAX_TOOLS, so the merged table is bounded at both sides' limit here
# and by MAX_TOOL_BYTES. (24 until the bounded skill tools, ADR 0088, took the
# guest-tools profile to twelve local declarations, 2026-09-22.)
# ADR 0243 section 8: a full administrator's assistant bot with extensions declares 49 tools;
# MAX_TOOL_BYTES (32 KiB) continues to bound the serialized catalog size.
MAX_DECLARED_TOOLS = 4 * MAX_TOOLS
# A connector with every discovered tool on; Hermes registers each one.
MAX_PROXY_MCP_STUBS = 256
# The host's own catalog, which is not the table a round declares. Under the
# tool search bridge the guest receives the catalog and defers it behind its own
# search, so no round declares more than MAX_DECLARED_TOOLS however many lanes
# the owner has admitted. A second connection of the same provider doubles that
# provider's lanes (ADR 0082), which took one live workspace past MAX_TOOLS and
# refused its every turn before any model ran (2026-09-23).
# This stays at the bound that the guest image holds in its own protocol module.
MAX_HOST_TOOLS = 2 * MAX_TOOLS
MAX_SCHEMA_DEPTH = 8
MAX_TOOL_CALLS = 8
# Skill helper copies read about 12 KiB a page; two large helpers took 9 reads in one live turn (2026-11-12),
# so a turn allows 24. The host and the guest image hold the same bound.
MAX_PROGRAMMATIC_READS = 24
# ADR 0024's platform maximum of provider rounds per admitted turn. A model
# family may choose a turn's limit within it (ADR 0111 presentation max_rounds);
# every validator that bounds a round number checks this ceiling. The host binds
# one turn's limit at admission, and a tool round at that limit becomes the
# round-limit outcome instead of another provider call.
MAX_ROUNDS = 100
# The turn limit when neither a model nor its family sets one.
DEFAULT_TURN_ROUNDS = 50
# The original audit record omits round_limit when the bound is eight.
DEFAULT_ROUNDS = 8
MIN_ROUND_LIMIT = 2
# ADR 0024 amendment 2026-10-04: one admitted turn's run time. The host binds a
# turn's run deadline once at admission, from the family presentation of the
# model the turn resolves to (ADR 0111 run_seconds), within this maximum; the
# default applies to every other turn. An application guard.
DEFAULT_RUN_SECONDS = 300
MAX_RUN_SECONDS = 900
# ADR 0068: corrective continuations a turn may take; a second or third one only after
# a round that made tool calls (amendments 2026-10-06 and 2026-11-17).
# Owner, 2026-11-17: no fixed cap; a turn's limit is MAX_ROUNDS, and the rounds bound it.
# Owner, 2026-11-19: an administrator may set a model's own limit, so any count up to MAX_ROUNDS is valid.
CORRECTION_LIMITS = tuple(range(1, MAX_ROUNDS + 1))
# The range of a model's limit on follow-through corrections in one turn; absent means no limit.
# The one range of the setting: the admin form, the registry answer and the model broker check it.
MODEL_CORRECTION_LIMIT = (1, 99)
# ADR 0036 guest observation batches: bounded reports from a sensor inside the
# guest. They are guest observations, never host evidence.
MAX_OBSERVATIONS = 128
MAX_OBSERVATION_BYTES = 1024
MAX_SEQUENCE = 1_000_000
# "plugin": ADR 0096, "loaded <name> <revision>" or "refused <name> <revision>", as the guest saw it.
OBSERVATION_KINDS = {"process", "package", "file", "browser", "exit", "resource", "sensor", "plugin"}
# A tool call's arguments are model output, so 64 KiB matches the
# 16,384-token output ceiling. A guest names the bound it accepts in each
# request; one that names none accepts the earlier 16 KiB, and the broker holds
# every call to the guest's bound, because every call reaches the guest.
MAX_ARGUMENT_BYTES = 64 * 1024
LEGACY_ARGUMENT_BYTES = 16 * 1024
GUEST_ARGUMENT_BYTES = (LEGACY_ARGUMENT_BYTES, MAX_ARGUMENT_BYTES)
# Arguments of all calls in one response, so a guest frame keeps room within MAX_FRAME_BYTES.
MAX_ROUND_ARGUMENT_BYTES = 256 * 1024
# One turn's answer, which matches the 32,768-token output ceiling.
# A guest names the bound it accepts in each request, as for arguments; one that
# names none accepts the earlier 64 KiB. Half of MAX_CONTEXT_BYTES, so a later
# turn gets back at most LEGACY_ANSWER_BYTES of it (bot_effects.given_back).
MAX_ANSWER_BYTES = 128 * 1024
LEGACY_ANSWER_BYTES = 64 * 1024
GUEST_ANSWER_BYTES = (LEGACY_ANSWER_BYTES, MAX_ANSWER_BYTES)
MAX_TURN_BYTES = 16 * 1024
MAX_CACHE_LABEL_BYTES = 256
NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
SCHEMA_FIELDS = {"type", "description", "enum", "properties", "required", "items", "minItems", "maxItems",
                 "additionalProperties"}
SCHEMA_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
EVENT_TYPES = {"text", "tool_call", "tool_result", "terminal"}
TERMINAL_OUTCOMES = {
    "completed", "tool_results_required", "continuation_required", "denied", "failed", "canceled", "unknown",
    "round_limit",
}


def _uuid(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied("Invalid v2 identifier.") from None
    return value


def _name(value):
    if not isinstance(value, str) or NAME.fullmatch(value) is None:
        raise ProviderDenied("Invalid v2 tool name.")
    return value



def _proxy_mcp_stub(tool):
    """Exactly the closed declaration a guest sends for one proxy MCP tool, and nothing more."""
    from guest.hermes.protocol import proxy_mcp_stub
    name = tool.get("function", {}).get("name") if isinstance(tool, dict) and isinstance(tool.get("function"), dict) else None
    return (isinstance(name, str) and name.startswith("mcp__") and len(name) <= 64
            and tool == proxy_mcp_stub(name))

def _encoded_size(value):
    try:
        return len(json.dumps(value, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied("Invalid v2 JSON value.") from exc


def _bounded_tree(value, depth=0, count=None):
    if count is None:
        count = [0]
    count[0] += 1
    if count[0] > MAX_NODES or depth > MAX_DEPTH:
        raise ProviderDenied("V2 JSON complexity limit exceeded.")
    if isinstance(value, str):
        try:
            size = len(value.encode("utf-8"))
        except UnicodeError:
            raise ProviderDenied("Invalid v2 JSON string.") from None
        if size > MAX_STRING_BYTES:
            raise ProviderDenied("V2 JSON string limit exceeded.")
    elif value is None or isinstance(value, (bool, int)):
        pass
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ProviderDenied("Invalid v2 JSON number.")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ProviderDenied("Invalid v2 JSON object key.")
            _bounded_tree(key, depth + 1, count)
            _bounded_tree(item, depth + 1, count)
    elif isinstance(value, list):
        for item in value:
            _bounded_tree(item, depth + 1, count)
    elif not (isinstance(value, (str, bool, int, float)) or value is None):
        raise ProviderDenied("Invalid v2 JSON value.")


def decode_v2(raw):
    """Decode one bounded UTF-8 JSON value while rejecting duplicate keys."""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_FRAME_BYTES:
        raise ProviderDenied("Invalid v2 frame size.")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ProviderDenied("Duplicate v2 object key.")
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                           parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
    except ProviderDenied:
        raise
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise ProviderDenied("Invalid v2 JSON.") from None
    _bounded_tree(value)
    return value


_IMAGE_DATA_URL = re.compile(r"^data:(image/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=]+)\Z", re.IGNORECASE)


def _digest_image_url(url):
    if not isinstance(url, str):
        return None
    match = _IMAGE_DATA_URL.match(url)
    if not match:
        return None
    media_type, payload = match.group(1).lower(), match.group(2)
    return f"data:{media_type};sha256:{hashlib.sha256(payload.encode('ascii', 'replace')).hexdigest()}"


def _image_digests(value):
    """A copy with each image's base64 data replaced by its SHA-256.

    ADR 0141 amendment 2026-10-09: a member's image is far past the string and
    context bounds, which exist for text. The digest still binds the exact
    image in every payload digest, and the bounds still hold for the rest."""
    if isinstance(value, list):
        return [_image_digests(item) for item in value]
    if not isinstance(value, dict):
        return value
    if (set(value) >= {"media_type", "data"} and isinstance(value.get("media_type"), str)
            and value["media_type"].startswith("image/") and isinstance(value["data"], str)):
        return {key: ("sha256:" + hashlib.sha256(item.encode("ascii", "replace")).hexdigest() if key == "data" else _image_digests(item))
                for key, item in value.items()}
    if (value.get("type") == "image_url" and isinstance(value.get("image_url"), dict)
            and (digest := _digest_image_url(value["image_url"].get("url"))) is not None):
        return {key: ({k: (digest if k == "url" else _image_digests(v)) for k, v in item.items()} if key == "image_url" else _image_digests(item))
                for key, item in value.items()}
    if (value.get("type") == "input_image"
            and (digest := _digest_image_url(value.get("image_url"))) is not None):
        return {key: (digest if key == "image_url" else _image_digests(item))
                for key, item in value.items()}
    return {key: _image_digests(item) for key, item in value.items()}


def image_count(value):
    """How many member images a context or payload carries."""
    if isinstance(value, list):
        return sum(image_count(item) for item in value)
    if not isinstance(value, dict):
        return 0
    if set(value) >= {"media_type", "data"} and str(value.get("media_type", "")).startswith("image/"):
        return 1
    if (value.get("type") == "image_url" and isinstance(value.get("image_url"), dict)
            and _digest_image_url(value["image_url"].get("url")) is not None):
        return 1
    if value.get("type") == "input_image" and _digest_image_url(value.get("image_url")) is not None:
        return 1
    return sum(image_count(item) for item in value.values())


def encode_context(value):
    """Return canonical UTF-8 for one assembled provider context."""
    if not isinstance(value, dict):
        raise ProviderDenied("Invalid assembled model context.")
    value = _image_digests(value)
    _bounded_tree(value)
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied("Invalid assembled model context.") from exc
    if not encoded or len(encoded) > MAX_CONTEXT_BYTES:
        raise DiagnosticDenied('model-context-size-limit')
    return encoded


def validate_text(value, limit=MAX_RECORD_BYTES):
    try:
        if not isinstance(value, str) or not value or len(value.encode("utf-8")) > limit:
            raise ValueError
    except (ValueError, UnicodeError):
        raise ProviderDenied("Invalid v2 text.") from None
    return value


_text = validate_text


def _schema(value, depth=0, *, open_path=None):
    if not isinstance(value, dict) or not value or set(value) - SCHEMA_FIELDS or depth > MAX_SCHEMA_DEPTH:
        raise ProviderDenied("Invalid v2 parameter schema.")
    kind = value.get("type")
    if kind not in SCHEMA_TYPES:
        raise ProviderDenied("Invalid v2 parameter schema.")
    if "description" in value:
        _text(value["description"], MAX_DESCRIPTION_BYTES)
    if "enum" in value and (not isinstance(value["enum"], list) or not value["enum"]):
        raise ProviderDenied("Invalid v2 parameter schema.")
    if kind == "object":
        properties = value.get("properties", {})
        required = value.get("required", [])
        if (not isinstance(properties, dict) or not isinstance(required, list)
                or not (value.get("additionalProperties") is False
                        or open_path == () and value.get("additionalProperties") is True)
                or any(not isinstance(name, str) or not name for name in properties)
                or any(not isinstance(name, str) for name in required)
                or len(set(required)) != len(required) or not set(required) <= set(properties)):
            raise ProviderDenied("Invalid v2 parameter schema.")
        for name, child in properties.items():
            path = open_path[1:] if open_path and open_path[0] == name else None
            _schema(child, depth + 1, open_path=path)
    elif "properties" in value or "required" in value or "additionalProperties" in value:
        raise ProviderDenied("Invalid v2 parameter schema.")
    if kind == "array":
        if "items" not in value:
            raise ProviderDenied("Invalid v2 parameter schema.")
        _schema(value["items"], depth + 1,
                open_path=open_path[1:] if open_path and open_path[0] == '[]' else None)
        for field in ('minItems', 'maxItems'):
            if field in value and (type(value[field]) is not int or not 0 <= value[field] <= MAX_NODES):
                raise ProviderDenied("Invalid v2 array bounds.")
        if value.get('minItems', 0) > value.get('maxItems', MAX_NODES):
            raise ProviderDenied("Invalid v2 array bounds.")
    elif any(field in value for field in ('items', 'minItems', 'maxItems')):
        raise ProviderDenied("Invalid v2 parameter schema.")
    return value


def validate_request(value, outstanding=(), host_resolved=()):
    """Validate the closed guest request without resolving any authority fields.

    ``host_resolved`` names tool-call identifiers whose results the host itself
    executed and recorded. A guest result for one of those is a forged host
    result and is denied before any audit or provider effect.
    """
    _bounded_tree(value)
    if (not isinstance(value, dict)
            or set(value) - {"operation", "schema", "request", "round", "segment", "tools", "argument_bytes",
                             "answer_bytes"}
            or set(value) < {"operation", "schema", "request", "round"}
            or "argument_bytes" in value and (type(value["argument_bytes"]) is not int
                                              or value["argument_bytes"] not in GUEST_ARGUMENT_BYTES)
            or "answer_bytes" in value and (type(value["answer_bytes"]) is not int
                                            or value["answer_bytes"] not in GUEST_ANSWER_BYTES)
            or value["operation"] != "model.respond" or value["schema"] != 2
            or type(value["round"]) is not int or not 1 <= value["round"] <= MAX_ROUNDS):
        raise ProviderDenied("Invalid model.respond v2 request.")
    _uuid(value["request"])
    segment = value.get("segment", [])
    tools = value.get("tools", [])
    if not isinstance(segment, list) or len(segment) > MAX_SEGMENT_RECORDS:
        raise ProviderDenied("Invalid v2 segment.")
    # A request's tools are the table the provider sees: the guest's own (at
    # most MAX_TOOLS, which the guest enforces) merged with the host's lanes.
    # The closed stubs of the turn's proxy MCP tools (ADR 0230) have their own
    # bound: the host declares at most a few of them and reaches the rest by search.
    if not isinstance(tools, list) or len(tools) > MAX_DECLARED_TOOLS + MAX_PROXY_MCP_STUBS:
        raise ProviderDenied("Invalid v2 tools.")
    stubs = [tool for tool in tools if _proxy_mcp_stub(tool)]
    declared = [tool for tool in tools if not _proxy_mcp_stub(tool)]
    if (len(declared) > MAX_DECLARED_TOOLS or _encoded_size(declared) > MAX_TOOL_BYTES
            or len(stubs) > MAX_PROXY_MCP_STUBS):
        raise ProviderDenied("Invalid v2 tools.")
    try:
        supplied = list(outstanding)
        pending = {(_uuid(call_id), _name(name)) for call_id, name in supplied}
    except (TypeError, ValueError):
        raise ProviderDenied("Invalid outstanding v2 tool calls.") from None
    if len(pending) != len(supplied):
        raise ProviderDenied("Invalid outstanding v2 tool calls.")
    try:
        resolved = {_uuid(call_id) for call_id in host_resolved}
    except (TypeError, ValueError):
        raise ProviderDenied("Invalid host-resolved v2 tool calls.") from None
    seen_results = set()
    for record in segment:
        if not isinstance(record, dict) or record.get("role") not in ("user", "assistant", "tool"):
            raise ProviderDenied("Invalid v2 segment record.")
        if record["role"] == "tool":
            if set(record) != {"role", "tool_call_id", "name", "content"}:
                raise ProviderDenied("Invalid v2 tool result.")
            call = (_uuid(record["tool_call_id"]), _name(record["name"]))
            if call[0] in resolved:
                raise ProviderDenied("Forged host tool result.")
            if call not in pending or call in seen_results:
                raise ProviderDenied("Unknown or repeated v2 tool result.")
            seen_results.add(call)
        elif set(record) != {"role", "content"}:
            raise ProviderDenied("Invalid v2 segment record.")
        _text(record["content"])
    if seen_results != pending:
        raise ProviderDenied("Every outstanding v2 tool call requires one result.")
    _declarations(tools)
    return value


def _declarations(tools):
    """Validate a closed list of function declarations and return their names in order."""
    names = []
    for declaration in tools:
        if not isinstance(declaration, dict) or set(declaration) != {"type", "function"} or declaration["type"] != "function":
            raise ProviderDenied("Invalid v2 tool declaration.")
        function = declaration["function"]
        if (not isinstance(function, dict) or set(function) - {"name", "description", "parameters"}
                or set(function) < {"name", "parameters"}):
            raise ProviderDenied("Invalid v2 tool declaration.")
        name = _name(function["name"])
        if name in names:
            raise ProviderDenied("Duplicate v2 tool declaration.")
        names.append(name)
        if "description" in function:
            _text(function["description"], MAX_DESCRIPTION_BYTES)
        # The generic bridge's argument bag describes whichever admitted tool
        # was discovered. Its wrapper stays closed; the target validates fields.
        path = None
        if name == 'tool_call':
            parameters = function['parameters']
            if isinstance(parameters, dict):
                properties = parameters.get('properties', {})
                if isinstance(properties, dict):
                    path = ('calls', '[]', 'arguments') if 'calls' in properties else ('arguments',)
        parameters = _schema(function["parameters"], open_path=path)
        if parameters.get("type") != "object":
            raise ProviderDenied("Invalid v2 tool parameters.")
    return names


def validate_delegate_request(value):
    """ADR 0230: one delegated child round; the inner request is checked
    later against the child's own transcript."""
    if (not isinstance(value, dict) or set(value) != {"operation", "schema", "call_id", "task", "respond"}
            or value["operation"] != "model.delegate" or value["schema"] != 1
            or type(value["task"]) is not int or not 0 <= value["task"] < 3
            or not isinstance(value["respond"], dict)):
        raise ProviderDenied("Invalid model.delegate request.")
    _uuid(value["call_id"])
    inner = value["respond"]
    _bounded_tree(inner)
    if (inner.get("operation") != "model.respond" or inner.get("schema") != 2
            or type(inner.get("round")) is not int or not 1 <= inner["round"] <= MAX_ROUNDS):
        raise ProviderDenied("Invalid model.delegate request.")
    _uuid(inner.get("request"))
    return value


def validate_delegate_tool_request(value):
    """ADR 0230: one delegated child's host tool call; the inner ``tool.call``
    is checked later against the child's own transcript."""
    if (not isinstance(value, dict) or set(value) != {"operation", "schema", "call_id", "task", "call"}
            or value["operation"] != "tool.delegate" or value["schema"] != 1
            or type(value["task"]) is not int or not 0 <= value["task"] < 3):
        raise ProviderDenied("Invalid tool.delegate request.")
    _uuid(value["call_id"])
    validate_tool_call(value["call"])
    return value


INTEGER_TEXT = re.compile(r'-?[0-9]{1,15}')
NUMBER_TEXT = re.compile(r'-?[0-9]{1,15}(\.[0-9]{1,15})?')
EXACT_FLOAT_INT_LIMIT = 1 << 53
_MAX_COERCE_DEPTH = 4
_TRUE_TEXT = frozenset({'true', 'yes', '1'})
_FALSE_TEXT = frozenset({'false', 'no', '0'})
# Never wrap a bare string into a 1-element list for argv-style fields (e.g. app.run `command`).
_NO_SCALAR_WRAP_FIELDS = frozenset({'command', 'argv', 'args'})


def _schema_type(declared):
    """Resolve a JSON Schema field's effective `(type_name, schema)` for coercion."""
    if not isinstance(declared, dict):
        return None, None
    kind = declared.get('type')
    if isinstance(kind, str):
        return kind, declared
    if isinstance(kind, list):
        non_null = [item for item in kind if item != 'null' and isinstance(item, str)]
        if len(non_null) == 1:
            return non_null[0], declared
    for union_key in ('anyOf', 'oneOf'):
        branches = declared.get(union_key)
        if not isinstance(branches, list):
            continue
        non_null = [branch for branch in branches
                    if isinstance(branch, dict) and branch.get('type') != 'null']
        if len(non_null) == 1 and any(isinstance(b, dict) and b.get('type') == 'null' for b in branches):
            return _schema_type(non_null[0])
    return None, declared


def _coerce_value(value, declared, depth=0, field_name=None):
    if depth > _MAX_COERCE_DEPTH or not isinstance(declared, dict):
        return value
    kind, schema = _schema_type(declared)
    if not isinstance(kind, str):
        return value
    if kind == 'boolean':
        if isinstance(value, str):
            text = value.strip().lower()
            if text in _TRUE_TEXT:
                return True
            if text in _FALSE_TEXT:
                return False
        elif type(value) is int and value in (0, 1):
            return bool(value)
        return value
    if kind == 'integer':
        if isinstance(value, str):
            text = value.strip()
            if INTEGER_TEXT.fullmatch(text):
                return int(text)
            if NUMBER_TEXT.fullmatch(text) and '.' in text:
                whole, frac = text.split('.', 1)
                if frac and set(frac) == {'0'}:
                    return int(whole)
        elif (type(value) is float and math.isfinite(value)
              and value.is_integer() and abs(value) <= EXACT_FLOAT_INT_LIMIT):
            return int(value)
        return value
    if kind == 'number':
        if isinstance(value, str):
            text = value.strip()
            if NUMBER_TEXT.fullmatch(text):
                return float(text) if '.' in text else int(text)
        return value
    if kind == 'object':
        if isinstance(value, str):
            text = value.strip()
            if text.startswith('{'):
                try:
                    parsed = json.loads(text)
                except ValueError:
                    return value
                if isinstance(parsed, dict):
                    value = parsed
        if isinstance(value, dict) and isinstance(schema.get('properties'), dict):
            props = schema['properties']
            return {
                key: _coerce_value(item, props[key], depth + 1, key) if key in props else item
                for key, item in value.items()
            }
        return value
    if kind == 'array':
        item_schema = schema.get('items') if isinstance(schema.get('items'), dict) else None
        if isinstance(value, str):
            text = value.strip()
            if text.startswith('['):
                try:
                    parsed = json.loads(text)
                except ValueError:
                    return value
                if isinstance(parsed, list):
                    value = parsed
            elif (text and not text.startswith('{') and item_schema is not None
                  and field_name not in _NO_SCALAR_WRAP_FIELDS):
                item_kind, _ = _schema_type(item_schema)
                if item_kind == 'string':
                    return [value]
        if isinstance(value, list) and item_schema is not None:
            return [_coerce_value(item, item_schema, depth + 1) for item in value]
        return value
    return value


def coerced_arguments(arguments, parameters):
    """A model's arguments, with common LLM type slips coerced to match the declared schema.

    Handles JSON-encoded arrays/objects, numeric strings, whole-number floats within exact
    integer range (<= 2^53), case-insensitive/numeric booleans, bare strings for non-argv
    string arrays, nullable unions, and bounded recursive coercion (depth <= 4) for nested
    objects and arrays. Unrecognized values are left as they came so each tool's own checks
    still decide; the input dict and the call recorded for the model are not mutated."""
    properties = parameters.get('properties') if isinstance(parameters, dict) else None
    if not isinstance(arguments, dict) or not isinstance(properties, dict):
        return arguments
    return {
        name: _coerce_value(value, properties[name], 0, name) if name in properties else value
        for name, value in arguments.items()
    }


def validate_tool_call(value, outstanding=None):
    """Validate the closed guest request for one host tool the guest chose to call.

    The guest names an outstanding host-observed call of the current round; it cannot
    invent a call, rename one, or change its arguments. ``outstanding`` lists the
    ``(id, name, arguments)`` triples the host still holds open for that round.
    """
    _bounded_tree(value)
    # ADR 0129: a guest that can save a whole result to its workspace says so.
    if (not isinstance(value, dict)
            or set(value) - {"result_files"} != {"operation", "schema", "request", "round", "call_id", "name",
                                                 "arguments"}
            or value.get("result_files", 1) != 1 or type(value.get("result_files", 1)) is not int
            or value["operation"] != "tool.call" or value["schema"] != 1):
        raise ProviderDenied("Invalid tool.call request.")
    _uuid(value["request"])
    _round(value["round"])
    call_id = _uuid(value["call_id"])
    name = _name(value["name"])
    arguments = value["arguments"]
    if not isinstance(arguments, dict) or _encoded_size(arguments) > MAX_ARGUMENT_BYTES:
        raise ProviderDenied("Invalid tool.call arguments.")
    if outstanding is not None:
        try:
            pending = {(_uuid(item[0]), _name(item[1])): item[2] for item in outstanding}
        except (TypeError, ValueError, IndexError):
            raise ProviderDenied("Invalid outstanding v2 tool calls.") from None
        if pending.get((call_id, name)) != arguments:
            raise ProviderDenied("Tool call is not outstanding.")
    return value


def validate_programmatic_read(value):
    """Validate one read requested from inside guest ``execute_code``."""
    _bounded_tree(value)
    if (not isinstance(value, dict)
            or set(value) != {"operation", "schema", "request", "round", "parent_call_id",
                              "call_id", "name", "arguments"}
            or value["operation"] != "tool.read" or value["schema"] != 1):
        raise ProviderDenied("Invalid tool.read request.")
    _uuid(value["request"])
    _round(value["round"])
    _uuid(value["parent_call_id"])
    _uuid(value["call_id"])
    _name(value["name"])
    if (not isinstance(value["arguments"], dict)
            or _encoded_size(value["arguments"]) > MAX_ARGUMENT_BYTES):
        raise ProviderDenied("Invalid tool.read arguments.")
    return value


def build_programmatic_read_result(request, round_number, parent_call_id, call_id, name, content):
    """Build the direct reply to one nested read that the provider did not emit."""
    value = {"operation": "tool.read.result", "schema": 1, "request": request,
             "round": round_number, "parent_call_id": parent_call_id,
             "call_id": call_id, "name": name, "content": content}
    _bounded_tree(value)
    _uuid(request)
    _round(round_number)
    _uuid(parent_call_id)
    _uuid(call_id)
    _name(name)
    _text(content, MAX_RECORD_BYTES)
    return value


def _round(value):
    if type(value) is not int or not 1 <= value <= MAX_ROUNDS:
        raise ProviderDenied("Invalid model event round.")
    return value


def round_limit_checked(value):
    """One admitted turn's round limit: an integer within the platform maximum."""
    if type(value) is not int or not MIN_ROUND_LIMIT <= value <= MAX_ROUNDS:
        raise ProviderDenied("Invalid model turn round limit.")
    return value


def run_seconds_checked(value):
    """One admitted turn's run time: an integer from the default to the platform maximum."""
    if type(value) is not int or not DEFAULT_RUN_SECONDS <= value <= MAX_RUN_SECONDS:
        raise ProviderDenied("Invalid model turn run time.")
    return value


def checked_usage(value, refusal):
    """Return closed token usage: exactly two counters, each a non-negative signed 64-bit integer.

    The guest terminal event, the broker's v2 round usage and the ledger share this rule.
    """
    if (not isinstance(value, dict) or set(value) != {"input_tokens", "output_tokens"}
            or any(type(item) is not int or not 0 <= item <= 2**63 - 1
                   for item in value.values())):
        raise ProviderDenied(refusal)
    return value


def _usage(value):
    return checked_usage(value, "Invalid model event token usage.")


def _declared_names(declared_tools):
    if not isinstance(declared_tools, (list, tuple, set, frozenset)):
        raise ProviderDenied("Invalid declared v2 tools.")
    names = set()
    for declaration in declared_tools:
        if isinstance(declaration, str):
            name = _name(declaration)
        else:
            try:
                name = _name(declaration["function"]["name"])
            except (KeyError, TypeError):
                raise ProviderDenied("Invalid declared v2 tools.") from None
        if name in names:
            raise ProviderDenied("Duplicate declared v2 tool.")
        names.add(name)
    return names


def _observed_calls(observed_calls):
    try:
        pairs = [(_uuid(call_id), _name(name)) for call_id, name in observed_calls]
    except (TypeError, ValueError):
        raise ProviderDenied("Invalid observed model tool calls.") from None
    if len({call_id for call_id, _name_ in pairs}) != len(pairs):
        raise ProviderDenied("Invalid observed model tool calls.")
    return dict(pairs)


def validate_guest_observation_report(value):
    """Validate the identity-free observation report accepted from the guest."""
    _bounded_tree(value)
    fields = {"operation", "schema", "round", "sequence",
              "sensor_started_at", "observations"}
    if (not isinstance(value, dict) or set(value) != fields
            or value["operation"] != "model.observation" or value["schema"] != 2):
        raise ProviderDenied("Invalid guest observation report.")
    return _validate_observation_values(value)


def _validate_observation_values(value):
    """Validate fields shared by a wire report and its host-bound durable batch."""
    _round(value["round"])
    if type(value["sequence"]) is not int or not 1 <= value["sequence"] <= MAX_SEQUENCE:
        raise ProviderDenied("Invalid guest observation sequence.")
    started = value["sensor_started_at"]
    if type(started) not in (int, float) or type(started) is bool or not 0 <= started <= 2**53:
        raise ProviderDenied("Invalid guest observation sensor start.")
    observations = value["observations"]
    if not isinstance(observations, list) or len(observations) > MAX_OBSERVATIONS:
        raise ProviderDenied("Invalid guest observation list.")
    records = []
    for observation in observations:
        if not isinstance(observation, dict) or set(observation) != {"kind", "at", "detail"}:
            raise ProviderDenied("Invalid guest observation record.")
        if observation["kind"] not in OBSERVATION_KINDS:
            raise ProviderDenied("Invalid guest observation kind.")
        at = observation["at"]
        if type(at) not in (int, float) or type(at) is bool or not 0 <= at <= 2**53:
            raise ProviderDenied("Invalid guest observation time.")
        validate_text(observation["detail"], MAX_OBSERVATION_BYTES)
        records.append({"kind": observation["kind"], "at": at, "detail": observation["detail"]})
    return {"operation": "model.observation", "schema": 2, "round": value["round"],
            "sequence": value["sequence"], "sensor_started_at": started,
            "observations": records}


def validate_observation_batch(value):
    """Validate one guest observation batch; the caller binds it to an admitted worker.

    Nothing here promotes the batch to host evidence. It bounds what a sensor may
    report so a compromised guest cannot flood or deepen the record, and it never
    interprets the content of an observation.
    """
    _bounded_tree(value)
    fields = {"operation", "schema", "generation", "run", "round", "sequence",
              "sensor_started_at", "observations"}
    if (not isinstance(value, dict) or set(value) != fields
            or value["operation"] != "model.observation" or value["schema"] != 2):
        raise ProviderDenied("Invalid guest observation batch.")
    if type(value["generation"]) is not int or not 1 <= value["generation"] <= 2**31:
        raise ProviderDenied("Invalid guest observation generation.")
    _uuid(value["run"])
    report = _validate_observation_values(value)
    return {"operation": "model.observation", "schema": 2, "generation": value["generation"],
            "run": value["run"], **{key: report[key] for key in (
                "round", "sequence", "sensor_started_at", "observations")}}


def validate_host_event(value, *, declared_tools=(), answer_bytes=0, observed_call_ids=(),
                        observed_calls=(), resolved_call_ids=(), answer_limit=MAX_ANSWER_BYTES):
    """Validate one closed host event against round declarations and turn aggregates.

    ``observed_calls`` are the ``(id, name)`` pairs of this round's already
    observed tool calls and ``resolved_call_ids`` the ones the host has already
    answered; both bound a ``tool_result`` event to one prior call in the same
    round. ``answer_limit`` is the answer bound the guest named.
    """
    _bounded_tree(value)
    base = {"operation", "schema", "request", "round", "type"}
    if (not isinstance(value, dict) or not base <= set(value)
            or value.get("operation") != "model.event" or value.get("schema") != 2
            or value.get("type") not in EVENT_TYPES):
        raise ProviderDenied("Invalid model event.")
    _uuid(value["request"])
    _round(value["round"])
    event_type = value["type"]
    if event_type == "text":
        if set(value) != base | {"text"}:
            raise ProviderDenied("Invalid model text event.")
        if answer_limit not in GUEST_ANSWER_BYTES:
            raise ProviderDenied("Invalid model answer limit.")
        _text(value["text"], answer_limit)
        if not value["text"]:
            raise ProviderDenied("Empty model text event.")
        if (type(answer_bytes) is not int or answer_bytes < 0
                or answer_bytes + len(value["text"].encode("utf-8")) > answer_limit):
            raise ProviderDenied("Model answer limit exceeded.")
    elif event_type == "tool_call":
        if set(value) != base | {"call"}:
            raise ProviderDenied("Invalid model tool-call event.")
        call = value["call"]
        if not isinstance(call, dict) or set(call) != {"id", "name", "arguments"}:
            raise ProviderDenied("Invalid model tool call.")
        call_id = _uuid(call["id"])
        name = _name(call["name"])
        if name not in _declared_names(declared_tools):
            raise UndeclaredModelTool("Undeclared model tool call.")
        if not isinstance(call["arguments"], dict):
            raise ProviderDenied("Invalid model tool arguments.")
        _bounded_tree(call["arguments"])
        if _encoded_size(call["arguments"]) > MAX_ARGUMENT_BYTES:
            raise ProviderDenied("Model tool arguments exceed limit.")
        try:
            observed = tuple(observed_call_ids)
        except TypeError:
            raise ProviderDenied("Invalid observed model tool calls.") from None
        if (len(observed) >= MAX_TOOL_CALLS or call_id in observed
                or len(set(observed)) != len(observed)):
            raise ProviderDenied("Repeated or excessive model tool call.")
        for item in observed:
            _uuid(item)
    elif event_type == "tool_result":
        if set(value) != base | {"result"}:
            raise ProviderDenied("Invalid model tool-result event.")
        result = value["result"]
        if not isinstance(result, dict) or set(result) != {"tool_call_id", "name", "content"}:
            raise ProviderDenied("Invalid model tool result.")
        call_id = _uuid(result["tool_call_id"])
        name = _name(result["name"])
        calls = _observed_calls(observed_calls)
        if calls.get(call_id) != name:
            raise ProviderDenied("Model tool result has no observed call.")
        try:
            resolved = {_uuid(item) for item in resolved_call_ids}
        except (TypeError, ValueError):
            raise ProviderDenied("Invalid resolved model tool calls.") from None
        if call_id in resolved:
            raise ProviderDenied("Repeated model tool result.")
        _text(result["content"], MAX_RECORD_BYTES)
    else:
        if set(value) not in (base | {"outcome"}, base | {"outcome", "usage"}):
            raise ProviderDenied("Invalid model terminal event.")
        if value["outcome"] not in TERMINAL_OUTCOMES:
            raise ProviderDenied("Invalid model terminal outcome.")
        if "usage" in value:
            _usage(value["usage"])
    return value


def build_text_event(request, round_number, text, *, answer_bytes=0, answer_limit=MAX_ANSWER_BYTES):
    value = {"operation": "model.event", "schema": 2, "request": request,
             "round": round_number, "type": "text", "text": text}
    return validate_host_event(value, answer_bytes=answer_bytes, answer_limit=answer_limit)


def build_tool_call_event(request, round_number, call_id, name, arguments, *,
                          declared_tools, observed_call_ids=()):
    value = {"operation": "model.event", "schema": 2, "request": request,
             "round": round_number, "type": "tool_call",
             "call": {"id": call_id, "name": name, "arguments": arguments}}
    return validate_host_event(value, declared_tools=declared_tools,
                               observed_call_ids=observed_call_ids)


def build_tool_result_event(request, round_number, call_id, name, content, *,
                            observed_calls, resolved_call_ids=()):
    """Build the host-executed result event for one observed call of this round."""
    value = {"operation": "model.event", "schema": 2, "request": request,
             "round": round_number, "type": "tool_result",
             "result": {"tool_call_id": call_id, "name": name, "content": content}}
    return validate_host_event(value, observed_calls=observed_calls,
                               resolved_call_ids=resolved_call_ids)


def build_terminal_event(request, round_number, outcome, usage=None):
    value = {"operation": "model.event", "schema": 2, "request": request,
             "round": round_number, "type": "terminal", "outcome": outcome}
    if usage is not None:
        value["usage"] = usage
    return validate_host_event(value)


def validate_turn_event(value):
    """Validate the closed host-to-guest admitted-turn event.

    ``host_tools`` lists the declarations of the host tools this turn's guest may
    call through ``tool.call``; the guest registers them under those exact names
    and never declares them itself in a round. The host counts the turn's rounds
    (ADR 0243), so the event names no round limit. ``run_seconds`` is the
    turn's run time when the host bound it longer than the default.
    """
    _bounded_tree(value)
    fields = {"operation", "schema", "text", "cache_label"}
    optional = {"host_tools", "programmatic_reads", "observation_sequence_start", "plugins", "run_seconds",
                "bot_memory", "mcp_servers", "turn_name"}
    version = value.get('schema') if isinstance(value, dict) else None
    if version == 2:
        from guest.hermes.catalog import valid_descriptor
        fields = fields | {'catalog'}
        optional = {'observation_sequence_start', 'plugins', 'run_seconds', 'bot_memory',
                    'mcp_servers', 'driver', 'turn_name'}
        if not valid_descriptor(value.get('catalog')):
            raise ProviderDenied('catalog-version-mismatch')
    if isinstance(value, dict) and 'turn_name' in value:
        try:
            if not isinstance(value['turn_name'], str) or str(UUID(value['turn_name'])) != value['turn_name']:
                raise ValueError
        except ValueError:
            raise ProviderDenied('Invalid host turn event.') from None
    # Optional extra turn-event fields registered by tool kinds, with their validators.
    extra = set(value) - fields - optional if isinstance(value, dict) else set()
    kinds = _turn_extension() if extra else ()
    names = frozenset().union(*(kind['frame_names'] for kind in kinds))
    if kinds and extra <= names:
        if not all(kind['frame_check'](value) for kind in kinds if extra & kind['frame_names']):
            raise ProviderDenied('Invalid host turn event.')
        optional = optional | names
    # ADR 0243: the host drives this turn, and the guest only runs its tools.
    if isinstance(value, dict) and 'driver' in value and value['driver'] != 'host':
        raise ProviderDenied('Invalid host turn event.')
    if (not isinstance(value, dict)
            or not fields <= set(value) or set(value) - fields - optional
            or value.get("operation") != "turn" or type(version) is not int or version not in (1, 2)):
        raise ProviderDenied("Invalid turn event.")
    _text(value["text"], MAX_TURN_BYTES)
    _text(value["cache_label"], MAX_CACHE_LABEL_BYTES)
    if not value["cache_label"]:
        raise ProviderDenied("Invalid turn cache label.")
    # Only a turn bound longer than the default names its run time, so a
    # default turn's event is unchanged for an older guest.
    if "run_seconds" in value and (type(value["run_seconds"]) is not int
                                   or not DEFAULT_RUN_SECONDS < value["run_seconds"] <= MAX_RUN_SECONDS):
        raise ProviderDenied("Invalid turn run time.")
    if ("observation_sequence_start" in value
            and (type(value["observation_sequence_start"]) is not int
                 or not 1 <= value["observation_sequence_start"] <= 2**63 - 1)):
        raise ProviderDenied("Invalid turn observation sequence.")
    # ADR 0052 amendment 2026-10-08: the folder name of the bot's own note,
    # never an identity the guest may act on.
    if "bot_memory" in value:
        try:
            _uuid(value["bot_memory"])
        except ProviderDenied:
            raise ProviderDenied("Invalid turn bot memory.") from None
    # ADR 0230: the registered MCP servers the guest's own MCP client
    # reaches through the route proxy, by label; only a turn that has some names them.
    if "mcp_servers" in value:
        from guest.hermes.protocol import MAX_PROXY_MCP_SERVERS, MCP_LABEL
        labels = value["mcp_servers"]
        if (not isinstance(labels, list) or not 1 <= len(labels) <= MAX_PROXY_MCP_SERVERS
                or labels != sorted(set(labels))
                or any(not isinstance(label, str) or MCP_LABEL.fullmatch(label) is None for label in labels)):
            raise ProviderDenied("Invalid turn MCP servers.")
    if "host_tools" in value:
        tools = value["host_tools"]
        if (not isinstance(tools, list) or not tools or len(tools) > MAX_HOST_TOOLS
                or _encoded_size(tools) > MAX_TOOL_BYTES):
            raise ProviderDenied("Invalid turn host tools.")
        _declarations(tools)
    if "programmatic_reads" in value:
        reads = value["programmatic_reads"]
        if (not isinstance(reads, list) or not reads or len(reads) > MAX_HOST_TOOLS
                or reads != sorted(set(reads))):
            raise ProviderDenied("Invalid programmatic read tools.")
        for name in reads:
            _name(name)
        host_names = {item["function"]["name"] for item in value.get("host_tools", [])}
        if not set(reads) <= host_names:
            raise ProviderDenied("Programmatic read tool is not a host tool.")
    if "plugins" in value:
        _turn_plugins(value["plugins"], {item["function"]["name"] for item in value.get("host_tools", [])})
    return value


# ADR 0096: company plugins offered with a turn, and one frame of files each.
MAX_TURN_PLUGINS = 16
MAX_PLUGIN_TOOLS = 8
MAX_PLUGIN_FILES = 64
MAX_PLUGIN_BYTES = 256 * 1024
PLUGIN_HOOKS = frozenset({"post_tool_call", "pre_tool_call", "transform_terminal_output", "transform_tool_result"})
PLUGIN_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def plugin_files_digest(files):
    """sha256 of the canonical files map, as the library computed it."""
    import hashlib
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def _turn_plugins(plugins, host_names=frozenset()):
    """The turn's plugin entries: identity, hooks and closed tool declarations."""
    if not isinstance(plugins, list) or not plugins or len(plugins) > MAX_TURN_PLUGINS:
        raise ProviderDenied("Invalid turn plugins.")
    names, tools = set(), set()
    for entry in plugins:
        if (not isinstance(entry, dict) or set(entry) != {"name", "revision", "digest", "tools", "hooks"}
                or type(entry["name"]) is not str or PLUGIN_NAME.fullmatch(entry["name"]) is None
                or entry["name"] in names
                or type(entry["revision"]) is not int or not 1 <= entry["revision"] < 2**53
                or type(entry["digest"]) is not str or DIGEST.fullmatch(entry["digest"]) is None
                or not isinstance(entry["hooks"], list) or entry["hooks"] != sorted(set(entry["hooks"]))
                or not set(entry["hooks"]) <= PLUGIN_HOOKS
                or not isinstance(entry["tools"], list) or len(entry["tools"]) > MAX_PLUGIN_TOOLS
                or not entry["tools"] and not entry["hooks"]):
            raise ProviderDenied("Invalid turn plugins.")
        names.add(entry["name"])
        declared = _declarations(entry["tools"]) if entry["tools"] else []
        if set(declared) & tools or set(declared) & set(host_names) or any("." in name for name in declared):
            raise ProviderDenied("Invalid turn plugins.")
        tools |= set(declared)
    if _encoded_size(plugins) > MAX_TOOL_BYTES:
        raise ProviderDenied("Invalid turn plugins.")
    return plugins


def validate_plugin_frame(value, entry):
    """One plugin's files, for exactly the offered entry, matching its digest."""
    if (not isinstance(value, dict) or set(value) != {"operation", "schema", "name", "revision", "digest", "files"}
            or value["operation"] != "plugin" or value["schema"] != 1
            or not isinstance(entry, dict) or value["name"] != entry.get("name")
            or value["revision"] != entry.get("revision") or value["digest"] != entry.get("digest")):
        raise ProviderDenied("Invalid plugin frame.")
    files = value["files"]
    if (not isinstance(files, dict) or not 1 <= len(files) <= MAX_PLUGIN_FILES
            or any(type(path) is not str or type(text) is not str for path, text in files.items())
            or _encoded_size(files) > MAX_PLUGIN_BYTES * 2
            or sum(len(text.encode("utf-8")) for text in files.values()) > MAX_PLUGIN_BYTES
            or plugin_files_digest(files) != value["digest"]):
        raise ProviderDenied("Invalid plugin frame.")
    _bounded_tree(value)
    return value


def build_plugin_frame(entry, files):
    return validate_plugin_frame({"operation": "plugin", "schema": 1, "name": entry["name"],
                                  "revision": entry["revision"], "digest": entry["digest"],
                                  "files": files}, entry)


def _turn_extension():
    """Registered tool kinds that declare extra turn-event fields and a validator."""
    from .extensions import registry
    return tuple(kind for kind in registry('tools').entries() if 'frame_names' in kind and 'frame_check' in kind)


def build_turn_event(text, cache_label, host_tools=None, programmatic_reads=None, plugins=None,
                     *, catalog=None, run_seconds=DEFAULT_RUN_SECONDS,
                     bot_memory=None, mcp_servers=(),
                     extension=None, host_driven=False, turn_name=None):
    value = {"operation": "turn", "schema": 1, "text": text, "cache_label": cache_label}
    # ADR 0300 decision 6: only a guest whose image takes it gets the turn's name.
    if turn_name is not None:
        value["turn_name"] = turn_name
    if host_driven:
        value["driver"] = "host"
    if bot_memory is not None:
        value["bot_memory"] = bot_memory
    if run_seconds != DEFAULT_RUN_SECONDS:
        value["run_seconds"] = run_seconds
    if plugins:
        value["plugins"] = plugins
    if mcp_servers:
        value["mcp_servers"] = sorted(mcp_servers)
    # Optional extra fields added by a registered tool kind; validate_turn_event validates them.
    if extension:
        value.update(extension)
    if catalog is not None:
        if host_tools or programmatic_reads:
            raise ProviderDenied('catalog-version-mismatch')
        value.update(schema=2, catalog=catalog)
    if host_tools:
        value["host_tools"] = host_tools
    if programmatic_reads:
        value["programmatic_reads"] = sorted(programmatic_reads)
    return validate_turn_event(value)


def call_observer(*, required=False):
    """Return the registered call observer provider, or None (or raise NotOffered when required)."""
    from .extensions import provided, require_provided
    return (require_provided if required else provided)('model_call_observer')
