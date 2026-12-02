# ADR 0010: Workspace Lifecycle, Storage, Dispatch, and Browser Control

- Status: Accepted
- Date: 2026-09-07
- Decision owners: Runtime, security, storage, and product maintainers

ADR 0059 (not in this repository) amends the initial milestone scope.
The open edition uses authenticated disk recovery and cold boot.
Memory hibernation and resume: Dezk Enterprise covers this part; it is not in this repository.


In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Amendment: private login handoff removed — 2026-11-14

- Decision owner: Product owner

The private login handoff below was never built into the product.
No page control or host path opened a `private-login` window, and no caller used the exclusive-entry gate.
Members sign in to a site on their own desktop with Use computer.
The guardian no longer accepts the `private-login` mode, and the `require_exclusive` gate is removed.
The text below that names a private login handoff is historical.
It does not describe a current control.

## Current rules

This section gives the rules of this record as amended on 2026-09-14 by ADR 0034 and ADR 0058, on 2026-09-15 by ADR 0059, on 2026-09-16 by ADR 0067, by ADR 0055, and on 2026-10-23 by the ADR 0067 deferred expansion correction.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- Every protected object has an immutable tenant owner and an explicit access class: `subject-private`, `room-published`, `tenant-administrative`, or `operator-operational`.
- An opaque object identifier is a locator and never establishes authority.
- Trusted context supplies tenant, subject, room, and operator identity, and ownership checks run before an existence result.
- Tenant membership alone does not grant access to subject-private execution content.
- A subject-private object becomes visible to a room only through a new room-published object, and publication does not change the source owner or ACL.
- One immutable `workspace_id` maps to one immutable tenant and subject pair.
- The control plane owns desired lifecycle state, and the coordinator owns observed state, the active generation, and attachment status.
- Each state-changing command has a stable command identifier and an expected prior revision, and retries are idempotent.
- Trusted storage code authenticates disk manifests, and the guest cannot supply or change ownership fields.
- Each workspace has a distinct data-encryption key reference, and the control plane stores no usable workspace key material.
- The staged stable states are `absent`, `stopped`, `awake`, `suspended`, and `deleted`.
- The recovery path is authenticated disk recovery and cold boot.
- Stop, suspend, repair system, reset, and delete have the distinct effects that the lifecycle table gives.
- ADR 0055 governs the system-repair operation.
- Hold and release hold: Dezk Enterprise covers this part; it is not in this repository.
- Suspension is not reported as enforced until every required acknowledgement arrives.
- At most one workspace generation is active, and storage, brokers, dispatch, and egress reject retired, missing, expired, or conflicting generations.
- Availability yields to single-writer safety when fencing is uncertain.
- One node fence result covers local retirement of the exact generation.
- Viewer expiry and dispatch expiry close their channels and do not stop an otherwise valid VM.
- The generation policy persists across bot turns and viewer reconnects.
- The staged profile runs one bot dispatch at a time and keeps exclusive interactive desktop control, and it can reuse a valid generation between admitted channels.
- One bot beside the open desktop is active under ADR 0047 and ADR 0110, and several simultaneous bot runs stay deferred.
- The trusted scheduler creates the `dispatch_id` and binds its ownership fields, and the guest supplies none of them.
- Broker calls are accepted only for the current dispatch, and the host records the accepted channel, not the guest process that made the call.
- An approval binds an exact operation and is single-use, and resume uses the original ceiling intersected with current restrictions.
- Browser destination policy is enforced outside the guest and governs reachability, not the meaning of website actions.
- The browser support matrix gives what each browser mode enforces, observes, and does not support.
- Private login handoff is an application guard and does not isolate the user from code retained in the workspace.
- Generic browser automation is never called read-only, and browser-derived content has unknown provenance unless a qualified integration gives stronger evidence.
- Scripts and alternate protocols follow the same destination policy as the browser.
- Workspace fencing does not cancel an external effect that already committed, and unknown outcomes are reconciled and never blindly repeated.
- M1 requires the local foundation items of the acceptance checklist, and the other items stay at their activation or release gates under ADR 0058.
- Requirements for deferred capabilities apply only when those capabilities are explicitly activated and qualified.

