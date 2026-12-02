# ADR 0036: Worker Observation Contract

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-10
- Decision owners: Model and agent maintainers, with evidence and security review

## Status review — 2026-10-23

The product owner accepted this record because the observation contract is built.
The guest sensor, the identity-free batch protocol, the host gap ledger, and gap-gated writes are in force.
The evidence-class field on an export is not built.
That export field is deferred.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Consolidated contract; ADR 0067 replaces conflicting lifecycle or transport details.
Retain the distinction between host-observed and guest-declared events in the shared broker and audit contract.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record defines what the platform observes about a worker, what each observation can establish, how observations are exported and linked to trusted host records, and what happens when collection fails.
It answers an internal issue from the 10 September 2026 direction review.
It amends the disabled-telemetry line of ADR 0024 (not in this repository) by stating what replaces telemetry for the initial Hermes profile, and it names the evidence classes that an export inherits.

It enables the initial bounded Hermes guest sensor but does not accept ADR 0024 or define the retention periods of ADR 0007.
It does not claim that any observation from inside a guest is trustworthy; it says the opposite and makes the gap visible.

## Context

ADR 0024 disables telemetry in the initial Hermes profile and nothing defines what replaces it.
[ADR 0003](0003-broker-rpc-contract.md) exposes audit-capacity exhaustion through bounded operational telemetry but does not define guest observation.
[ADR 0028](0028-tool-call-provenance-enforcement.md) already separates guest-declared records from host-observed ones for tool calls and provenance, and the v2 model protocol records host-executed tool results as host-observed.
The direction review's finding is that a compromised guest can disable a sensor or forge a report, and the platform cannot today report that a gap exists.
A dispatch record plus a shell history file is not an execution record, and reviewers will assume it is unless the contract says otherwise.

## Decision

### Three evidence classes

Every retained record about a worker belongs to exactly one class, and each class establishes only what its column says.

| Class | Examples | Establishes | Producer |
| --- | --- | --- | --- |
| Trusted service evidence | Admission, policy decision, approval receipt, worker generation, model request and usage, broker receipt, connector read with citation, audit reservation and outcome | What a trusted host service accepted, denied, performed, or confirmed | Host services under peer-credential admission, giving the outcome to the audit sink before the effect |
| Guest observation | Process start and exit, package change, file change under the workspace, browser navigation event, tool exit code, resource usage | What a sensor inside the guest reported, within the sensor's own limits and only while it was running | A guest sensor whose reports cross the authenticated guest channel |
| Retained content | Authorized input versions, command bodies, draft outputs, final artifacts, conversation chunks | What a reviewer can inspect or reproduce, under the retention class of ADR 0007 | The content and conversation services, host side |

A trusted service evidence record never restates a guest observation as fact.
A guest observation is stored with its class and never promoted, even when it agrees with host evidence.
Retained content is evidence of what existed, not of what ran.

### Guest observations are exported promptly and linked

A guest sensor reports over the same authenticated channel as the guest's other records, in bounded batches, at least once per model round and at worker stop.
The guest report carries the round, a monotonic sequence, and the sensor's own start time.
The guest report never names a generation, run, tenant, subject, or workspace.
The host obtains the generation and run from the authenticated channel and adds them to the durable batch.
The host turn event supplies the next sequence number so an authorized reconnect continues the generation's monotonic sequence without learning its identity.
The host records each batch as a guest-observation record linked to the run's trusted service evidence and rejects a report whose shape or sequence does not match the admitted worker.
An observation that arrives after the generation is fenced is recorded as late and linked, never merged into the live run.

### Collection gaps are explicit records

The host writes a collection-gap record whenever it can tell that observations are missing:

| Gap | Detection | Record |
| --- | --- | --- |
| Sensor never started | No first batch within the readiness budget after boot | `gap:absent` with the budget |
| Sequence break | A batch sequence skips one or more values | `gap:missing` with the missing range |
| Sensor silence | No batch for a full round or for the stop | `gap:silent` with the last sequence seen |
| Sensor stopped early | Guest reports the sensor exit, or the stop finds no final batch | `gap:stopped` with the last sequence |
| Channel lost | The guest channel closes before the final batch | `gap:channel` with the fence outcome |
| Report rejected | A batch fails validation or binding | `gap:rejected` with the reason class, never the payload |

A gap record is trusted service evidence: it states what the host did not receive.
The absence of a gap record is not a claim that the sensor observed everything; it is a claim that the host saw a consistent sequence.

### Action on collection failure by operation class

| Operation class | Action when a gap is open during the run |
| --- | --- |
| Model turn with no tool effects | Continue; record the gap |
| Guest-local tool under ADR 0024 | Continue; the tool result stays guest-declared, which it already was |
| Host-executed read, including browser read and connector read under ADR 0035 | Continue; host evidence is unaffected by guest gaps |
| Approved external write or cascading write | Deny new writes until the gap closes or the reviewer accepts the gap explicitly; the approval receipt records the gap |
| Persistent workspace promotion | Deny while a gap is open for the generation |

The gap does not revoke authority; policy and admission do that.
It withholds the effects whose review depends on knowing what ran.

### What a record is not

A dispatch record proves that a worker was admitted with a ceiling.
A shell history file is retained content and proves that text existed in a file.
Neither is an execution record.
An execution record for a guest command exists only as a guest observation with its gaps, plus the trusted service evidence of the broker calls the command made.
Documentation, an export when one exists, and the personal web home label each record with its class and never present a guest observation as a host finding.

### Export

An export, when one exists, carries the class as a field on every record and exports gap records as records, not as absences.
A tenant may filter classes for export but cannot relabel one.

## Consequences

- ADR 0024's disabled-telemetry line reads, after this record, as: guest telemetry is disabled and replaced by classed guest observations with explicit gaps; no guest observation is host evidence.
- The v2 guest channel gains one identity-free record type for observation reports and the host gains bound batches and gap detection per generation; both are model-lane work.
- The conversation history gains a per-turn summary of gaps beside its existing actions and sources.
- Persistent-worker promotion and external writes acquire a gap check, which the external-loop comparison must apply to both candidates.
- An export, when one exists, inherits the class field and the gap records.

## Rejected defaults

- Treating a guest sensor as a security boundary; it is a reporter that a compromised guest can silence, which is why silence is itself recorded.
- Filling gaps from retained content or from the dispatch record; that promotes weaker classes.
- Blocking every operation on any gap; read-only work whose evidence is host-side loses nothing from a guest gap.
- Exporting only successful observations; an export without gap records misrepresents coverage.

## Required behavioral tests

1. A malformed sensor report or an invalid sequence is rejected and produces a `gap:rejected` record with no payload.
2. The guest cannot name a generation or run, and the host binds every durable batch to the authenticated channel grant.
3. A skipped sequence produces `gap:missing` with the exact range, and a silent round produces `gap:silent`.
4. A batch arriving after the fence is recorded as late and does not change the run's records.
5. An approved external write is denied while a gap is open and admitted after the reviewer accepts the gap, with the receipt recording it.
6. History, and an export when one exists, show every record with its class, and a guest observation never appears in a trusted service evidence field.
7. A worker that never starts its sensor completes a read-only turn with a `gap:absent` record and no other change.

## Acceptance

Acceptance requires the observation batch record in the v2 protocol, gap detection in the broker with the seven tests above, and the class field on an export when one exists.
Acceptance enables the bounded lifecycle sensor for the initial ADR 0024 bot profile and requires exact-image qualification before that evidence applies.
