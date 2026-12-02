# ADR 0003: Broker RPC and Channel-Bound Identity

- Status: Accepted
- Date: 2026-09-06
- Decision owners: Project maintainers

The deterministic policy-decision contract was added on 2026-09-09 by product direction F7.
The workspace lifetime and authority model are revised by ADR 0008 (not in this repository).
[ADR 0010](0010-workspace-lifecycle-storage-and-browser-control.md) defines the dispatch-generation and initial single-active-dispatch contract.


In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Current rules

This section gives the rules of this record as amended on 2026-09-09 by product direction F7, by ADR 0008 and ADR 0010, on 2026-09-16 by ADR 0067, and on 2026-10-30 by ADR 0230.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- Identity is a property of the channel: a guest never sends a tenant identifier, subject identifier, or policy version, and no request message has a field for them.
- The node agent binds each workspace channel host-side to one tenant, subject, and workspace generation.
- A retired generation fails closed, including after stop, revocation, and handoff, and an outstanding effect keeps its original audit owner.
- Run correlation comes from trusted dispatch records and is not an isolation boundary between bots inside a shared guest.
- A broker accepts calls only through the current host-bound dispatch channel, enforces that dispatch's admitted ceiling, checks current user entitlements, and never exposes raw connector tokens.
- The operation set is a closed enumeration, with no generic execute, path passthrough, opaque provider call, or guest-reachable extension hook.
- Adding an operation is a decision record, not a code change.
- Under ADR 0230 a route table is the closed enumeration for connector effects, a path template is not a path passthrough, and a route change is a merge request.
- Every operation takes validated bounded arguments and returns bounded results.
- Every brokered operation receives one deterministic host policy decision before its effect begins.
- The guest, model, connector, and reviewer cannot supply or replace any identity, generation, revision, ceiling, or evaluation time in the decision input.
- An unknown field, unsupported operation class, missing input, stale revision, ownership conflict, invalid digest, expired result, or unresolved obligation produces `deny`.
- An approval or review satisfies only the exact obligation that current policy names, and it cannot turn a denial into an allow or widen the run's ceiling.
- Under ADR 0067 the mandatory independent review covers configured high-impact mediated operations, and an enabled mandatory review with no valid result denies the operation.
- The policy evaluator is an application guard; the broker is the boundary that prevents an effect when the decision is absent or denied.
- A recorded policy decision does not claim that an unmediated browser action was authorized or semantically audited; browser traffic stays under its separate egress controls.
- Every broker call resolves identity from the channel, verifies current authority, validates the request, reserves audit capacity, evaluates policy, records the decision, performs the effect only when allowed, and records the exact terminal outcome, in that order.
- A failure before the effect denies the call, and a failure after the effect still records the actual outcome, also when the caller has disconnected or was destroyed.
- Audit-capacity exhaustion rejects the request before policy evaluation and effect admission.
- The capability set of a run is fixed at admission; a policy change does not widen it, and a narrowing denies the next affected call.
- These ceilings do not isolate successive runs in a persistent guest.
- The broker holds credentials, file descriptors, and database handles, and never passes them to the guest; results contain no host path, credential, storage identifier, or another tenant's existence facts.
- An unknown operation, a policy-hidden operation, an unknown object, and another tenant's object produce the same public result.
- Requirements for deferred capabilities apply only when those capabilities are explicitly activated and qualified.

This section does not cover the operation schemas, the wire encoding, the connector route table (ADR 0230), the open implementation decisions, or the required tests.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
Trusted channel identity, current run owner, deterministic effect policy, observed attribution, and exact outcomes remain the broker contract.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record defines the effect surface between a sandbox and the trusted host, how the run
owner is established on that surface, and the call discipline every broker follows.

It does not define individual operation schemas, the wire encoding, or the tool catalog.
Those follow once this contract is accepted.

## Context

The workspace from ADR 0008 (not in this repository) carries browser authority inside its user boundary.
Connector and platform operations cross into trusted brokers; browser networking has a separate enforced egress path.
This surface is therefore the most security-critical interface in the system.

The caller on this surface is outside the trust boundary.
It is a guest that may be fully compromised, not trusted host code passing an argument.

Every choice below follows from that.
A broker cannot trust anything the caller states about itself.
It cannot assume the caller stops calling when denied.
It cannot assume the caller is still alive when an effect commits.