This section does not cover the production placement profile.
The text below cites ADR 0027 for it, ADR 0027 is Withdrawn, and ADR 0067 and ADR 0153 state the current placement rules.
It does not cover the full object table, the restart reconciliation order, open implementation decisions, or required tests.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
Viewer and dispatch expiry close their channels rather than an otherwise valid VM; generation policy persists across turns, disk recovery cold boots, and one node fence result covers local retirement.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record defines the M1 contract for persistent user workspace ownership, storage authorization, lifecycle recovery, dispatch attribution, and browser modes.
It resolves the design gaps in documentation review findings R01, R02, R04, and R05.
It refines ADRs 0003, 0007, 0008, and 0009 without changing their individual acceptance status.
It does not select a microVM provider, browser implementation, database engine, cryptographic service, or numerical service target.
It does not define connector operation schemas, room publication internals, or the final multi-node placement design.

## Context

Each user has a persistent computer shared by all of their bots.
Different users require isolation even when they belong to the same organization.
Tenant-private data-plane storage alone does not establish which user may access an object.
Persistent guests also make exact bot attribution impossible after guest compromise.

Workspace suspension, reset, and deletion have different security and recovery effects.
A durable state machine is required so a crash cannot create two writers or report a request as enforced.

The browser is useful precisely because it can use ordinary websites and persistent login sessions.
That same flexibility prevents a generic firewall or browser driver from proving the semantics of every action.
The supported modes must state which controls are enforced and which evidence is merely observed.

## Decision

### Ownership model

Every protected object has an immutable tenant owner and an explicit access class.
An opaque object identifier is a locator and never establishes authority.
Trusted context supplies tenant, subject, room, and operator identity.
Object lookup applies ownership and access checks before returning existence information.

The initial access classes are `subject-private`, `room-published`, `tenant-administrative`, and `operator-operational`.
New access classes require a decision because they change the authorization model.

| Object | Physical scope | Authorization owner | Access rule |
| --- | --- | --- | --- |
| Workspace disk | Separate per workspace | Tenant and subject | Only the owning subject's currently fenced workspace generation may attach it |
| Writable system overlay and installed guest software | Workspace disk | Tenant and subject | Only the owning subject's compatible current workspace generation may attach it |
| Browser profile, cookies, downloads, and recordings | Workspace disk or subject-owned artifact storage | Tenant and subject | Subject-private; no manager or ordinary administrator content access |
| Private session history and run result | Tenant data-plane store | Tenant and subject | Only the owning subject may read content |
| Task directory and temporary artifact | Workspace disk | Tenant, subject, and dispatch | Guest organization only; it is not isolation from other bots in the workspace |
| Retained file or artifact | Tenant file storage or workspace disk | Tenant and subject, plus provenance | Subject-private until an explicit publication creates a separately authorized object |
| Bot definition and version | Control-plane metadata | Tenant and bot owner | Visibility grants invocation or management rights; it grants no execution authority |
| Schedule | Control-plane metadata | Tenant and schedule owner | Firing reconstructs the stored owner and current authority |
| Room definition and membership | Control-plane metadata | Tenant and room | Administration follows room roles and published membership revisions |
| Room post and room history | Tenant data-plane store | Tenant, room, and per-post audience | Current room membership does not widen a restricted historical audience |
| Retrieval scope and candidate | Tenant retrieval store | Tenant and source-derived scope | Only held scopes may be queried; live provider revalidation remains authoritative |
| Connector grant status | Connector service | Tenant and subject | Only that subject's runs may use the grant; raw tokens never enter Django or the guest |
| Provisioning and lifecycle command | Control-plane metadata | Tenant and target subject | Authorized customer or operator command with actor identity, reason, and audit acknowledgement |

A subject-private object may become visible to a room only through a new room-published object bound to exact content and audience.
Publication does not change the owner or ACL of the source object.
Deleting or moving a guest file does not erase retained provenance or published copies.

Tenant-wide administrative metadata may be shared inside the control plane when its role permits it.
Tenant membership alone does not grant access to subject-private execution content.
Operators use operator context and never become the target subject.

### Workspace identity and durable records

One immutable `workspace_id` maps to one immutable `(tenant_id, subject_id)` pair.
The control plane owns desired lifecycle state and provisioning intent.
The workspace coordinator owns observed runtime state, the active lease generation, and attachment status.
The data-plane storage catalog owns disk ownership metadata.

