# ADR 0183: Typing-triggered workspace warm-up

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-18
- Decision owners: Product owner and implementation owner

## Status review — 2026-10-24

The product owner accepted this record because the empty warm-up hint, its edge and host limits, the host session recheck, the 60-second queued and unused limits, and orphan rejection after recovery are built.
The note of 2026-10-23 is built: the page starts the computer through the Files start route and sends the hint only when the Files status is unavailable, or no bot is known (`warmup` in `frontend/src/chat-controller.ts`).
That note does not say that a Files start has no 60-second unused-session limit (ADR 0185 (not in this repository), section "Files start route (amendment, 2026-10-19)"; `frontend/src/chat-controller.ts`).
The 60-second unused limit in the Decision and the bounded startup cost of an abandoned draft in the Consequences now apply only to the fallback hint.
An internal change makes the admin assistant a bot on the member's computer, so the Scope line that excludes the admin assistant needs a review.
The open measurement has one private native sample that shows startup overlap and no matched cold control (`docs/history/results/typing-warmup-results.md`, not in this repository).

## Scope

Prepare the member's stopped computer when the member types a private chat message.
This decision does not start model work or cover shared rooms and the admin assistant.
It does not change a security boundary.

## Context

The product owner asked to overlap computer startup with message composition.
ADR 0138 already permits an admitted wake with no model run.
ADR 0041 supplies the held session and its retirement rules.

## Decision

The page sends `POST /chat/api/warmup` with exactly `{}` on a real nonempty text change.
The request carries the current cookie, Origin, and published CSRF token.
The page sends no draft, conversation, bot, tenant, or owner field.
The edge derives the owner from the authenticated session.
The edge applies private chat admission and a per-member limit of one request per minute.
The host callback is `TypingWarmup(source: dict) -> str`.
Its result is exactly `queued`, `pending`, or `skipped`.
The response is exactly `{"state": result}`.
The host resolves the session again and requires the exact owner and permission revision.
The host accepts only a stopped computer with no active or queued work.
It uses the existing bot admission, policy, audit, and preparation path.
The first generation uses automated mode, as a network-test wake does.
It starts no model, grant, or guest run channel.
A queued warm-up expires after 60 seconds.
A prepared warm-up has a 60-second unused session limit.
A real turn or answered app request removes that unused limit.
Normal session, policy, and sign-out limits still apply.
Typing does not extend an existing running session.
The host also limits accepted requests to one per minute.
A stale or uncertain state fails closed.
A lost in-memory warm-up record causes queue rejection before model work.
Warm-up failure never blocks Send and has no retry loop in the page.
The rate limits and eligibility checks are application guards.
Existing broker and operating-system boundaries remain authoritative.

### Note of 2026-10-23

The product owner asked that typing start the computer through the Files start route of ADR 0185.
The page first reads the Files status on a real nonempty text change in a conversation with a bot.
When the status is asleep, the page asks for a Files start and does not send the warm-up hint.
When the status is awake, the page sends no hint, because the host skips a running computer.
When the status is unavailable, or no bot is known, the page sends the hint as this record says.
The section "Typing start — 2026-10-23" of ADR 0185 gives the full behavior.
This is a client convenience, and the host and edge checks of this record do not change.

## Consequences

Typing can hide computer startup time before Send.
An abandoned draft can consume one bounded computer startup.
Warm-up does not reduce provider response time.

## Rejected defaults

Do not submit a draft turn, open a desktop, or wake on page load and focus.
Do not use typing as a session heartbeat.

## Open implementation decisions

Measure the useful overlap on a private native fixture before release.

## Required behavioral tests

Type and paste text without a submit or model call.
Refuse client identity fields, bad CSRF, sign-out, and foreign owners.
Reuse a pending wake and skip running, busy, and uncertain computers.
Expire an unused warm-up and keep a generation adopted by real work.
Reject an orphan warm-up after host recovery.
Keep Send usable after warm-up failure.
