# ADR 0053: A Schedule Runs on Standing Authority, Not a Login

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-13
- Decision owners: Product owner (decided 2026-09-13: signing out of the web site does not stop schedules), with security review
- Amends: [ADR 0042](0042-scheduled-turns.md) ("a schedule outlives no login" is withdrawn; its bounds and the propose/wake shape stand)

## Status review — 2026-10-23

The product owner accepted this record because standing schedule authority is built and proven live.
No production caller ends a schedule as `permissions-changed` yet.
A revision change re-enrolls the schedule under the current revision.
An internal issue can change how schedule eligibility is published.

## Reset transfer — 2026-09-30

Reset moves a pending routine to the same bot's new current conversation.
The content service clears the old authority digest when it changes the routine's conversation.
The publisher retires the old eligibility and enrolls a new one before a wake can run.
The routine keeps its identifier, timing, prompt, and proposer provenance.
The content service repairs a transfer interrupted between its content and schedule databases before publishing standing routines.
This amendment does not change who owns the routine or the conditions that end its standing.


## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
Standing schedule authority with a human sponsor is a necessary unattended-run rule.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record decides what authority a scheduled turn runs under when its owner is not signed in, and what ends that authority.
It changes the binding of a schedule from the login session that proposed it to a standing authority of its owner.
It does not change ADR 0042's bounds, the reviewer's role, or what a wake may do.

## Context

ADR 0042 bound a schedule to the session digest of the login under which the bot proposed it, and expired it as `session-ended` when that session stopped being published.
Measured on 2026-09-13, that session ends on explicit sign-out, on suspension, and — because every login's enrollment carries a thirty-minute limit (`session_limit`) — thirty minutes after sign-in, when the page asks for a new sign-in and the next session has a new digest.
"Expire on logout" was therefore "expire within thirty minutes", and a schedule proposed for the morning never ran.

The product owner's rule: signing out of the web site does not stop schedules.
What should stop them is the owner losing the standing to have them run: cancelling, the workspace or the bot being suspended, the membership ending, or the permissions the schedule was proposed under changing.

## Decision

### A schedule has its own published authority

When the host records a schedule (ADR 0042 `schedule.propose`), it also creates a **schedule authority**: a control-plane record naming the owner (tenant, subject, workspace), the conversation, the schedule, the permission revision at proposal, and the login and run that proposed it (as provenance, not as a binding).
The publisher publishes it to the consumers exactly as it publishes a login's eligibility — a session record with a digest derived from the authority's identifier, refreshed every cycle while the authority stands, carrying the owner's current permission revision.
A wake runs under that digest: the chat host submits the stored prompt as a turn of the conversation with the authority's session digest, and every consumer checks it as it checks a login's.

The consent is the owner's own turn: the bot proposed the schedule inside a turn the owner started, under the owner's login, through a reviewed host tool, and the owner sees it listed on the page and can cancel it.

### What ends the authority

- The owner cancels the schedule (page or `schedule.cancel`).
- The schedule fires for the last time (a one-shot fired, or a repeat past its end).
- The workspace or the bot is suspended, the membership ends, or the tenant is disabled: the same restriction that ends the owner's logins ends the authority, in the same publisher cycle, so row 8's deadline covers it.
- The owner's permission revision changes: the authority is refreshed with the new revision (a wake runs under current permissions, never the proposal's), and a revision that removes the conversation's tool or model ends it as `permissions-changed`.
- The proposing login ending — sign-out, the thirty-minute limit, cookie expiry — ends **nothing**.

### What the owner sees

The Scheduled section lists pending schedules whether or not the owner is signed in when they run; a wake's turn appears in the conversation with its "Scheduled wake" label as today.
A schedule ended by suspension or a permission change shows its reason.

## Consequences

- A `ScheduleAuthority` model in the control plane (`publication/models.py`), with an eligibility row (`DesktopEligibility.schedule`) the publishers refresh like a login's. The content publisher keeps them: each cycle it reads the content service's pending schedules (`schedule.standing`), enrols an authority for each (`enroll_schedule`), publishes its content sessions like a login's, and tells the content service the digest (`schedule.bind`); a schedule no longer standing ends its authority (`revoke_schedule`, reason `ended`); a fired schedule stands for a further thirty minutes (`FIRED_GRACE_SECONDS`) so the turn it woke runs to completion under it — the first live wake was queued and booted under the authority and then lost it a second later, when the publisher saw the schedule fired.
- The digest is that of a private token the control plane never discloses, so no cookie reproduces it; the consumers need no change.
- Ending: cancel, the last firing and expiry end it through the standing list; suspension, membership end, a deactivated user and tenant disable end it the way they end a login (`schedule_is_current`), in the next publisher cycle. A permission revision change ends the current eligibility and the next cycle enrols a fresh one under the new revision, so the wake runs under current permissions; the managed policy compiler's `schedule-suspend` has `revoke_schedule(schedule, 'permissions-changed')` to call when it is wired, as the other restriction kinds are not yet.
- The content service's `schedule.due` names only schedules whose authority is currently published; a bound schedule whose authority is between eligibilities waits, and only the missed window (`LATE_SECONDS`) expires it. `session-ended` is no longer produced there.
- Open on the page: the Scheduled section lists the pending schedules of the conversation on screen, so an owner who signs in to a new conversation does not see the wakes pending in older ones until they open them; an owner-wide list is a page item, not an authority one.
- The chat host's `wake_due` is unchanged in shape: it enqueues the wake under the digest the content service returns, now the authority's.
- ADR 0042's test 6 ("a wake after logout expires as `session-ended`") is replaced by: a wake after sign-out runs; a wake after suspension expires within the deadline. `workspaces/test_bot_effects.py` (proposal, bind, wake after the login is gone, waiting without authority, missed) and `publication/test_conversations.py` (the publisher's cycle: enrol, bind, wake after sign-out, end on firing, suspension and cancel, the digest is nobody's cookie) carry tests 1, 2, 4 and the first half of 3 at the unit level.

## Rejected defaults

- **Keeping the login binding and lengthening the login.** Ties a bot's standing to a browser cookie; the thirty-minute enrollment exists for the desktop's reasons and should not become the schedule's clock.
- **A schedule that runs as a service account.** ADR 0006 keeps schedules on their owner's own accounts and permissions; this record keeps that.
- **Asking the owner to consent again at each wake.** Defeats the purpose.

## Required behavioral tests

1. Propose a wake, sign out, wait past the thirty-minute limit: the wake runs, its turn shows in the conversation, and the owner sees it on next sign-in.
2. Propose a wake, suspend the workspace: the schedule ends `session-ended` within the declared deadline and the wake never runs.
3. A permission change that removes the conversation's tools ends the schedule as `permissions-changed`; a change that keeps them refreshes the authority and the wake runs under the new revision.
4. Cancel ends the authority; the digest is refused thereafter.
5. Two owners' schedule authorities are distinct: a wake under one cannot reach the other's conversation.

## Acceptance

Accepted when the product owner confirms the ending conditions, tests 1–5 pass, and a wake proposed on a test install runs after its owner signed out and the enrollment limit passed.

### Live evidence (2026-09-13)

Note — 2026-10-25, an internal change: the live evidence for test 1 moved without change to the delivery ledger (not in this repository).