A workspace record contains opaque identifiers, desired state, observed state, image revision, disk generation, authority revision, and last reconciliation result.
It contains no browser credential or tenant content.
Every state-changing command has a stable command identifier and expected prior revision.
Retries with the same command identifier are idempotent.
Conflicting commands serialize through revision checks rather than last-write-wins updates.

Disk manifests bind workspace, tenant, subject, image revision, immutable lower-image digest, writable-overlay format, disk generation, encryption-key reference, creation event, and integrity metadata.
The manifest is authenticated by trusted storage code.
The guest cannot supply or modify ownership fields.
Snapshot restore and selected file restoration: Dezk Enterprise covers this part; it is not in this repository.

Each workspace has a distinct data-encryption key reference.
The data plane can use that key only while acting for the bound workspace lifecycle operation.
The control plane stores no usable workspace key material.
Deletion cryptographically retires the workspace key and schedules all replicas for physical reclamation under the declared retention policy.
Backup retention and proof of erasure: Dezk Enterprise covers this part; it is not in this repository.

### Desired and observed lifecycle

The control plane requests a desired state.
The coordinator reports observed states and evidence.
The customer interface never collapses these into one status.

The staged stable observed states are `absent`, `stopped`, `awake`, `suspended`, and `deleted`.
The transitional states are `provisioning`, `waking`, `stopping`, `suspending`, `resetting`, `deleting`, and `recovering`.
`failed` records a terminal attempt outcome while preserving the last verified stable state.

| Request | Required starting evidence | Commit point | Resulting stable state | Crash recovery rule |
| --- | --- | --- | --- | --- |
| Provision | No live workspace for the identity | Owned disk manifest and catalog record are durable | `stopped` | Reconcile by command ID; remove or adopt only resources with the exact ownership manifest |
| Wake | Valid authority, owned disk, no active conflicting lease | New fenced lease is durable and storage, broker, and egress accept only its generation | `awake` | Revoke incomplete generation and retry with a newer generation |
| Hibernate | Dezk Enterprise covers this part; it is not in this repository. | | | |
| Stop | Any nondeleted state | Dispatch, broker, and egress fencing is confirmed before compute release | `stopped` | Continue fencing until all boundaries confirm or the authority lease expires |
| Suspend | Any nondeleted state | Execution, brokers, egress, triggers, and connector use are fenced | `suspended` | Remain requested or recovering until every required acknowledgement arrives; never report enforcement early |
| Repair system | `stopped` or `suspended`, with no active lease | A fresh compatible overlay manifest is durable and the replacement generation reaches readiness while authenticated home data remains owner-bound | Prior `stopped` or `suspended` state | Reconcile by stable command ID; retain the fenced predecessor until the successor commit point and never activate both |
| Reset | `stopped` or `suspended`, with no active lease | The old disk is unreachable and a fresh owned disk generation is durable | Previous desired state, without restored sessions | Never reattach an old generation |
| Delete | `stopped` or `suspended`, after retention authorization | Keys are retired, identifiers tombstoned, and future attachment is denied | `deleted` | Resume reclamation idempotently; tombstone prevents reprovisioning from adopting old storage |
| Hold and release hold | Dezk Enterprise covers this part; it is not in this repository. | | | |

Hibernation: Dezk Enterprise covers this part; it is not in this repository.
Stopping releases compute and network access but preserves durable state.
Suspension also stops triggers and connector use under the published bound.
Reset removes guest execution state and browser sessions but does not delete independent control-plane, audit, or retained tenant records.
[ADR 0055](0055-persistent-guest-package-installation.md) adds a system-repair operation that replaces the writable system overlay while preserving verified home data and leaves full reset semantics unchanged.
Deletion follows retention policy.

Provider-session revocation is a separate best-effort workflow with explicit `pending`, `confirmed`, `failed`, or `unsupported` outcomes.
Workspace suspension prevents platform use even if a remote provider session cannot be invalidated.
The interface does not claim remote logout merely because local cookies were deleted.

### Lease generation and fencing

At most one workspace lease generation is active.
The durable lease authority issues a monotonically increasing generation for each ownership acquisition.
Time expiry limits a holder; generation fencing prevents an old holder from regaining access after a newer holder exists.

Storage attachment, broker channels, guest dispatch, egress policy, and lifecycle acknowledgements all carry the host-bound workspace generation.
Each enforcing component rejects retired, missing, expired, or conflicting generations.
The guest never selects tenant, subject, workspace, or lease generation in a request body.
Closing a network namespace is insufficient by itself; existing connections and boundary state are tied to the retired generation and terminated.

