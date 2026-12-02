# ADR 0001: Three-Plane Architecture

- Status: Accepted
- Date: 2026-09-06
- Decision owners: Project maintainers

Workspace guest lifetime follows accepted ADR 0008.
References to sandbox execution in this record mean that persistent guest, not ADR 0002's superseded per-run pool.


## Current rules

This section gives the rules of this record as amended on 2026-09-16 by ADR 0067, with the ADR 0008 workspace lifetime and the ADR 0009 control-plane refinement.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- The system has three planes: the control plane, the data plane, and the audit plane.
- The three planes keep their separate privileges and data ownership, and one node policy owner does not merge them.
- The control plane owns organizations, users, roles, service accounts, credential issuance, policy authoring, and tenant lifecycle.
- The control plane serves the self-service portal and the operator surface.
- The data plane owns request admission, scheduling, tenant state, brokered effects, and execution in the persistent user workspace of ADR 0008.
- In Dezk Enterprise, the audit plane owns append-only decision and outcome records.
  The open edition has no audit plane: its audit sink keeps no record.
- The control plane is never in the data path of a run, and an admitted run completes without a control-plane call.
- Work continues only while its authority stays unexpired.
- The control plane publishes and the data plane reads; under ADR 0067 an outbox publishes one complete compiled tenant document to each assigned node, and no runtime authorization call queries Django.
- Admission pins a ceiling, effects also enforce newer restrictions, and a renewal cannot hide a missing update.
- Revocation is a push: a tenant epoch change, disable, or deletion makes the data plane evict the affected tenant's cached state and authority.
- Under ADR 0067 a notification triggers authenticated retrieval, bounded polling repairs a lost notification, and expiry fails closed.
- The window between a control-plane revocation and data-plane eviction is bounded, measured, and stated.
- In Dezk Enterprise, neither the control plane nor the data plane can rewrite audit history.
  The open edition keeps no audit record, so this rule does not apply to it.
- The portal keeps its own trust zone, deployment, and repository, separate from the data plane, as ADR 0009 refines.
- End-user identity in the portal and tenant principal identity in the data plane are two identity systems, and a portal session never authorizes a data-plane effect.
- In Dezk Enterprise, a control-plane compromise can change future policy and provision credentials, but it cannot read existing tenant data directly or erase its own traces.
  In the open edition the planes share one host and one database, so this limit does not apply there.
- The security claim states this as a reduction in blast radius, not as an isolation guarantee.
- Requirements for deferred capabilities apply only when those capabilities are explicitly activated and qualified.

This section does not cover the snapshot and restriction protocol (ADR 0011 and ADR 0067), the Django control-plane details (ADR 0009), operator authentication, the open implementation decisions, or the required tests.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
The three planes keep their separate privileges and data ownership; one node policy owner does not merge them.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record defines the top-level separation of the system into a control plane, a data
plane, and an audit plane.
It defines which plane owns which responsibility and what each plane's failure means.

It does not define the sandbox boundary, the broker surface, the state placement protocol,
or the portal's own internal design.

## Context

Self-service signup is a product requirement.
Tenants provision themselves, author policy, and manage their own users without operator
intervention.

This makes the administrative surface online and internet-facing.
That surface is the most exposed part of the system and the most likely to be compromised.

An online administrative surface that shares a process, a database, or a request path with
tenant execution makes its compromise equivalent to a data breach.
The separation below exists to bound what such a compromise can reach.

## Decision

The system has three planes.

The control plane owns organizations, users, roles, service accounts, credential issuance,
policy authoring, and tenant lifecycle.
It serves the self-service portal and the operator surface.

The data plane owns request admission, scheduling, tenant state, brokered effects, and
sandboxed execution.

In Dezk Enterprise, the audit plane owns append-only decision and outcome records.
The open edition has no audit plane: its audit sink keeps no record.

Four rules govern the separation.

1. The control plane is never in the data path of a run.
   An admitted run completes without any control-plane call.
   Work may continue only while its snapshot freshness lease remains valid.

2. The control plane publishes; the data plane reads.
   Policy snapshots and tenant epoch are append-only and versioned.
   Admission pins a ceiling; effects also enforce newer restrictions under a freshness lease.
   Renewal certifies the applied revision and cannot mask a missing delta.

3. Revocation is a push, not a poll for correctness.
   A tenant epoch change, disable, or deletion notifies the data plane, which evicts the
   affected tenant's cached state, leases, and sandboxes.
   Lease expiry fails closed if a missed notification cannot be reconciled.

4. In Dezk Enterprise, neither the control plane nor the data plane can rewrite audit history.
   The open edition keeps no audit record, so this rule does not apply to it.

## Consequences

A control-plane compromise can change future policy and provision credentials.
In Dezk Enterprise, it cannot read existing tenant data directly and cannot erase its own traces.
In the open edition the planes share one host and one database, so this limit does not apply there.
This is a reduction in blast radius and is stated as such in the security claim, not as an
isolation guarantee.

Revocation becomes asynchronous.
The window between a control-plane revocation and data-plane eviction must be bounded,
measured, and stated.
After a revocation is applied, new admissions and affected effects are denied.
A missed update cannot authorize work beyond the snapshot freshness deadline.

The portal is a separate service with its own trust zone, its own deployment, and its own
repository.
It handles session cookies and email, none of which belong near the data plane's
import graph.

Two identity systems exist: end-user identity in the portal and tenant principal identity in
the data plane.
They must not be conflated.
A portal session never authorizes a data-plane effect.

## Rejected defaults

- One process serving both planes. An administrative surface in the same process as tenant
  execution makes its compromise a data breach.
- An offline control plane with a maintenance window. This cannot support signup.
- A shared mutable database written by both planes. This makes the control plane a direct
  path to tenant data.
- Synchronous policy lookup during a run. This puts the control plane in the data path and
  makes a portal outage a service outage.
- Treating a portal session as a data-plane credential.

## Open implementation decisions

- The implementation choices for the snapshot, restriction, and lease protocol defined by [ADR 0011](0011-policy-publication-and-revocation.md).
- Detailed metadata constraints and tenant authorization, following the Django/PostgreSQL contract in ADR 0009 (not in this repository).
- Operator surface authentication, which is distinct from tenant authentication.

## Required behavioral tests

- An admitted run can complete during an outage before its freshness lease expires.
- Lease expiry denies new admissions and affected in-flight effects.
- A renewal cannot extend a stale revision after a dropped delta.
- A run admitted after a tenant epoch change is denied.
- A run admitted before an epoch change either completes or is evicted.
- A control-plane actor cannot read a tenant's session, memory, or file content through any
  supported control-plane interface.
- In Dezk Enterprise, a control-plane actor cannot delete or alter an existing audit record.
- A portal session credential is rejected by every data-plane route.
- Revocation reaches eviction within the stated bound under normal operation, and the fallback
  lease-expiry path closes the gap when a notification is dropped.
