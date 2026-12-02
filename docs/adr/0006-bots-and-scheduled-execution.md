# ADR 0006: Bots and Scheduled Execution

- Status: Accepted
- Date: 2026-09-06
- Decision owners: Project maintainers

The maintainer accepted this bot registry and scheduled-execution contract on 2026-09-09 through hosting requirement R10.
ADR 0008 (not in this repository) revises this record's workspace lifetime and authority model.
[ADR 0010](0010-workspace-lifecycle-storage-and-browser-control.md) defines serial dispatch and durable approval parking.
ADR 0230 slice 8 (not in this repository) (2026-11-02) lets the model's own Hermes cron tool, `cronjob_manage`, create a host schedule directly in a private member turn, with no proposal step.
The schedule stays host-owned and belongs to the member who owns the run; each firing still checks that owner's current authority, and only the host fires it.


In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Current rules

This section gives the rules of this record as accepted on 2026-09-09 and amended by ADR 0008 and ADR 0010, on 2026-09-16 by ADR 0067, and on 2026-11-02 by ADR 0230 slice 8.
It adds no rule and changes no rule.
The sections below and the records that amend this one stay authoritative when they disagree with this summary.

- A bot is a configured resource with a name, instructions, templates, and routines.
- Every bot is owned by one subject in one tenant, and a bot never spans tenants.
- Bot visibility is private, shared with named subjects or teams, or tenant-wide; administrative roles do not form sharing audiences.
- Visibility controls who can invoke a bot, not what authority an invocation carries.
- A bot never grants authority that its invoker does not have; the invoker's own entitlements and provider grants govern, as ADR 0008 states.
- A schedule records the subject who created it, and a fired schedule rebuilds that owner's identity from durable trusted storage.
- Trigger definitions, guest arguments, and stored parameters cannot select or change the owner.
- An administrator can bind a schedule to a service account only as an explicit grant with its own audit record.
- The human review of service-account output is a proposal that stays gated on G01 and G02 and is not built.
- A schedule stops when its owner is deprovisioned, loses the required role, has the required connector grant revoked, or when the tenant epoch advances.
- A stopped or denied schedule is recorded and shown to the tenant; it does not fail silently.
- Authorization happens when the trigger fires: tenant lifecycle, epoch, policy, bot visibility, connector grants, and owner permissions are checked again.
- A fired trigger becomes an ordinary run through the same admission, dispatch binding, brokers, and audit as an interactive turn, with its own session.
- Admission pins a bot version for the run.
- Approval parking ends the active dispatch under ADR 0010, and resume creates a new segment under the original ceiling intersected with current restrictions.
- Schedules stay host-owned with accountable owners; unused recurrence and bot-registry generality are deferred under ADR 0067.
- Under ADR 0230 slice 8 the model's Hermes cron tool, `cronjob_manage`, creates a host schedule directly in a private member turn, with no proposal step.
- That schedule belongs to the member who owns the run, each firing checks that owner's current authority, and only the host fires it.
- Interactive work has reserved headroom and admission priority; scheduled work receives bounded fair service.
- Scheduled concurrency and resource budgets are bounded per tenant and globally, and trigger firing times are jittered.
- Fan-out depth and total work for each trigger firing are bounded.

This section does not cover the bot authoring interface, the trigger syntax, the schedule details of ADR 0042 and ADR 0053, the open implementation decisions, or the required tests.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
Retain host-owned schedules and accountable owners, and defer unused recurrence and bot-registry generality.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record defines the bot as the configured unit of agent work, how a bot is owned and
shared, and how work runs when no user is present.

It does not define the bot authoring interface, the trigger expression syntax, or a bot
catalog or marketplace.

## Context

A user creates several bots and schedules them.

A bot is therefore a durable, named, owned resource rather than a transient session
configuration.

Scheduled work runs with no request, no waiting caller, and no live user.
Every authority decision in this design so far has assumed a live authenticated subject: the
workspace channel binds to one, connectors resolve that subject's token, and retrieval searches
the scopes that subject holds.

A schedule that fires at three in the morning has none of those.
Deciding what authority it carries is the central problem this record solves.

## Decision

### A bot is a configured, owned resource

A bot has a name, instructions, templates, and routines.
Tools and account entitlements belong to the invoking user under ADR 0008.

Every bot is owned by one subject in one tenant.
A bot never spans tenants.

Visibility is private to its owner, shared with named subjects or teams, or tenant-wide.
Administrative roles do not implicitly form sharing audiences.
Visibility controls who may invoke a bot.
It does not control what authority an invocation carries.

### A bot never grants authority its invoker lacks

Authority is the invoking subject's effective company/team/user entitlements and provider grants.
A bot definition neither grants authority nor creates an enforced entitlement subset.

If one subject creates a bot with a capability and another subject invokes it, the invoker's
permissions govern.
The bot is a convenience, not a grant.

### A scheduled run binds to a stored owner subject

A schedule records the subject who created it.

When the trigger fires, execution rebuilds that subject's identity from durable trusted
storage and runs with that subject's delegated credentials.

Trigger definitions, guest arguments, and stored parameters cannot select or change the owner.

An administrator may bind a schedule to a service account instead.
That is an explicit grant with its own audit record, not the default.

