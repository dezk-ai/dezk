# ADR 0011: Policy Publication and Revocation

- Status: Accepted
- Amended: 2026-09-16 by ADR 0067 (not in this repository)
- Decision owners: Product, runtime, security, and operations maintainers

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Current rules

This section gives the rules of this record as amended on 2026-09-16 by ADR 0067, by the ADR 0068 second-pass contract, and on 2026-10-19 by the ADR 0046 timing amendment.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- Django commits an audited policy revision and its outbox atomically.
- The publisher supplies one complete bounded tenant policy document to each authenticated assigned node.
- The node stores the tenant binding, epoch, revision, digest, expiry, and effective subject policy outside the guest.
- Under ADR 0068, the one node snapshot also holds memberships, login-session validity and revocation, and subject and workspace eligibility, with one applied revision and expiry.
- Local enforcement reads the document through the node agent or an atomic protected view with a common revision barrier.
- A node acknowledges only after all affected local brokers and kernel rules enforce the revision.
- Independent remote enforcement services keep their own authenticated assignments and acknowledgements.
- A restriction blocks renewal of older policy at its recorded revision.
- An active run's ceiling intersects current restrictions and never widens on renewal.
- Notifications only start authenticated retrieval, and bounded reconciliation and absolute expiry cover lost notifications.
- A partial install, a restart without fresh authority, a rollback, or invalid ownership denies the affected authority.
- The timings of the AWS profile: Dezk Enterprise covers this part; it is not in this repository.
- The local implementation keeps its qualified timings until replacement qualification.
- Fragment trees, per-process policy journals, and staged chunk protocols are deferred.
- Requested, published, applying, and confirmed enforcement stay distinct facts that administrators can see.
- The applicable ADR 0067 tests govern the replacement profile.

This section does not cover the historical protocol, which the prior record keeps, or migration mechanics and deployment limits.

## Second-pass applicability

ADR 0068 (not in this repository) governs the explicitly amended runtime, provider, and image contracts.
Its scope identifies the replaced requirements; historical implementation evidence does not imply migration completion.

## Scope

This is the current staged-profile contract following the approved complexity review.
The prior record (not in this repository) preserves the superseded protocol and implementation checkpoints.
This amendment does not claim deployment or qualification of the replacement behavior.
Historical required tests apply to the historical profile rather than imposing a second active design.

## Context

The product requires persistent user computers and a small set of auditable enforcement boundaries.
ADR 0067 consolidates authority ownership and removes redundant protocols inside those boundaries.

## Decision

Django commits an audited policy revision and its outbox atomically.
The publisher supplies one complete bounded tenant policy document to each authenticated assigned node.
The node stores its tenant binding, epoch, revision, digest, expiry, and effective subject policy outside the guest.
Local enforcement reads that document through the node agent or an atomic protected view with a common revision barrier.
An active run's ceiling intersects current restrictions and never widens on renewal.
A restriction blocks renewal of older policy at its recorded revision.
Notifications accelerate authenticated retrieval; bounded reconciliation and absolute expiry cover notification loss.
A node acknowledges only after all affected local brokers and kernel rules enforce the revision.
Independent remote enforcement services retain their own authenticated assignments and acknowledgements.
A partial install, restart without fresh authority, rollback, or invalid ownership denies affected authority.
The timings of the AWS profile: Dezk Enterprise covers this part; it is not in this repository.
The local implementation retains its qualified timings until replacement qualification.
Fragment trees, per-process policy journals, and staged chunk protocols are deferred.
Requested, published, applying, and confirmed enforcement remain distinct administrator-visible facts.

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
