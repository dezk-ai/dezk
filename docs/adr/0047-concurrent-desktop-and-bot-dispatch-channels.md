# ADR 0047: Concurrent Desktop and Bot Dispatch Channels

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-13
- Decision owners: Product, runtime, security, and capacity maintainers

## Status review — 2026-10-23

The product owner accepted this record because one bot beside the desktop is the live Send path.
The 2026-09-16 line "Deferred expansion; this record is not an active staged-launch dependency" is out of date.
[ADR 0110](0110-per-bot-browsers-and-watching.md) made the coexisting channel active.
Several simultaneous bots stay deferred under ADR 0067 (not in this repository).
Grant narrowing for `browser:automate` stays a host-lane follow-up.
An internal issue will change the dispatch path that holds this channel.

## Amendment — 2026-11-14

The product owner accepted [ADR 0110](0110-per-bot-browsers-and-watching.md)'s amendment "the agent shares the member's open computer, one step at a time" on 2026-11-14.
A coexisting turn on the member's own desktop gets browser tools.
An input lock in the desktop gateway replaces the exclusive rule of "Exclusive interface modes" below, for each agent browser step.
It was built and qualified in a test on 2026-11-14.
For the member's own desktop, it replaces the rule that a coexisting bot has no browser, pointer, keyboard or screen operations, and the "Coexistence in use" exclusion below.
The rules below still apply to a private login handoff and to anything this amendment does not cover.

## Private login removed — 2026-11-14

The private login handoff named below was never built, and the guardian no longer accepts its mode ([ADR 0010](0010-workspace-lifecycle-storage-and-browser-control.md) amendment of 2026-11-14).
The rules below that name it are historical.

## Coexistence in use — 2026-10-02

[ADR 0110](0110-per-bot-browsers-and-watching.md)'s 2026-10-02 amendment makes this the path a Send takes while the member's desktop is open.
The product owner allows the brokered connector operations listed below in a coexisting turn.
Browser automation is excluded in practice by two host checks.
The browser tool service is bound only to an automated generation, and the browser guardian refuses automation unless its window is automated or held.
The node dispatch grant for such a turn still lists `browser:automate`, because its closed claim shape carries no channel class.
Narrowing that grant is a follow-up on the host lane.
These checks are application guards, not an operating-system boundary.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Deferred expansion; this record is not an active staged-launch dependency.
Concurrent desktop and bot channels increase attribution and resource complexity before a measured need.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record replaces ADR 0010's single active workspace dispatch rule with one bot dispatch that may coexist with one user-interactive desktop channel.
It preserves ADR 0020's renewable desktop authority and binds the local prototype workload to the resource profiles in ADR 0031 and the production workload to the capacity limits in ADR 0046.
It records the M0 channel, screen, guest-sizing, and capacity decision required by F11 and R10.
It does not enable multiple simultaneous bot dispatches, add a broker operation, isolate bots from other code in the same guest, qualify AWS capacity, or publish a security guarantee.

## Context

ADR 0010 initially serialized browser, script, model, connector, and desktop work through one active dispatch.
That rule made host attribution simple but forced a user to close the desktop while a text or local-tool bot ran.
F11 asks for several bots with separate screens and host-bound channels while user desktop control remains exclusive.
The product owner selected a narrower first profile of one concurrent bot dispatch per user alongside one desktop.
The first profile must establish channel attribution, resource accounting, and user-visible task separation before a later profile raises the bot count.
All processes in one persistent guest remain inside the same subject-owned trust domain.
A compromised or retained guest process can observe or interfere with other same-workspace processes within the authority available to the active channels.

## Decision

### Concurrency profile

An awake workspace may hold at most one active user-interactive desktop channel and one active bot dispatch channel.
The two channels have independent identifiers, authority grants, deadlines, renewal state, audit reservations, and terminal outcomes.
The workspace generation, subject owner, lifecycle state, and host resource ceiling remain common to both channels.
A second desktop channel or second bot dispatch is denied or queued before a guest channel opens.
The scheduler never closes an existing desktop or bot channel merely to admit the other class.
Raising the bot-dispatch limit above one requires a later amendment with measured guest sizing and fairness evidence.

