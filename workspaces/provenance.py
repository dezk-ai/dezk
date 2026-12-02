"""Bounded provenance application guards for ADR 0028 tool calls.

This module grants no connector, publication, or operating-system authority.
"""

import hashlib
import json
import math
from uuid import UUID

from .conversations import identifier
from .desktop_authority import canonical_bytes, digest_checked, identity_checked
from .admission_owner import owner_checked
from .firecracker import ProviderDenied


ACCESS_LABELS = frozenset({
    "subject-private", "audience-authorized", "public", "unknown-access",
})
SOURCE_CLASSES = frozenset({
    "browser", "connector-read", "file", "guest-produced", "history",
    "public-source", "tool-result",
})
SOURCE_FIELDS = frozenset({
    "schema", "source", "owner", "source_class", "access", "operation",
    "acquired_at", "policy_revisions", "content_digest", "record_digest",
})
MAX_SOURCES = 256


def _digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _time(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ProviderDenied("Invalid provenance time.")
    return value


def _revisions(value):
    if (not isinstance(value, dict) or not value or len(value) > 64
            or any(type(revision) is not int or revision < 0
                   for revision in value.values())):
        raise ProviderDenied("Invalid provenance policy revisions.")
    try:
        for name in value:
            identity_checked(name)
    except (TypeError, ValueError) as exc:
        raise ProviderDenied("Invalid provenance policy revisions.") from exc
    return json.loads(canonical_bytes(value))


def _operation(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 128
            or any(not (character.isascii()
                        and (character.isalnum() or character in "._-"))
                   for character in value)):
        raise ProviderDenied("Invalid provenance operation.")
    return value


def normalize_access(value, owner):
    if not isinstance(value, dict) or value.get("kind") not in ACCESS_LABELS:
        raise ProviderDenied("Invalid provenance access label.")
    kind = value["kind"]
    if kind in {"public", "unknown-access"}:
        expected = {"kind"}
    elif kind == "subject-private":
        expected = {"kind", "subject"}
        try:
            subject = str(UUID(value["subject"]))
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise ProviderDenied("Invalid provenance access label.") from exc
        if subject != value["subject"] or subject != owner["subject"]:
            raise ProviderDenied("Cross-owner provenance access label.")
    else:
        expected = {"kind", "audience_digest", "policy_revision"}
        try:
            digest_checked(value["audience_digest"])
        except (TypeError, ValueError, KeyError) as exc:
            raise ProviderDenied("Invalid provenance access label.") from exc
        if type(value.get("policy_revision")) is not int or value["policy_revision"] < 1:
            raise ProviderDenied("Invalid provenance access label.")
    if set(value) != expected:
        raise ProviderDenied("Invalid provenance access label.")
    return json.loads(canonical_bytes(value))


def compile_source_record(*, source, owner, source_class, access, operation,
                          acquired_at, policy_revisions, content_digest):
    """Compile one immutable host source record."""
    owner = json.loads(owner_checked(owner))
    identifier(source)
    if source_class not in SOURCE_CLASSES:
        raise ProviderDenied("Invalid provenance source class.")
    _operation(operation)
    acquired_at = _time(acquired_at)
    try:
        digest_checked(content_digest)
    except (TypeError, ValueError) as exc:
        raise ProviderDenied("Invalid provenance content digest.") from exc
    body = {
        "schema": 1,
        "source": source,
        "owner": owner,
        "source_class": source_class,
        "access": normalize_access(access, owner),
        "operation": operation,
        "acquired_at": acquired_at,
        "policy_revisions": _revisions(policy_revisions),
        "content_digest": content_digest,
    }
    if (body["access"]["kind"] == "audience-authorized"
            and body["access"]["policy_revision"]
            not in body["policy_revisions"].values()):
        raise ProviderDenied("Invalid provenance audience revision.")
    return json.loads(canonical_bytes({**body, "record_digest": _digest(body)}))


def validate_source_record(value):
    if not isinstance(value, dict) or set(value) != SOURCE_FIELDS or value.get("schema") != 1:
        raise ProviderDenied("Invalid provenance source record.")
    compiled = compile_source_record(**{
        key: value[key] for key in SOURCE_FIELDS
        if key not in {"schema", "record_digest"}
    })
    if compiled != value:
        raise ProviderDenied("Noncanonical provenance source record.")
    return compiled


def accumulate_provenance(*record_sets, owner=None, current_policy_revisions=None):
    """Return the conservative canonical union of every supplied source set."""
    if not record_sets:
        raise ProviderDenied("Provenance sources are unavailable.")
    expected_owner = json.loads(owner_checked(owner)) if owner is not None else None
    current = (_revisions(current_policy_revisions)
               if current_policy_revisions is not None else None)
    records = {}
    count = 0
    for record_set in record_sets:
        if not isinstance(record_set, (list, tuple)):
            raise ProviderDenied("Invalid provenance source set.")
        count += len(record_set)
        if count > MAX_SOURCES:
            raise ProviderDenied("Provenance source bound exceeded.")
        for candidate in record_set:
            record = validate_source_record(candidate)
            if expected_owner is None:
                expected_owner = record["owner"]
            if record["owner"] != expected_owner:
                raise ProviderDenied("Cross-owner provenance source record.")
            if (current is not None
                    and record["policy_revisions"] != current):
                # Complete model-input history is deliberately unknown-access.
                # Its immutable acquisition evidence grants no permission and
                # must survive unrelated restrictions. Current exact disclosure
                # consent remains required; no label or revision is rewritten.
                acquired = record["policy_revisions"]
                historical_input = (record['source_class'] == 'history'
                    and record['operation'] == 'model.respond'
                    and record['access'] == {'kind': 'unknown-access'}
                    and acquired.keys() == current.keys()
                    and all(revision <= current[key] for key, revision in acquired.items()))
                if not historical_input:
                    raise ProviderDenied("Stale provenance source revision.")
            previous = records.get(record["source"])
            if previous is not None and previous != record:
                raise ProviderDenied("Conflicting provenance source record.")
            records[record["source"]] = record
    if expected_owner is None or not records:
        raise ProviderDenied("Provenance sources are unavailable.")
    body = {
        "schema": 1,
        "owner": expected_owner,
        "sources": [records[source] for source in sorted(records)],
    }
    return {**body, "provenance_digest": _digest(body)}
