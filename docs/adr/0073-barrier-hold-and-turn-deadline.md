# ADR 0073: Holding Admitted Work Through a Restriction Barrier

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-18
- Decision owners: Runtime, control-plane, and security maintainers

## Status review — 2026-10-23

The product owner accepted this record because the barrier hold and the turn deadline are built.
The deadline is 300 seconds by default and up to 900 seconds per model family under ADR 0024 (not in this repository).
The amendment of 2027-01-01 below makes 900 seconds the default.
Test 4 reads as "up to 300 seconds"; the 900-second maximum replaces that bound.
An internal change decides which dispatch path keeps the hold.
An internal issue will move `scripts/chat_host.py`.

## Scope

This record refines how a data-plane consumer treats work it already admitted while a restriction barrier under [ADR 0011](0011-policy-publication-and-revocation.md) is pending, and raises the bot turn's run deadline.
It does not change what a restriction is, how it is published, how a consumer acknowledges it, or when the barrier clears.
It does not change desktop attachment fencing, which keeps its own rule under [ADR 0018](0018-controlled-browser-and-egress-slice.md) and [ADR 0020](0020-renewable-desktop-authority.md).

## Context

A restriction is any narrowing of authority: a login ending, a schedule authority ending, a membership change.
The publisher pushes it on the fast path and raises a barrier until every consumer has proved it applied the snapshot that carries it, so no consumer can widen authority from a stale snapshot while another has not yet narrowed.
Every consumer denied every operation while its barrier was pending, including the routine checks a running bot turn makes several times a second.

On 2026-09-18 the 22-case chat qualification showed the cost.
The schedule case created a reminder and cancelled it; the publisher tombstoned the schedule's eligibility as a restriction; every consumer denied the very turn that cancelled it, and the turn ended with an unknown outcome.
Eight restrictions were published in half an hour on a one-member tenant, most from schedules ending, and each one ended whichever turn happened to make a host call during its window.
Any tenant with recurring work would see the same: every reminder that fires or ends pauses every other member's turn.

The consumer already holds what it needs to be safe.
The snapshot that raises its barrier is the one that carries the revoked sessions and the restriction high-water mark, and applying it records the revocations before the barrier is checked.
What the barrier must still prevent is new authority: a new run, a newly applied session, a new attachment, admitted on a snapshot other consumers have not reached.

The same run also showed the 120-second run deadline losing to provider latency.
The remote model's first-chunk latency rose with the length of the conversation from 10 to 29 seconds, and a six-round tool turn cannot fit in 120 seconds at that pace.

## Decision

### Admitted work holds; new authority waits

A consumer whose applied snapshot has a pending barrier keeps answering checks for a session it already applied and a run it already admitted, on that applied snapshot, without a lease.
Under a hold the session may predate the applied restriction but never exceed it: its issuer must match, its manifest revision and restriction high-water mark may be at most the snapshot's, and it must not be among the revoked sessions.
A revoked session is denied at once, under a barrier or not.
A renewal of an admitted run is a hold.
A session the publisher republished under a newer restriction mark or manifest than the consumer's applied snapshot is a freshness lapse, retried within the consumer's ordinary wait, not a denial: the snapshot follows within a cycle.
A new run, a newly applied session, and any desktop attachment authority still require fresh authority and wait for the barrier to clear.
The host asks every consumer for fresh tenant authority before a new run's first grant is issued, and waits for it up to 60 seconds inside the window the guardian holds through the barrier; nothing is bound or applied while it waits.
A barrier that outlasts the wait is a freshness lapse, and the turn fails as it did before.
Before this (2026-09-18, three runs) a turn that started within a few seconds of a restriction had its first grant refused at the dispatcher, and the dispatcher's failure path stopped the held guest as well, so one refused grant cost the turn and a reboot.

### A held generation ends before its hostname policy expires

A guest-tools generation held between turns keeps the hostname policy pinned at its start, whose freshness is at most 600 seconds; the egress supervisor fences the generation when that policy expires.
Four turns died that way on 2026-09-18, each exactly ten minutes after its session started, with nothing on the guest console and no host reason.
The host now reads the pinned policy's expiry when a session starts, ends the session between turns fifteen seconds before it with the reason `policy-expiry`, and starts a fresh generation for a turn that arrives with less than a full run's worth of policy life left instead of joining.
The policy itself stays immutable per generation; renewing it in place would change its digest and every window and mapping bound to it.

### The run deadline is 300 seconds

A bot turn's grant binds a run deadline of at most 300 seconds, within the live window.
The renewal cadence, the grant lifetime of 30 seconds, and the window cap are unchanged.

Amended 2026-10-04 by the Per-family run time section of ADR 0024 (not in this repository).
300 seconds is now the default.
A model family may bind up to 900 seconds, and every grant check bounds the deadline by 900 seconds.
A held session still ends for `policy-expiry` with less than a default run of policy life left.

Amended 2027-01-01, product owner: the default is 900 seconds, which is also the maximum.
A slow model could spend most of 300 seconds on one long step, and the host then lost the work of that step.
300 seconds is now only the minimum (`MIN_RUN_SECONDS`): the lowest run time that an administrator or a model family can set.
A family that sets its own run time keeps it.
A held session still ends for `policy-expiry` with less than this minimum of policy life left, so a longer default restarts no computer earlier.
A turn that no longer makes progress can now run for 900 seconds before the host ends it; a member can stop it at any time.

## Consequences

- A schedule ending, a colleague signing out, or a role change no longer ends other members' running turns.
- A revoked login's turn still ends within the fast path's delivery, as before.
- No consumer admits new work on a snapshot the barrier has not cleared, as before.
- Long tool turns on a slow provider complete instead of dying at two minutes; the harness timeout must exceed the deadline.
- A login reaching its session limit is a restriction like a sign-out; a barrier of a publisher cycle or two follows each, and a turn arriving inside one pauses for it instead of failing.

## Rejected defaults

- Retrying denied host calls in the model worker until the barrier clears: refused as the primary fix; it hides the semantics and every caller would need the same loop.
- Publishing schedule endings as non-barrier markers: refused; they are narrowings, and the barrier's purpose stands for them.
- Keeping the deadline at 120 seconds and shortening turns: refused; the useful work is multi-round tool turns.

## Open implementation decisions

- Whether the model broker should bound conversation context growth so provider latency stops rising with turn count.

## Required behavioral tests

1. With a pending barrier applied, a consumer answers checks for an admitted grant and accepts its renewal; a new run's first grant and a new session are denied as freshness unavailable.
2. A barrier whose snapshot revokes the run's own session denies the run's checks at once.
3. Desktop attachment fencing under a revoking barrier is unchanged.
4. A grant may bind a run deadline up to 300 seconds after issue.
5. Applying or checking a session whose restriction mark or manifest revision exceeds the consumer's applied snapshot raises freshness unavailable; after that snapshot and its lease apply, the session applies.
6. A held session ends with reason `policy-expiry` before its generation's pinned policy expires, and a turn arriving within a run's length of that expiry boots a fresh generation rather than joining.
7. A new run under a pending barrier issues no grant until the barrier clears, then its first grant applies; a barrier outlasting the wait raises freshness unavailable with no grant applied anywhere.

## Acceptance

On a test install, the schedule case creates and cancels a reminder and its own turn completes, and a six-round tool turn on the remote provider completes inside the deadline.
