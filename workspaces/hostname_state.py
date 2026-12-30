"""Hostname state: closed operations, PostgreSQL groups and the selected parent.

This module joins the former hostname state contract, statements, records,
PostgreSQL, database, lease, enrollment, publication, parent, runtime,
supervisor and child modules. It changes no SQL, shape or boundary.

No object here selects a caller SQL string or grants packet access.
Each store accepts only the finite operation enum and the already selected
PostgreSQL scope. No SQLite store is opened.
This component does not enroll a graph, activate packet rules or create schema.
The credential factory and the lifetime lease of each group come from the root launcher.
No guest or RPC can construct the tenant context for this port.
Existing hostname policy and broker methods retain their authorization checks.
"""
from .runtime_postgresql_schema import (
    UnifiedServiceSchemaSpec,
    detect_unified_service_schema,
    generated_service_policy,
    unified_rls_policies,
    verify_unified_service_schema_once,
)
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum, unique
import fcntl
from functools import cache
import hashlib
from importlib import import_module
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import threading
import time
from uuid import UUID
import weakref

from .errors import ProviderDenied
from .hostname_egress_runtime import checked_context
from .identifiers import bounded_int, canonical_json as canonical, canonical_uuid
from .network_observation_database import _pairs
from .runtime_postgresql_profile import (ServiceDatabaseProfile, ServiceProfilePolicy,
    read_service_profile, BoundedServiceConnectionFactory, protect_service_profile)
from .runtime_postgresql_records import CheckedServiceRecords
from .boot_identity import same_file
from . import env as dezk_env

# How long an egress child's start reuses its own enrollment read of the same generation.
ENROLLMENT_REUSE_SECONDS = 2.0

REFUSAL = 'Hostname state unavailable or conflicting.'
# docs/editions.md amendment: the open edition's component has only the state database; its window events go to
# the open AuditSink. This module names only the state group. An extension gives each other group of its
# edition as a part (:func:`groups_extension`), and the open edition has none.
OPEN_GROUPS = ('state',)


class StateGroup:
    """The names of the state group, in the shape of the part of another group: its service, its schema, the kinds
    of its records and the policy of its profile (set below, after the profile type)."""
    service = 'hostname-state'
    schema = 'hostname_state'
    policy = None
    kinds = frozenset({'supervisor','policy','bindings','mapping','allocator','connections','gateway',
                       'gateway-audit','passthrough-dialer','address-audit'})


def groups_extension(edition=None):
    """The named part of ``edition``, or of the tree's edition (None), that gives the other groups of the
    hostname component (``RECORD_PARTS``, in group order) and the code that selects and checks them. The open edition
    has no such part (None); a commercial edition without it refuses (``EditionRefused``). An application guard, not
    a boundary."""
    from . import extensions
    from .edition import EDITION_ENVIRONMENT
    return extensions.provided('hostname_group_parts', None if edition is None else {EDITION_ENVIRONMENT: edition})


def group_parts(edition=None):
    """Each group of an edition and its names, in group order: the state group, then each group of the extension."""
    extension = groups_extension(edition)
    return {'state': StateGroup, **({} if extension is None else extension.RECORD_PARTS)}


def _group(group, refusal=None):
    """The names of one group of this process's edition; a group that the edition does not have refuses."""
    parts = group_parts()
    if type(group) is not str or group not in parts:
        raise ProviderDenied(REFUSAL if refusal is None else refusal)
    return parts[group]


def hostname_groups(edition):
    """The hostname groups of an edition. Any other value refuses, and so does an edition whose extension this
    tree does not hold."""
    from .edition import EDITIONS, EditionRefused
    if type(edition) is not str or edition not in EDITIONS:
        raise ProviderDenied('Unknown edition for the hostname component.')
    try:
        return tuple(group_parts(edition))
    except EditionRefused:
        raise ProviderDenied('The hostname groups of this edition are unavailable.') from None


def __getattr__(name):
    """Rollback compatibility: the install tools read ``HOSTNAME_GROUP_SERVICES`` from this module by name,
    also the tools of an earlier release. Its value is the former one in the edition of this process: the service
    of each group, in group order. This module attribute hook gives it, so that this module holds no name of a
    group of another edition."""
    if name == 'HOSTNAME_GROUP_SERVICES':
        return {group: part.service for group, part in group_parts().items()}
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def selected_hostname_groups():
    """The hostname groups of the tree's edition, never of ``DEZK_EDITION``: a tree that declares its
    extensions keeps each group of its extension also when ``DEZK_EDITION=open`` is set by hand."""
    from .edition import own_edition
    return hostname_groups(own_edition())


def _known_groups(keys, refusal):
    """The groups that a selection names, with the names of each: the open set or the whole set of this process's
    edition, never a part of one."""
    parts = group_parts()
    for groups in (OPEN_GROUPS, tuple(parts)):
        if set(keys) == set(groups):
            return {group: parts[group] for group in groups}
    raise ProviderDenied(refusal)


# Closed records, child and copy shapes.


@dataclass(frozen=True)
class Statement:
    kind: str
    current: str
    arguments: int
    readonly: bool