### Proposed human review for service-account output

A service-account schedule or event registration names a human reviewer for workflows that require held-output review.
The reviewer must be an active subject in the same tenant.
Reviewer designation is routing metadata and grants neither content access nor publication authority.
A separate authorized review grant must cover reading the exact held object.
A separate publication decision must establish the reviewer's authority to consent for its exact content and audience.
Neither role is inferred from being the bot author, schedule administrator, or service-account creator.
Each recipient has a separately tracked held object, audience, decision, expiry, and delivery outcome.
Reviewer departure or loss of authority leaves the output held and requires explicit authorized reassignment.
Notifications disclose no held content until the reviewer is authorized to read it.
Missing review authority blocks delivery; it never falls back to a manager or creator.
This proposal remains gated on G01's machine-data audience authority and G02's held-object access contract before implementation.
It does not permit unattended publication of machine-credential output under ADR 0015.

### A schedule does not outlive its owner's authority

A schedule stops when its owner subject is deprovisioned, loses the required role, has the
required connector grant revoked, or when the tenant epoch advances.

A stopped schedule is recorded and surfaced to the tenant.
It does not fail silently.

This rule is not optional.
It is the control that bounds credentials acting with no user present.

### Authorization happens at execution, not at scheduling

Tenant lifecycle, tenant epoch, policy snapshot, bot visibility, connector grants, and the
owner's permissions are all revalidated when the trigger fires.

A schedule created when its owner held a permission is denied once that permission is gone.
Nothing is carried forward from the moment of scheduling except the owner's identity and the
schedule's own definition.

### A fired trigger becomes an ordinary run

There is no parallel execution path for background work.

A fired trigger produces a run that passes through the same admission, the same run
scheduler, the same workspace dispatch binding, the same brokers, and the same audit discipline as an
interactive turn.

A scheduled run creates its own session, so history, retrieval, and audit behave normally and
its output is readable afterwards.
Admission pins a bot version for the run.
Schedule creation-time pinning versus selecting a version at firing remains an explicit rollout decision.
Approval parking ends the active dispatch and releases the workspace for other work under ADR 0010.
Resume creates a new segment under the original ceiling intersected with current restrictions.

### Scheduled work is a separate priority class

Interactive work has reserved headroom and admission priority at safe scheduling boundaries.
Background work receives bounded fair service.
Priority never undoes an in-flight external effect.
A user waiting for an answer outranks a job that runs unattended.

Scheduled concurrency and resource budgets are bounded per tenant and globally.
CPU, memory, I/O, provider quota, and audit reservations preserve interactive headroom.

Trigger firing times are jittered.
Many tenants scheduling work at the same wall-clock hour must not produce a synchronized
load spike.

## Consequences

The connector service now holds credentials that are used with no user present.
This is a real escalation of its risk profile and is why the schedule-stops-with-its-owner
rule exists.

Two different things in this system are called scheduling.
The run scheduler performs admission and fairness.
The trigger service creates runs from time or event conditions.
Documents and code use these two names and do not blur them.

Scheduled work is bursty by nature.
Workspace wake capacity must account for trigger spikes rather than average load.

A bot that invokes another bot, or a schedule that creates further work, can produce
unbounded fan-out.
Depth and total work per trigger firing must be bounded.

Long-running scheduled work has a different lifetime from an interactive turn and does not
share its deadline class.

## Rejected defaults

- Running a bot with its creator's authority rather than its invoker's. This makes every
  shared bot a privilege-escalation path.
- Binding scheduled work to a service account by default. This discards per-user permission
  awareness, which is a product differentiator.
- Authorizing at scheduling time. A permission held then may be gone now.
- Letting a schedule survive its owner's deprovisioning.
- A separate execution path, broker surface, or audit path for background work.
- Unbounded schedule frequency, count, or fan-out.
- Silent failure of a stopped or denied schedule.
- Letting bot visibility imply capability.

## Open implementation decisions

- Trigger types beyond time: webhook, connector event, and file or record change.
- Maximum schedule frequency, schedules per tenant, and fan-out depth.
- Retry, backoff, and alerting policy for a failed scheduled run.
- Whether a bot may invoke another bot, and under whose authority.
- Bot version rollout, including whether a schedule pins at creation or selects a version at firing.
- Approval notification channels and user experience under the accepted durable parking contract.
- Long-running scheduled work and its deadline class.

## Required behavioral tests

- A subject invoking another subject's shared bot receives only its own authority.
- A bot cannot perform an effect its invoker is not independently permitted to perform.
- A schedule stops after its owner is deprovisioned, and is recorded as stopped.
- A schedule stops after its owner's connector grant is revoked.
- A schedule stops after the tenant epoch advances.
- A permission removed after scheduling denies the next firing.
- A trigger definition cannot select or change the run owner.
- A scheduled run and an interactive run produce audit records of the same shape.
- Interactive work is admitted ahead of scheduled work under contention.
- A tenant's scheduled work cannot exhaust its interactive concurrency.
- Many schedules at one wall-clock time do not fire simultaneously.
- Bot, schedule, and scheduled-run state is unreachable across tenants.
- A denied or failed schedule is visible to the tenant rather than silently dropped.
