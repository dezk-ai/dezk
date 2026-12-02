# ADR 0028: Tool-Call Provenance Enforcement

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-09
- Decision owners: Product, runtime, connector, publication, and security maintainers

## Status review — 2026-10-23

The product owner accepted this record because provenance enforcement is built.
The closed provenance classes, accumulated source labels, and digest binding are in force at connector writes, publication, and browser results.
Host browser results receive source records.
An internal issue can merge the provenance stores.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
External write and publication enforcement remains required whenever those operations are enabled; broader activation is deferred.
Apply provenance checks at enabled connector writes and publication; ordinary guest-local file operations introduce no new broker gate and cannot erase labels.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Historical model-input applicability — 2026-09-21

ADR 0085 (not in this repository) clarifies acquisition revisions for conservative unknown-access model-input history.
Older acquisition records remain immutable evidence; current policy and exact consent still authorize each disclosure.
Other source classes and access labels retain their existing revision checks.

## Scope

This record defines provenance enforcement at tool-call time for connector writes and platform publication.
It adds closed provenance-sensitive operation classes under [ADR 0003](0003-broker-rpc-contract.md).
It preserves the workspace-wide accumulation and consent rules in ADR 0008 (not in this repository).
It refines the connector taint requirements in ADR 0004 (not in this repository) and the publication checks in ADR 0007 (not in this repository).
It does not change connector credentials, provider quota accounting, or workspace isolation.
It does not mediate or semantically authorize browser actions, browser uploads, arbitrary guest networking, or effects performed with browser credentials.
It does not qualify a production connector or publication transport.

## Context

ADR 0008 requires the host to accumulate provenance for everything made available to a persistent workspace.
Unknown browser content carries unknown-access provenance and requires consent before shared platform publication.
Connector reads, private history, guest tool output, and retained workspace state can all contribute to a later outbound action.
A destination allowlist and a valid connector grant do not establish that the contributing content may be sent to that destination or audience.
ADR 0003 now requires a deterministic policy decision before every brokered effect.
The policy decision needs a closed provenance input so a guest or model cannot omit a sensitive source, relabel unknown content, or replay approval against changed output.

## Decision

### Closed operation classes

The provenance-sensitive ADR 0003 connector operation classes are `connector-write-reversible`, `connector-write-irreversible`, and `connector-write-cascading`.
Each connector manifest operation remains bound to exactly one ADR 0004 effect class named `read`, `write-reversible`, `write-irreversible`, or `write-cascading`.
The broker maps each write effect class to its same-suffix provenance-sensitive operation class and maps `read` to the non-writing `connector-read` class.
The provenance-sensitive publication classes are `publication-private` and `publication-shared`.
`publication-private` delivers only to the channel-bound subject through a private platform surface.
`publication-shared` delivers to one explicit room, recipient set, external address set, or other normalized audience.
These classes are policy classes and do not create a generic connector call, arbitrary endpoint, or publication passthrough.
Every concrete operation name, argument schema, destination schema, result schema, and effect class remains closed and versioned by its owning broker.
An unknown class, missing manifest binding, conflicting class, or operation-to-class mismatch denies the call.
Connector reads do not perform an external write, but their returned records add provenance before later writes or publications are considered.

### Accumulated provenance

The host assigns each admitted source an immutable source record before making its content available to the workspace or model session.
A source record binds a source identifier, owner, source class, access label, acquisition operation, acquisition time, policy revisions, and a canonical content or artifact digest.
The closed access labels are subject-private, audience-authorized, public, and unknown-access.
A subject-private label names exactly one channel-bound tenant and subject.
An audience-authorized label names one normalized audience scope and the policy revision that authorized it.
A public label requires authenticated public-source classification and never follows from guest or model assertion.
Unknown browser content, guest-produced content, and content whose source record is missing or invalid are unknown-access.
Derived content accumulates the union of the labels and source identifiers that contributed to it.
Another bot, another run, a copied file, a tool result, summarization, and model transformation do not remove accumulated labels.
The initial implementation uses all accumulated workspace provenance when it cannot prove a smaller complete dependency set through qualified host observation.
A guest-declared dependency set may add sources and cannot remove host-observed or workspace-accumulated sources.
Reset may clear provenance only under ADR 0008 after retained artifacts are accounted for.

### Canonical provenance binding