@unique
class HostnameOperation(Enum):
    """Each closed leaf operation and its one fixed statement.

    The scope is already bound to its world or enrolled logical store.
    Each leaf checks its exact operation arguments before opening a transaction.
    No RPC accepts these enum values or a row/table selector from a guest.
    """
    POLICY_DENIAL_GET_NODE_NETWORK_DENIALS_1 = Statement('policy',
        'SELECT 1 FROM (SELECT tenant,revision FROM hostname_state.node_network_denials WHERE store=:scope) AS node_network_denials WHERE tenant=:p0', 1, True)
    POLICY_DENIAL_ADVANCE_NODE_NETWORK_DENIALS_INSERT = Statement('policy',
        'INSERT INTO hostname_state.node_network_denials (store,tenant,revision) VALUES (:scope,:p0,:p1) ON CONFLICT(store,tenant) DO UPDATE SET revision=max(revision,excluded.revision)', 2, False)
    POLICY_LIST_GENERATIONS_WORKSPACE_GENERATION_CONTEXT_DIGEST_CONTEXT = Statement('policy',
        'SELECT workspace,generation,context_digest,context FROM (SELECT workspace,generation,context_digest,context,policy_digest,policy,state FROM hostname_state.generations WHERE store=:scope) AS generations', 0, True)
    POLICY_GET_GENERATIONS_CONTEXT_DIGEST_CONTEXT = Statement('policy',
        'SELECT context_digest,context FROM (SELECT workspace,generation,context_digest,context,policy_digest,policy,state FROM hostname_state.generations WHERE store=:scope) AS generations WHERE workspace=:p0 AND generation=:p1', 2, True)
    POLICY_DENIAL_ADVANCE_NODE_NETWORK_DENIALS_DELETE = Statement('policy',
        'DELETE FROM hostname_state.node_network_denials AS node_network_denials WHERE store=:scope AND (tenant=:p0 AND revision<=:p1)', 2, False)
    POLICY_INSTALL_GENERATIONS_INSERT = Statement('policy',
        'INSERT INTO hostname_state.generations (store,workspace,generation,context_digest,context,policy_digest,policy,state) VALUES (:scope,:p0,:p1,:p2,:p3,:p4,:p5,:p6)', 7, False)
    POLICY_INSTALL_GENERATIONS_CONTEXT_DIGEST_CONTEXT_POLICY_DIGEST_POLICY_STATE = Statement('policy',
        'SELECT context_digest,context,policy_digest,policy,state FROM (SELECT workspace,generation,context_digest,context,policy_digest,policy,state FROM hostname_state.generations WHERE store=:scope) AS generations WHERE workspace=:p0 AND generation=:p1', 2, True)
    POLICY_INSTALL_GENERATIONS_MAX_GENERATION = Statement('policy',
        'SELECT max(generation) FROM (SELECT generation FROM (SELECT workspace,generation,context_digest,context,policy_digest,policy,state FROM hostname_state.generations WHERE store=:scope) AS generations WHERE workspace=:p0 UNION ALL SELECT generation FROM (SELECT workspace,generation FROM hostname_state.pruned_generations WHERE store=:scope) AS pruned_generations WHERE workspace=:p1)', 2, True)
    POLICY_WIDEN_SUPERSEDED_POLICIES_INSERT = Statement('policy',
        'INSERT INTO hostname_state.superseded_policies (store,workspace,generation,policy_digest,policy) VALUES (:scope,:p0,:p1,:p2,:p3)', 4, False)
    POLICY_WIDEN_GENERATIONS_POLICY_DIGEST_POLICY = Statement('policy',
        'UPDATE hostname_state.generations AS generations SET policy_digest=:p0,policy=:p1 WHERE store=:scope AND (workspace=:p2 AND generation=:p3)', 4, False)
    POLICY_SUPERSEDED_GET_SUPERSEDED_POLICIES_POLICY = Statement('policy',
        'SELECT policy FROM (SELECT workspace,generation,policy_digest,policy FROM hostname_state.superseded_policies WHERE store=:scope) AS superseded_policies WHERE workspace=:p0 AND generation=:p1 AND policy_digest=:p2', 3, True)
    POLICY_PRUNE_PRUNED_GENERATIONS_INSERT = Statement('policy',
        'INSERT INTO hostname_state.pruned_generations (store,workspace,generation) VALUES (:scope,:p0,:p1) ON CONFLICT(store,workspace) DO UPDATE SET generation=max(generation,excluded.generation)', 2, False)
    POLICY_PRUNE_GENERATIONS_DELETE = Statement('policy',
        'DELETE FROM hostname_state.generations AS generations WHERE store=:scope AND (workspace=:p0 AND generation=:p1)', 2, False)
    POLICY_PRUNE_SUPERSEDED_POLICIES_DELETE = Statement('policy',
        'DELETE FROM hostname_state.superseded_policies AS superseded_policies WHERE store=:scope AND (workspace=:p0 AND generation=:p1)', 2, False)
    POLICY_PRUNE_GENERATIONS_CONTEXT_DIGEST_STATE = Statement('policy',
        'SELECT context_digest,state FROM (SELECT workspace,generation,context_digest,context,policy_digest,policy,state FROM hostname_state.generations WHERE store=:scope) AS generations WHERE workspace=:p0 AND generation=:p1', 2, True)
    POLICY_FENCE_GENERATIONS_STATE_FENCED = Statement('policy',
        "UPDATE hostname_state.generations AS generations SET state='fenced' WHERE store=:scope AND (workspace=:p0 AND generation=:p1)", 2, False)
    BINDING_WORKSPACE_GET_WORKSPACES_TENANT_SUBJECT_WORKSPACE_GENERATION_HWM_BINDING_STAT = Statement('bindings',
        'SELECT tenant,subject,workspace,generation_hwm,binding,state FROM (SELECT workspace,tenant,subject,generation_hwm,binding,state FROM hostname_state.binding_workspaces WHERE store=:scope) AS workspaces WHERE workspace=:p0', 1, True)
    BINDING_BIND_WINDOWS_INSERT = Statement('bindings',
        'INSERT INTO hostname_state.binding_windows (store,"window",workspace,generation,binding_digest) VALUES (:scope,:p0,:p1,:p2,:p3)', 4, False)
    BINDING_BIND_WORKSPACES_INSERT = Statement('bindings',
        'INSERT INTO hostname_state.binding_workspaces (store,workspace,tenant,subject,generation_hwm,binding,state) VALUES (:scope,:p0,:p1,:p2,:p3,:p4,:p5)', 6, False)
    BINDING_BIND_WORKSPACES_GENERATION_HWM_BINDING_STATE_ACTIVE = Statement('bindings',
        "UPDATE hostname_state.binding_workspaces AS workspaces SET generation_hwm=:p0,binding=:p1,state='active' WHERE store=:scope AND (workspace=:p2)", 3, False)
    BINDING_BIND_WINDOWS_WORKSPACE_GENERATION_BINDING_DIGEST = Statement('bindings',
        'SELECT workspace,generation,binding_digest FROM (SELECT "window",workspace,generation,binding_digest FROM hostname_state.binding_windows WHERE store=:scope) AS windows WHERE "window"=:p0', 1, True)
    BINDING_RENEW_WORKSPACES_BINDING = Statement('bindings',
        'UPDATE hostname_state.binding_workspaces AS workspaces SET binding=:p0 WHERE store=:scope AND (workspace=:p1)', 2, False)
    BINDING_RENEW_WINDOWS_BINDING_DIGEST = Statement('bindings',
        'UPDATE hostname_state.binding_windows AS windows SET binding_digest=:p0 WHERE store=:scope AND ("window"=:p1)', 2, False)
    BINDING_SUCCEED_SUPERSEDED_WINDOWS_DELETE = Statement('bindings',
        'DELETE FROM hostname_state.superseded_windows AS superseded_windows WHERE store=:scope AND (workspace=:p0 AND generation<:p1)', 2, False)
    BINDING_SUCCEED_SUPERSEDED_WINDOWS_INSERT = Statement('bindings',
        'INSERT INTO hostname_state.superseded_windows (store,"window",workspace,generation,binding) VALUES (:scope,:p0,:p1,:p2,:p3)', 4, False)
    BINDING_SUCCEED_WINDOWS_1 = Statement('bindings',
        'SELECT 1 FROM (SELECT "window",workspace,generation,binding_digest FROM hostname_state.binding_windows WHERE store=:scope) AS windows WHERE "window"=:p0', 1, True)
    BINDING_SUPERSEDED_GET_SUPERSEDED_WINDOWS_BINDING = Statement('bindings',
        'SELECT binding FROM (SELECT "window",workspace,generation,binding FROM hostname_state.superseded_windows WHERE store=:scope) AS superseded_windows WHERE "window"=:p0 AND workspace=:p1 AND generation=:p2', 3, True)
    BINDING_FENCE_WORKSPACES_STATE_RETIRED = Statement('bindings',
        "UPDATE hostname_state.binding_workspaces AS workspaces SET state='retired' WHERE store=:scope AND (workspace=:p0)", 1, False)
    BINDING_FENCE_WORKSPACES_INSERT = Statement('bindings',
        "INSERT INTO hostname_state.binding_workspaces (store,workspace,tenant,subject,generation_hwm,binding,state) VALUES (:scope,:p0,:p1,:p2,:p3,NULL,'retired')", 4, False)
    BINDING_FENCE_WORKSPACES_GENERATION_HWM_BINDING_NULL_STATE_RETIRED = Statement('bindings',
        "UPDATE hostname_state.binding_workspaces AS workspaces SET generation_hwm=:p0,binding=NULL,state='retired' WHERE store=:scope AND (workspace=:p1)", 2, False)
    BINDING_FENCE_WORKSPACES_STATE_CLOSED = Statement('bindings',
        "UPDATE hostname_state.binding_workspaces AS workspaces SET state='closed' WHERE store=:scope AND (workspace=:p0)", 1, False)
    MAPPING_POISON_MAPPINGS_STATE_REBOUND = Statement('mapping',
        "UPDATE hostname_state.mappings AS mappings SET state='rebound' WHERE configuration=:scope AND (mapping_digest=:p0)", 1, False)
    MAPPING_POISON_ROUTES_MAPPING_DIGEST = Statement('mapping',
        'SELECT mapping_digest FROM (SELECT route,mapping_digest FROM hostname_state.routes WHERE configuration=:scope) AS routes WHERE route=:p0', 1, True)
    MAPPING_POISON_MAPPINGS_BODY_STATE = Statement('mapping',
        'SELECT body,state FROM (SELECT mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state FROM hostname_state.mappings WHERE configuration=:scope) AS mappings WHERE mapping_digest=:p0', 1, True)
    MAPPING_OBSERVE_MAPPINGS_INSERT = Statement('mapping',
        "INSERT INTO hostname_state.mappings (configuration,mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state) VALUES (:scope,:p0,:p1,:p2,:p3,:p4,:p5,:p6,'active')", 7, False)
    MAPPING_OBSERVE_ROUTES_INSERT = Statement('mapping',
        'INSERT INTO hostname_state.routes (configuration,route,mapping_digest) VALUES (:scope,:p0,:p1) ON CONFLICT(configuration,route) DO UPDATE SET mapping_digest=excluded.mapping_digest', 2, False)
    MAPPING_OBSERVE_WORKSPACES_INSERT = Statement('mapping',
        'INSERT INTO hostname_state.mapping_workspaces (configuration,workspace,tenant,subject,generation_hwm) VALUES (:scope,:p0,:p1,:p2,:p3)', 4, False)
    MAPPING_OBSERVE_WORKSPACES_TENANT_SUBJECT_GENERATION_HWM = Statement('mapping',
        'SELECT tenant,subject,generation_hwm FROM (SELECT workspace,tenant,subject,generation_hwm FROM hostname_state.mapping_workspaces WHERE configuration=:scope) AS workspaces WHERE workspace=:p0', 1, True)
    MAPPING_OBSERVE_WORKSPACES_GENERATION_HWM = Statement('mapping',
        'UPDATE hostname_state.mapping_workspaces AS workspaces SET generation_hwm=:p0 WHERE configuration=:scope AND (workspace=:p1)', 2, False)
    MAPPING_OBSERVE_MAPPINGS_STATE_RETIRED = Statement('mapping',
        "UPDATE hostname_state.mappings AS mappings SET state='retired' WHERE configuration=:scope AND (workspace=:p0 AND generation<:p1 AND state='active')", 2, False)
    MAPPING_OBSERVE_MAPPINGS_STATE_RETIRED_SYNTHETIC_IPV4_NULL_SYNTHETIC_IPV6_NUL = Statement('mapping',
        "UPDATE hostname_state.mappings AS mappings SET state='retired', synthetic_ipv4=NULL, synthetic_ipv6=NULL WHERE configuration=:scope AND (mapping_digest=:p0)", 1, False)
    MAPPING_OBSERVE_MAPPINGS_1 = Statement('mapping',
        'SELECT 1 FROM (SELECT mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state FROM hostname_state.mappings WHERE configuration=:scope) AS mappings WHERE (synthetic_ipv4=:p0 OR synthetic_ipv6=:p1) AND route!=:p2', 3, True)
    MAPPING_OBSERVE_MAPPINGS_COUNT = Statement('mapping',
        'SELECT count(*) FROM (SELECT mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state FROM hostname_state.mappings WHERE configuration=:scope) AS mappings', 0, True)
    MAPPING_BY_ADDRESS_MAPPINGS_BODY = Statement('mapping',
        "SELECT body FROM (SELECT mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state FROM hostname_state.mappings WHERE configuration=:scope) AS mappings WHERE synthetic_ipv4=:p0 AND state='active'", 1, True)
    MAPPING_BY_ADDRESS_MAPPINGS_BODY_IPV6 = Statement('mapping',
        "SELECT body FROM (SELECT mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state FROM hostname_state.mappings WHERE configuration=:scope) AS mappings WHERE synthetic_ipv6=:p0 AND state='active'", 1, True)
    MAPPING_BY_ADDRESS_MAPPINGS_MAPPING_DIGEST_IPV4 = Statement('mapping',
        "SELECT mapping_digest FROM (SELECT mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state FROM hostname_state.mappings WHERE configuration=:scope) AS mappings WHERE synthetic_ipv4=:p0 AND state='active'", 1, True)
    MAPPING_BY_ADDRESS_MAPPINGS_MAPPING_DIGEST_IPV6 = Statement('mapping',
        "SELECT mapping_digest FROM (SELECT mapping_digest,workspace,generation,route,synthetic_ipv4,synthetic_ipv6,body,state FROM hostname_state.mappings WHERE configuration=:scope) AS mappings WHERE synthetic_ipv6=:p0 AND state='active'", 1, True)
    ALLOCATION_INSERT_ALLOCATIONS_INSERT = Statement('allocator',
        'INSERT INTO hostname_state.allocations (configuration,route,ordinal,ipv4,ipv6) VALUES (:scope,:p0,:p1,:p2,:p3)', 4, False)
    ALLOCATION_INSERT_ALLOCATIONS_IPV4_IPV6 = Statement('allocator',
        'SELECT ipv4,ipv6 FROM (SELECT route,ordinal,ipv4,ipv6 FROM hostname_state.allocations WHERE configuration=:scope) AS allocations WHERE route=:p0', 1, True)
    ALLOCATION_INSERT_ALLOCATIONS_COALESCE_MAX_ORDINAL_0_1 = Statement('allocator',
        'SELECT coalesce(max(ordinal),0)+1 FROM (SELECT route,ordinal,ipv4,ipv6 FROM hostname_state.allocations WHERE configuration=:scope) AS allocations', 0, True)
    CONNECTION_WORKSPACE_GET_WORKSPACES_TENANT_SUBJECT_WORKSPACE_GENERATION_HWM_STATE = Statement('connections',
        'SELECT tenant,subject,workspace,generation_hwm,state FROM (SELECT workspace,tenant,subject,generation_hwm,state FROM hostname_state.connection_workspaces WHERE configuration=:scope) AS workspaces WHERE workspace=:p0', 1, True)
    CONNECTION_FENCE_CONNECTIONS_BODY_STATE_TERMINAL = Statement('connections',
        "UPDATE hostname_state.connections AS connections SET body=:p0,state='terminal' WHERE configuration=:scope AND (connection_id=:p1)", 2, False)
    CONNECTION_FENCE_CONNECTIONS_CONNECTION_ID_BODY = Statement('connections',
        "SELECT connection_id,body FROM (SELECT connection_id,workspace,generation,body,state FROM hostname_state.connections WHERE configuration=:scope) AS connections WHERE workspace=:p0 AND generation<:p1 AND state='active'", 2, True)
    CONNECTION_INSERT_CONNECTIONS_INSERT = Statement('connections',
        "INSERT INTO hostname_state.connections (configuration,connection_id,workspace,generation,body,state) VALUES (:scope,:p0,:p1,:p2,:p3, 'active')", 4, False)
    CONNECTION_INSERT_WORKSPACES_INSERT = Statement('connections',
        "INSERT INTO hostname_state.connection_workspaces (configuration,workspace,tenant,subject,generation_hwm,state) VALUES (:scope,:p0,:p1,:p2,:p3, 'active')", 4, False)
    CONNECTION_INSERT_CONNECTIONS_BODY_STATE = Statement('connections',
        'SELECT body,state FROM (SELECT connection_id,workspace,generation,body,state FROM hostname_state.connections WHERE configuration=:scope) AS connections WHERE connection_id=:p0', 1, True)
    CONNECTION_INSERT_WORKSPACES_GENERATION_HWM_STATE_ACTIVE = Statement('connections',
        "UPDATE hostname_state.connection_workspaces AS workspaces SET generation_hwm=:p0,state='active' WHERE configuration=:scope AND (workspace=:p1)", 2, False)
    CONNECTION_INSERT_CONNECTIONS_COUNT = Statement('connections',
        'SELECT count(*) FROM (SELECT connection_id,workspace,generation,body,state FROM hostname_state.connections WHERE configuration=:scope) AS connections', 0, True)
    CONNECTION_FENCE_WORKSPACES_STATE_RETIRED = Statement('connections',
        "UPDATE hostname_state.connection_workspaces AS workspaces SET state='retired' WHERE configuration=:scope AND (workspace=:p0)", 1, False)
    CONNECTION_FENCE_CONNECTIONS_CONNECTION_ID_BODY_2 = Statement('connections',
        "SELECT connection_id,body FROM (SELECT connection_id,workspace,generation,body,state FROM hostname_state.connections WHERE configuration=:scope) AS connections WHERE workspace=:p0 AND generation=:p1 AND state='active'", 2, True)
    GATEWAY_GET_ATTEMPTS_BODY_STATE = Statement('gateway',
        "SELECT body,state FROM (SELECT attempt_id,connection_id,workspace,generation,body,state FROM hostname_state.gateway_attempts WHERE configuration=:scope AND state<>'reserved') AS attempts WHERE attempt_id=:p0", 1, True)
    GATEWAY_RESERVE_RESERVATIONS_INSERT = Statement('gateway',
        "INSERT INTO hostname_state.gateway_attempts (configuration,attempt_id,connection_id,workspace,generation,state) VALUES (:scope,:p0,:p1,:p2,:p3,'reserved')", 4, False)
    GATEWAY_RESERVE_ATTEMPTS_ATTEMPT_ID_CONNECTION_ID = Statement('gateway',
        "SELECT attempt_id,connection_id FROM (SELECT attempt_id,connection_id,workspace,generation,body,state FROM hostname_state.gateway_attempts WHERE configuration=:scope AND state<>'reserved') AS attempts WHERE attempt_id=:p0 OR connection_id=:p1", 2, True)
    GATEWAY_RESERVE_RESERVATIONS_ATTEMPT_ID_CONNECTION_ID_WORKSPACE_GENERATION = Statement('gateway',
        "SELECT attempt_id,connection_id,workspace,generation FROM (SELECT attempt_id,connection_id,workspace,generation FROM hostname_state.gateway_attempts WHERE configuration=:scope AND state='reserved') AS reservations WHERE attempt_id=:p0 OR connection_id=:p1", 2, True)
    GATEWAY_RESERVE_ATTEMPTS_SELECT_COUNT = Statement('gateway',
        "SELECT (SELECT count(*) FROM (SELECT attempt_id,connection_id,workspace,generation,body,state FROM hostname_state.gateway_attempts WHERE configuration=:scope AND state<>'reserved') AS attempts) + (SELECT count(*) FROM (SELECT attempt_id,connection_id,workspace,generation FROM hostname_state.gateway_attempts WHERE configuration=:scope AND state='reserved') AS reservations)", 0, True)
    GATEWAY_RELEASE_RESERVATION_RESERVATIONS_DELETE = Statement('gateway',
        "DELETE FROM hostname_state.gateway_attempts AS reservations WHERE configuration=:scope AND state='reserved' AND (attempt_id=:p0)", 1, False)
    GATEWAY_PREPARE_ATTEMPTS_INSERT = Statement('gateway',
        "UPDATE hostname_state.gateway_attempts SET body=:p4,state='prepared' WHERE configuration=:scope AND attempt_id=:p0 AND connection_id=:p1 AND workspace=:p2 AND generation=:p3 AND state='reserved'", 5, False)
    GATEWAY_PREPARE_ATTEMPTS_BODY = Statement('gateway',
        "SELECT body FROM (SELECT attempt_id,connection_id,workspace,generation,body,state FROM hostname_state.gateway_attempts WHERE configuration=:scope AND state<>'reserved') AS attempts WHERE attempt_id=:p0 OR connection_id=:p1", 2, True)
    GATEWAY_REPLACE_ATTEMPTS_BODY_STATE = Statement('gateway',
        "UPDATE hostname_state.gateway_attempts AS attempts SET body=:p0,state=:p1 WHERE configuration=:scope AND state<>'reserved' AND (attempt_id=:p2)", 3, False)
    GATEWAY_AUDIT_GET_EVENTS_ATTEMPT_ID_CONNECTION_ID_WORKSPACE_RESERVATION_DIGES = Statement('gateway-audit',
        'SELECT attempt_id,connection_id,workspace,reservation_digest,binding_digest,state,reservation,binding,terminal,terminal_digest FROM (SELECT attempt_id,connection_id,workspace,reservation,reservation_digest,binding,binding_digest,state,terminal,terminal_digest FROM hostname_state.gateway_events WHERE configuration=:scope) AS events WHERE attempt_id=:p0', 1, True)
    GATEWAY_AUDIT_RESERVE_EVENTS_INSERT = Statement('gateway-audit',
        "INSERT INTO hostname_state.gateway_events (configuration,attempt_id,connection_id,workspace,reservation,reservation_digest,binding,binding_digest,state,terminal,terminal_digest) VALUES (:scope,:p0,:p1,:p2,:p3,:p4,NULL,NULL,'reserved',NULL,NULL)", 5, False)
    GATEWAY_AUDIT_RESERVE_EVENTS_ATTEMPT_ID_CONNECTION_ID_RESERVATION_RESERVATION_DIG = Statement('gateway-audit',
        'SELECT attempt_id,connection_id,reservation,reservation_digest FROM (SELECT attempt_id,connection_id,workspace,reservation,reservation_digest,binding,binding_digest,state,terminal,terminal_digest FROM hostname_state.gateway_events WHERE configuration=:scope) AS events WHERE attempt_id=:p0 OR connection_id=:p1', 2, True)
    GATEWAY_AUDIT_RESERVE_EVENTS_COUNT = Statement('gateway-audit',
        'SELECT count(*) FROM (SELECT attempt_id,connection_id,workspace,reservation,reservation_digest,binding,binding_digest,state,terminal,terminal_digest FROM hostname_state.gateway_events WHERE configuration=:scope) AS events', 0, True)
    GATEWAY_AUDIT_BIND_EVENTS_BINDING_BINDING_DIGEST_STATE_BOUND = Statement('gateway-audit',
        "UPDATE hostname_state.gateway_events AS events SET binding=:p0,binding_digest=:p1,state='bound' WHERE configuration=:scope AND (attempt_id=:p2)", 3, False)
    GATEWAY_AUDIT_FINISH_EVENTS_STATE_TERMINAL_TERMINAL_TERMINAL_DIGEST = Statement('gateway-audit',
        "UPDATE hostname_state.gateway_events AS events SET state='terminal',terminal=:p0,terminal_digest=:p1 WHERE configuration=:scope AND (attempt_id=:p2)", 3, False)
    DIAL_GET_ATTEMPTS_REQUEST_REQUEST_DIGEST_STATE_RECEIPT_CLOSE_RECEIPT = Statement('passthrough-dialer',
        'SELECT request,request_digest,state,receipt,close_receipt FROM (SELECT idempotency_key,request,request_digest,state,receipt,close_receipt FROM hostname_state.dial_attempts WHERE configuration=:scope) AS attempts WHERE idempotency_key=:p0', 1, True)
    DIAL_RESERVE_ATTEMPTS_INSERT = Statement('passthrough-dialer',
        "INSERT INTO hostname_state.dial_attempts (configuration,idempotency_key,request,request_digest,state,receipt,close_receipt) VALUES (:scope,:p0,:p1,:p2,'started',NULL,NULL)", 3, False)
    DIAL_RESERVE_ATTEMPTS_STATE_CONNECTED_RECEIPT = Statement('passthrough-dialer',
        "UPDATE hostname_state.dial_attempts AS attempts SET state='connected',receipt=:p0 WHERE configuration=:scope AND (idempotency_key=:p1)", 2, False)
    DIAL_RESERVE_ATTEMPTS_STATE_FAILED = Statement('passthrough-dialer',
        "UPDATE hostname_state.dial_attempts AS attempts SET state='failed' WHERE configuration=:scope AND (idempotency_key=:p0)", 1, False)
    DIAL_RESERVE_ATTEMPTS_COUNT = Statement('passthrough-dialer',
        'SELECT count(*) FROM (SELECT idempotency_key,request,request_digest,state,receipt,close_receipt FROM hostname_state.dial_attempts WHERE configuration=:scope) AS attempts', 0, True)
    DIAL_FINISH_ATTEMPTS_STATE_CLOSED_CLOSE_RECEIPT = Statement('passthrough-dialer',
        "UPDATE hostname_state.dial_attempts AS attempts SET state='closed',close_receipt=:p0 WHERE configuration=:scope AND (idempotency_key=:p1)", 2, False)
    ADDRESS_AUDIT_RESERVE_ATTEMPTS_INSERT = Statement('address-audit',
        'INSERT INTO hostname_state.address_attempts (configuration,position,attempt,tenant,subject,workspace,generation,policy_digest,address,address_class,protocol,port,rule,decision,reason,started_at,outcome,bytes) VALUES (:scope,(SELECT next_position-1 FROM hostname_state.store_configuration WHERE identity=:scope),:p0,:p1,:p2,:p3,:p4,:p5,:p6,:p7,:p8,:p9,:p10,:p11,:p12,:p13,NULL,NULL)', 14, False)
    ADDRESS_AUDIT_RESERVE_ATTEMPTS_COUNT = Statement('address-audit',
        'SELECT count(*) FROM (SELECT attempt,tenant,subject,workspace,generation,policy_digest,address,address_class,protocol,port,rule,decision,reason,started_at,outcome,bytes,position FROM hostname_state.address_attempts WHERE configuration=:scope) AS attempts', 0, True)
    ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_BYTES = Statement('address-audit',
        'UPDATE hostname_state.address_attempts AS attempts SET outcome=:p0,bytes=:p1 WHERE configuration=:scope AND (attempt=:p2)', 3, False)
    ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_BYTES_2 = Statement('address-audit',
        'SELECT outcome,bytes FROM (SELECT attempt,tenant,subject,workspace,generation,policy_digest,address,address_class,protocol,port,rule,decision,reason,started_at,outcome,bytes,position FROM hostname_state.address_attempts WHERE configuration=:scope) AS attempts WHERE attempt=:p0', 1, True)
    ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_FENCED = Statement('address-audit',
        "UPDATE hostname_state.address_attempts AS attempts SET outcome='fenced' WHERE configuration=:scope AND (outcome IS NULL)", 0, False)
    ADDRESS_AUDIT_FINISH_ATTEMPTS_COUNT = Statement('address-audit',
        'SELECT count(*) FROM (SELECT attempt,tenant,subject,workspace,generation,policy_digest,address,address_class,protocol,port,rule,decision,reason,started_at,outcome,bytes,position FROM hostname_state.address_attempts WHERE configuration=:scope) AS attempts WHERE outcome IS NULL', 0, True)
    ADDRESS_AUDIT_GET_ATTEMPTS_ATTEMPT_TENANT_SUBJECT_WORKSPACE_GENERATION_POLICY_D = Statement('address-audit',
        'SELECT attempt,tenant,subject,workspace,generation,policy_digest,address,address_class,protocol,port,rule,decision,reason,started_at,outcome,bytes FROM (SELECT attempt,tenant,subject,workspace,generation,policy_digest,address,address_class,protocol,port,rule,decision,reason,started_at,outcome,bytes,position FROM hostname_state.address_attempts WHERE configuration=:scope) AS attempts ORDER BY position', 0, True)


