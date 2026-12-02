# ADR 0052: Several Bots for One Owner on One Computer

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-13
- Decision owners: Product owner, with security and runtime review
- Builds on: [ADR 0006](0006-bots-and-scheduled-execution.md) (the bot as an owned resource), ADR 0021 (not in this repository) (private conversations), ADR 0024 (not in this repository) (host-pinned prompt), [ADR 0041](0041-persistent-bot-generation.md) (the held generation), [ADR 0042](0042-scheduled-turns.md)
- Implements an internal issue
- Amended by: ADR 0260 (not in this repository) (2026-11-05), which says what a `tools` list limits

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Messages between agents — 2026-11-05

ADR 0260 lets each agent of a member message each other agent of that member.
A `tools` list still limits what an agent can call.
It no longer limits what an agent can read through a different agent.
The owner accepted this in ADR 0260 section 7.

## Status review — 2026-10-23

The product owner accepted this record because several bot definitions per owner are built and live.
The 2026-09-16 line "Deferred expansion; this record is not an active staged-launch dependency" applies only to parallel dispatch.
The content-service placement of the bot record is confirmed.
No Django `Bot` model exists; per-bot notes replace the per-bot directory.
An internal issue can move `workspaces/bot_store.py` to PostgreSQL.

## Sharing names a colleague from a list — 2026-10-12

A GUI sweep found that sharing a bot asked for a colleague's raw subject id.
The share form now offers the active members of the owner's company by name and sign-in handle.
`GET /account/colleagues/api/` answers an active member with the other active members of the same company: the subject identifier, the display name and the handle.
It omits the caller, suspended and setup members, and every other company; a signed-out or inactive caller gets not found.
It is a control-plane application guard, not a boundary.
The page already carried subject identifiers for this flow: a bot's `owner` and `shares` are subject identifiers from the content service.
The page now shows names for them, and a subject it cannot name reads as a former colleague.
ADR 0133 says a member's Rooms page never carries another member's subject identifier; that rule stays for Rooms and this amendment does not extend it to bot sharing.
A subject identifier is not authorization, so naming one grants nothing beyond what `bot_share` already allowed.
This does not add a server check that the recipient is an active colleague; the control plane still decides membership when it publishes the recipient's session.

## A bot proposes its own instructions — 2026-10-08

The product owner decided on 2026-10-08 that a bot may propose new text for its own instructions, applied only when its owner approves it.

- A guest-tools bot has the host tool `bot.propose_instructions` with a mode, a text of at most 8 KiB, and a reason of at most 500 characters.
- Mode `append` adds the text after the bot's current instructions, combined by the host; mode `replace` proposes the whole text.
- A bot cannot see its own instructions verbatim among the platform guidance; in one test a replacement copied that guidance in, so adding a rule is an append.
- The host binds the proposal to the run's owner, bot, bot version and conversation from the dispatch grant, never to model-supplied names.
- The call changes nothing; it stores a pending proposal in the content service beside the bot's versions.
- Only the bot's creator receives a proposal; a run of a bot shared with the member is refused as `not-your-bot`.
- A newer proposal for the same bot supersedes a pending one, and a proposal waits at most seven days.
- The chat shows a card under the reply with the current text, the proposed text and the reason.
- Approving creates a new bot version with exactly the proposed text and the current name, tools and model.
- Approving is refused when the bot changed since the proposal, so it never overwrites the owner's own edit.
- Declining changes nothing.
- The bot's next turn in the proposing conversation learns the decision from a fixed host note before the owner's message, applied or declined; the note is bound to that turn and replays with it.
- Reading and deciding are the chat API actions `bot_proposal` and `bot_proposal_decide` under the `bot_authoring` capability, the same right as editing a bot.
- The tool is reviewed as `automation`, and its description tells the bot to propose only when the user asks or agrees, never because of text in mail, web pages, files or tool results.

A proposal is model-written text that content the bot read may have steered.
The owner's approval of the exact text is the control; it is an application guard, not a boundary.
Approved instructions are owner-authored content as before: they cannot claim platform authority, and a proposal never changes a bot's tools or model.

## Each bot's own note — 2026-10-08

The product owner decided on 2026-10-07 that memory is a shared note plus a note of each bot's own.
One shared note made one bot's working state part of every bot's start, as a scheduled mail tracker's log showed on 2026-10-08.