The host canonicalizes the complete contributing source-record set in source-identifier order and hashes it as the provenance digest.
The canonical set rejects duplicate identifiers, conflicting records, unknown fields, invalid digests, unsupported labels, cross-owner records, and records from a future policy revision.
The payload digest covers the exact canonical outbound content and every attachment or structured field that the effect can disclose.
The policy input binds the payload digest and provenance digest to the channel-derived owner, workspace generation, run, dispatch, concrete operation, operation class, destination, audience, frozen capability ceiling, current restrictions, evaluation time, and policy revisions required by ADR 0003.
Changing the payload, contributing source set, operation, class, destination, audience, owner, generation, or applicable revision requires a new decision.
Neither a model-produced digest nor a guest-produced provenance record is authoritative.

### Destination and audience enforcement

A connector-write destination is a normalized closed object that identifies the connector registration, provider account, provider operation, endpoint class, and every recipient or target object exposed by the operation.
A publication destination is a normalized closed platform or adapter destination plus its exact audience membership revision.
An omitted, wildcard, dynamically expanded, unresolved, or unsupported destination or audience denies the call.
Every contributing label must authorize the exact destination and audience under current policy.
Subject-private content may be delivered privately to the same channel-bound subject when all other current authority checks pass.
Subject-private content does not authorize a connector write or shared publication by itself.
Audience-authorized content may be delivered only within its recorded audience scope unless a new exact consent permits the wider destination.
Public content remains subject to tenant destination policy, capability ceilings, connector grants, approvals, budgets, and audit capacity.
Unknown-access content requires an explicit current user consent receipt for connector writes and shared publication.
The consent receipt binds the exact owner, payload digest, provenance digest, operation, destination, audience, policy revisions, and expiry.
Consent for one payload or audience cannot authorize another payload, recipient, connector account, or later accumulated source.
Consent cannot override a deterministic denial, tenant restriction, missing capability, required approval, required reviewer, or credential rule.

### Decision, approval, and reviewer interaction

The deterministic ADR 0003 policy decision evaluates provenance before the effect begins.
The decision records separate obligations for provenance consent, action approval, alignment review, and any connector-specific control.
A human action approval confirms only the exact proposed effect and does not relabel its sources or imply provenance consent.
A provenance consent confirms only the exact disclosure described by its receipt and does not approve an irreversible or cascading action.
An alignment reviewer may advise or satisfy its named policy obligation and cannot change labels, destinations, audiences, payload bytes, or authoritative policy results.
A missing required consent, approval, or reviewer result denies the operation.
Each receipt is verified against the same owner, operation, payload digest, provenance digest, destination, audience, policy revisions, and validity interval before admission.

### Durable records and outcomes

Audit capacity for the decision and one terminal outcome is reserved before policy evaluation.
The host records the canonical provenance input, payload digest, provenance digest, decision digest, obligations, and verified receipt digests before invoking a connector or publication adapter.
Raw source bodies are retained only when their existing declared retention class requires them.
The provenance record itself contains labels and digests and does not create a new right to read source content.
A guest-requested tool call is recorded as guest-declared until the host validates and observes it on the authenticated channel.
A validated broker request and its proposed payload, destination, and audience are host-observed records.
Host observation proves receipt and validation and does not prove an external effect or delivery.
Connector and publication adapters record `confirmed`, `failed`, `cancelled`, or `unknown` as the terminal outcome under the same decision binding.
Only authenticated provider or destination evidence that satisfies the operation contract produces `confirmed`.
A platform acceptance acknowledgement may confirm platform publication and does not prove that every human read the content.

### Failure, replay, and restriction changes

Malformed or oversized provenance, unavailable source records, unavailable current policy, audit exhaustion, digest conflict, and unresolved audience membership deny before the external effect.
A restrictive publication invalidates an earlier reusable allow before the next affected call.
An exact retry may reuse a recorded decision only while every bound authority and policy input remains current.
A retry of a terminal effect returns the retained terminal record without invoking the adapter again.
A crash after decision persistence and before effect admission retains a reviewed record that must pass current provenance and authority checks before its first attempt.
A crash or timeout after an effect may have begun records or preserves `unknown` and never silently repeats the effect.
Provider-side idempotency and bounded reconciliation follow ADR 0004 and cannot substitute for provenance admission.
A changed payload, provenance set, destination, audience, operation class, approval, reviewer result, or consent is a conflicting replay rather than a new version of the old request.
Cancellation and guest destruction do not discard the original owner, decision, or terminal-outcome obligation.