class Rows:
    def __init__(self, rows=(), rowcount=0):
        self.rows, self.rowcount = list(rows), rowcount

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def __iter__(self):
        return iter(self.fetchall())


def checked_child_selection(value):
    """Validate only the closed wire; root/profile admission remains required."""
    if (type(value) is not dict or set(value)!={'schema','world_root','bindings','profile_sha256','enrollment'}
            or type(value['schema']) is not int or value['schema']!=1):
        raise ProviderDenied('Invalid selected hostname child configuration.')
    root=value['world_root']
    if type(root) is not str or not Path(root).is_absolute() or str(Path(root))!=root or '..' in Path(root).parts or '\x00' in root:
        raise ProviderDenied('Explicit selected hostname world root required.')
    if type(value['bindings']) is not dict or type(value['profile_sha256']) is not dict:
        raise ProviderDenied('Complete selected hostname groups required.')
    groups=_known_groups(value['bindings'],'Complete selected hostname groups required.')
    if set(value['profile_sha256'])!=set(groups):
        raise ProviderDenied('Complete selected hostname groups required.')
    for group,part in groups.items():
        service=part.service
        binding=value['bindings'][group]
        if (type(binding) is not dict or set(binding)!={'schema','service','database_identity','store','epoch','runtime_role'}
                or type(binding['schema']) is not int or binding['schema']!=2 or binding['service']!=service
                or type(binding['epoch']) is not int or not 1<=binding['epoch']<2**63
                or type(binding['runtime_role']) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}',binding['runtime_role'])):
            raise ProviderDenied('Invalid selected hostname copy binding.')
        try:
            if any(type(binding[key]) is not str or str(UUID(binding[key]))!=binding[key] for key in ('database_identity','store')):
                raise ValueError
        except (ValueError,TypeError,AttributeError):
            raise ProviderDenied('Invalid selected hostname copy identity.') from None
        digest=value['profile_sha256'][group]
        if type(digest) is not str or not re.fullmatch('[a-f0-9]{64}',digest):
            raise ProviderDenied('Exact selected hostname profile hash required.')
    for field in ('database_identity','store','runtime_role'):
        if len({binding[field] for binding in value['bindings'].values()})!=len(groups):
            raise ProviderDenied('Separate selected hostname domains required.')
    receipt=value['enrollment']
    if (type(receipt) is not dict or set(receipt)!={'schema','namespace','request_sha256','state'}
            or type(receipt['schema']) is not int or receipt['schema']!=1 or receipt['state']!='complete'
            or any(type(receipt[key]) is not str or not re.fullmatch('[a-f0-9]{64}',receipt[key])
                   for key in ('namespace','request_sha256'))):
        raise ProviderDenied('Exact completed hostname enrollment required.')
    return deepcopy(value)


def checked_launch_channel(selection, value):
    selection=checked_child_selection(selection)
    if (type(value) is not dict or set(value)!={'schema','profiles'} or type(value['schema']) is not int
            or value['schema']!=1 or type(value['profiles']) is not dict
            or set(value['profiles'])!=set(selection['bindings'])):
        raise ProviderDenied('Complete protected hostname launch channel required.')
    descriptors=[]
    for group,profile in value['profiles'].items():
        if (type(profile) is not dict or set(profile)!={'profile_fd','profile_sha256'}
                or type(profile['profile_fd']) is not int or profile['profile_fd']<3
                or profile['profile_sha256']!=selection['profile_sha256'][group]):
            raise ProviderDenied('Protected hostname launch channel conflicts.')
        descriptors.append(profile['profile_fd'])
    if len(set(descriptors))!=len(selection['bindings']):
        raise ProviderDenied('Separate protected hostname descriptors required.')
    return deepcopy(value)


Op = HostnameOperation


# Fixed operation dispatch and retained transaction composition.

def checked_statement(operation, values, operations=Op):
    """The statement of ``operation``; ``operations`` is the closed operation enum of the store that runs it."""
    if type(operation) is not operations or type(values) is not tuple:
        raise ProviderDenied(REFUSAL)
    statement = operation.value
    if len(values) != statement.arguments:
        raise ProviderDenied(REFUSAL)
    for value in values:
        if (type(value) not in (str, int, float, bool, bytes, type(None))
                or (type(value) is float and not math.isfinite(value))):
            raise ProviderDenied(REFUSAL)
    return statement


def execute(db, operation, values=()):
    if type(db) is not SelectedStore:
        raise ProviderDenied(REFUSAL)
    return db.execute(operation, values)


def begin(db):
    return db.begin()


def commit(db):
    return db.commit()


def rollback(db):
    return db.rollback()


class SelectedStore:
    """Keep each retained store's original context/BEGIN transaction shape."""
    def __init__(self, records, kind, values, error, changed=None):
        self.error = error
        # The closed operation enum of the records; a record of the state group has HostnameOperation.
        self.operations = getattr(records, 'operations', Op)
        try:
            records.require_configuration(kind, values)
        except ProviderDenied as exc:
            message = changed if changed is not None else {
                'mapping':'Hostname mapping configuration changed.',
                'allocator':'Synthetic address allocator configuration changed.',
                'connections':'Hostname connection configuration changed.',
                'gateway':'Hostname gateway configuration changed.',
                'gateway-audit':'Gateway audit configuration changed.',
                'passthrough-dialer':'Pass-through dialer configuration changed.',
                'address-audit':'Address audit configuration changed.',
            }.get(kind,REFUSAL)
            raise error(message) from exc
        self.records, self._context, self._entered = records, None, False

    def __enter__(self):
        if self._entered or self._context is not None:
            raise ProviderDenied(REFUSAL)
        self._context = self.records.transaction()
        try:
            self._context.__enter__()
        except ProviderDenied as exc:
            self._context = None
            raise self.error(REFUSAL) from exc
        self._entered = True
        return self

    def __exit__(self, *error):
        context, self._context, self._entered = self._context, None, False
        try:
            return context.__exit__(*error)
        except ProviderDenied as exc:
            if exc is error[1]:
                raise
            raise self.error(REFUSAL) from exc

    def begin(self):
        # A retained ``with db`` has already entered its write transaction.
        if self._entered:
            return
        if self._context is not None:
            raise ProviderDenied(REFUSAL)
        self._context = self.records.transaction()
        try:
            self._context.__enter__()
        except ProviderDenied as exc:
            self._context = None
            raise self.error(REFUSAL) from exc

    def commit(self):
        if self._context is None or self._entered:
            raise ProviderDenied(REFUSAL)
        context, self._context = self._context, None
        try:
            context.__exit__(None,None,None)
        except ProviderDenied as exc:
            raise self.error(REFUSAL) from exc

    def rollback(self):
        if self._context is None or self._entered:
            raise ProviderDenied(REFUSAL)
        context, self._context = self._context, None
        error = sys.exc_info()
        if error[0] is None:
            failure = ProviderDenied(REFUSAL)
            error = (type(failure),failure,None)
        context.__exit__(*error)

    def execute(self, operation, values=()):
        statement = checked_statement(operation, values, self.operations)
        try:
            if self._context is not None:
                return self.records.command(operation, values)
            with self.records.transaction(readonly=statement.readonly):
                return self.records.command(operation, values)
        except ProviderDenied as exc:
            raise self.error(REFUSAL) from exc

    def close(self):
        try:
            if self._context is not None:
                self.rollback()
        finally:
            self.records.close()


def selected_store(records, kind, values, *, error=ProviderDenied, changed=None):
    """A selected store of ``records``. ``changed`` is the refusal text of a changed configuration for a kind that
    this module does not name."""
    return SelectedStore(records, kind, values, error, changed)


# ADR 0026 amendment of 2026-11-12: the gateway, dial and connection state of a generation lives
# in the memory of its generation child, which alone reads and writes it. The durable records check the
# store configuration once, at open. A denied or uncertain gateway outcome is also written durably, with
# its reservation and binding, in one transaction before the memory change commits. A denied direct-address
# attempt is written durably in the same way.
MEMORY_KINDS = frozenset({'connections','gateway','gateway-audit','passthrough-dialer','address-audit',
                          'mapping','allocator'})
DURABLE_KINDS = frozenset({'gateway-audit','address-audit'})
DURABLE_GATEWAY_OUTCOMES = frozenset({'denied','uncertain'})
DURABLE_ADDRESS_OUTCOMES = frozenset({'denied'})
_EVENT_FIELDS = ('connection_id','workspace','reservation','reservation_digest','binding',
                 'binding_digest','state','terminal','terminal_digest')