## Decision

### Identity is a property of the channel

A sandbox never sends a tenant identifier, subject identifier, or policy version.
No request message contains a field for any of them.

The node agent binds each workspace channel host-side to one tenant, subject, and workspace lease generation.
No message body selects tenant or subject authority.
Retired generations fail closed, including after revocation and lease handoff.
Outstanding effects keep their original audit owner.
Run correlation comes from trusted dispatch records, but is not a bot isolation boundary inside a shared guest.
Surviving guest code can influence later work under the same user's authority.
Brokers accept calls only through the current host-bound dispatch channel and enforce that dispatch's admitted ceiling.
This attributes a call to the accepted authority channel, not to a particular guest process.
Brokers check current user entitlements and never expose raw connector tokens.
Exact approved connector actions execute through the trusted approval service, not a reusable guest grant.

### The surface is narrow, fixed, and versioned

The operation set is a closed enumeration.
There is no generic execute, no path passthrough, no opaque provider call, and no
extensibility hook reachable from the guest.

Adding an operation is a decision record, not a code change.

The initial operation classes are file, tool, model, memory, and session history.
Every operation takes validated bounded arguments and returns bounded results.

### Deterministic policy decision

Every brokered operation receives one deterministic host policy decision before its effect begins.
The decision input binds the channel-derived tenant, subject, workspace, and generation to the trusted run and dispatch, the closed operation name and class, a canonical argument digest, any destination and audience, the run's frozen capability ceiling, the current restriction publication, the evaluation time, and every applicable policy revision.
The guest, model, connector, and policy reviewer cannot supply or replace any identity, generation, revision, ceiling, or evaluation time in that input.
The policy evaluator reads no ambient clock, network service, mutable global, model output, or provider response.
The same canonical input produces the same closed decision document and digest.
The document records `allow` or `deny`, stable reason codes, applicable obligation identifiers, policy input and result digests, absolute expiry, and the next required re-evaluation time.
An unknown field, unsupported operation class, missing input, stale revision, ownership conflict, invalid digest, expired result, or unresolved obligation produces `deny`.

An approval, alignment review, or human review satisfies only the exact obligation named by current policy.
It cannot grant an operation that the deterministic decision denies or widen the run's frozen ceiling.
The broker verifies each obligation receipt against the exact operation, arguments, destination, audience, owner, policy revision, and validity interval before recording an allowed decision.
Changing any bound field requires a new decision.
A retry may reuse a recorded decision only when its complete binding remains identical, its policy and authority remain current, and no narrower publication applies.

The policy evaluator is a trusted host application guard.
The broker remains the boundary that prevents an effect when the decision is absent or denied.
Recording a policy decision does not claim that an unmediated browser action was authorized or semantically audited.
Browser traffic remains governed by its separately approved egress boundary and supported mediation modes.

### Call discipline

Every broker call performs these steps in this order.

1. Resolve tenant, subject, and workspace generation from the channel and run correlation from trusted dispatch.
2. Verify the tenant epoch and current authority against an unexpired snapshot freshness lease.
3. Validate and canonicalize the closed operation request without performing its effect.
4. Reserve audit capacity for the policy decision and one terminal outcome.
5. Evaluate current restrictions, the frozen capability ceiling, quota eligibility, and applicable obligations as one deterministic policy input.
6. Durably record the exact policy decision and its binding digest.
7. Account the admitted quota and perform the effect only for an allowed decision.
8. Record the exact terminal outcome, including denial, cancellation, uncertainty, and error.

A failure at any step before the effect denies the call.
A failure after the effect still records the actual outcome.
An outcome is written even when the caller has disconnected or been destroyed.
Audit-capacity exhaustion rejects the request before policy evaluation and effect admission because no complete decision record can be promised.
The service exposes that condition through bounded operational telemetry without inventing an unreserved audit record.

### Broker ceilings and shared workspace authority

The capability set available to a run is fixed when the run is admitted.
A policy change during a run does not widen it.
A policy change that narrows authority denies the next affected call.

This limits each broker request but does not isolate successive runs in a persistent guest.
Current workspace egress permissions apply to browser traffic as specified in ADR 0008.

### No ambient authority