M1 keeps all work for one tenant on one lease holder as required by the current architecture.
The workspace lease remains separately represented so the contract survives future independent placement.
Node loss enters `recovering` until lease expiry or positive fencing evidence permits a newer generation.
Availability yields to single-writer safety when fencing state is uncertain.

The placement profile of ADR 0027: Dezk Enterprise covers this part; it is not in this repository.
The local M1 provider and its existing evidence retain the single-host contract in this record.
[ADR 0047](0047-concurrent-desktop-and-bot-dispatch-channels.md) retains a deferred coexistence profile.
ADR 0067 selects one bot dispatch and exclusive interactive desktop control while allowing generation reuse between their admitted channels.

### Dispatch identity and broker calls

The trusted scheduler creates an opaque `dispatch_id` for one admitted run segment.
The host binds it to tenant, subject, workspace generation, bot version, admitted capability ceiling, provenance seed, quota reservation, and audit reservation.
The guest does not supply any of those ownership fields.

The initial profile permits one active platform dispatch at a time in a workspace.
This includes browser, script, model, and connector work, not only browser mutation.
Serial dispatch avoids simultaneous run ceilings inside a guest that provides no hostile-process isolation.
Approval parking ends the active dispatch and releases the workspace for other work.
Resume creates a new dispatch segment under the original ceiling intersected with current restrictions.

The node exposes broker access only for the current dispatch generation.
Calls without an active dispatch, calls after retirement, and calls on a prior generation fail closed.
The host attributes accepted calls to the active dispatch and records that fact.
This proves which host-issued authority channel accepted the call.
It does not prove which bot process originated the call because retained malicious code in the shared guest may use a later active channel.

No dispatch can exceed its admitted ceiling.
A malicious prior task may exploit authority legitimately available to a later active dispatch in the same user workspace.
The product contains that risk at the user boundary and does not describe bot or run attribution as tamper-proof.
Workspace reset is the containment operation for suspected persistent guest compromise.

An approval binds tenant, subject, exact operation and arguments, destination, dispatch lineage, policy ceiling, expiry, and a single-use nonce.
The trusted approval service consumes it and invokes the exact brokered effect.
The guest never receives a reusable approval capability.
Resume rechecks current authority and preserves the original ceiling.

### Browser support matrix

Browser destination policy is enforced outside the guest.
It governs reachability rather than the meaning of website actions.
All enabled browser modes inherit DNS, redirect, protocol, private-address, connection-reuse, and lease-expiry enforcement.

An awake workspace has one host-enforced generation policy whose allowed destinations persist across bot turns and viewer reconnects.
Viewer tickets and dispatch grants have independent lifetimes and cannot extend generation authority.
The host can identify the generation policy that permitted traffic but cannot prove which guest process generated it.
Persistent guest code can use destinations currently available to that workspace.

| Mode | Intended use | Enforced | Observed | Unsupported or denied |
| --- | --- | --- | --- | --- |
| Private login handoff | User signs in, completes MFA, or performs sensitive setup | Exclusive access window, user and destination binding, host egress, dispatch pause, bounded duration | Window start/end, destinations, workspace generation | No claim that persistent guest code cannot observe or act through the logged-in profile; secrets must not pass through model chat |
| User interactive browser | User directly uses their cloud computer | Exclusive access window, workspace ownership, destination egress, lifecycle fencing | Window metadata and network metadata according to retention policy | No proof that all traffic came from the user; no bot-action approval, semantic action classification, or exact external outcome claim |
| General automated browser | Bot reads or acts on an allowed website | Current user entitlement, active dispatch, destination egress, resource and time bounds | Dispatched commands, available browser artifacts, and network metadata | Denied for destinations where every bot write requires mandatory approval, exact outcome audit, or guaranteed publication control |
| Qualified mediated operation | Platform performs a declared semantic operation | Exact schema, current authority, approval when required, destination, idempotency, and audit through a broker or separately qualified mediation boundary | Exact request and confirmed, partial, or unknown outcome | No generic website capability; each operation and bypass analysis requires qualification |
| Connector operation | Platform API integration outside the guest | Per-user grant, declared operation/effect class, policy, approval, quota, idempotency, and audit | Exact broker request and provider outcome when knowable | Does not reuse browser cookies or imply browser-site denial unless egress policy also denies it |

