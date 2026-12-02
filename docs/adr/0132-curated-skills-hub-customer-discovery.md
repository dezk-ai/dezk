# ADR 0132: Curated Skills Hub Customer Discovery

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-05
- Decision owners: Product and runtime maintainers

## Status review — 2026-10-24

The product owner accepted this record because the customer Skills Hub shows only the Platform and Company scopes, answers 404 to `scope=hermes`, and the member chat API no longer offers Hermes search or attach.
The open decision stays open.

## Scope

This record removes exploratory Hermes discovery from the customer Skills Hub page and bot Skills panel.
It amends the customer interface in ADR 0124 and ADR 0091 while keeping their existing attachment records and runtime rules.
It does not remove guest workspace skill search or installation under ADR 0088.
It does not change catalog verification, publication, eligibility, or bot selection.

## Context

The customer page currently places verified Platform and Company revisions beside exploratory Hermes results.
The bot panel repeats this split with a second Hermes search below the curated hub link.
An exploratory result cannot be selected as a verified bot skill, which makes the two paths hard to distinguish.
The product owner asked to focus the customer interface on skills verified for Agent Platform.

## Decision

The customer Skills Hub shows Platform and Company scopes only.
The bot Skills panel shows existing conversation attachments, selected bot skills, and one link to the curated Skills Hub.
Amendment, 2026-10-21 (ADR 0202): this changes lines 23-24.
The bot Skills panel also has "Your skills", which lists, creates, edits, and deletes personal skills on the member's computer and selects them for the bot.
The customer page refuses a `scope=hermes` URL rather than displaying a hidden source.
Previously attached Hermes skills remain visible and removable from their conversations.
The underlying bounded Hermes adapter and guest skill tools remain available to existing integrations.
Amendment, 2026-10-21: guest `skills_search` and `skill_install` are off unless the company turns on "Bots can install public hub skills"; see the ADR 0088 amendment of the same date.
This is a product presentation change and is not a security boundary.
ADR 0124's three-scope page and Hermes browsing tests no longer apply to the customer interface.
ADR 0091's host attachment rules continue to apply to stored attachments.

## Consequences

Customers see only catalog revisions that have a verification and publication path.
Curators may still import a Hermes source through the existing management process.
The customer interface no longer offers a way to create a new exploratory Hermes attachment.

## Rejected defaults

- Do not label an unverified Hermes result as a verified platform skill.
- Do not delete existing attachments when hiding discovery.
- Do not remove guest workspace skill tools as part of this interface change.

## Open implementation decisions

The underlying host Hermes attachment API may be retired separately after its callers and stored records are inventoried.

## Required behavioral tests

1. The customer Skills Hub displays Platform and Company scopes and no Hermes scope.
2. A direct customer `scope=hermes` URL is refused.
3. The bot panel links to the curated Hub and does not offer Hermes search.
4. Existing conversation attachments remain visible and removable.

## Not Covered

This record does not qualify a new skill or alter any runtime authority.

## Public Hermes discovery amendment — 2026-10-27

The owner requested direct reuse of Hermes public skill discovery and installation.
This amendment replaces the earlier restriction to Platform and Company scopes on the customer page.
The page also has an explicit public Hermes scope with unverified source labels.
Platform and Company catalogs keep their managed verification and publication purpose.
Current company controls apply before public search and again before an installation request.
The page never creates a legacy conversation attachment from a public result.
It submits an explicit owner-bound foreground installation request through the existing native guest tool instead.
This differs from the retired attachment path in ADR 0091: the requested result is workspace content, not a host-served attachment.
The closed public discovery contract (not in this repository) defines the fields, cross-lane seam and failure semantics.
Existing attachments, selections, personal skills and `/learn` remain compatible.
This amendment does not decide whether bot selections should later be retired.
It does not change a company default, enable background learning or authorize a deployment.

The native fetch can return an incomplete bundle after a remote fetch fails.
A partial bundle must not become an installed or usable skill.
The adapter refuses a GitHub bundle without a confirmed source revision.
The adapter also uses native support-path discovery to refuse missing referenced files before quarantine.
This check is an application guard and does not prove that the skill can complete a task.

## Search identity correction — 2026-10-27

The search identifier contract (not in this repository) extends public metadata with native publisher and installability fields.
It binds an installation to the selected native source family and publisher identity.
A missing owner or a source conflict is not resolved by a guessed prefix or a community substitution.
Publisher metadata stays untrusted and is not platform verification.
The other controls and preserved learning rules stay unchanged.
