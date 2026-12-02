# ADR 0122: Bot-Selected Skills

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-02
- Decision owners: Product, model and agent, control plane, and security maintainers

## Status review — 2026-10-24

The product owner accepted this record because the owner-bound bot selection of scanned attachments is built with its bound of 16, and selections carry over at a context reset.
Since [ADR 0125](0125-retire-legacy-company-skills.md), the last list source is the bot's selected Platform and Company catalog revisions (`catalog_skills_for` in `workspaces/bot_effects.py`), not the company library.
No legacy company skill is listed or preloaded.
The bound of 16 per bot (`PER_BOT`) is shared by attachment selections and catalog selections.
[ADR 0202](0202-chat-commands-and-personal-skills.md) adds a separate bound of 16 personal selections per bot (`PER_BOT_PERSONAL`).
[ADR 0132](0132-curated-skills-hub-customer-discovery.md) closes the open decision to select a hub result directly.

## Current applicability

ADR 0124 adds platform and tenant catalog revisions as bot selection sources.
ADR 0125 ends old company skill delivery without a tenant migration cutover.
The conversation attachment, owner-bound private selection, untrusted content, and preload bounds in this record remain applicable.

## Scope

This record lets a bot owner select a scanned conversation attachment for that bot's later conversations.
It extends ADR 0091 and the preload hints of ADR 0119.
It does not change company skill audiences, guest-installed skills, tool authorization, or skill-declared secrets.

## Context

Conversation attachments end at one conversation.
A context reset is the exception recorded in the dated subsection below.
The same person's bot may serve several conversations and scheduled turns.
Repeated attachment makes useful skills easy to miss and causes the model to search a broad catalog.
The host already stores scanned bundles by digest and serves them as bounded untrusted tool results.

## Decision

A bot owner may select up to sixteen of their active conversation attachments for a bot they own.
Selection records the scanned bundle digest and metadata under the owner's tenant, subject, and bot.
The selected record persists when the source conversation detaches its copy.
Selecting an existing name is refused until the owner removes that selection.
Removing a selection ends its availability on subsequent host reads, including an in-flight turn.
The bot's selected set is read using the current run owner and bot identity supplied by trusted host records.
A recipient of a shared bot sees none of its creator's private selected bundles.
They may still receive their own conversation attachments and their current company skills.

The list tool presents conversation attachments first, then the current owner's selected bot skills, then the company library, with earlier names shadowing later ones.
Amendment, 2026-10-21 (ADR 0202): this changes lines 29 and 38.
A bot owner can also select up to sixteen personal skills on their own computer for a bot, and the list order is conversation attachments, personal selections, other bot selections, then the company library.
List descriptions are bounded summaries so the combined catalog fits the tool-result limit.
The view tool reads only a name currently present in that list.
Selected skill text remains an untrusted, bounded tool result and never enters the privileged host prompt or bot instructions.
Selection sidecar hints follow conversation hints and precede company skill hints under ADR 0119's existing cap.
Hints affect presentation only.
The host still checks current identity, policy, executor availability, approval, and audit capacity at execution.
The selection store and hint ranking are application guards, not security boundaries.
Guest files remain shared by bots in one user's workspace under ADR 0088.

## Context reset keeps attachments — 2026-10-02

The product owner decided on 2026-10-02 that attached skills are not deleted when the context is reset.
A reset creates the new conversation with a `previous` field naming the conversation it replaces.
The content service then copies that conversation's active attachments to the new one.
The copy keeps each attachment's name, description, identifier, source, trust level, scan verdict, digest, and attachment time.
The copy names the stored bundle by digest and does not fetch from the hub again.
A copy is made only when the previous conversation belongs to the same owner and runs the same bot.
A foreign, missing, or other-bot source copies nothing, and the reset still succeeds with the same reply.
This keeps a reset usable while it reveals nothing about the named conversation.
A malformed identifier is refused.
Detaching in either conversation does not change the other.
Attachments have no audit record of their own, so the carry-over adds none.
The reset from the bots list resolves that bot's current conversation before it resets.
This is an application rule enforced by the content service, not a security boundary.
It does not change bot-selected skills, company skills, or guest-installed skills.

## Consequences

A person can keep a scanned skill with one bot without repeating the attachment in every conversation.
The selected bundle is stable by digest until the owner removes and selects it again.
A conversation can deliberately shadow the selected copy by attaching another skill with the same name.
Changing a selection affects subsequent host reads and does not rewrite earlier records.

## Rejected defaults

- Do not infer a bot selection from its instruction text.
- Do not grant a selected skill to a shared bot's recipient.
- Do not narrow the authorized registry to selected skills.
- Do not place selected skill text or sidecar data in host instructions.
- Do not accept a client-supplied tenant or treat a bot identifier as authorization.

## Open implementation decisions

- A future company administrator may define mandatory bot skill defaults through the company library.
- A later interface may select a hub result directly after the host scans it.

## Required behavioral tests

1. An owner selects an active conversation attachment for their own bot and sees it in another conversation with that bot.
2. A foreign conversation, bot, tenant, or shared bot edit cannot create or read the owner's private selection.
3. Detaching the source conversation copy does not remove the selected bot copy; removing the selection does.
4. A conversation attachment shadows a selected bot skill of the same name, and the selected skill shadows the company copy.
5. The selected skill's bounded view remains untrusted and its sidecar hints stay under the existing preload limit.
6. A shared bot recipient sees only their own conversation attachments and eligible company skills.

## Platform guide amendment — 2026-10-27

The closed guide contract applies.
ADR 0124 gives its current state in [The ambient guide marker](0124-verified-skill-libraries-and-bot-selection.md#the-ambient-guide-marker).
This amendment permits one qualified platform guide without a per-bot selection.
All other selections and unscoped name precedence stay unchanged.
