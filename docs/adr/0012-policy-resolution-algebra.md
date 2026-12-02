# ADR 0012: Policy Resolution Algebra

- Status: Accepted
- Amended: 2026-09-16 by ADR 0067 (not in this repository)
- Decision owners: Product, runtime, security, and operations maintainers

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Current rules

This section gives the rules of this record as amended on 2026-09-16 by ADR 0067 and on 2026-09-19 by ADR 0083.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- The staged compiler accepts company defaults, company locks, explicit team memberships, delegated team grants and restrictions, connector grants, operation allowlists, and resource limits.
- ADR 0083 adds group administration and policy-selected automated review to the authoring surface.
- The platform and company delegation ceiling bounds company defaults and team grants.
- All applicable explicit restrictions and locks then narrow the result.
- Team silence is neutral, and team order never changes the outcome.
- Required obligations accumulate, and resource limits take the lowest applicable ceiling.
- Connector permission and browser reachability do not grant each other.
- Unknown dimensions, foreign ownership, invalid membership, and conflicting retention or capture requirements fail closed.
- The compiler emits one deterministic document and a bounded explanation list for each revision.
- A commit uses current actor authority and an expected revision in an atomic audited outbox transaction.
- Subject exceptions, rule-displacement graphs, future activation, and general preview replay are deferred.
- Existing restrictions and obligations survive migration, and an unrepresentable legacy rule blocks activation until it is resolved.
- An active dispatch keeps its original ceiling intersected with current restrictions.
- The applicable ADR 0067 tests govern the replacement profile.

This section does not cover the historical algebra, which the prior record keeps, or migration mechanics and deployment limits.

## Scope

ADR 0083 (not in this repository) extends the authoring surface with group administration and policy-selected automated review.

This is the current staged-profile contract following the approved complexity review.
The prior record (not in this repository) preserves the superseded protocol and implementation checkpoints.
This amendment does not claim deployment or qualification of the replacement behavior.
Historical required tests apply to the historical profile rather than imposing a second active design.

## Context

The product requires persistent user computers and a small set of auditable enforcement boundaries.
ADR 0067 consolidates authority ownership and removes redundant protocols inside those boundaries.

## Decision

The staged compiler accepts company defaults, company locks, explicit team memberships, delegated team grants and restrictions, connector grants, operation allowlists, and resource limits.
Company defaults and team grants are bounded by the platform and company delegation ceiling.
All applicable explicit restrictions and locks then narrow the result.
Team silence is neutral and team order never changes the outcome.
Required obligations accumulate and resource limits take the lowest applicable ceiling.
Connector permissions do not grant browser reachability and browser reachability does not grant connector authority.
Unknown dimensions, foreign ownership, invalid membership, and conflicting retention or capture requirements fail closed.
The compiler emits one deterministic document and a bounded explanation list for each revision.
Commit uses current actor authority and an expected revision in an atomic audited outbox transaction.
Subject exceptions, rule-displacement graphs, future activation, and general preview replay are deferred.
Existing restrictions and obligations survive migration; an unrepresentable legacy rule blocks activation until resolved.
An active dispatch retains its original ceiling intersected with current restrictions.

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