_TERMINAL_PREDICATES = {
    'connections': lambda row: row['state'] == 'terminal',
    'gateway': lambda row: row['state'] == 'terminal',
    'gateway-audit': lambda row: row['state'] == 'terminal',
    'passthrough-dialer': lambda row: row['state'] in ('closed', 'failed'),
    'address-audit': lambda row: row['outcome'] is not None,
}


class MemoryHostnameRecords:
    """Generation-child memory for the per-connection hostname state (an application guard, not a boundary)."""
    def __init__(self, durable, kind):
        if kind not in MEMORY_KINDS:
            raise ProviderDenied(REFUSAL)
        self.durable, self.kind = durable, kind
        self._lock = threading.RLock()
        self._tables = {'rows': {}, 'workspaces': {}, 'routes': {}}
        self._active = self._readonly = False
        self._pending = []
        self._capacity = None

    def require_configuration(self, kind, values):
        if kind != self.kind:
            raise ProviderDenied(REFUSAL)
        self.durable.require_configuration(kind, values)
        if kind in _TERMINAL_PREDICATES:
            if (type(values) is not tuple or len(values) != 1
                    or type(values[0]) is not int or values[0] < 1):
                raise ProviderDenied(REFUSAL)
            self._capacity = values[0]
        if kind not in DURABLE_KINDS:
            # Nothing of this kind is written durably, so its connection is not kept.
            self.durable.close()
            self.durable = None

    def binding(self):
        if self.durable is None:
            raise ProviderDenied(REFUSAL)
        return self.durable.binding()

    @contextmanager
    def transaction(self, *, readonly=False):
        with self._lock:
            if self._active or type(readonly) is not bool:
                raise ProviderDenied(REFUSAL)
            saved = None if readonly else {name: dict(table) for name, table in self._tables.items()}
            self._active, self._readonly, self._pending = True, readonly, []
            try:
                yield
                if self._pending:
                    self._write_durable(self._pending)
            except BaseException:
                if saved is not None:
                    self._tables = saved
                raise
            finally:
                self._active = self._readonly = False
                self._pending = []

    def _write_durable(self, events):
        if self.durable is None:
            raise ProviderDenied(REFUSAL)
        with self.durable.transaction():
            if self.kind == 'address-audit':
                for insert, finish in events:
                    self.durable.command(Op.ADDRESS_AUDIT_RESERVE_ATTEMPTS_INSERT, insert)
                    self.durable.command(Op.ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_BYTES, finish)
                return
            for attempt_id, event in events:
                self.durable.command(Op.GATEWAY_AUDIT_RESERVE_EVENTS_INSERT, (
                    attempt_id, event['connection_id'], event['workspace'],
                    event['reservation'], event['reservation_digest']))
                if event['binding'] is not None:
                    self.durable.command(Op.GATEWAY_AUDIT_BIND_EVENTS_BINDING_BINDING_DIGEST_STATE_BOUND,
                                         (event['binding'], event['binding_digest'], attempt_id))
                self.durable.command(Op.GATEWAY_AUDIT_FINISH_EVENTS_STATE_TERMINAL_TERMINAL_TERMINAL_DIGEST,
                                     (event['terminal'], event['terminal_digest'], attempt_id))

    @staticmethod
    def _require_unique(rows, key, field, value):
        if key in rows or any(row[field] == value for row in rows.values()):
            raise ProviderDenied(REFUSAL)

    @staticmethod
    def _update_row(rows, key, condition=None, **values):
        row = rows.get(key)
        if row is None or (condition is not None and not condition(row)):
            return 0
        rows[key] = row | values
        return 1

    def _active_count(self, rows):
        terminal = _TERMINAL_PREDICATES[self.kind]
        return sum(not terminal(row) for row in rows.values())

    def _evict_terminal(self, rows):
        if self._capacity is None or len(rows) < self._capacity:
            return
        terminal = _TERMINAL_PREDICATES[self.kind]
        needed = len(rows) - self._capacity + 1
        evict = []
        for key, row in rows.items():
            if terminal(row):
                evict.append(key)
                if len(evict) == needed:
                    break
        for key in evict:
            del rows[key]
        if len(rows) >= self._capacity:
            raise ProviderDenied(REFUSAL)

    def _cmd_connections(self, name, a):
        rows, workspaces = self._tables['rows'], self._tables['workspaces']
        result, changed = [], 0
        if name == 'CONNECTION_WORKSPACE_GET_WORKSPACES_TENANT_SUBJECT_WORKSPACE_GENERATION_HWM_STATE':
            if (w := workspaces.get(a[0])) is not None:
                result = [(w['tenant'], w['subject'], a[0], w['generation_hwm'], w['state'])]
        elif name == 'CONNECTION_INSERT_WORKSPACES_INSERT':
            if a[0] in workspaces:
                raise ProviderDenied(REFUSAL)
            workspaces[a[0]] = dict(tenant=a[1], subject=a[2], generation_hwm=a[3], state='active')
            changed = 1
        elif name == 'CONNECTION_INSERT_WORKSPACES_GENERATION_HWM_STATE_ACTIVE':
            if a[1] in workspaces:
                workspaces[a[1]] = workspaces[a[1]] | dict(generation_hwm=a[0], state='active')
                changed = 1
        elif name == 'CONNECTION_FENCE_WORKSPACES_STATE_RETIRED':
            if a[0] in workspaces:
                workspaces[a[0]] = workspaces[a[0]] | dict(state='retired')
                changed = 1
        elif name == 'CONNECTION_INSERT_CONNECTIONS_INSERT':
            if a[0] in rows:
                raise ProviderDenied(REFUSAL)
            self._evict_terminal(rows)
            rows[a[0]] = dict(workspace=a[1], generation=a[2], body=a[3], state='active')
            changed = 1
        elif name == 'CONNECTION_INSERT_CONNECTIONS_BODY_STATE':
            if (row := rows.get(a[0])) is not None:
                result = [(row['body'], row['state'])]
        elif name == 'CONNECTION_INSERT_CONNECTIONS_COUNT':
            result = [(self._active_count(rows),)]
        elif name == 'CONNECTION_FENCE_CONNECTIONS_BODY_STATE_TERMINAL':
            changed = self._update_row(rows, a[1], body=a[0], state='terminal')
        elif name in ('CONNECTION_FENCE_CONNECTIONS_CONNECTION_ID_BODY',
                      'CONNECTION_FENCE_CONNECTIONS_CONNECTION_ID_BODY_2'):
            older = name.endswith('_BODY')
            result = [(key, row['body']) for key, row in rows.items()
                      if row['workspace'] == a[0] and row['state'] == 'active'
                      and (row['generation'] < a[1] if older else row['generation'] == a[1])]
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    def _cmd_gateway(self, name, a):
        rows = self._tables['rows']
        result, changed = [], 0

        def match(row):
            return row['state'] != 'reserved'

        if name == 'GATEWAY_GET_ATTEMPTS_BODY_STATE':
            if (row := rows.get(a[0])) is not None and match(row):
                result = [(row['body'], row['state'])]
        elif name == 'GATEWAY_RESERVE_RESERVATIONS_INSERT':
            self._require_unique(rows, a[0], 'connection_id', a[1])
            self._evict_terminal(rows)
            rows[a[0]] = dict(connection_id=a[1], workspace=a[2], generation=a[3], body=None,
                              state='reserved')
            changed = 1
        elif name == 'GATEWAY_RESERVE_ATTEMPTS_ATTEMPT_ID_CONNECTION_ID':
            result = [(key, row['connection_id']) for key, row in rows.items()
                      if match(row) and (key == a[0] or row['connection_id'] == a[1])]
        elif name == 'GATEWAY_RESERVE_RESERVATIONS_ATTEMPT_ID_CONNECTION_ID_WORKSPACE_GENERATION':
            result = [(key, row['connection_id'], row['workspace'], row['generation'])
                      for key, row in rows.items()
                      if not match(row) and (key == a[0] or row['connection_id'] == a[1])]
        elif name == 'GATEWAY_RESERVE_ATTEMPTS_SELECT_COUNT':
            result = [(self._active_count(rows),)]
        elif name == 'GATEWAY_RELEASE_RESERVATION_RESERVATIONS_DELETE':
            if (row := rows.get(a[0])) is not None and not match(row):
                del rows[a[0]]
                changed = 1
        elif name == 'GATEWAY_PREPARE_ATTEMPTS_INSERT':
            changed = self._update_row(rows, a[0], lambda row: (
                row['state'] == 'reserved' and row['connection_id'] == a[1]
                and row['workspace'] == a[2] and row['generation'] == a[3]),
                body=a[4], state='prepared')
        elif name == 'GATEWAY_PREPARE_ATTEMPTS_BODY':
            result = [(row['body'],) for key, row in rows.items()
                      if match(row) and (key == a[0] or row['connection_id'] == a[1])]
        elif name == 'GATEWAY_REPLACE_ATTEMPTS_BODY_STATE':
            if a[1] == 'reserved':
                raise ProviderDenied(REFUSAL)
            changed = self._update_row(rows, a[2], match, body=a[0], state=a[1])
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    def _cmd_gateway_audit(self, name, a):
        rows = self._tables['rows']
        result, changed = [], 0
        if name == 'GATEWAY_AUDIT_GET_EVENTS_ATTEMPT_ID_CONNECTION_ID_WORKSPACE_RESERVATION_DIGES':
            if (row := rows.get(a[0])) is not None:
                result = [(a[0], row['connection_id'], row['workspace'], row['reservation_digest'],
                           row['binding_digest'], row['state'], row['reservation'], row['binding'],
                           row['terminal'], row['terminal_digest'])]
        elif name == 'GATEWAY_AUDIT_RESERVE_EVENTS_INSERT':
            self._require_unique(rows, a[0], 'connection_id', a[1])
            self._evict_terminal(rows)
            rows[a[0]] = dict(zip(_EVENT_FIELDS, (a[1], a[2], a[3], a[4], None, None, 'reserved',
                                                  None, None), strict=True))
            changed = 1
        elif name == 'GATEWAY_AUDIT_RESERVE_EVENTS_ATTEMPT_ID_CONNECTION_ID_RESERVATION_RESERVATION_DIG':
            result = [(key, row['connection_id'], row['reservation'], row['reservation_digest'])
                      for key, row in rows.items() if key == a[0] or row['connection_id'] == a[1]]
        elif name == 'GATEWAY_AUDIT_RESERVE_EVENTS_COUNT':
            result = [(self._active_count(rows),)]
        elif name == 'GATEWAY_AUDIT_BIND_EVENTS_BINDING_BINDING_DIGEST_STATE_BOUND':
            changed = self._update_row(rows, a[2], binding=a[0], binding_digest=a[1], state='bound')
        elif name == 'GATEWAY_AUDIT_FINISH_EVENTS_STATE_TERMINAL_TERMINAL_TERMINAL_DIGEST':
            changed = self._update_row(rows, a[2], state='terminal', terminal=a[0], terminal_digest=a[1])
            if changed:
                try:
                    outcome = json.loads(a[0])['outcome']
                except (ValueError, TypeError, KeyError):
                    raise ProviderDenied(REFUSAL) from None
                if outcome in DURABLE_GATEWAY_OUTCOMES:
                    self._pending.append((a[2], dict(rows[a[2]])))
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    def _cmd_mapping_observe(self, name, a):
        rows, workspaces, routes = self._tables['rows'], self._tables['workspaces'], self._tables['routes']
        result, changed = [], 0
        if name == 'MAPPING_OBSERVE_MAPPINGS_INSERT':
            if a[0] in rows or any(value is not None and row[field] == value
                                   for row in rows.values()
                                   for field, value in (('synthetic_ipv4', a[4]), ('synthetic_ipv6', a[5]))):
                raise ProviderDenied(REFUSAL)
            rows[a[0]] = dict(workspace=a[1], generation=a[2], route=a[3], synthetic_ipv4=a[4],
                              synthetic_ipv6=a[5], body=a[6], state='active')
            changed = 1
        elif name == 'MAPPING_OBSERVE_ROUTES_INSERT':
            routes[a[0]] = a[1]
            changed = 1
        elif name == 'MAPPING_OBSERVE_WORKSPACES_INSERT':
            if a[0] in workspaces:
                raise ProviderDenied(REFUSAL)
            workspaces[a[0]] = dict(tenant=a[1], subject=a[2], generation_hwm=a[3])
            changed = 1
        elif name == 'MAPPING_OBSERVE_WORKSPACES_TENANT_SUBJECT_GENERATION_HWM':
            if (w := workspaces.get(a[0])) is not None:
                result = [(w['tenant'], w['subject'], w['generation_hwm'])]
        elif name == 'MAPPING_OBSERVE_WORKSPACES_GENERATION_HWM':
            if a[1] in workspaces:
                workspaces[a[1]] = workspaces[a[1]] | dict(generation_hwm=a[0])
                changed = 1
        elif name == 'MAPPING_OBSERVE_MAPPINGS_STATE_RETIRED':
            for key, row in tuple(rows.items()):
                if row['workspace'] == a[0] and row['generation'] < a[1] and row['state'] == 'active':
                    rows[key] = row | dict(state='retired')
                    changed += 1
        elif name == 'MAPPING_OBSERVE_MAPPINGS_STATE_RETIRED_SYNTHETIC_IPV4_NULL_SYNTHETIC_IPV6_NUL':
            changed = self._update_row(rows, a[0], state='retired', synthetic_ipv4=None, synthetic_ipv6=None)
        elif name == 'MAPPING_OBSERVE_MAPPINGS_1':
            if any(row['route'] != a[2] and ((a[0] is not None and row['synthetic_ipv4'] == a[0])
                                             or (a[1] is not None and row['synthetic_ipv6'] == a[1]))
                   for row in rows.values()):
                result = [(1,)]
        elif name == 'MAPPING_OBSERVE_MAPPINGS_COUNT':
            result = [(len(rows),)]
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    def _cmd_mapping(self, name, a):
        # ADR 0026 amendment of 2026-11-12, item 4: the synthetic mappings of a generation stay
        # in its child; a child does not restart within its generation.
        if name.startswith('MAPPING_OBSERVE_'):
            return self._cmd_mapping_observe(name, a)
        rows, routes = self._tables['rows'], self._tables['routes']
        result, changed = [], 0

        def addressed(field, value):
            return [(key, row) for key, row in rows.items()
                    if value is not None and row[field] == value and row['state'] == 'active']

        if name == 'MAPPING_POISON_MAPPINGS_STATE_REBOUND':
            changed = self._update_row(rows, a[0], state='rebound')
        elif name == 'MAPPING_POISON_ROUTES_MAPPING_DIGEST':
            result = [(routes[a[0]],)] if a[0] in routes else []
        elif name == 'MAPPING_POISON_MAPPINGS_BODY_STATE':
            if (row := rows.get(a[0])) is not None:
                result = [(row['body'], row['state'])]
        elif name in ('MAPPING_BY_ADDRESS_MAPPINGS_BODY', 'MAPPING_BY_ADDRESS_MAPPINGS_BODY_IPV6'):
            field = 'synthetic_ipv6' if name.endswith('IPV6') else 'synthetic_ipv4'
            result = [(row['body'],) for _, row in addressed(field, a[0])]
        elif name in ('MAPPING_BY_ADDRESS_MAPPINGS_MAPPING_DIGEST_IPV4', 'MAPPING_BY_ADDRESS_MAPPINGS_MAPPING_DIGEST_IPV6'):
            field = 'synthetic_ipv6' if name.endswith('IPV6') else 'synthetic_ipv4'
            result = [(key,) for key, _ in addressed(field, a[0])]
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    def _cmd_allocator(self, name, a):
        rows = self._tables['rows']
        result, changed = [], 0
        if name == 'ALLOCATION_INSERT_ALLOCATIONS_INSERT':
            if a[0] in rows or any(row[field] == value for row in rows.values()
                                   for field, value in (('ordinal', a[1]), ('ipv4', a[2]), ('ipv6', a[3]))):
                raise ProviderDenied(REFUSAL)
            rows[a[0]] = dict(ordinal=a[1], ipv4=a[2], ipv6=a[3])
            changed = 1
        elif name == 'ALLOCATION_INSERT_ALLOCATIONS_IPV4_IPV6':
            if (row := rows.get(a[0])) is not None:
                result = [(row['ipv4'], row['ipv6'])]
        elif name == 'ALLOCATION_INSERT_ALLOCATIONS_COALESCE_MAX_ORDINAL_0_1':
            result = [(max((row['ordinal'] for row in rows.values()), default=0) + 1,)]
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    def _cmd_address_audit(self, name, a):
        # The rows keep the insert arguments in their order; an attempt is open while outcome is None.
        rows = self._tables['rows']
        result, changed = [], 0
        if name == 'ADDRESS_AUDIT_RESERVE_ATTEMPTS_INSERT':
            if a[0] in rows:
                raise ProviderDenied(REFUSAL)
            self._evict_terminal(rows)
            rows[a[0]] = dict(insert=a, outcome=None, bytes=None)
            changed = 1
        elif name == 'ADDRESS_AUDIT_RESERVE_ATTEMPTS_COUNT':
            result = [(self._active_count(rows),)]
        elif name == 'ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_BYTES_2':
            if (row := rows.get(a[0])) is not None:
                result = [(row['outcome'], row['bytes'])]
        elif name == 'ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_BYTES':
            changed = self._update_row(rows, a[2], outcome=a[0], bytes=a[1])
            if changed and a[0] in DURABLE_ADDRESS_OUTCOMES:
                self._pending.append((rows[a[2]]['insert'], a))
        elif name == 'ADDRESS_AUDIT_FINISH_ATTEMPTS_COUNT':
            result = [(sum(row['outcome'] is None for row in rows.values()),)]
        elif name == 'ADDRESS_AUDIT_FINISH_ATTEMPTS_OUTCOME_FENCED':
            for key, row in tuple(rows.items()):
                if row['outcome'] is None:
                    rows[key] = row | dict(outcome='fenced')
                    changed += 1
        elif name == 'ADDRESS_AUDIT_GET_ATTEMPTS_ATTEMPT_TENANT_SUBJECT_WORKSPACE_GENERATION_POLICY_D':
            result = [row['insert'] + (row['outcome'], row['bytes']) for row in rows.values()]
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    def _cmd_dial(self, name, a):
        rows = self._tables['rows']
        result, changed = [], 0
        if name == 'DIAL_GET_ATTEMPTS_REQUEST_REQUEST_DIGEST_STATE_RECEIPT_CLOSE_RECEIPT':
            if (row := rows.get(a[0])) is not None:
                result = [(row['request'], row['request_digest'], row['state'], row['receipt'],
                           row['close_receipt'])]
        elif name == 'DIAL_RESERVE_ATTEMPTS_INSERT':
            if a[0] in rows:
                raise ProviderDenied(REFUSAL)
            self._evict_terminal(rows)
            rows[a[0]] = dict(request=a[1], request_digest=a[2], state='started', receipt=None,
                              close_receipt=None)
            changed = 1
        elif name == 'DIAL_RESERVE_ATTEMPTS_STATE_CONNECTED_RECEIPT':
            changed = self._update_row(rows, a[1], state='connected', receipt=a[0])
        elif name == 'DIAL_RESERVE_ATTEMPTS_STATE_FAILED':
            changed = self._update_row(rows, a[0], state='failed')
        elif name == 'DIAL_RESERVE_ATTEMPTS_COUNT':
            result = [(self._active_count(rows),)]
        elif name == 'DIAL_FINISH_ATTEMPTS_STATE_CLOSED_CLOSE_RECEIPT':
            changed = self._update_row(rows, a[1], state='closed', close_receipt=a[0])
        else:
            raise ProviderDenied(REFUSAL)
        return Rows(result, changed)

    _KIND_HANDLERS = {
        'connections': _cmd_connections,
        'gateway': _cmd_gateway,
        'gateway-audit': _cmd_gateway_audit,
        'mapping': _cmd_mapping,
        'allocator': _cmd_allocator,
        'address-audit': _cmd_address_audit,
        'passthrough-dialer': _cmd_dial,
    }
    if frozenset(_KIND_HANDLERS) != MEMORY_KINDS:
        raise RuntimeError('MemoryHostnameRecords._KIND_HANDLERS must cover every MEMORY_KINDS entry.')

    def command(self, operation, arguments=()):
        if not self._active or type(operation) is not Op or type(arguments) is not tuple:
            raise ProviderDenied(REFUSAL)
        statement = checked_statement(operation, arguments)
        if statement.kind != self.kind or (self._readonly and not statement.readonly):
            raise ProviderDenied(REFUSAL)
        handler = self._KIND_HANDLERS.get(self.kind)
        if handler is None:
            raise ProviderDenied(REFUSAL)
        return handler(self, operation.name, arguments)

    def close(self):
        durable, self.durable = self.durable, None
        if durable is not None:
            durable.close()