### Exclusive interface modes

A private login handoff remains exclusive and cannot coexist with a bot dispatch.
An automated browser or computer-control dispatch remains exclusive of user desktop input because both can mutate the same visible interface.
A bot may coexist with the desktop only when its admitted ceiling excludes browser automation, pointer input, keyboard input, screen capture, and other computer-control operations.
The coexisting bot may use admitted model, terminal, file, code-execution, memory, skill, todo, and brokered connector operations.
Those tools can still change the user's files and processes, and the interface states that shared-workspace consequence.
When a coexisting bot requests computer control, the host denies that operation or parks the run until the desktop channel retires and authority is revalidated.
No model instruction, guest process, or client flag can convert a coexisting channel into an exclusive interface channel.

### Host-bound channel identity

The trusted scheduler creates each opaque `dispatch_id` and `screen_id` and binds both to the admitted run segment.
The bot channel binds tenant, subject, workspace generation, bot version, conversation, permission ceiling, provenance seed, quota reservation, audit reservation, channel class, and screen.
The desktop channel binds its independently authenticated session, renewable access window, workspace generation, and channel class under ADR 0020.
The guest never names a tenant, subject, workspace, generation, dispatch, screen, channel class, model, endpoint, or credential in a broker request body.
The node derives the active dispatch from the accepted host-bound connection rather than trusting a guest-supplied identifier.
Every broker call records the channel and dispatch that the host accepted.
That record proves the accepted host-issued authority path and does not prove which process in the shared guest originated the call.
Retiring one channel immediately denies new use through that channel without inventing retirement of the other channel.
Workspace suspension, reset, deletion, generation fencing, or lease loss retires both channels and closes their affected connections.

### Screens and durable state

Each bot run appears in a separate subject-private task screen identified by the host-issued `screen_id`.
A screen presents the pinned bot version, conversation, run status, admitted capability summary, approval state, and durable visible output.
The screen identifier is a locator and never grants authority to read, resume, cancel, or invoke the run.
The host conversation and run stores remain authoritative for history and terminal state.
Hermes state and guest process state remain rebuildable caches.
Desktop reconnect does not create a new bot screen or change bot authority.
Bot reconnect resumes durable output delivery only after current subject and channel authority are verified.
Approval parking retires the active bot dispatch while retaining the screen and held operation state.
Approval resume creates a new dispatch segment under the original ceiling intersected with current restrictions.

### Resource and scheduling budgets

The local prototype `compact` profile admits one bot dispatch and no interactive desktop.
The local prototype `browser` profile admits one desktop plus one eligible coexisting bot dispatch within the existing 1,536 MiB host cgroup ceiling.
The production workspace is one user computer configured with eight guest vCPUs, 16 GiB of guest memory, and zero guest swap whether it runs a bot, a desktop, or both allowed channels.
The production entitlement is available to the whole workspace and does not reserve eight dedicated physical host cores.
The host scheduler treats the full 16 GiB as admitted guest memory and does not depend on ballooning, host swap, or uncommitted memory to satisfy the entitlement.
An active workspace counts once against ADR 0046's active-guest limit regardless of whether it holds one or two channels.
Every admitted channel consumes its own run, model, connector, audit, and deadline reservations.
All channels in a workspace share an aggregate cgroup CPU, memory, process, file-descriptor, storage-I/O, and network budget enforced for that guest.
Per-channel accounting cannot increase the workspace's host resource allocation or borrow another workspace's reserve.
The production qualification workload includes an active desktop and one eligible bot dispatch so its measured memory and CPU represent the selected combined profile.
If the combined workload cannot meet the ADR 0046 latency targets, concurrency remains disabled until an explicit sizing amendment passes.
Interactive desktop input retains scheduling priority over background guest work at safe preemption points.
Provider, connector, audit, and host-capacity admission may still queue the bot even when its channel-count slot is free.

### Lifecycle and recovery

Desktop and bot channels reopen only from fresh host grants bound to the successor workspace generation.
One channel's crash cannot be reported as completion of the other channel.
Hibernation and recovery from a snapshot: Dezk Enterprise covers this part; it is not in this repository.

