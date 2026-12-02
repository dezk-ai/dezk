# ADR 0056: The Content Service Answers Callers Concurrently

- Status: Accepted on 2026-11-02 by the product owner (an internal issue)
- Amended: 2026-09-16 by ADR 0067 (not in this repository)
- Decision owners: Product, runtime, security, and operations maintainers

## Scope

This is the current staged-profile contract following the approved complexity review.
The prior record (not in this repository) preserves the superseded protocol and implementation checkpoints.
This amendment does not claim deployment or qualification of the replacement behavior.
Historical required tests apply to the historical profile rather than imposing a second active design.
Note — 2026-11-02, an internal change: the status said "Superseded by ADR 0067", which was wrong.
The owner corrected it to Accepted.
This record is the current concise contract, as amended by ADR 0067 on 2026-09-16.
The note does not change the decision below.

## Context

The product requires persistent user computers and a small set of auditable enforcement boundaries.
ADR 0067 consolidates authority ownership and removes redundant protocols inside those boundaries.

## Decision

Bound content-service concurrency and queues so one slow request does not serialize unrelated owners.
Keep tenant and subject authorization, lock ordering, atomic history transitions, and key handling checks.
Pool size and SQLite lock implementation are operating and code-review choices rather than new product contracts.
The earlier measured results remain historical evidence and do not qualify new deployment concurrency.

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
