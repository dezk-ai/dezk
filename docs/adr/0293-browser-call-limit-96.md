# ADR 0293: A larger browser call limit per turn

- Status: Accepted on 2026-11-18 by the product owner (in the session for an internal issue)
- Amends: [ADR 0030](0030-host-relayed-browser-tool.md), section Bounds

## Context

ADR 0030 permits at most 32 browser calls in one turn, across its rounds.
In a test on 2026-11-17, a LinkedIn market watch turn on GPT-6 Sol used all 32 calls.
The turn read two feeds and five company pages.
The broker refused the next browser_read with "This turn has used its 32 browser calls".
The agent then reported that browser access had stopped, and its scan was incomplete.
About half of the calls were a browser_read directly after a browser_navigate.

## Decision

The broker permits at most 96 browser calls in one turn (`BROWSER_CALL_LIMIT` in `workspaces/model_broker.py`).
All the other rules of ADR 0030 for the limit stay the same:

- The model ledger reserves each call durably before its executor runs.
- An uncertain attempt keeps its slot.
- The first call over the limit records a denied browser-call-limit outcome before any effect.
- The limit counts the whole turn: the parent and each delegated child (ADR 0230).

A browser_navigate result can also hold part 1 of the page text, so that a read after each navigation is not necessary (owner, 2026-11-18, same session):

- The guest relay returns part 1 in the navigation reply. The host checks it exactly as a read reply of part 1.
- The host shows the text only when the landing address is one that current policy admits, as for a read.
- A navigation result that holds page text gets an exact ADR 0028 provenance source, as a read does. The stored-history checks require that source.
- A navigation result without page text needs no source. Earlier stored navigation results stay valid.
- The answer-link check counts a navigation with page text as a read of its landing page.

browser_scroll can also take the direction `end`, for an image whose relay has `browser-scroll-end-v1` (owner, 2026-11-18):

- On FakeIn, Haiku 5.5 did not scroll at all and Opus 5.5 stopped scrolling too early, so both missed a new post far down a page sorted by Top.
- Hermes reads a lazy page in code (the scrapling skill's page action), not by model instruction; this follows it.
- The relay jumps to the bottom and waits up to 2 s for the page to grow, at most 40 times, within the 12 s command limit.
- The result has no page text. It gives the position, the loads, whether the page stopped growing, and the read parts.
- The model then reads the parts with browser_read, under the same checks as any read. A page that was still growing gets `end` again.
- Each `end` is one browser call, so it counts against the limit as any other call.

## Consequences

- A turn can browse three times as much before the broker refuses a call.
- A long browser turn uses more model rounds, tokens and time. The per-turn round limit still applies.
- The limit is an application guard on the use of resources. It is not a security boundary.

## Not covered

This record does not make the limit an admin setting, and does not change the per-round tool call limit or the round limit.