### Control classification

Channel-count admission, capability intersection, screen lookup, scheduling priority, and resource accounting are application guards.
The model and connector services remain broker boundaries for their declared operations.
Firecracker, cgroups, KVM, and host networking remain operating-system boundaries only on a qualified deployment profile.
Separate channels and screens are attribution and product controls rather than isolation boundaries between guest processes.

## Consequences

A user can keep one desktop open while one eligible bot works in the same persistent computer.
Private login and computer-control work still require exclusive interface ownership.
The host can attribute each accepted broker call to a distinct issued channel while preserving the documented same-guest attribution limit.
The combined browser workload may reduce the number of computers that a host can run if its measured resource use exceeds ADR 0046's current assumptions.
Support for several simultaneous bots remains M3 work behind a later measured amendment.

## Rejected defaults

- Allow an unlimited number of bot channels because most provisioned workspaces are asleep.
- Treat separate screen identifiers as authorization or guest-process isolation.
- Let a bot move the pointer or type while the user controls the desktop.
- Pause or close the user's desktop silently when a bot requests computer control.
- Give all concurrent channels the union of their permission ceilings.
- Let per-channel reservations bypass the guest's aggregate host limits.
- Restore channel credentials or active effects from guest memory.
- Claim exact bot-process attribution from a channel reachable by code in the same persistent guest.

## Open implementation decisions

- The user-interface layout for desktop and bot task screens.
- The fair-share scheduler and guest process supervisor used within the selected one-bot profile.
- The measured memory, CPU, process, file-descriptor, and I/O headroom of the combined browser workload.
- The maximum bot count, guest sizing, and scheduling profile for the later several-bot amendment.
- Whether later bot concurrency uses one Hermes process, multiple processes, or separately isolated workers.

## Required behavioral tests

1. Open one desktop and one eligible bot dispatch and prove both remain usable through separate renewable host-bound channels.
2. Attempt a second desktop and a second bot dispatch and observe denial or queuing before either guest channel opens.
3. Start a private login handoff and prove bot admission remains closed until the handoff retires and fresh authority is validated.
4. Request browser automation, pointer input, keyboard input, and screen capture from a bot while the desktop is active and prove each is denied or parked without changing the desktop.
5. Run model, terminal, file, code-execution, memory, skill, todo, and admitted connector operations beside the desktop and attribute every accepted broker call to the bot channel.
6. Forge dispatch, screen, channel-class, owner, and generation values in guest requests and prove none can select authority.
7. Retire the bot channel and prove new bot calls fail while the independently valid desktop continues.
8. Retire the desktop channel and prove the bot retains only its original ceiling and cannot acquire computer control without new exclusive admission.
9. Suspend, reset, delete, and fence the workspace and prove both channels and affected connections retire within their declared bounds.
10. Dezk Enterprise covers this part; it is not in this repository.
11. Park a bot for approval and prove its screen persists while its dispatch retires and resume creates a newly authorized segment.
12. Reconnect to a screen with the owning subject and recover durable output without waking the guest, then deny same-tenant wrong-subject and cross-tenant identifiers indistinguishably.
13. Crash one channel and prove its terminal state cannot complete, cancel, or relabel the other channel.
14. Run the combined browser workload under CPU, memory, process, file-descriptor, storage-I/O, and network pressure and meet the selected cgroup and latency targets without borrowing another workspace's reserve.
15. Drive a host to ADR 0046's normal and peak active-workspace limits with combined browser workloads and prove every workspace and channel admission remains inside host, tenant, recovery, and audit budgets.

## Prototype implementation note

The 2026-09-14 prototype stores one coexisting bot locator separately from the desktop locator and binds both to the exact owner and generation.
The bot admission path revalidates server-held session and policy authority before coexistence.
The desktop gateway retires only its guardian window when the bot remains and requires an exact channel receipt before releasing admission.
Whole-generation recovery retires both records atomically after independent fencing evidence.
The application tests do not qualify the guest, Firecracker, or kernel packet enforcement.