Private login handoff pauses platform dispatch and gives the user an exclusive interface, but this is an application guard.
It does not isolate the user from code already retained inside their workspace.
The product warns the user and offers reset before login when compromise is suspected.

Generic browser automation cannot be honestly labeled read-only.
An HTTP read may mutate server state, loaded JavaScript may act, and cookies may authorize writes.
A destination permitted to general automation is therefore a grant of unmediated website use within destination and resource limits.
The company interface states this consequence.

Downloads remain inside the user workspace or enter subject-private artifact storage through a broker.
Browser-derived content receives unknown-access provenance unless a qualified integration supplies stronger source identity and access evidence.
Unknown provenance prevents automatic shared publication under ADR 0007.

Browser command logs and optional recordings support investigation but do not establish exact downstream effects.
Recordings are subject-private content with explicit retention.
Credentials, password fields, and declared sensitive regions require masking where the implementation can enforce it.
If reliable masking cannot be qualified, recording is disabled during login and sensitive entry.

Direct HTTP from scripts follows the same destination policy as the browser.
A destination denied to general browser automation is also denied to scripts and alternate protocols.
A required mediated action is useful only if direct website and API alternatives are closed at the egress boundary.

### Recovery and outstanding effects

Workspace fencing does not cancel an external effect that already crossed its commit point.
Broker and delivery services retain durable effect state independently of guest and workspace lifetime.
They finish recording confirmed, failed, partial, or unknown outcomes after the dispatch or workspace stops.
Unknown outcomes are reconciled where the provider exposes safe status lookup and are never blindly repeated.

On coordinator restart, reconciliation proceeds in this order.

1. Establish current durable tenant and workspace lease ownership.
2. Fence every unproven prior generation at storage, brokers, and egress.
3. Reconcile lifecycle commands and attachment manifests.
4. Reconcile outstanding broker, approval, and delivery effects without replaying guest execution.
5. Restore only authenticated storage belonging to the same workspace identity.
6. Validate current authority and desired state before waking or accepting a dispatch.

A guest checkpoint is never proof that an effect committed or that the guest is quiescent.
Recovery may resume durable orchestration state, but it does not replay an uncommitted browser gesture as though it were idempotent.

### M1 acceptance checklist

ADR 0058 (not in this repository) amends the milestone assignment of this checklist.
M1 requires its local foundation obligations on the declared synthetic profile.
The complete product retains every item below at its named activation or release gate.
Deferred features remain unavailable, and every component enabled in the M1 profile retains its full security and recovery obligations.
The exit audit (not in this repository) maps split rows without upgrading historical evidence.

- Provision two subjects in one tenant and one subject in another tenant with independent disks, browser profiles, channels, and keys.
- Deny guessed and swapped object identifiers across tenants and between subjects of the same tenant with indistinguishable public results.
- Demonstrate that bot sharing transfers only a definition and invokes the recipient's workspace and accounts.
- Prove storage, broker, dispatch, and egress rejection for stale and conflicting workspace generations.
- Kill the coordinator during every lifecycle transition and show deterministic reconciliation without two writers or cross-owner attachment.
- Exercise wake after node loss, failed compute release, and delayed fencing acknowledgement.
- Show lifecycle requests, progress, failures, and recovery outcomes honestly using this record's workspace states.
  Authority publication uses ADR 0011's canonical stages and does not substitute for provider lifecycle evidence.
- Suspend an awake workspace and close dispatch, new broker calls, existing network connections, schedules, and connector use within the chosen deadline.
- Reset a workspace and prove that browser sessions and old execution state do not return.
- Repair a customized guest system and prove the old overlay cannot return while verified home data remains bound to the same owner.
- Install guest software for two subjects in one tenant and one subject in another tenant and prove no overlay can be attached, listed, or inferred by a different subject.
- Delete a workspace and prove tombstoned identifiers and retired keys cannot attach retained replicas through supported interfaces.
- Run private login handoff, direct user browsing, general automation, a download, and one qualified mediated operation against controlled fixtures.
- Attempt browser, redirect, DNS, script HTTP, alternate protocol, private-address, and existing-connection bypasses for a denied destination.
- Demonstrate that a mandatory mediated operation has no enabled unmediated route to the same destination.
- Verify that browser-derived unknown provenance blocks unattended shared publication.
- Show that calls without an active dispatch and calls after dispatch retirement are denied.
- Demonstrate that one active dispatch cannot exceed its frozen ceiling and that approval resume intersects it with current restrictions.
- Record the attribution limitation by showing that host records identify the accepted dispatch channel without claiming which guest process called it.
- Crash after an external effect commit and preserve its terminal or unknown outcome without duplicate execution.
- Measure cold provisioning, warm wake, reset, suspension, and scheduled wake bursts at p50, p95, and p99.
- Publish per-workspace awake memory, idle durable storage, CPU and I/O contention, failure rates, and the tested host capacity.

