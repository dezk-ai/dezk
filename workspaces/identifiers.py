"""Shared validators for identifiers, bounded integers and canonical JSON.

Each function is an application guard in trusted host code.
None of them is a broker boundary or an operating-system boundary.

Callers keep their own exception type and message.
`error` is an exception class, or a callable that raises the caller's own refusal.
A `message` of None calls `error()` with no argument.

This module does not decide which fields a record carries.
Callers still check closed field sets and every other bound.
"""
from collections import namedtuple
from copy import deepcopy
from hashlib import sha256
import json
from uuid import UUID

OWNER_FIELDS = ("tenant", "subject", "workspace")
MAX_TIMESTAMP = 253402300799  # 9999-12-31T23:59:59Z, the largest record time.

_UNCHANGING = (str, int, float, bool, type(None), bytes)


def json_copy(value):
    """A private copy of a value, as ``copy.deepcopy`` gives it, made fast for JSON shapes.

    Each dict, list and tuple is new, and a value that cannot change is used as it is.
    A value of any other type, a subclass of dict or list included, is copied by ``deepcopy``.
    A JSON value has no shared part and no loop; this copy keeps neither.

    On free-threaded CPython 3.14 one ``deepcopy`` of a dispatch grant took 10 microseconds
    on one thread and about 950 on 64 threads, also when no other thread used the grant.
    This copy took 4 to 5 microseconds at each thread count."""
    kind = type(value)
    if kind is dict:
        return {key: json_copy(item) for key, item in value.items()}
    if kind is list:
        return [json_copy(item) for item in value]
    if kind in _UNCHANGING:
        return value
    if kind is tuple:
        return tuple(json_copy(item) for item in value)
    return deepcopy(value)


def _refusal(error, message):
    return error() if message is None else error(message)


def canonical_uuid(value, error=ValueError, message=None, *, version=None):
    """Return value when it is a plain str in canonical lowercase UUID form.

    A str subclass is refused: it can override comparison and pass a
    non-canonical identifier through the canonical-form check.
    """
    if type(value) is str:
        try:
            parsed = UUID(value)
        except (ValueError, TypeError, AttributeError):
            parsed = None
        if (parsed is not None and str(parsed) == value
                and (version is None or parsed.version == version)):
            return value
    raise _refusal(error, message) from None


def bounded_int(value, error=ValueError, message=None, *, minimum=0, maximum=None):
    """Return value when it is an int, not a bool, within inclusive bounds."""
    if (type(value) is int and value >= minimum
            and (maximum is None or value <= maximum)):
        return value
    raise _refusal(error, message)


def workspace_owner(value, error=ValueError, message=None):
    """Return a fresh tenant, subject and workspace owner of canonical UUIDs."""
    if not isinstance(value, dict) or set(value) != set(OWNER_FIELDS):
        raise _refusal(error, message)
    return {key: canonical_uuid(value[key], error, message) for key in OWNER_FIELDS}


def canonical_json(value, error=None, message=None, *, maximum=None, oversized=None):
    """Encode value as sorted, compact, ASCII JSON bytes without NaN or infinities.

    With `error` None, encoding failures propagate as TypeError, ValueError
    or RecursionError.
    Otherwise every encoding failure, including deep nesting, raises the
    caller's refusal.
    `maximum` bounds the encoded length; `oversized` is its message.
    """
    try:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("ascii")
    except (TypeError, ValueError, RecursionError) as exc:
        if error is None:
            raise
        raise _refusal(error, message) from exc
    if maximum is not None and len(encoded) > maximum:
        if error is None:
            raise ValueError("Canonical JSON exceeds its size limit.")
        raise _refusal(error, message if oversized is None else oversized)
    return encoded


def is_hex_digest(value):
    """Return True when value is a str of 64 lowercase hexadecimal characters."""
    return (isinstance(value, str) and len(value) == 64
            and all(character in "0123456789abcdef" for character in value))


Validators = namedtuple("Validators", "canonical digest uuid integer owner hex")


def validators(error, encoding=None, *, maximum=None, oversized=None, owner=None, largest=MAX_TIMESTAMP):
    """Return the record checks of one store, bound to its refusal class and messages.

    `canonical` encodes with `canonical_json` and the `encoding`, `maximum` and
    `oversized` arguments; `digest` is the SHA-256 hex of that encoding.
    `uuid`, `integer` and `hex` take a label and refuse with "Invalid {label}.".
    `integer` has the inclusive default bound `largest`.
    `owner` refuses a value that is not exactly an OWNER_FIELDS dict with the
    `owner` message, then checks each field in sorted order as "owner {field}".
    """
    def canonical(value):
        return canonical_json(value, error, encoding, maximum=maximum, oversized=oversized)

    def digest(value):
        return sha256(canonical(value)).hexdigest()

    def uuid(value, label):
        return canonical_uuid(value, error, f"Invalid {label}.")

    def integer(value, label, *, minimum=0, maximum=largest):
        return bounded_int(value, error, f"Invalid {label}.", minimum=minimum, maximum=maximum)

    def checked_owner(value):
        if not isinstance(value, dict) or set(value) != set(OWNER_FIELDS):
            raise _refusal(error, owner)
        return {field: uuid(value[field], f"owner {field}") for field in sorted(OWNER_FIELDS)}

    def hexdigest(value, label):
        if not is_hex_digest(value):
            raise error(f"Invalid {label}.")
        return value

    return Validators(canonical, digest, uuid, integer, checked_owner, hexdigest)


class StrictJSONError(ValueError):
    """JSON that parses but is ambiguous: a repeated key or a non-finite constant."""


class DuplicateKeyError(StrictJSONError):
    """One JSON object names the same key twice."""


def unique_pairs(pairs):
    """An object_pairs_hook that refuses a repeated key."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError("Duplicate JSON field.")
        result[key] = value
    return result


def _no_constant(name):
    raise StrictJSONError(f"Non-finite JSON constant {name}.")


def strict_loads(raw, *, allow_nan=False, parse_float=None):
    """json.loads that refuses repeated keys and, unless allow_nan, NaN and infinities.

    Failures raise ValueError subclasses: json.JSONDecodeError,
    UnicodeDecodeError, DuplicateKeyError or StrictJSONError.
    Deep nesting raises RecursionError.
    The caller decodes bytes first when it needs one exact text encoding.
    """
    return json.loads(
        raw, object_pairs_hook=unique_pairs,
        parse_constant=None if allow_nan else _no_constant,
        parse_float=parse_float,
    )