def memory_records(durable, kind):
    """Wrap a generation's durable records of one per-connection kind in generation-child memory."""
    return MemoryHostnameRecords(durable, kind)


class ScopedQueries:
    """Closed selected world or generation operations, shared by two test backends."""
    # The closed operation enum of these records, and the part of a group that an extension gives (None for the
    # state group): its backend, its closed operation enum and its configuration checks.
    operations = HostnameOperation
    _part = None

    def binding(self):
        return dict(schema=2, service=self.service, database_identity=str(self.identity),
                    store=str(self.store), epoch=self.epoch, runtime_role=self.role)

    def require_configuration(self, kind, values):
        if kind != self.kind or type(values) is not tuple:
            raise ProviderDenied(REFUSAL)
        if self._part is not None:
            return self._part.require_configuration(self, values)
        with self.transaction(readonly=True):
            if kind in ('policy','bindings','supervisor'):
                if values:
                    raise ProviderDenied(REFUSAL)
            else:
                row = self._execute('SELECT capacity,ipv4_network,ipv6_network,allocator_context_digest FROM hostname_state.store_configuration WHERE identity='+self._marker,
                                    (self.scope,)).fetchone()
                if row is None:
                    raise ProviderDenied(REFUSAL)
                expected = ((row[3],row[0],row[1],row[2]) if kind=='allocator' else
                            row[:3] if kind=='mapping' else row[:1])
                if expected != values:
                    raise ProviderDenied(REFUSAL)

    def command(self, operation, arguments=()):
        statement = checked_statement(operation, arguments, self.operations)
        if not self._active or statement.kind != self.kind or (self._readonly and not statement.readonly):
            raise ProviderDenied(REFUSAL)
        params = {'scope':self._scope_value, **{'p'+str(i):v for i,v in enumerate(arguments)}}
        query = statement.current
        if self._marker == '%s':
            query = re.sub(r':(scope|p[0-9]+)',r'%(\1)s',query)
            query = query.replace('max(revision,excluded.revision)','greatest(node_network_denials.revision,excluded.revision)').replace('max(generation,excluded.generation)','greatest(pruned_generations.generation,excluded.generation)')
        else:
            query = query.replace('hostname_state.','')
        if self.kind == 'address-audit' and statement.current.startswith('INSERT'):
            self._execute('UPDATE hostname_state.store_configuration SET next_position=next_position+1 WHERE identity='+self._marker, (self.scope,))
        cursor = self._execute(query,params)
        return Rows(cursor.fetchall() if cursor.description else (), cursor.rowcount)


# Checked current PostgreSQL groups; no ORM, serving DDL or fallback.

# docs/editions.md (amendment): the generated catalog and the record backend of each other group come with its
# part from the extension (_records_part); the open edition has none.
_MANIFESTS = {'state': import_module('.hostname_state_schema_generated', __package__)}
TRIGGERS = {group: manifest.TRIGGERS for group, manifest in _MANIFESTS.items()}


def schema_policy(schema):
    """The generated service policy of one hostname schema."""
    import_module('workspaces.'+schema+'_schema_generated')
    return generated_service_policy(schema, refusal=REFUSAL)


def _policy(group):
    return schema_policy(_group(group).schema)


class StateBackend(CheckedServiceRecords):
    schema_version=2
    schema_policy=schema_policy(StateGroup.schema)
    configuration='hostname_state.configuration'
    refusal=REFUSAL


_HOSTNAME_STATE_TABLES = tuple(sorted(_MANIFESTS['state'].COLUMNS, key=len, reverse=True))
_HOSTNAME_STATE_STORE_TABLES = (
    'binding_windows',
    'binding_workspaces',
    'generations',
    'node_network_denials',
    'pruned_generations',
    'superseded_policies',
    'superseded_windows',
    'supervisor',
)
_HOSTNAME_STATE_CONFIG_TABLES = (
    'address_attempts',
    'allocations',
    'connection_workspaces',
    'connections',
    'dial_attempts',
    'gateway_attempts',
    'gateway_events',
    'mapping_workspaces',
    'mappings',
    'routes',
)
_HOSTNAME_STATE_TABLE_PATTERN = re.compile(
    r"('(?:''|[^'])*')|\bhostname_state\.(" + '|'.join(_HOSTNAME_STATE_TABLES) + r')\b'
)


def _hostname_state_rls_policies():
    policies = list(
        unified_rls_policies(
            'hostname_state_configuration',
            tuple(f'hostname_state_{table}' for table in _HOSTNAME_STATE_STORE_TABLES),
        )
    )
    store_cfg_expr = (
        '(EXISTS ( SELECT 1 FROM (hostname_state_supervisor sup JOIN hostname_state_configuration cfg '
        'ON ((cfg.store = sup.store))) WHERE ((cfg.runtime_role = CURRENT_USER) AND '
        '(sup.namespace = hostname_state_store_configuration.namespace))))'
    )
    policies.append((
        'hostname_state_store_configuration',
        'hostname_state_store_configuration_role_isolation',
        'PERMISSIVE',
        '{public}',
        'ALL',
        store_cfg_expr,
        store_cfg_expr,
    ))
    for table in _HOSTNAME_STATE_CONFIG_TABLES:
        tname = f'hostname_state_{table}'
        expr = (
            f'(EXISTS ( SELECT 1 FROM ((hostname_state_store_configuration sc JOIN hostname_state_supervisor sup '
            f'ON ((sup.namespace = sc.namespace))) JOIN hostname_state_configuration cfg ON ((cfg.store = sup.store))) '
            f'WHERE ((cfg.runtime_role = CURRENT_USER) AND (sc.identity = {tname}.configuration))))'
        )
        policies.append((
            tname,
            f'{tname}_role_isolation',
            'PERMISSIVE',
            '{public}',
            'ALL',
            expr,
            expr,
        ))
    return tuple(sorted(policies))


_UNIFIED_HOSTNAME_STATE_SPEC = UnifiedServiceSchemaSpec(
    target_schema='node',
    legacy_schema='hostname_state',
    columns={
        f'hostname_state_{table}': _MANIFESTS['state'].COLUMNS[table]
        for table in sorted(_MANIFESTS['state'].COLUMNS)
    },
    table_privileges={
        f'hostname_state_{table}': StateBackend.schema_policy.table_privileges[table]
        for table in sorted(_MANIFESTS['state'].COLUMNS)
    },
    updates={
        f'hostname_state_{table}': StateBackend.schema_policy.updates[table]
        for table in sorted(_MANIFESTS['state'].COLUMNS)
    },
    policies=_hostname_state_rls_policies(),
    checked_functions=(
        'hostname_state_preserve_binding_workspaces_floor',
        'hostname_state_preserve_configuration',
        'hostname_state_preserve_connection_workspaces_floor',
        'hostname_state_preserve_enrollment',
        'hostname_state_preserve_mapping_workspaces_floor',
        'hostname_state_preserve_node_network_denials_floor',
        'hostname_state_preserve_pruned_generations_floor',
        'hostname_state_preserve_store_configuration',
        'hostname_state_require_store_kind',
    ),
    executable_functions=(),
    triggers=tuple(
        sorted(
            (f'hostname_state_{table}', enabled, f'hostname_state_{proc}', secdef)
            for table, enabled, proc, secdef in _MANIFESTS['state'].TRIGGERS
        )
    ),
    catalog_fingerprint='4fc1ec59091d64b91a025a3850b622eb76e05e2e22cd9bd75a16fa467fff06b4',
    refusal=REFUSAL,
)


