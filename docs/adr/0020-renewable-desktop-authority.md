# ADR 0020: Renewable Desktop Authority

- Status: Accepted
- Amended: 2026-09-16 by ADR 0067 (not in this repository)
- Decision owners: Product, runtime, security, and operations maintainers

## Current rules

This section gives the rules of this record as amended on 2026-09-16 by ADR 0067 and on 2026-10-16 by the failed open reconciliation amendment below.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- Renewable viewer authority stays bound to the authenticated owner, the gateway audience, and the current workspace generation.
- An expired or revoked viewer ticket closes that viewer's connection and denies its input.
- Viewer expiry does not stop an otherwise authorized VM or recreate generation egress policy.
- The node renews generation policy separately, and only from current trusted authority.
- A viewer heartbeat cannot renew workspace, dispatch, or policy authority.
- Reconnection checks current identity, origin, generation, and ticket use before it attaches.
- Suspension or generation fencing closes every viewer and each affected broker channel.
- Node-owned enforcement and one truthful acknowledgement replace the prior multi-consumer prepare/commit protocol.
- Gateway authentication, RFB filtering, privilege separation, and ticket replay protection stay required.
- When an open fails before its placement reply reaches the gateway, the gateway keeps that uncertainty and retries cleanup for the exact admitted desktop claim.
- `DesktopOpenRecovery.recover_unplaced(claim)` returns true only after independent retirement proof and policy outcome recovery, and it refuses a changed claim or a sibling bot channel.
- Missing proof, unavailable authority, and unavailable recovery keep the reservation held; a successful host cleanup alone does not authorize admission retirement.
- This recovery is an application guard; it does not create a new fencing boundary or stop a live session on a timeout.
- The record does not claim deployment or qualification of this behavior.

This section does not cover the historical protocol in the prior record, the required tests, or the open implementation decisions.

## Scope

This is the current staged-profile contract following the approved complexity review.
The prior record (not in this repository) preserves the superseded protocol and implementation checkpoints.
This amendment does not claim deployment or qualification of the replacement behavior.
Historical required tests apply to the historical profile rather than imposing a second active design.

## Context

The product requires persistent user computers and a small set of auditable enforcement boundaries.
ADR 0067 consolidates authority ownership and removes redundant protocols inside those boundaries.

## Decision

Renewable viewer authority remains bound to the authenticated owner, gateway audience, and current workspace generation.
An expired or revoked viewer ticket closes that viewer's connection and denies its input.
It does not stop an otherwise authorized VM or recreate generation egress policy.
The node separately renews generation policy only from current trusted authority.
A viewer heartbeat cannot renew workspace, dispatch, or policy authority.
Reconnection validates current identity, origin, generation, and ticket use before attaching.
Suspension or generation fencing closes every viewer and affected broker channel.
The prior multi-consumer prepare/commit protocol is replaced by node-owned enforcement and one truthful acknowledgement.
Existing gateway authentication, RFB filtering, privilege separation, and ticket replay protection remain required.

## Consequences

Implementation may retain the earlier protocol until a tested migration supplies this behavior.
The migration must preserve existing restrictions, independent service privileges, durable outcomes, and owner bindings.
The backlog (not in this repository) tracks that work without awarding qualification credit for this document change.

## Rejected defaults

- Treating guest state or opaque identifiers as authority.
- Silently widening policy or interpreting incomplete recovery as success.
- Claiming a new deployment passes because historical application tests passed.

## Open implementation decisions

Bounded schemas, migration mechanics, and deployment limits are resolved in the owning implementation lane against ADR 0067.
No new distributed framework is required merely to implement this record.

## Required behavioral tests

The applicable ADR 0067 tests (not in this repository) govern the replacement profile.
Retain existing same-tenant and cross-tenant denial, expiry, replay, crash, and audit-failure coverage for every enabled operation.

## Failed open reconciliation — 2026-10-16

An open can fail before its placement reply reaches the gateway.
The gateway must retain that uncertainty and retry cleanup for the exact admitted desktop claim.
`DesktopOpenRecovery.recover_unplaced(claim)` accepts the trusted owner, generation, slot, and desktop kind.
It returns true only after independent retirement proof and policy outcome recovery.
It uses the durable admission transaction and refuses a changed claim or a sibling bot channel.
The host recovery adapter can finish an already fenced generation journal.
It must refuse a live or conflicting generation.
Missing proof, unavailable authority, and unavailable recovery keep the reservation held.
A successful host cleanup alone does not authorize admission retirement.
The monitor then uses the existing independent admission retirement check.
This application guard does not create a new fencing boundary or stop a live session on a timeout.
Tests cover failed and lost open replies, a lagging host journal, active generations, sibling bot channels, changed slots, and missing proof.
This amendment does not change RFB input, viewer authority, or generation renewal.