## Consequences

Subject ownership now applies inside each tenant's physically separate data-plane storage.
The state machine favors safety over wake availability whenever fencing cannot be proven.
One active dispatch per workspace reduces initial concurrency but gives each broker call one unambiguous host-issued ceiling.
It still does not create bot isolation or trustworthy process attribution inside a compromised guest.

The browser remains useful for ordinary governed website work.
Customers must explicitly allow general automation at a destination when semantic enforcement is unavailable.
Mandatory approvals and exact audit guarantees narrow those destinations to qualified mediated operations.
Private login handoff improves usability but does not neutralize retained malicious guest code.

Per-workspace disks, key references, and reconciliation records scale with provisioned users.
Compute scales with awake users under admission limits.
Lifecycle correctness and recovery add control-path work that must be measured before choosing cache sizes.

## Rejected defaults

- Treating tenant-private storage as sufficient authorization between users in one tenant.
- Treating object IDs, guest paths, or guest-supplied owner fields as authorization.
- Reassigning an existing disk to another subject after deprovisioning.
- Using time expiry without generation fencing for single-writer safety.
- Reporting suspension as enforced when only the control-plane request is durable.
- Concurrent dispatches with different ceilings inside the initial shared guest profile.
- Claiming exact bot attribution from a channel accessible to all code in one persistent workspace.
- Calling generic browser automation read-only or semantically approved.
- Assuming a paused dispatcher makes private login safe from persistent guest code.
- Recording browser commands as proof of provider-side outcomes.
- Replaying browser gestures after a crash without operation-specific idempotency.
- Allowing a script or alternate protocol to reach a destination denied to the browser.

## Open implementation decisions

- MicroVM provider, disk format, manifest encoding, and qualified image compatibility rules.
  Accepted ADR 0015 defines key handling; the concrete service and deployment qualification remain open.
- Exact lifecycle command schema, reconciliation transport, and provider-session revocation procedures.
- Browser engine, remote display transport, automation interface, masking capability, and retained recording policy.
- The first destinations approved for general automation and the first qualified mediated operation.
- Whether later concurrency uses separately isolated workers, one common user ceiling, or another reviewed design.
- Exact storage ACL schemas, room-post representation, and provenance bounds.
- Numerical M1 latency, capacity, retry, retention, and availability targets.

## Required behavioral tests

- Every subject-private object denies another subject in the same tenant and every subject in another tenant.
- Publication creates a new audience-bound object without widening the source ACL.
- A forged object, workspace, dispatch, or lease identifier cannot select authority.
- A disk manifest mismatch prevents attachment before guest execution begins.
- A lower-image digest, writable-overlay format, owner, or disk-generation mismatch prevents overlay attachment before guest execution begins.
- No supported failure sequence creates two accepted workspace generations.
- Lifecycle retries converge by command ID without duplicate resources or early success reporting.
- Stopping, suspension, reset, provider logout, and deletion produce their distinct documented effects.
- A retired encryption-key reference cannot restore a deleted workspace through supported interfaces.
- Missing, expired, stale, and conflicting authority or lease state fails closed at dispatch, broker, storage, and egress boundaries.
- A broker call is accepted only under the current active dispatch ceiling and recorded against that dispatch channel.
- Persistent guest code cannot exceed the current user's active dispatch authority, even though it may exploit that authority.
- An approval executes only its exact operation once and remains effective only under current restrictions.
- Each browser mode enforces and reports exactly the controls in its support matrix.
- Denied destinations remain unreachable through redirects, DNS rebinding, private addresses, scripts, alternate protocols, and existing connections.
- Generic browser activity never produces an exact semantic outcome claim or automatic publication from unknown provenance.
- Coordinator and node crashes preserve effect outcomes and never replay an uncertain external action blindly.