@cache
def _rewrite_hostname_state_sql(statement):
    """Rewrite legacy ``hostname_state.<table>`` SQL to store-scoped ``node.hostname_state_*``."""
    rewritten = _HOSTNAME_STATE_TABLE_PATTERN.sub(
        lambda match: match.group(1) if match.group(1) is not None else 'node.hostname_state_' + match.group(2),
        statement,
    )
    return (
        rewritten
        .replace(
            'greatest(node_network_denials.revision,excluded.revision)',
            'greatest(hostname_state_node_network_denials.revision,excluded.revision)',
        )
        .replace(
            'greatest(pruned_generations.generation,excluded.generation)',
            'greatest(hostname_state_pruned_generations.generation,excluded.generation)',
        )
    )


def _hostname_state_is_unified(connect):
    return detect_unified_service_schema(
        connect,
        target_schema='node',
        target_table='hostname_state_configuration',
        legacy_schema='hostname_state',
        legacy_table='configuration',
        refusal=REFUSAL,
    )


class UnifiedHostnameStateBackend(StateBackend):
    """Unified ``node.hostname_state_*`` adapter scoped by store RLS."""

    schema_fingerprint = _UNIFIED_HOSTNAME_STATE_SPEC.catalog_fingerprint

    def _connection_schema(self):
        return 'node'

    def _verify_schema(self, connection):
        verify_unified_service_schema_once(
            connection,
            self.role,
            _UNIFIED_HOSTNAME_STATE_SPEC,
            (self.identity, self.store, self.epoch),
        )

    def _check_binding(self, connection):
        actual = connection.execute(
            'SELECT database_identity,store,epoch,schema_version,runtime_role '
            'FROM node.hostname_state_configuration WHERE store=%s',
            (self.store,),
        ).fetchall()
        if actual != [(self.identity, self.store, self.epoch, self.schema_version, self.role)]:
            raise ProviderDenied(self.refusal)

    def _prepare_query(self, query):
        return _rewrite_hostname_state_sql(query)


def _records_part(group):
    """The part of a group that an extension gives: its names, its record backend, its closed operation enum, its
    record options and its configuration checks. The state group has none (None); the open edition refuses each
    other group (``NotOffered``), and an edition refuses a group that its extension does not give."""
    if group == 'state':
        return None
    extension = groups_extension()
    if extension is None:
        from .extensions import NotOffered
        raise NotOffered()
    part = extension.RECORD_PARTS.get(group) if type(group) is str else None
    if part is None:
        raise ProviderDenied(REFUSAL)
    return part


# The open hostname transaction of each factory in this thread.
_OPEN=threading.local()


def _open_transactions():
    opened=getattr(_OPEN,'value',None)
    if opened is None:
        opened=_OPEN.value={}
    return opened


class PostgreSQLHostnameRecords(ScopedQueries):
    _marker='%s'

    def __init__(self, connect, *, group, kind, scope=None, **binding):
        part=_records_part(group)
        names=StateGroup if part is None else part
        if kind not in names.kinds:
            raise ProviderDenied(REFUSAL)
        if part is not None:
            # The record options of the group: its part checks them, keeps them and gives the binding that is left.
            binding=part.bind(self,group,binding)
        elif set(binding)-{'database_identity','store','runtime_role','epoch'}:
            # A state record has no option of another group.
            raise ProviderDenied(REFUSAL)
        self.group,self.kind,self.schema=group,kind,names.schema
        self.service=self.schema.replace('_','-')
        if part is not None:
            self._part,self.operations=part,part.operations
            backend_type=part.backend
        else:
            try:
                db_id,st,role,ep=binding['database_identity'],binding['store'],binding['runtime_role'],binding.get('epoch',1)
                if (str(UUID(db_id))!=db_id or str(UUID(st))!=st or not callable(connect)
                        or type(ep) is not int or not 1<=ep<2**63
                        or type(role) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}',role)):
                    raise ValueError
            except (ValueError,TypeError,AttributeError,KeyError):
                raise ProviderDenied(REFUSAL) from None
            unified=connect.is_unified() if isinstance(connect,HostnameConnectionFactory) else _hostname_state_is_unified(connect)
            backend_type=UnifiedHostnameStateBackend if unified else StateBackend
        self.backend=backend_type(connect,**binding)
        self.identity,self.store,self.epoch,self.role=(self.backend.identity,self.backend.store,self.backend.epoch,self.backend.role)
        self.scope=scope or str(self.store)
        if type(self.scope) is not str or not self.scope:
            self.backend.close()
            raise ProviderDenied(REFUSAL)
        self._scope_value=self.store if part is not None or kind in ('supervisor','policy','bindings') else self.scope
        self._active=self._readonly=False
        self._lock=self.backend._lock
        try:
            with self.transaction(readonly=True):
                pass
        except BaseException:
            self.backend.close()
            raise

    def _execute(self, text, values=()):
        return self.backend._execute(text,values)

    @contextmanager
    def transaction(self, *, readonly=False):
        with self._lock:
            if self._active or type(readonly) is not bool:
                raise ProviderDenied(REFUSAL)
            if fence:=getattr(self,'_process_fence',None):
                fence.check()
            opened=_open_transactions()
            outer=opened.get(self.backend.connect)
            if outer is not None:
                # ADR 0198: a read of another store of this factory, such as
                # the policy binding of a mapping write, runs in the open
                # transaction of this thread. It never opens a second
                # transaction, and a nested write is refused.
                if not readonly:
                    raise ProviderDenied(REFUSAL)
                with self.backend.joined(outer.backend):
                    with self._checked(readonly=True):
                        yield
                return
            with self.backend.transaction(readonly=readonly):
                opened[self.backend.connect]=self
                try:
                    with self._checked(readonly):
                        yield
                finally:
                    del opened[self.backend.connect]

    @contextmanager
    def _checked(self, readonly):
        if self._part is not None:
            self._part.check(self)
        if self._part is None and self.kind not in ('supervisor','policy','bindings'):
            configured=self._execute('SELECT kind FROM hostname_state.store_configuration WHERE identity=%s'+('' if readonly else ' FOR UPDATE'),(self.scope,)).fetchall()
            if configured != [(self.kind,)]:
                raise ProviderDenied(REFUSAL)
        elif not readonly:
            if self.kind=='supervisor' and self.scope!=str(self.store):
                if self._execute('SELECT namespace FROM hostname_state.supervisor WHERE namespace=%s FOR UPDATE',(self.scope,)).fetchall()!=[(self.scope,)]:
                    raise ProviderDenied(REFUSAL)
            else:
                self._execute('SELECT singleton FROM '+self.schema+'.configuration WHERE store=%s FOR UPDATE',(self.store,)).fetchall()
        self._active,self._readonly=True,readonly
        try:
            yield
        finally:
            self._active=self._readonly=False

    def close(self):
        self.backend.close()


# One protected credential group for each hostname group; no path-based backend inference.

PROFILE_REFUSAL = 'Selected hostname database profile unavailable or conflicting.'
PROFILE_FIELDS = frozenset({'schema','service','database','user','password','host','port','sslrootcert',
                    'database_identity','store','epoch','budget_directory','schema_version',
                    'process_lock','lock_device','lock_inode'})


@dataclass(frozen=True)
class HostnameStateProfile(ServiceDatabaseProfile):
    process_lock: str
    lock_device: int
    lock_inode: int
    schema_version: int = 2


def check_process_lock(profile, expected_uid):
    value = (lambda key:profile[key]) if type(profile) is dict else (lambda key:getattr(profile,key))
    path=Path(value('process_lock'))
    if (not path.is_absolute() or path.resolve(strict=True)!=path
            or type(value('lock_device')) is not int or value('lock_device')<0
            or type(value('lock_inode')) is not int or value('lock_inode')<1):
        raise ValueError
    parent,info=path.parent.lstat(),path.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=expected_uid or stat.S_IMODE(parent.st_mode)!=0o700
            or not stat.S_ISREG(info.st_mode) or info.st_uid!=expected_uid or stat.S_IMODE(info.st_mode)!=0o600
            or info.st_nlink!=1 or not same_file(info,value('lock_inode'))):
        raise ValueError
    return path,info


def _checked_profile(value,uid):
    """The checks that the profile of each group passes: its process lock and its schema version. The policy of
    another group adds its own checks after these."""
    check_process_lock(value,uid)
    return type(value['schema_version']) is int and value['schema_version']==2


StateGroup.policy=ServiceProfilePolicy(StateGroup.service,PROFILE_FIELDS,HostnameStateProfile,PROFILE_REFUSAL,_checked_profile)


def read_hostname_profile(descriptor, *, group, expected_uid):
    return read_service_profile(descriptor,_group(group,PROFILE_REFUSAL).policy,expected_uid=expected_uid)


# Each computer's egress service process takes one of the two host-wide hostname slots for its
# first connection: TLS, SCRAM and the schema check held a slot for up to 1.2 s on a test install (8 CPUs).
# With the default 1 s wait, a third computer that started at the same time was refused, and its
# start or cleanup ended unconfirmed. A hostname caller waits this long for a slot instead.
HOSTNAME_SLOT_WAIT_SECONDS=10.0


def hostname_slot_budget(budget):
    """The budget of a hostname factory, with its longer slot wait. A resource guard, not a boundary."""
    budget.acquire_seconds=HOSTNAME_SLOT_WAIT_SECONDS
    return budget


class HostnameConnectionFactory(BoundedServiceConnectionFactory):
    # ADR 0198: one slot holds one connection. A store read inside an open
    # transaction joins it, so no write path opens a second transaction here.
    refuse_nested=True

    def __init__(self,descriptor,*,group,expected_uid):
        self.group=group
        profile=read_hostname_profile(descriptor,group=group,expected_uid=expected_uid)
        super().__init__(profile,expected_uid=expected_uid,application_name='agent-platform-'+_group(group,PROFILE_REFUSAL).service,refusal=PROFILE_REFUSAL)
        hostname_slot_budget(self.budget)
        self._unified_lock=threading.Lock()
        self._unified=None

    def is_unified(self):
        if self.group!='state':
            return False
        with self._unified_lock:
            if self._unified is None:
                self._unified=_hostname_state_is_unified(self)
            return self._unified

    def open_records(self, kind, *, scope=None):
        p=self.profile
        # The record options that the profile of another group names; the state group has none.
        part=_records_part(self.group)
        metadata={} if part is None else part.record_options(p)
        return PostgreSQLHostnameRecords(self,group=self.group,kind=kind,scope=scope,
            database_identity=p.database_identity,store=p.store,epoch=p.epoch,runtime_role=p.user,**metadata)


def configured_hostname_factory(configuration, *, group, expected_uid):
    if configuration is None:
        raise ProviderDenied('Explicit selected hostname group required.')
    return HostnameConnectionFactory(protect_service_profile(configuration),group=group,expected_uid=expected_uid)


def read_hostname_state_profile(descriptor, *, expected_uid):
    return read_hostname_profile(descriptor,group='state',expected_uid=expected_uid)


# Component lifetime leases; local OS exclusion only.

class HostnameLease:
    """A pinned shared serving lease, never activation. A subclass can hold the process lock in another mode
    (``LOCK``)."""
    LOCK=fcntl.LOCK_SH
    def __init__(self, profile, expected_uid):
        self.profile,self.uid,self.descriptor=profile,expected_uid,None
        try:
            if os.geteuid() not in (0,expected_uid):
                raise ValueError
            path,info=check_process_lock(profile,expected_uid)
            self.descriptor=os.open(path,os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC)
            if (os.fstat(self.descriptor).st_dev,os.fstat(self.descriptor).st_ino)!=(info.st_dev,info.st_ino):
                raise ValueError
            fcntl.flock(self.descriptor,self.LOCK|fcntl.LOCK_NB)
            self.check()
        except (OSError,ValueError,TypeError,ProviderDenied):
            self.close()
            raise ProviderDenied('Selected hostname lifetime exclusion unavailable.') from None

    def check(self):
        if self.descriptor is None:
            raise ProviderDenied('Selected hostname lifetime lease is closed.')
        try:
            _,info=check_process_lock(self.profile,self.uid)
            held=os.fstat(self.descriptor)
            if (held.st_dev,held.st_ino,held.st_uid,held.st_nlink)!=(info.st_dev,info.st_ino,self.uid,1):
                raise ValueError
        except (OSError,ValueError,TypeError):
            raise ProviderDenied('Original selected hostname lease required.') from None

    def close(self):
        if self.descriptor is not None:
            descriptor,self.descriptor=self.descriptor,None
            try:
                fcntl.flock(descriptor,fcntl.LOCK_UN)
            finally:
                os.close(descriptor)


# Closed trusted-parent enrollment requests; no authority from IDs.

KINDS = frozenset({'mapping','allocator','connections','gateway','gateway-audit','passthrough-dialer','address-audit'})
ENROLLMENT_FIELDS = frozenset({'kind','capacity','ipv4_network','ipv6_network','allocator_context_digest'})
ENROLLMENT_REFUSAL = 'Exact trusted-parent hostname enrollment required.'


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def checked_request(value, world):
    try:
        if (type(value) is not dict or set(value)!={'schema','run_owner','attempt','context','configurations'}
                or type(value['schema']) is not int or value['schema']!=1
                or type(value['run_owner']) is not dict or set(value['run_owner'])!={'kind','service','world','context_digest'}
                or type(value['attempt']) is not str or str(UUID(value['attempt']))!=value['attempt']):
            raise ValueError
        context=checked_context(value['context'],ENROLLMENT_REFUSAL)
        if value['run_owner']!=dict(kind='host-service',service='hostname-egress-parent',world=world,
                                   context_digest=context['context_digest']):
            raise ValueError
        configurations=value['configurations']
        if (type(configurations) is not list or len(configurations)!=7
                or any(type(c) is not dict or set(c)!=ENROLLMENT_FIELDS for c in configurations)
                or {c['kind'] for c in configurations}!=KINDS):
            raise ValueError
        by_kind={c['kind']:c for c in configurations}
        for kind,configuration in by_kind.items():
            maximum=65536 if kind in ('allocator','address-audit') else 2**63-1 if kind=='mapping' else 1000000
            if type(configuration['capacity']) is not int or not 1<=configuration['capacity']<=maximum:
                raise ValueError
            for name,version in (('ipv4_network',4),('ipv6_network',6)):
                text=configuration[name]
                if kind in ('mapping','allocator'):
                    network=ipaddress.ip_network(text,strict=True)
                    if (type(text) is not str or str(network)!=text or network.version!=version
                            or network.is_global or network.num_addresses<4
                            or (kind=='allocator' and network.num_addresses-(2 if version==4 else 1)<configuration['capacity'])):
                        raise ValueError
                elif text is not None:
                    raise ValueError
            if configuration['allocator_context_digest']!=(context['context_digest'] if kind=='allocator' else None):
                raise ValueError
        if any(by_kind['mapping'][name]!=by_kind['allocator'][name] for name in ('ipv4_network','ipv6_network')):
            raise ValueError
        # Canonical ordering is part of the request digest and exact replay.
        if [c['kind'] for c in configurations]!=sorted(KINDS):
            raise ValueError
        canonical(value)
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        raise ProviderDenied(ENROLLMENT_REFUSAL) from None
    return deepcopy(value)


