# ADR 0041: A Bot Generation That Outlives One Turn

- Status: Accepted
- Amended: 2026-09-16 by ADR 0067 (not in this repository)
- Decision owners: Product, runtime, security, and operations maintainers

## Scope

This is the current staged-profile contract following the approved complexity review.
The prior record (not in this repository) preserves the superseded protocol and implementation checkpoints.
This amendment does not claim deployment or qualification of the replacement behavior.
Historical required tests apply to the historical profile rather than imposing a second active design.

## Context

The product requires persistent user computers and a small set of auditable enforcement boundaries.
ADR 0067 consolidates authority ownership and removes redundant protocols inside those boundaries.

## Decision

A bot turn uses the owner's existing valid generation or cold boots it when absent.
Completing a turn retires its dispatch channel and releases the slot without destroying the workspace.
The node retains the same generation hostname policy between turns.
A missing hostname policy still denies network access.
Idle resource policy may stop the guest while preserving its encrypted disk.
Policy expiry, suspension, ownership loss, and replacement fence the affected generation.
Viewer expiry and ordinary turn completion do not renew or revoke unrelated generation authority.
Only separately admitted standing schedule authority survives the end of a human login.
Bots sharing the workspace are not isolated and guest process attribution remains observational.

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
