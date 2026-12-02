# ADR 0018: Controlled Browser and Egress Slice

- Status: Accepted
- Amended: 2026-09-16 by ADR 0067 (not in this repository)
- Decision owners: Product, runtime, security, and operations maintainers

## Current rules

This section gives the rules of this record as amended on 2026-09-16 by ADR 0067.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- Each active workspace generation has one host-enforced hostname policy.
- Outbound traffic stays denied when no policy is configured.
- By design, guest policy changes cannot reach the namespace, the DNS proxy, the connection state, or the packet rules; no external review has tested this.
- The policy stays installed across turns and viewer reconnects while its authority is valid.
- Viewer tickets and dispatch grants authorize their callers independently of the generation network lifetime.
- A restriction closes the affected connections.
- Expired generation authority fences the required network and compute paths.
- An independent watchdog enforces the expiry if the controlling service stops.
- Network records identify the owner, the generation, the policy revision, the destination, and the observed network outcome.
- Network records do not prove the semantics or the exact external outcome of browser actions.
- A mandatory mediated effect cannot get an unmediated bypass through this policy.
- The historical fixed 30-second experiment windows are not a product lifetime requirement.
- The applicable ADR 0067 tests govern the replacement profile, and existing denial, expiry, replay, crash, and audit-failure coverage stays.

This section does not cover the historical protocol in the prior record, the migration from it, or deployment and qualification of this behavior.

## Scope

This is the current staged-profile contract following the approved complexity review.
The prior record (not in this repository) preserves the superseded protocol and implementation checkpoints.
This amendment does not claim deployment or qualification of the replacement behavior.
Historical required tests apply to the historical profile rather than imposing a second active design.

## Context

The product requires persistent user computers and a small set of auditable enforcement boundaries.
ADR 0067 consolidates authority ownership and removes redundant protocols inside those boundaries.

## Decision

One host-enforced hostname policy belongs to each active workspace generation.
Without configured policy, outbound traffic remains denied.
The namespace, DNS proxy, connection state, and packet rules remain inaccessible to guest policy changes.
The policy remains installed across turns and viewer reconnects while its authority is valid.
Viewer tickets and dispatch grants authorize their callers independently of the generation network lifetime.
Restrictions close affected connections and expired generation authority fences required network and compute paths.
An independent watchdog enforces the expiry if the controlling service dies.
Network records identify the owner, generation, policy revision, destination, and observed network outcome.
They do not prove the semantics or exact external outcome of browser actions.
Mandatory mediated effects cannot gain an unmediated bypass through this policy.
Historical fixed 30-second experiment windows are not a product lifetime requirement.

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