def enrollment_receipt(value):
    return dict(schema=1,namespace=value['context']['context_digest'],request_sha256=digest(value),state='complete')


def enrollment_configurations(context, capacity):
    """The existing supported world transport composition, with fixed defaults."""
    if type(capacity) is not int or not 1<=capacity<=65536:
        raise ProviderDenied(ENROLLMENT_REFUSAL)
    result=[]
    for kind in sorted(KINDS):
        result.append(dict(kind=kind,capacity=4096 if kind=='address-audit' else capacity,
            ipv4_network='198.18.0.0/15' if kind in ('mapping','allocator') else None,
            ipv6_network='fd76:6167:656e:7400::/56' if kind in ('mapping','allocator') else None,
            allocator_context_digest=context['context_digest'] if kind=='allocator' else None))
    return result


# Root-selected parent and selected capabilities.

PARENT_REFUSAL='Selected hostname parent capability unavailable or conflicting.'
# Per-generation egress detail; the *_workspaces floors are not detail.
DETAIL_TABLES=('address_attempts','allocations','connections','dial_attempts',
               'gateway_attempts','gateway_events','mappings','routes')


# A supervisor row whose generation still has a row in a detail table, by the indexed column. The names are made
# outside the detail reads: PostgreSQL gives a comparison that joins text to a table only after its row security, so
# it would check each detail row again for each earlier generation.
_HOLDS_DETAIL=('EXISTS (SELECT 1 FROM unnest(ARRAY['
    +','.join("hostname_state.supervisor.namespace||':"+kind+"'" for kind in sorted(KINDS))+']) held(configuration) WHERE '
    +' OR '.join('EXISTS (SELECT 1 FROM hostname_state.'+table+' detail WHERE detail.configuration=held.configuration)'
                 for table in DETAIL_TABLES)+')')


def completion_mark(request_sha256):
    """ADR 0228 rule 7: the local evidence that an enrollment committed. It is no audit
    acknowledgement, and it is written in the same transaction as the enrollment rows."""
    if type(request_sha256) is not str or not re.fullmatch('[a-f0-9]{64}',request_sha256):
        raise ProviderDenied(PARENT_REFUSAL)
    return dict(schema=1,state='complete',request_sha256=request_sha256)


def _ack(encoded, request_sha256=None):
    """A retained enrollment acknowledgement: a completion mark, which must name the exact request when the caller
    knows it. Another form is one that the extension of the other groups accepts (its ``retained_ack``); without
    the extension, as in the open edition, it refuses."""
    try:
        value=json.loads(encoded)
        if type(value) is dict and 'schema' in value:
            if (value!=completion_mark(value.get('request_sha256'))
                    or request_sha256 is not None and value['request_sha256']!=request_sha256):
                raise ValueError
        else:
            extension=groups_extension()
            if extension is None:
                raise ValueError
            extension.retained_ack(value)
        if canonical(value).decode('ascii')!=encoded:
            raise ValueError
        return value
    except (ValueError,TypeError,UnicodeError,ProviderDenied):
        raise ProviderDenied('Exact retained hostname enrollment acknowledgement required.') from None


class _ParentFence:
    def __init__(self,parent,group):self.parent,self.group=parent,group
    def check(self):self.parent.check()


class HostnameParent:
    """A root-selected fixed component; IDs alone never create this authority.

    This class is the parent of the state group alone. The parent of a whole group set of an extension is
    the subclass that the extension gives (:func:`parent_type`); it names its groups and their services."""
    groups=OPEN_GROUPS
    services={'state':StateGroup.service}

    def __init__(self, factories, leases, profiles, *, world_root, enrollment_enabled=False):
        groups=self.groups
        try:
            known=set(factories)==set(groups)
        except TypeError:
            known=False
        if not known or set(leases)!=set(groups) or set(profiles)!=set(groups) or os.geteuid()!=0:
            raise ProviderDenied(PARENT_REFUSAL)
        if type(enrollment_enabled) is not bool:
            raise ProviderDenied(PARENT_REFUSAL)
        self.enrollment_enabled=enrollment_enabled
        self.factories,self.leases,self.profiles=factories,leases,deepcopy(profiles)
        self.world_root=str(world_root)
        self.pid,self._closed=os.getpid(),False
        self._open_records=weakref.WeakSet()
        self.bindings={group:self._binding(group) for group in groups}
        for field in ('database_identity','store','runtime_role'):
            if len({b[field] for b in self.bindings.values()})!=len(groups):
                raise ProviderDenied('Separate selected hostname domains required.')
        self.check()

    def _binding(self,group):
        p=self.factories[group].profile
        return dict(schema=2,service=self.services[group],database_identity=p.database_identity,
                    store=p.store,epoch=p.epoch,runtime_role=p.user)

    def check(self):
        if self._closed or os.geteuid()!=0 or os.getpid()!=self.pid:
            raise ProviderDenied(PARENT_REFUSAL)
        for group in self.groups:
            self.leases[group].check()
            if self._binding(group)!=self.bindings[group]:
                raise ProviderDenied(PARENT_REFUSAL)

    def require_world(self,root):
        self.check()
        if str(Path(root).resolve())!=self.world_root:
            raise ProviderDenied('Exact selected hostname world required.')

    def _records(self,group,kind,scope=None):
        self.check()
        if group not in self.groups:
            # A state-only (open edition) parent has no database of another group.
            raise ProviderDenied('The hostname '+group+' database is not selected in this edition.')
        records=self.factories[group].open_records(kind,scope=scope)
        records._process_fence=_ParentFence(self,group)
        self._open_records.add(records)
        return records

    @contextmanager
    def _controller(self):
        records=self._records('state','supervisor')
        try:
            yield records
        finally:
            records.close()

    @staticmethod
    def _sql(records,text,values=()):
        return records._execute(text.replace('?',records._marker),values)

    def _namespace(self,records,context):
        return self._sql(records,'SELECT context,digest,enrollment_digest,state,enrollment_ack FROM hostname_state.supervisor WHERE store=? AND namespace=?',
                         (records._scope_value,context['context_digest'])).fetchone()

    def _configurations(self,records,namespace):
        rows=self._sql(records,'SELECT kind,capacity,ipv4_network,ipv6_network,allocator_context_digest FROM hostname_state.store_configuration WHERE namespace=? ORDER BY kind',
                       (namespace,)).fetchall()
        return [
            dict(zip(('kind','capacity','ipv4_network','ipv6_network','allocator_context_digest'),r,strict=True))
            for r in rows
        ]

    def _floors(self,records,context):
        owner=context['owner']
        workspace=owner['workspace']
        generation=context['generation']
        if self._sql(records,'SELECT 1 FROM hostname_state.node_network_denials WHERE store=? AND tenant=?',
                     (records._scope_value,owner['tenant'])).fetchone():
            raise ProviderDenied('Hostname tenant denial prevents enrollment.')
        floor=self._sql(records,'SELECT generation FROM hostname_state.pruned_generations WHERE store=? AND workspace=?',
                        (records._scope_value,workspace)).fetchone()
        if floor is not None and floor[0]>=generation:
            raise ProviderDenied('Hostname prune floor prevents enrollment.')
        rows=self._sql(records,'SELECT generation,context,state FROM hostname_state.generations WHERE store=? AND workspace=?',
                       (records._scope_value,workspace)).fetchall()
        for previous,encoded,state in rows:
            retained=checked_context(json.loads(encoded),PARENT_REFUSAL)
            if (retained['owner']!=owner or previous>generation or (previous==generation and (retained!=context or state=='fenced'))):
                raise ProviderDenied('Hostname policy floor prevents enrollment.')
        row=self._sql(records,'SELECT tenant,subject,generation_hwm,state FROM hostname_state.binding_workspaces WHERE store=? AND workspace=?',
                      (records._scope_value,workspace)).fetchone()
        if row is not None and (row[:2]!=(owner['tenant'],owner['subject']) or row[2]>generation
                                or (row[2]==generation and row[3]=='retired')):
            raise ProviderDenied('Hostname owner or binding floor prevents enrollment.')

    def enroll_generation(self, value, *, reconcile=False):
        """Enroll one generation's namespace and its seven stores in one transaction.

        ADR 0228 rule 7: enrollment is bookkeeping, so it publishes no audit record. The
        completion mark commits with the rows, so a retry after a lost commit acknowledgement finds either a
        complete enrollment or none. Only a pending namespace
        from before that change needs ``reconcile``, which writes its mark."""
        self.check()
        if not self.enrollment_enabled:
            raise ProviderDenied('Only the selected trusted parent can enroll hostname metadata.')
        if type(reconcile) is not bool:
            raise ProviderDenied('Explicit hostname reconciliation mode required.')
        value=checked_request(value,self.bindings['state']['store'])
        context=value['context']
        expected=enrollment_receipt(value)
        namespace=expected['namespace']
        encoded=canonical(context).decode('ascii')
        with self._controller() as records, records.transaction(readonly=True):
            self._floors(records,context)
            row=self._namespace(records,context)
            if row is not None:
                if row[:3]!=(encoded,context['context_digest'],expected['request_sha256']) or self._configurations(records,namespace)!=value['configurations']:
                    raise ProviderDenied('Hostname enrollment conflicts with retained facts.')
                if row[4] is not None:
                    _ack(row[4],expected['request_sha256'])
                    return expected
                if not reconcile:
                    raise ProviderDenied('Hostname enrollment is pending; explicit reconciliation required.')
        mark=canonical(completion_mark(expected['request_sha256'])).decode('ascii')
        with self._controller() as records, records.transaction():
            # Recheck every floor after the world control-row lock.
            self._floors(records,context)
            row=self._namespace(records,context)
            if row is not None:
                if (row[:3]!=(encoded,context['context_digest'],expected['request_sha256'])
                        or self._configurations(records,namespace)!=value['configurations']):
                    raise ProviderDenied('Hostname enrollment changed while awaiting its transaction.')
                if row[4] is not None:
                    _ack(row[4],expected['request_sha256'])
                    return expected
                if not reconcile:
                    raise ProviderDenied('Hostname pending enrollment requires reconciliation.')
                changed=self._sql(records,'UPDATE hostname_state.supervisor SET enrollment_ack=? WHERE namespace=? AND enrollment_digest=? AND enrollment_ack IS NULL',
                    (mark,namespace,expected['request_sha256'])).rowcount
                if changed!=1:
                    raise ProviderDenied(PARENT_REFUSAL)
                return expected
            if reconcile:
                raise ProviderDenied('No retained hostname enrollment to reconcile.')
            self._sql(records,"INSERT INTO hostname_state.supervisor(namespace,store,workspace,generation,context,digest,enrollment_digest,state,enrollment_ack) VALUES(?,?,?,?,?,?,?,'new',?)",
                (namespace,records._scope_value,context['owner']['workspace'],context['generation'],encoded,context['context_digest'],expected['request_sha256'],mark))
            for config in value['configurations']:
                self._sql(records,'INSERT INTO hostname_state.store_configuration(identity,namespace,kind,capacity,ipv4_network,ipv6_network,allocator_context_digest,next_position) VALUES(?,?,?,?,?,?,?,?)',
                    (namespace+':'+config['kind'],namespace,config['kind'],config['capacity'],config['ipv4_network'],config['ipv6_network'],config['allocator_context_digest'],1 if config['kind']=='address-audit' else None))
        return expected

    def current_enrollment(self,context):
        self._recent_enrollment=None
        self.check()
        context=checked_context(context,PARENT_REFUSAL)
        with self._controller() as records, records.transaction(readonly=True):
            row=self._namespace(records,context)
            if (row is None or row[0]!=canonical(context).decode('ascii') or row[1]!=context['context_digest']
                    or type(row[2]) is not str or not re.fullmatch('[a-f0-9]{64}',row[2]) or row[4] is None):
                raise ProviderDenied('Completed selected hostname enrollment required.')
            _ack(row[4],row[2])
            configurations=self._configurations(records,context['context_digest'])
            if len(configurations)!=7 or {c['kind'] for c in configurations}!=KINDS:
                raise ProviderDenied('Complete selected hostname generation stores required.')
            result=dict(schema=1,namespace=context['context_digest'],request_sha256=row[2],state='complete')
        self._recent_enrollment=(context['context_digest'],dict(result),time.monotonic())
        return result

    def recent_enrollment(self,context):
        """This parent's own enrollment read of the same generation from the last
        ENROLLMENT_REUSE_SECONDS, or a fresh read. An egress child's start read it five times,
        each over its own controller connection, within one second; the stores it opens
        still check their own binding. An application guard; fencing and serving checks
        keep calling current_enrollment."""
        context=checked_context(context,PARENT_REFUSAL)
        recent=getattr(self,'_recent_enrollment',None)
        if (recent is not None and recent[0]==context['context_digest']
                and 0<=time.monotonic()-recent[2]<ENROLLMENT_REUSE_SECONDS):
            self.check()
            return dict(recent[1])
        return self.current_enrollment(context)

    def pending_enrollment(self,context):
        """True when the exact enrollment of this generation committed but was never acknowledged.

        A lost acknowledgement leaves the namespace pending until explicit reconciliation.
        A pending enrollment issues no child capability, so a fence needs no address audit for it.
        A missing or conflicting namespace refuses."""
        self.check()
        context=checked_context(context,PARENT_REFUSAL)
        with self._controller() as records, records.transaction(readonly=True):
            row=self._namespace(records,context)
        if (row is None or row[0]!=canonical(context).decode('ascii') or row[1]!=context['context_digest']
                or type(row[2]) is not str or not re.fullmatch('[a-f0-9]{64}',row[2])):
            raise ProviderDenied('Exact selected hostname enrollment required.')
        return row[4] is None

    def prepare_generation(self,context,*,capacity):
        """Explicit trusted-parent preparation; children cannot create namespaces."""
        from uuid import uuid4
        from .hostname_egress_world import _directory
        from .network_observation_selection import publish_record
        self.check()
        if not self.enrollment_enabled:
            raise ProviderDenied(PARENT_REFUSAL)
        context=checked_context(context,PARENT_REFUSAL)
        expected=enrollment_configurations(context,capacity)
        with self._controller() as records,records.transaction(readonly=True):
            row=self._namespace(records,context)
            if row is not None:
                if self._configurations(records,context['context_digest'])!=expected:
                    raise ProviderDenied('Hostname generation configuration conflicts.')
        if row is not None:
            return self.current_enrollment(context)
        directory=_directory(Path(self.world_root)/'generation-enrollment-requests')
        path=directory/(context['context_digest']+'.json')
        if os.path.lexists(path):
            raise ProviderDenied('Retained hostname enrollment requires explicit reconciliation.')
        value=dict(schema=1,run_owner=dict(kind='host-service',service='hostname-egress-parent',
            world=self.bindings['state']['store'],context_digest=context['context_digest']),
            attempt=str(uuid4()),context=context,configurations=expected)
        publish_record(path,value)
        return self.enroll_generation(value)

    def retired_unenrolled_generation(self,context):
        """Read an exact retirement floor; absence alone grants no cleanup receipt."""
        self.check()
        context=checked_context(context,PARENT_REFUSAL)
        owner=context['owner']
        with self._controller() as records,records.transaction(readonly=True):
            rows=self._sql(records,'SELECT context,digest FROM hostname_state.supervisor WHERE store=? AND workspace=? AND generation=? LIMIT 2',
                (records._scope_value,owner['workspace'],context['generation'])).fetchall()
            if rows:
                if len(rows)!=1 or rows[0]!=(canonical(context).decode('ascii'),context['context_digest']):
                    raise ProviderDenied('Conflicting selected hostname supervisor records.')
                return False
            row=self._sql(records,'SELECT tenant,subject,generation_hwm,state FROM hostname_state.binding_workspaces WHERE store=? AND workspace=?',
                (records._scope_value,owner['workspace'])).fetchone()
            if (row is None or row[:2]!=(owner['tenant'],owner['subject'])
                    or row[2]<context['generation'] or row[3]!='retired'):
                raise ProviderDenied('Exact retired hostname generation required before unenrolled cleanup.')
            return True

    def retired_generations(self,context):
        """Older absent generations of this context's workspace that still hold detail rows,
        oldest first (ADR 0229). A purge keeps the supervisor row, so without this test every
        boot purges every earlier generation again."""
        self.check()
        context=checked_context(context,PARENT_REFUSAL)
        owner=context['owner']
        with self._controller() as records,records.transaction(readonly=True):
            # The row security makes a plan of more than a thousand functions; to compile it takes seconds.
            self._sql(records,"SELECT set_config('jit','off',true)")
            rows=self._sql(records,"SELECT context,digest FROM hostname_state.supervisor WHERE store=? AND workspace=? AND generation<? AND state='absent' AND ("+_HOLDS_DETAIL+") ORDER BY generation",
                (records._scope_value,owner['workspace'],context['generation'])).fetchall()
        retired=[]
        for raw,digest in rows:
            value=checked_context(json.loads(raw),PARENT_REFUSAL)
            if raw!=canonical(value).decode('ascii') or value['context_digest']!=digest or value['owner']!=owner:
                raise ProviderDenied('Conflicting selected hostname supervisor records.')
            retired.append(value)
        return retired

    def purge_retired_generation(self,context):
        """Delete one absent generation's egress detail rows (ADR 0229 class A).

        The supervisor row, the store configuration and the workspace floors
        stay, so retirement observation and rollback checks read as before.
        The namespace-scoped write transaction locks the supervisor row against a restart.
        """
        self.check()
        context=checked_context(context,PARENT_REFUSAL)
        namespace=context['context_digest']
        scopes=tuple(namespace+':'+kind for kind in sorted(KINDS))
        records=self._records('state','supervisor',scope=namespace)
        try:
            with records.transaction():
                row=self._namespace(records,context)
                if row is None or row[0]!=canonical(context).decode('ascii') or row[3]!='absent':
                    raise ProviderDenied('Absent hostname generation required before purge.')
                marks=','.join('?'*len(scopes))
                return sum(self._sql(records,'DELETE FROM hostname_state.'+table+' WHERE configuration IN ('+marks+')',scopes).rowcount
                           for table in DETAIL_TABLES)
        finally:
            records.close()

    def world_records(self,kind):
        if kind not in ('supervisor','policy','bindings'):
            raise ProviderDenied(PARENT_REFUSAL)
        return self._records('state',kind)

    def generation_records(self,receipt,context,kind):
        if kind not in KINDS or receipt!=self.recent_enrollment(context):
            raise ProviderDenied('Exact selected hostname generation capability required.')
        return self._records('state',kind,receipt['namespace']+':'+kind)

    def open_window_store(self,path,*,window_capacity=None,clock=None):
        # The open edition sends its window events to the open AuditSink and keeps no window
        # records; a DNS answer or connection still needs the exact binding in the state database.
        # The parent of an extension's group set opens its own window store in place of this one.
        from .hostname_window_sink import SinkWindowStore
        from .edition import OPEN, audit_sink
        from .hostname_policy_binding import HostnamePolicyBindingStore
        path=Path(path)
        self.check()
        return SinkWindowStore(path,sink=audit_sink(None,edition=OPEN),
            bindings=lambda:HostnamePolicyBindingStore(path.with_name(path.name+'.bindings'),
                                                       records=self.world_records('bindings')),
            clock=clock,window_capacity=window_capacity)

    def child_selection(self,context):
        return checked_child_selection(dict(schema=1,world_root=self.world_root,bindings=self.bindings,
            profile_sha256={group:self.profiles[group]['profile_sha256'] for group in self.groups},
            enrollment=self.current_enrollment(context)))

    def launch_channel(self,context):
        return checked_launch_channel(self.child_selection(context),dict(schema=1,profiles=self.profiles))

    def close(self):
        self._closed=True
        failure=None
        for records in tuple(self._open_records):
            try:
                records.close()
            except BaseException as error:
                if failure is None:
                    failure=error
                else:
                    failure.add_note('Another hostname record close failed: '+type(error).__name__)
        if failure is not None:
            raise failure