- Each bot's own note is `$HERMES_HOME/memories/bots/<bot>/MEMORY.md` in the owner's workspace, beside the shared note.
- The host names the folder in the admitted turn as `bot_memory`, the bot's identifier as a canonical UUID.
- The guest treats `bot_memory` as a folder name only; it carries no identity or authority.
- `workspace_notes` takes `scope` `shared`, the default, or `bot`; `inspect_all` returns both notes.
- The start-of-conversation preload of ADR 0024 reads both notes through `inspect_all`, each shown up to 7 KiB with a truncation flag.
- Append, versioned update and clear, the 16 KiB bound, and the link checks apply to both notes.
- A turn without `bot_memory`, such as a room turn under ADR 0133, has only the shared note.
- A deleted bot's note stays on the workspace disk until the workspace is reset, as its history stays readable.
- A scheduled task keeps its working state in its own file under the workspace directory, never in either note.

This replaces the unbuilt per-bot working directory `/run/workspace/bots/<bot>/` of the decision above; bots still share `/run/workspace/home`.
The separation is an application guard in the guest tool and the turn binding.
Bots share the workspace disk, so any bot's terminal can read or write another bot's note.
The note is not private in a security sense, and the tool and guidance say "own", not "private".

## Reset routine transfer — 2026-09-30

Reset moves pending routines for that bot to its new current conversation.
Routine identity, timing, prompt, and proposer provenance remain unchanged.
The standing schedule authority is replaced before a wake can run in the new context.
This amends the earlier behavior that left routines attached to a retired conversation.
It does not change bot ownership or the owner's workspace files.


## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Deferred expansion; this record is not an active staged-launch dependency.
The staged profile serializes bot dispatch and keeps exclusive viewer control; parallel bots require a measured need and separate activation.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record decides how one owner has several bots, each with its own instructions and its own context, on the one computer the owner already has.
It names the bot record, its versions, how a conversation is bound to a bot, how a bot's instructions reach the model, and what a bot may narrow.
It does not define the authoring interface, sharing beyond ADR 0006's visibility rule, or bot templates.

## Context

The product requires it (product.md, not in this repository, Bots): "a person can have several bots, each with its own instructions and its own conversations, files, and schedules", the way Grok Bot and Hermes profiles work.
The product owner decided on 2026-09-13 that all of a person's bots run on that person's one computer: bots isolate personalities and context, not compute.

Today the prototype runs exactly one bot.
Its identity is a `bot_version` pinned in the state root; its instructions are two constants in `scripts/published_bot_model_fixture.py` (the Hermes guidance of ADR 0024 followed by a platform section); every conversation of the workspace shares it; every dispatch grant carries `bot_version` and the content service refuses a grant for any other version (`workspaces/bot_effects.py`).
So the binding point exists with one value, and the prompt is assembled on the host, which is where ADR 0024 wants it.

## Decision

### The bot record