The broker holds provider credentials, file descriptors, and database handles.
None of these are ever passed to, named by, or derivable from the guest.
Results contain opaque references and safe metadata, never host paths, credentials, storage
identifiers, or another tenant's existence facts.

### Denials are uniform

An unknown operation, a policy-hidden operation, an unknown object, and another tenant's
object all produce the same public result.

## Consequences

The RPC surface becomes the primary audit and review artifact.
Its operation list defines brokered effects.
Guest-local operations and browser traffic have the separate scope and limitations in ADR 0008.

Each broker audit record now contains the immutable policy-decision binding and the exact terminal outcome.
This adds storage and policy-evaluation latency to every brokered call.
It also makes policy replay, omission, stale-revision use, and obligation bypass directly testable without treating policy code as an isolation boundary.

Serialization must be bounded and total.
Every message is parsed with explicit limits on size, depth, and node count before any
dispatch.
A parser defect here is reachable from a hostile guest, so the encoding must be simple and the
parser must be small.

The broker runs host-side and handles untrusted input from a possibly-compromised guest.
This is the strongest argument in the system for a memory-safe implementation language for
the node agent and broker layer, independent of the language used elsewhere.

Cancellation needs explicit handling.
A destroyed sandbox may leave an in-flight effect.
The audit obligation survives the caller.
Destroying a sandbox never discards a committed effect or its outcome record.

## Rejected defaults

- A tenant identifier in the request message, validated on receipt. Validation can be wrong;
  an absent field cannot.
- Treating a run channel as isolation between bots sharing a user workspace.
- A generic execute, eval, or passthrough operation.
- A guest-extensible operation registry or plugin surface.
- Passing a file descriptor, connection, or credential into the guest.
- Returning host paths or storage identifiers in results or errors.
- Distinguishing an unknown object from a forbidden object in a public response.
- Letting a policy change widen an active run's authority.
- Treating sandbox destruction as sufficient to abandon an audit obligation.
- Letting a model, reviewer, connector, or guest return the authoritative policy result.
- Evaluating policy after an effect and attaching the result retrospectively.
- Recording only a free-form explanation without the canonical decision input and digest.

## Open implementation decisions

- Wire encoding and its bounded parser.
- The exact operation list and per-operation argument and result schemas.
- Implementation language for the node agent and broker layer.
- Streaming semantics for model responses across the channel.
- Backpressure and per-run concurrency limits on the channel.
- Whether brokers run in the node agent process or a separate host process.
- The normalized policy schema and reason-code registry for each operation class.
- The storage service and retention class for policy-decision documents.
- Whether quota accounting shares the policy-decision transaction or uses a separately bound reservation.

## Required behavioral tests

- A guest cannot cause an effect on another tenant's resource by any message content.
- A guest cannot forge another user's channel or a retired workspace generation.
- A call using a retired workspace lease generation is rejected, including after wake or handoff.
- An effect admitted before its channel retired records its outcome under the original run.
- An unknown object, a forbidden object, and another tenant's object return identical
  public results.
- A malformed, oversized, or deeply nested message is rejected before dispatch and does not
  crash the broker.
- A policy change during a run does not widen the run's capability set.
- A narrowed policy denies the next affected call in that run.
- A committed effect records its terminal outcome after the sandbox is destroyed mid-call.
- A cancelled call records cancellation, not success and not silence.
- No result or error contains a host path, credential, or storage identifier.
- A guest cannot obtain connector tokens from the broker; browser credentials remain within their user workspace.
- The same canonical owner, authority, operation, arguments, destination, audience, time, and policy inputs produce byte-identical decisions and digests.
- Changing any decision input produces a different binding and requires a new decision.
- A missing, malformed, stale, expired, conflicting, or unknown policy input denies before the effect.
- A model, guest, reviewer, or connector cannot select a policy revision, waive an obligation, or turn a denial into an allow.
- Audit exhaustion prevents evaluation and effect admission without claiming a policy decision was recorded.
- A crash after the recorded allow and before the effect preserves the decision and does not create an unrecorded provider attempt.
- A crash after the effect begins records `confirmed`, `failed`, `cancelled`, or `unknown` against the same decision without performing the effect twice.
- A restrictive policy publication invalidates a reusable earlier allow before the next affected broker call.
- An unmediated browser action never appears as a deterministically authorized broker operation.