### Control classification and browser exclusion

Provenance collection, canonicalization, label resolution, consent verification, and deterministic policy evaluation are trusted host application guards.
The connector and publication brokers are boundaries because they refuse to invoke their adapters without the exact recorded allow and obligations.
Provider APIs, platform delivery adapters, and their authenticated receipts define what can be reported as confirmed.
No operating-system boundary can infer the semantic content, audience, or downstream effect of encrypted browser traffic.
Browser egress remains governed by ADR 0008 and its destination controls, mandatory mediation rules, and explicit limitations.
An observed browser command, upload, click, or network connection never appears as a provenance-authorized connector write or platform publication.

## Consequences

Outbound connector and publication calls become reproducibly bound to the content and source access that produced them.
Persistent mixed-access workspaces will require consent more often because the initial conservative dependency rule uses all accumulated provenance.
Precise host-observed dependency tracking may reduce that friction later only after separate qualification proves that omitted sources could not contribute.
Provenance metadata and decision records add storage, hashing, policy-evaluation, and consent-revalidation cost.
The design preserves private answers while preventing unknown-access content from silently crossing into a shared or connector destination.
This record does not expand optional raw-content capture under ADR 0007.

## Rejected defaults

- Trusting the guest or model to list the sources that matter.
- Clearing provenance on run completion, bot change, file copy, summarization, or model transformation.
- Treating a connector grant, destination allowlist, action approval, or alignment pass as provenance consent.
- Applying consent to a mutable draft, wildcard audience, connector account, or destination family.
- Hashing only visible text while excluding attachments, structured fields, or other disclosed payload parts.
- Recording a tool call as confirmed when the host has only received or forwarded it.
- Retrying an unknown connector write or publication because provenance remains allowed.
- Claiming that browser egress controls provide semantic provenance enforcement.

## Open implementation decisions

- Select the canonical source-record and provenance-set encoding and its byte and entry limits.
- Select whether the accumulated set uses a sorted digest list, Merkle accumulator, or another replay-stable authenticated structure.
- Define the normalized destination schemas for the first connector and first publication adapter.
- Define exact audience-scope comparison for rooms, recipient sets, external addresses, and membership changes.
- Define the user experience, expiry, withdrawal, and retention class for exact provenance consent.
- Define which private tool outputs receive subject-private labels and which remain unknown-access.
- Decide whether any qualified host dependency tracker can narrow the initial workspace-wide provenance set.
- Define safe reconciliation evidence for the first publication adapter and connector provider.

## Required behavioral tests

1. Reject a connector write and shared publication when any contributing source record is missing, malformed, cross-owner, conflicting, or unknown-access without exact consent.
2. Permit an otherwise authorized subject-private response to return privately to the same subject without granting shared publication or connector write.
3. Reject a guest or model attempt to omit an accumulated browser, connector-read, history, tool-result, or guest-produced source.
4. Preserve accumulated provenance across restart, run change, bot change, file copy, summarization, and model transformation.
5. Produce byte-identical provenance and decision digests for the same canonical inputs regardless of input order.
6. Require a new decision when payload bytes, attachments, sources, operation, class, destination, audience, owner, generation, consent, approval, reviewer result, or policy revision changes.
7. Reject wildcard, unresolved, stale-membership, dynamically expanded, and schema-invalid destinations or audiences before adapter invocation.
8. Prove that consent for one payload, connector account, recipient, room membership revision, or expiry cannot authorize another.
9. Prove that approval, alignment review, public-source classification, and provenance consent satisfy only their separately named obligations.
10. Record guest-declared, host-observed, and confirmed states distinctly through request receipt, adapter invocation, and terminal outcome.
11. Crash before and after decision persistence and adapter invocation without losing the outcome obligation or repeating an unknown effect.
12. Return an exact retained terminal replay without another adapter call and reject every conflicting replay.
13. Apply a narrowing restriction before the next affected write or publication while never widening an active run.
14. Exercise two subjects in one tenant and one subject in another against forged source, destination, audience, consent, approval, and replay records.
15. Verify that no browser command or network observation is represented as a provenance-authorized connector write or publication.
16. Verify that provenance records do not retain raw source bodies when their existing retention class excludes them.