# Composition of the protected factories of an edition's groups.

COMPONENT_REFUSAL='Complete selected hostname component unavailable or conflicting.'


def check_factories(factories):
    """Refuse a set of factories that is not the whole group set of an edition. The state group alone is the open
    edition's component; the extension checks its own whole set, and each other set refuses."""
    if set(factories)==set(OPEN_GROUPS):
        if (factories['state'].group!='state'
                or type(factories['state'].profile) is not StateGroup.policy.profile_type):
            raise ProviderDenied(COMPONENT_REFUSAL)
        return
    extension=groups_extension()
    if extension is None:
        raise ProviderDenied(COMPONENT_REFUSAL)
    extension.check_factories(factories)


def parent_type(groups):
    """The parent class of a whole group set: :class:`HostnameParent` for the state group alone, or the parent that
    the extension gives for its set. Each other set refuses."""
    try:
        if set(groups)==set(OPEN_GROUPS):
            return HostnameParent
        extension=groups_extension()
        if extension is not None and set(groups)==set(extension.Parent.groups):
            return extension.Parent
    except TypeError:
        pass
    raise ProviderDenied(PARENT_REFUSAL)


@contextmanager
def selected_hostname_parent(profiles,*,world_root,enrollment_enabled=False,lease=HostnameLease):
    """No caller SQL, role selection, DDL or graph activation is accepted.

    The profiles must name exactly the groups of the selected edition, so a changed pin cannot
    remove a group of the edition, and the open edition never opens a group of another edition.
    Each group holds a ``lease`` (a :class:`HostnameLease` type) for the parent's lifetime."""
    resources,leases=ExitStack(),ExitStack()
    parent=None
    try:
        try:
            if (os.geteuid()!=0 or type(enrollment_enabled) is not bool or type(profiles) is not dict
                    or not isinstance(lease,type) or not issubclass(lease,HostnameLease)):
                raise ValueError
            groups=selected_hostname_groups()
            if set(profiles)!=set(groups):
                raise ValueError
            factories={}
            for group in groups:
                factory=configured_hostname_factory(profiles[group],group=group,expected_uid=0)
                resources.callback(factory.close)
                factories[group]=factory
            check_factories(factories)
            held={}
            for group in groups:
                held[group]=lease(factories[group].profile,0)
                leases.callback(held[group].close)
            parent=parent_type(factories)(factories,held,profiles,world_root=world_root,
                enrollment_enabled=enrollment_enabled)
        except (OSError,ValueError,TypeError,KeyError,ProviderDenied):
            raise ProviderDenied(COMPONENT_REFUSAL) from None
        yield parent
    finally:
        primary=sys.exc_info()[1]
        failures=[]
        for close in ((parent.close if parent is not None else lambda:None),resources.close,leases.close):
            try:
                close()
            except BaseException as error:
                failures.append(error)
        if failures:
            if primary is not None:
                for error in failures:
                    primary.add_note('Hostname cleanup failed: '+type(error).__name__)
            else:
                for error in failures[1:]:
                    failures[0].add_note('Another hostname cleanup failed: '+type(error).__name__)
                raise failures[0]


# Supervisor journal and mode/absence reader facts.

SUPERVISOR_STATES=frozenset({'new','starting','ready','recovering','absent'})


class SupervisorJournal:
    def __init__(self,parent,context,*,serving=False):
        self.parent=parent
        self.context=checked_context(context,'Invalid selected hostname supervisor context.')
        if serving:
            parent.current_enrollment(self.context)
        self.records=parent._records('state','supervisor',scope=self.context['context_digest'])
        try:
            with self.records.transaction(readonly=True):
                row=parent._namespace(self.records,self.context)
                if (row is None or row[0]!=canonical(self.context).decode('ascii')
                        or row[1]!=self.context['context_digest'] or row[3] not in SUPERVISOR_STATES):
                    raise ProviderDenied('Selected hostname supervisor context conflicts or is missing.')
                self.state=row[3]
        except BaseException:
            self.records.close()
            raise

    def set_state(self,state):
        if type(state) is not str or state not in SUPERVISOR_STATES-{'new'}:
            raise ProviderDenied('Closed hostname supervisor transition required.')
        with self.records.transaction():
            row=self.parent._namespace(self.records,self.context)
            if (row is None or row[0]!=canonical(self.context).decode('ascii')
                    or row[1]!=self.context['context_digest'] or row[3] not in SUPERVISOR_STATES):
                raise ProviderDenied('Selected hostname supervisor context changed.')
            changed=self.parent._sql(self.records,'UPDATE hostname_state.supervisor SET state=? WHERE store=? AND namespace=? AND digest=?',
                (state,self.records._scope_value,self.context['context_digest'],self.context['context_digest'])).rowcount
            if changed!=1:
                raise ProviderDenied('Selected hostname supervisor transition unconfirmed.')
        self.state=state

    def close(self):self.records.close()


def recorded_mode(parent,workspace,generation):
    workspace=canonical_uuid(workspace,ProviderDenied,'Invalid hostname workspace.')
    generation=bounded_int(generation,ProviderDenied,'Invalid hostname generation.',minimum=1,maximum=2**63-1)
    with parent._controller() as records,records.transaction(readonly=True):
        rows=parent._sql(records,'SELECT context,digest FROM hostname_state.supervisor WHERE store=? AND workspace=? AND generation=? LIMIT 2',
                         (records._scope_value,workspace,generation)).fetchall()
    if not rows:
        return None
    if len(rows)!=1:
        raise ProviderDenied('Conflicting selected hostname supervisor records.')
    context=checked_context(json.loads(rows[0][0]),'Invalid retained hostname supervisor context.')
    if (rows[0][0]!=canonical(context).decode('ascii') or rows[0][1]!=context['context_digest']
            or context['owner']['workspace']!=workspace or context['generation']!=generation):
        raise ProviderDenied('Conflicting selected hostname supervisor mode.')
    return context['mode']


# Per-launch protected descriptor channel for the hostname child.

ENVIRONMENT='DEZK_HOSTNAME_DATABASE'


@contextmanager
def selected_child(selection,context,*,channel=None):
    raw=dezk_env.get(ENVIRONMENT) if channel is None else None
    if selection is None:
        # Issue 461: no child runs without the selected PostgreSQL hostname state.
        raise ProviderDenied('Complete protected hostname child channel required.')
    try:
        selection=checked_child_selection(selection)
        if channel is None:
            if type(raw) is not str or len(raw.encode('utf-8'))>16384:
                raise ValueError
            channel=json.loads(raw,object_pairs_hook=_pairs)
            if canonical(channel).decode('ascii')!=raw:
                raise ValueError
        channel=checked_launch_channel(selection,channel)
    except (ValueError,TypeError,UnicodeError,KeyError,ProviderDenied):
        raise ProviderDenied('Complete protected hostname child channel required.') from None
    # The exec child owns these inherited descriptors. The parent keeps its
    # own independent descriptors and lifetime leases.
    with ExitStack() as descriptors:
        for profile in channel['profiles'].values():
            descriptors.callback(os.close,profile['profile_fd'])
        with selected_hostname_parent(channel['profiles'],world_root=selection['world_root']) as parent:
            if (parent.bindings!=selection['bindings'] or parent.current_enrollment(context)!=selection['enrollment']):
                raise ProviderDenied('Selected hostname child copy or enrollment conflicts.')
            yield parent