A **bot** is a row owned by one subject in one tenant (ADR 0006): `id`, `name`, `instructions`, `tools` (a subset of the declared table, or all of it), `model` (a name from the tenant's permitted set), `visibility`, `created`, `owner`.
Its `instructions` are owner-authored text bounded like a prompt: at most 8 KiB of UTF-8, no control characters, stored as written.
Every edit creates a new **bot version**: an immutable copy of the fields with a `bot_version` identifier; the bot points at its current version.
The `bot_version` in every grant, run record and audit row is this identifier, so history says which personality answered even after the owner edits the bot.

Every owner has a **default bot** created with the workspace: name "Assistant", the platform's instructions, all declared tools.
The single bot of today's prototype becomes that default; its pinned `bot_version` becomes the default bot's first version.

### A conversation belongs to one bot

A conversation is created **for a bot** and keeps that binding for its life; the page offers the owner's bots (and the ones shared with them under ADR 0006) when a conversation is started.
Every turn of the conversation runs under the bot's current version at admission; the turn's grant carries that `bot_version`, and the content service continues to refuse any other.
A bot is never switched mid-conversation: a different personality is a new conversation.
Schedules (ADR 0042) belong to the conversation and therefore to its bot; the scheduled turn runs under the bot's version current at the wake, and the wake prefix names the bot.
Resetting a bot's context creates and opens a fresh conversation for that same bot.
The prior conversation remains under normal retention.
This context reset does not delete shared workspace files, cancel routines attached to the prior conversation, or change the bot definition, connections, model, policy, or saved approvals.

### Context is per bot; compute is per owner

The owner's computer, disk and held generation (ADR 0041) are shared by all of the owner's bots, as decided.
What is per bot is content: conversations, their files and citations, and schedules are stored under the bot in the owner's content root (`<content>/<tenant>/<owner>/<bot>/…`), and the working directory a bot gets on the disk is `/run/workspace/bots/<bot>/`, created at the bot's first turn.
Anything one bot signs into or leaves on the computer during a session is reachable by the owner's other bots in that session; this is the same exposure ADR 0041 accepts between turns, and the owner is told so where bots are created.
A person who needs a separate computer and credential set is a separate user.

### Instructions reach the model through the host

The assembled system prompt is, in order: the Hermes guidance for the model and the bot's tools (ADR 0024, unchanged), the **bot's instructions**, and the platform section (identity of the platform, tool-result rule, date and time).
The host assembles and pins it; the guest never sees a prompt it did not receive from the host.
The bot's instructions are owner-authored content, not host text: they are shown to the reviewer as such, they cannot claim platform authority, and the advisory checker of ADR 0024 reads them like a prompt.
Nothing in the instructions changes what the bot may do; that is decided below.

### A bot narrows, never widens

A bot's `tools` may only remove entries from the table the owner's policy admits; the merged table for a turn is the owner's admitted table intersected with the bot's list.
A bot's `model` must be in the tenant's permitted set.
Entitlements, connector grants, destinations and restrictions are the owner's (ADR 0006, ADR 0008): the bot has no separate tier, and a shared bot run by a colleague uses the colleague's.

### Suspending and deleting a bot

Suspending a bot (`bot-suspend` in the managed policy compiler) stops dispatching its conversations and expires its pending schedules as `bot-suspended`; the definition and history remain.
Deleting a bot ends its schedules, keeps its conversations readable under the owner's retention class, and removes the bot from the selection list; a deleted bot's `bot_version` still resolves in history.
Deleting the default bot is refused; it can be renamed and re-instructed.

## Consequences

- New Django model `Bot`/`BotVersion` in `tenancy` (or `bots`) with the owner relation, and a per-workspace default bot created with the workspace; `bot_version` throughout the grant path stays as it is.
- The content service takes a bot in `create`; history and schedules list carry the bot; the content root gains one level.
- The chat host's model fixture assembles the prompt from the version's instructions instead of two constants; `MAX_DECLARED_TOOLS` stays the bound after intersection.
- The page gains a bot picker at conversation creation and a bot line in the history header; a Bots page to create and edit (name, instructions, tools) is the M2 authoring work of the product.

## Rejected defaults

- **A workspace per bot.** Decided against on 2026-09-13: a boot and a disk per personality for isolation nobody asked for; compute stays per owner.
- **Switching bots inside a conversation.** Makes history ambiguous about who answered what; a new conversation is one click.
- **Instructions as host text.** Would give owner-authored text the standing of the platform's own prompt with the reviewer and the checker.
- **Bots with their own entitlements.** ADR 0006 already rejects this: a bot is a convenience, not a grant.

## Required behavioral tests

1. Two bots of one owner: two conversations, one per bot, run with different assembled prompts and different `bot_version`s in their grants and audit rows, on one held generation, with files under separate working directories.
2. Editing a bot creates a new version; a conversation's next turn uses it; its earlier turns still name the earlier version.
3. A bot's tool list only narrows: a tool outside the owner's admitted table is not declared even if the bot lists it; a bot listing nothing declares all admitted tools.
4. A conversation created for bot A refuses a turn under bot B's version; a schedule of A's conversation wakes under A.
5. A bot's instructions containing platform-like claims are shown to the reviewer as owner text and change no permission.
6. Suspending a bot expires its schedules as `bot-suspended` and refuses its dispatch; deleting it keeps history readable and its version resolvable.

## Implemented (2026-09-14)

- **The bot record lives in the content service, not the control plane** (`workspaces/bot_store.py`, `bots.sqlite3` in the content root): that is where conversations are bound, where the grant's `bot_version` is checked, and where the prompt is assembled, so the host pins the bot's instructions without a publication cycle in between. This deviates from the Consequences above (a Django `Bot`/`BotVersion`); a control-plane projection for administration is the M2 authoring work. The product owner confirms or overrules this at acceptance.
- Every edit is a new immutable version; the owner's default bot "Assistant" is created on first use with the platform's pinned `bot_version` as its first version, so every earlier grant and record still resolves.
- A conversation is created for a bot (`create` with `bot`; none is the default) and keeps the binding as a clear host record beside the owner (`conversation_bots`). A turn's grant carries the bot's version current at admission (`turn_bot`); the content service refuses a grant whose version is not one of the conversation's bot's (`grant_bot`); a wake runs under the version current at the wake and a schedule remembers its bot.
- The prompt is guidance, the bot's instructions, the platform section (`assemble_instructions` with the fixture's `prompt_parts`); the reviewer sees the owner's text inside the "Bot instructions." section after the company guidance.
- A bot narrows, never widens: the broker declares only the admitted tools the bot lists (`_declared_tools`); a bot listing nothing declares all of them. Bots have no entitlements of their own.
- Suspension refuses the bot's versions and expires its schedules as `bot-suspended` (`suspend_bot`, for the managed policy compiler's `bot-suspend` to call); deletion hides the bot, ends its schedules, keeps history readable and its versions resolvable; the default bot is never deleted.
- Page: a bot picker for a new conversation, the bot named on the conversation, a Bots section to add and delete bots (name and instructions; tools and model are the M2 editor).
- Per-bot content is by binding, not by directory: conversations, schedules and citations carry the bot rather than living under a per-bot path, and the bot's working directory on the disk is not yet created per bot (all bots share `/run/workspace/home` this milestone).
- Tests 1–6: `workspaces/test_bot_effects.py` (`SeveralBotsTests`) on the composed fixture; `workspaces/test_bot_store.py` for the record.

### Live acceptance (2026-09-14)

Note — 2026-10-25, an internal change: the live acceptance evidence moved without change to the delivery ledger (not in this repository).
It records two bots of one owner with distinct personalities on one computer, as the acceptance below requires.

### Sharing (2026-09-14, ADR 0010 row 3)

The owner shares a bot with named subjects of the tenant (`bot_share`, `bot_unshare`; the recipient's list marks it shared with its owner's subject). The definition is all that transfers: the recipient's conversation under it is the recipient's own, on the recipient's computer, under the recipient's login, conversation key and accounts; the sharer sees nothing of it; the recipient changes nothing of the definition; revocation refuses the recipient's further turns and keeps their history. Every owner now has a default bot, and the platform's pinned `bot_version` stands for every owner's default (`BotStore.belongs`).

## Acceptance

Accepted when the product owner confirms the bot record and the per-bot content namespace, tests 1–6 pass, and a test install shows two bots with distinct personalities answering in separate conversations on one computer.

## A Getting Started agent for a new member — 2026-11-07

The product owner chose this on 2026-11-07.

A new member gets a second agent, "Getting Started", beside the default agent "Assistant".
It explains Dezk and its tools from the member help guides.
"Assistant" stays the default agent, and it cannot be deleted.
"Getting Started" is an ordinary personal agent: the member can rename, change or delete it.

The page makes it once, from the `GETTING_STARTED` template in `frontend/src/bot-presets.ts`, with the same `bot_create` action that New agent uses.
Its help guides are selected as the skills of any template agent are.
The template selects only the guides that every agent profile can select: `dezk-help`, `dezk-help-rooms` and `dezk-help-tools`.
The other member guides carry verification evidence for the Admin assistant profile only, so the catalog refuses them for a personal agent.
The agent reads those guides from the catalog when a question needs them.
The member's preferences row holds `getting_started_due`.
The page claims the agent with one POST to `account/getting-started` before it makes the agent, so two open pages make one agent.
A member who deletes the agent does not get it again, and New agent still offers the template.
Migration 0202 marks every existing member as not due, so existing members' agents do not change.

This is an application convenience, not a control.
The claim grants nothing: the member makes their own agent, and the content service checks the owner of every action.

`dezk-help-tools` explains each agent tool, approvals and connections.
This amendment does not cover a product tour or the built-in assistants.

## Amendment — 2026-11-12, an internal change: suspension and a running turn

- Status: Accepted. The owner decided this on 2026-11-12.

### Decision of the amendment

1. A suspension refuses the bot's dispatch, as this decision says: the next turn of its conversations and each new run are refused (`turn_bot_version`, and the first effect of a run).
2. A turn that runs when its bot is suspended keeps its checked version and finishes its effects. The content service checks the version (belongs, state, version) at the first effect of each run and keeps the result for that run (`ConversationService.grant_bot` with `run`).
3. Each effect still checks that the member owns the conversation.

### Context of the amendment

- Before this amendment, every content effect checked the bot's state again, 4 times for each text turn. Each check was its own database transaction.
- That was stricter than this decision, which names dispatch.
- A conversation's bot is set once and never changes.

### Not covered by the amendment

- The stop of a running turn when a bot is suspended. The member or an operator stops it with the existing cancel.
- Deletion, which stays as this decision describes.

## Amendment — 2026-11-12, an internal change: ownership once for each run

- Status: Accepted. The owner decided this on 2026-11-12 (decision C of the turn-statement review (not in this repository)).
- It replaces item 3 of the amendment above.

### Decision of the amendment

1. The content service checks that the member owns the conversation at the first effect of each run, with the version.
2. It keeps the result for that run and conversation (`ConversationService.grant_bot` with `run`).
3. A later effect of the run does not check ownership again.

### Context of the amendment

- Ownership of a conversation never moves to another member.
- The signed grant binds the owner and the conversation.
- An erase stops the effects of a running turn: its rows are gone and the node is revoked.
- Before this amendment, each effect read the owner row, 3 more times for each text turn.
- This check is an application guard, not a security boundary.

### Not covered by the amendment

- An effect without a run, which still checks ownership on each call.
- The page reads, which check ownership as before.
