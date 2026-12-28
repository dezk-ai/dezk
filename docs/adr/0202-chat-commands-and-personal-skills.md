# ADR 0202: Chat commands and personal skills

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-21
- Decision owners: Product owner
- Issue: An internal issue. Investigation: An internal issue and `docs/chat-slash-commands-investigation.md` (not in this repository).
- Product decision: the product owner made the decisions in this record on 2026-10-21.
- Amended on 2026-10-21: conversation rename and `/rename` are added, and `/search` moves to an internal issue (see the section "Conversation rename — 2026-10-21").
- Amended on 2026-10-21: ADR 0204 adds `/search <text>` and the search of the member's own conversations.
- Amended on 2026-10-22: `/remember <text>` and `/memory` are added for the workspace notes (see the section "Notes commands — 2026-10-22").
- Note of 2026-10-23: `/remember` and `/memory` wait for a starting computer (see "Computer start before a notes command — 2026-10-23").
- Amended on 2026-11-03: `/resume` opens the agent's Past conversations (see the section "Resume command — 2026-11-03").
- Proposed on 2026-12-28, not accepted: `/recap` shows the catch-up line (see the section "Recap command — 2026-12-28").

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because the command parser with 20 commands and 2 aliases, conversation rename, personal skills, `/learn` drafts, skill commands, `/remember`, and `/memory` are built.
"Changes to earlier decisions" says that [ADR 0122](0122-bot-selected-skills.md), [ADR 0124](0124-verified-skill-libraries-and-bot-selection.md), and [ADR 0132](0132-curated-skills-hub-customer-discovery.md) are Proposed; the owner accepted all three.
The skill list order does not end with the company library.
Since [ADR 0125](0125-retire-legacy-company-skills.md), the last source is the selected Platform and Company catalog revisions of the bot (`catalog_skills_for` and `skill.list` in `workspaces/bot_effects.py`).
The 2026-10-21 file contract and `/learn` sections close the open decisions on the guest operation names and the `/learn` text.
The Behavior list gives `/memory` two choices.
`/memory` offers three choices: this bot's notes, the shared notes, and Profile (`USER.md`) (`NotesScope` in `frontend/src/workspace-notes.tsx`).
The user profile of an internal issue is built, so "Not covered" is out of date for it.
The full-note message has no "(16 KiB)" (`FULL` in `frontend/src/workspace-notes.tsx`).

## Scope

This record adds a small set of chat commands that the member types in the composer.
It adds personal skills: skill files that a member keeps on their own computer and selects for their own bots.
It adds `/learn`, which asks a bot to draft a personal skill that the member then saves or discards.
It changes four earlier decisions: ADR 0122, ADR 0124, ADR 0132, and ADR 0157.
The section "Changes to earlier decisions" names each change.

This record does not cover these items.

- It does not pass a command to Hermes in the guest.
- It does not share a personal skill with other members outside the company publishing path.
- It does not import skill files from Files, an upload, or an archive.
- It does not add a safety scan of a personal skill.
- It does not isolate the bots of one member from each other.
- It does not add audit for skill files that a bot or the member changes in the terminal.
- It does not change the company or platform skill catalog, its verification, or its publication.
- It does not change ADR 0024, ADR 0088, ADR 0091, or ADR 0112.
- It does not publish a security guarantee.

## Context

Before this record, a message that starts with `/` is ordinary chat text.
No code on the browser, the host, or the guest reads it as a command.
The model receives `/skills` as a question and often answers from the wrong skill list.
Pinned Hermes 0.21.5 has 103 slash commands, but the guest never calls the Hermes command code.
Almost all of them control a local command-line session, Hermes configuration, or an outside account.
The investigation found that only a small platform set has value here.
Each useful command matches a control that already exists on the page.

The product owner also decided that a member can create skills without administrator or curator approval.
A member can already write skill files in `HERMES_HOME/skills` on their computer with the terminal or the file tools (ADR 0024, "Local skill activation").
Before this record, no page lists those files, no bot selection names them, and no record shows a change to them.

## Decision

### Command contract

The browser runs each command.
No command is sent to the guest, and no Hermes command code runs.
A command calls the same function as the matching control, so the request, the endpoint, and the permission checks are the same.
A command adds no tool, no permission, and no authority.
The chat edge and the control plane still derive the tenant and the member from the signed-in session.

The composer reads a command only when the member sends the text from the composer with the keyboard or the Send button.
The composer removes the outer spaces and then applies these rules in this order.

1. Text that starts with `//` is sent as a message with the first `/` removed. This is the only change to sent text.
2. Text whose first word is exactly a command name or alias runs that command when its arguments fit the command.
3. All other text is sent unchanged as a message.

The match is exact and case-sensitive.
A command without arguments runs only when nothing follows its name.
Text such as `/new plan for Monday`, `/Skills`, `/skills2`, `/etc/hosts is broken`, or `/ is the root` is not a command and is sent unchanged.
An unknown command is not refused, so every message keeps the meaning it had before this record.
A command that needs an argument, such as `/bot`, does not send when the argument is missing or matches nothing.
The composer then keeps the text and shows a plain message that says what to type.

These paths never run a command.

- A proposed next step from the model, which fills or sends text through the composer.
- Retry of an earlier message, including the retry that `/retry` starts.
- A queued message that the page sends again.
- A draft that the page restores, a starter question, or text from a shared link.
- Any text that the server, a bot, or another member supplies.

The parser is an application guard in the browser.
The server checks stay the only authority.

The same commands are available in every interface mode, Simple mode included.
Simple mode hides some controls to keep the page short, and that is not a permission.
In Simple mode a command opens the same panel or dialog when Simple mode can show it.
Simple mode does not show bot editing or the model choice.
There `/settings` and `/model` change nothing and say in plain words that these controls are in the full layout.
When the member has no such control (for example, no computer, no Rooms, or no permission), the command shows a plain message and changes nothing.

### Help and suggestions

When the text starts with one `/` and has no space yet, the composer shows a list of the commands that match.
Each row shows the command and one plain sentence.
The list has `role="listbox"`, and each row has `role="option"`.
The message field keeps its `textbox` role, because it has more than one line.
The field has `aria-autocomplete="list"`, `aria-controls`, and `aria-activedescendant` while the list is open.
Amendment, 2026-10-21: an earlier text of this line asked for `role="combobox"` on the field.
ARIA in HTML does not allow that role on a `textarea`, so the field keeps `textbox`.
Up and Down move, Enter or Tab chooses, and Escape closes the list and keeps the text.
On a phone the list sits above the composer, a row is at least 44 px high, and a tap chooses.
A polite live region tells a screen reader the number of matches and the result of each command.
`/help` shows the full list beside the composer as a local note.
The note is not sent to the model and is not stored.

### First command set

| Command | Action | Same function as |
| --- | --- | --- |
| `/help` | List the commands | None. The browser shows the list. |
| `/new` (aliases `/reset`, `/clear`) | New conversation | The composer "New conversation" control, chat action `create` (`private_chat`). It skips the control's confirmation, because the member typed the command. |
| `/stop` | Stop the running reply | The run strip Stop, chat action `cancel` (`private_chat`, own queue). |
| `/retry` | Retry the last message | The Retry or Continue control of the last turn, chat action `submit` (`private_chat`). It works only where that control shows: after a reply fails or stops. The text is sent as text. |
| `/skills` | Open the bot's Skills panel | The bot panel Skills control, chat action `bot_skills` (`private_chat`). |
| `/model` | Open the model picker | The model picker, `tenancy/bot_model.py` `model_api` (active member, choosable key). |
| `/bot <name>` | Switch to another of the member's bots | The bot list choice, chat action `ensure` (`private_chat`, own or shared bot). |
| `/rename <title>` | Rename this conversation | The Rename control beside the title in the chat header, chat action `rename` (`private_chat`, the conversation owner). Added on 2026-10-21. |
| `/link` | Copy this conversation's link | The conversation link that the page keeps for the open conversation. The browser copies it. |
| `/files` | Open Files | The rail Files control (ADR 0185). |
| `/computer` | Open this bot's computer | The computer control (ADR 0019). |
| `/attach` | Attach or upload a file | The composer Attach control (ADR 0141). |
| `/settings` | Edit this bot | The bot Edit control (`bot_authoring`, bot creator). |
| `/routine` | Create a routine from this conversation | The routines "Add a routine" control, which starts a routine request in the composer. |
| `/room` | Open Rooms or ask in a room | The Rooms view of the rail (ADR 0133). |
| `/search <text>` | Search the member's conversations | The search box of the conversation list, chat action `conversation_search` (`private_chat`, the signed-in owner's own conversations). Added on 2026-10-21 by ADR 0204. |
| `/resume` | Reopen an earlier conversation with this bot | The Past conversations entry of the bot's ⋯ menu ([ADR 0106](0106-member-conversation-list.md)), chat actions `past_conversations` and `reopen_conversation` (`private_chat`, the conversation owner). Added on 2026-11-03. |
| `/learn [topic]` | Draft a personal skill | The `/learn` flow below. It ships after personal skills. |
| `/remember <text>` | Add a dated line to this bot's notes, or to the shared notes after `shared` | The notes view that `/memory` opens, through the Files edge notes routes. Added on 2026-10-22. |
| `/memory` | Open the notes to read and edit them | The notes view beside the chat. Added on 2026-10-22. |

The list can grow later.
A new command needs an existing control with the same function, or a decision record of its own.
`/bot <name>` matches the name of one of the member's bots without regard to case.
When no bot or more than one bot has that name, the composer shows a plain message and does not switch.

When this record was first written, the page had no control that renamed a conversation and no search of the member's own conversations.
The conversation title came from its first message, and a member could not search their own conversations.
So `/rename` and `/search` had no matching control, and this record deferred them.
Until a control exists, the composer does not know a command, and its text is sent unchanged.
Each one needs its own control and an owner-bound chat action with `private_chat`.
That work adds it to the list, and the parser then gives it its argument as the rest of the text.

Amendment, 2026-10-21: `/rename` is no longer deferred.
The product owner added conversation rename to an internal change on 2026-10-21.
The section "Conversation rename — 2026-10-21" records the control and the chat action.
`/search` stays deferred and moves to an internal issue (member search of their own conversations).

Amendment, 2026-10-21: `/search` is no longer deferred.
ADR 0204 records the search, its control in the conversation list, and its chat action `conversation_search`.

### Notes commands — 2026-10-22

The product owner asked for these commands in an internal issue, phase 2.
They amend the first command set and the Files edge of this record.

#### Behavior

- `/remember <text>` adds one line to the end of this bot's notes, `memories/bots/<bot>/MEMORY.md` in the Hermes home.
- `/remember shared <text>` adds the line to the shared notes, `memories/MEMORY.md`, that all bots on the computer read.
- The line is `- YYYY-MM-DD: text`, with the member's own date and the text on one line of at most 1,000 characters.
- No model turn starts, and nothing is sent to Hermes.
- The page then says "Saved to this bot's notes." or "Saved to the shared notes of your bots."
- `/memory` opens the notes beside the chat to read and edit, with a choice between this bot's notes and the shared notes.
- The view names the file on the computer, because the Files tree does not show the Hermes home.
- `/remember` without text keeps the text and says what to type.
- `//remember` sends a message, and a proposed next step, a Retry, or other supplied text never runs the command.

#### Files edge and guest

- The Files edge adds the routes `/workspace/notes/read`, `/workspace/notes/append`, and `/workspace/notes/save` with closed JSON bodies.
- The edge takes the owner only from the login and the computer only from the provider, as for every Files route.
- The body names a scope and a bot folder name, never an owner. A folder name addresses only the signed-in member's own computer.
- The guest file service reaches `/run/workspace/hermes/memories` as a third fixed root, with no links and no other folder.
- An append takes the lock file of the `workspace_notes` tool and refuses a note that would pass 16 KiB.
- A save names the SHA-256 version that the member read and fails closed when the note changed since.
- The routes need the image feature `workspace-notes-v1`; the status result reports it as `notes`.
- Each read and write gives its identifier fields to the audit sink, without the note text.
- The host refuses `/remember` text that looks like a password, key, or token. This check is best effort.

#### Plain messages

- A full note: "This bot's notes are full (16 KiB). Type /memory to tidy them, then try again."
- A computer that is off: "Your computer is off. Start it, then try again.", with a Start computer control that the member chooses.
- A computer image without the feature: the page says that notes cannot change from here yet and suggests asking the bot.
- A note that changed after the member opened it: the save is refused, and the page asks for Refresh.

#### Computer start before a notes command — 2026-10-23

The product owner asked for this on 2026-10-23.
The first keystroke in the message field starts the member's own computer when it is off.
The section "Typing start — 2026-10-23" of ADR 0185 gives that behavior.
When `/remember` or `/memory` runs while the computer starts or is off, the page shows "Starting your computer…".
The page then waits until the Files status says awake, for at most 90 seconds, and then runs the command.
When the computer is off and no start was refused in this view, the page first asks for one start through the Files start route.
After a time-out or a refused start, the page shows "Your computer is off. Start it, then try again." with the Start computer control.
The typed text stays in the field after a failure.
This is a client convenience.
The server checks of the Files start route and the notes routes do not change.

#### Claim discipline

The parser, the routes, the lock, the version check, the size bound, and the credential check are application guards, not boundaries.
The notes stay untrusted workspace content (ADR 0024); they do not change policy, identity, authority, or approval.
Bots on one computer share the shared notes and can read each other's notes, and they are not isolated from one another.
The microVM stays the operating-system boundary between users.

#### Not covered

- A user profile file, entry-level edits, and a smaller preload budget (phase 1).
- Search of past conversations by a bot (phase 3).
- Audit of note changes made by a bot or in the terminal.

#### Required behavioral tests

| Behavior | Test |
| --- | --- |
| Append, size limit, concurrent change, asleep computer, and no other owner | `workspaces/test_workspace_notes_edit.py` (`NotesBrokerTests`, `GuestNotesTests`) |
| `/remember` and `/remember shared` save without a model turn | `frontend/tests/app.spec.ts` "/remember saves to this bot's notes and /remember shared to the shared notes, without a model turn" |
| Full notes, an off computer, a secret, and an older image are plain messages | "/remember says when the notes are full, the computer is off, or the text looks like a secret" |
| `/memory` reads and edits both notes and fails closed on a change | "/memory opens this bot's notes beside the chat to read and edit, with the shared notes one choice away" |
| A proposed or retried `/remember` is text | "a proposed or retried /remember is only text and writes no note" |
| `/remember` waits for a starting computer, then saves | "/remember while the computer starts waits for it, then saves the note" |
| `/memory` starts a computer that is off, waits, then opens the notes | "/memory on a computer that is off starts it, waits, then opens the notes" |
| After a refused start, `/remember` offers Start computer and keeps the text | "a refused start is shown once, and /remember then offers Start computer and keeps the text" |

### Model change audit

Dezk Enterprise covers this part; it is not in this repository.

### Conversation rename — 2026-10-21

The product owner made this decision on 2026-10-21 (note of 2026-10-21).
It amends ADR 0106, which did not add renaming, and the chat header of ADR 0178.

#### Stored title

The owner of a private conversation can store a title for it.
The content service keeps the title in the conversation store of the company, as a content record of kind `title` of the conversation.
The record is encrypted under the owner's conversation key, as the messages are.
The host keeps no clear copy of the title.
A rename replaces the record.
An empty title removes the record, and the default title shows again.
The default title is the first-message title of ADR 0106: the first user message with its whitespace collapsed, cut to 80 characters.
When retention expires the last turn of a conversation, the stored title expires with it.

A title has these limits.

- The page and the server remove the outer white space first.
- The result has 0 to 120 characters.
- The result has only printable text on one line.
- Control, format, surrogate, private-use, and unassigned characters and line or paragraph separators are refused.
- A result of 0 characters restores the default title.

#### Chat action

The chat edge has the action `rename` with exactly `conversation` and `title`.
It needs the `private_chat` capability.
The edge checks the title limits and the identifier before it reserves the audit record.
The content service then accepts the rename only for the signed-in owner's current private conversation.
Another member's conversation, a conversation of another company, a retired context, and the record of a room turn are not found.
The answer is exactly `title` and `renamed`.
`title` is the title that shows, and `renamed` is true when the owner's title is stored.
The `conversations` list adds `renamed` to each entry, and `title` is the owner's title when one is stored.
Another member never sees or changes the title, because the list and the action read only the signed-in owner's conversations.

#### Audit

Each rename reserves an audit record before the change and records the exact outcome.
The edge gives the conversation identifier to the audit sink, and not the title.
The record never holds the title.
A rename that the content service refuses is recorded as failed.
A title or identifier that the edge refuses before the reservation has no record, because nothing changes.

#### Page

The chat header shows the title after the bot's name, as the last item of the breadcrumb.
A conversation with no message shows "New conversation".
A Rename control (✎, named "Rename conversation") is beside the title.
It opens an inline field with Save and Cancel.
Enter saves, and Escape cancels and gives focus back to the Rename control.
A refused title shows a plain message, and nothing is sent.
A polite status tells a screen reader the result.
When the header is narrow, the title and the run go to a second row, so that no item covers another.
On a phone the title is on its own row under the bot's name, and each control is at least 44 px.
The title is hidden while a room or the Admin assistant uses the header.
In the bot list, a stored title names the bot's conversation in place of its last line.
The page reads the title from the `conversations` list when it opens a conversation and after each sent message.
Another open page of the same member shows a new title after it reads the list again.

#### `/rename`

`/rename <title>` calls the same function as the Rename control, with the rest of the text as the title.
`/rename` with no title does not open the inline field.
It keeps the text and shows the plain message "Type /rename and the new title.", as other commands with a missing argument do.
To restore the default title, the member uses the Rename control with an empty title.
`/help` lists `/rename`.

#### Not covered

- Rename of a room.
- A title that the model writes.
- Search of titles, which an internal issue covers.
- Rename of a retired context.

#### Claim discipline

The title limits in the page, the edge, and the content service are application guards.
The owner check of the content service is an application guard.
The audit emitter is an application guard on the emitting side; the open edition keeps no audit record (NullAudit).
The encryption of the title uses the existing conversation key handling, unchanged.

#### Required behavioral tests

1. The owner renames their own conversation, and the header, the bot list, and a second page show the title.
2. Another member's rename of the conversation and a rename of an unknown conversation are not found, and nothing changes.
3. A title longer than 120 characters or with a line break or a control character is refused with a plain message.
4. An empty title restores the first-message title.
5. Each rename gives the conversation to the audit sink, and not the title.
6. `/rename <title>` renames as the control does, and `/rename` alone shows the plain message.
7. The control works with the keyboard, with a screen reader name and status, and on a phone with 44 px targets.

### Personal skills: storage

A personal skill is a folder in `HERMES_HOME/skills` on the member's computer, which is `/run/workspace/hermes/skills`.
This is the folder where Hermes keeps skills and where ADR 0024 already reads local skills.
The folder holds `SKILL.md` and may hold other files.
The files are on the persistent workspace disk.
They survive a conversation reset, a computer restart, and a cold boot.
A full reset or a deletion of the computer removes them with the rest of the workspace.
The host keeps no copy of the skill text.

Every direct child skill folder is a personal skill of the member, whoever wrote it.
This includes skills that a bot, the terminal, or an earlier hub install wrote.
The panel does not claim an author for a skill.
"No import" means that the page does not copy skill files from Files, an upload, or an archive into the folder.

The name of a new skill follows the Agent Skills rule of an internal issue: 1 to 64 lowercase letters, digits, and single hyphens.
`SKILL.md` must start with front matter that has `name` and `description`, checked as `workspaces/skill_frontmatter.py` checks it.
The front matter name must be the folder name.

### Personal skills: limits

A member can have at most 32 personal skills.
The panel refuses a new skill when the folder already holds 32 skills or more.
A skill is at most 256 KiB in all its files.
The panel edits only `SKILL.md`, and it refuses a `SKILL.md` larger than 64 KiB.
That bound is the ADR 0024 read bound for one file, so the bot can read all the text that the panel saves.
The panel shows a skill that is larger than 256 KiB, for example one made in the terminal, as too large, and it cannot be selected for a bot.
Each limit refusal is a plain message, for example "You have 32 skills. Delete one before you add another."

### Personal skills: Skills panel

The bot's Skills panel has a section "Your skills".
It lists, shows, creates, edits, and deletes personal skills, as Files does for files.
The computer must be awake.
The panel never starts the computer and never takes a desktop control slot.
When the computer is not awake, the section says so and offers the existing way to start it.

A skill that the member types or pastes is saved directly when the member saves the form.
There is no administrator or curator approval and no safety scan.
Edit replaces `SKILL.md` with the new text.
An edit names the digest of the text the member read, and the guest refuses the edit when the file changed since then.
Delete removes the whole skill folder after the member confirms it.
Delete also removes the skill from every bot selection of the member.

The panel operations go through the member Files edge and the guest file service (ADR 0185 and ADR 0188).
They use the same authority as Files: the trusted login adapter supplies the owner, and the current published desktop permission is required.
They do not need `bot_authoring`.
The bot owner can save, edit, and delete personal skills without `bot_authoring`.
The guest file service gets a second fixed root for the skills folder, with the same no-link, no-mount-crossing, and no-replacement rules as the home folder.
The guest image advertises the feature `workspace-skills-v1`.
An older image refuses every skills operation, and the panel then hides the section.

| Route | Body | Result |
| --- | --- | --- |
| `POST /workspace/skills/list` | none | `skills`, `count`, `limit` |
| `POST /workspace/skills/read` | `name` | `name`, `description`, `text`, `digest`, `size` |
| `POST /workspace/skills/save` | `name`, `text`, `digest`, `source` | `name`, `digest` |
| `POST /workspace/skills/delete` | `name`, `digest` | `removed` |

Each route keeps the Files request rules: same Origin, the current cookie, published CSRF, no query, and a closed JSON body.
No body can select a tenant, owner, workspace, endpoint, root, or run.
A list entry has exactly `name`, `description`, `size`, `digest`, and `state`.
`state` is `ok`, `too-large`, or `invalid`.
`digest` is the SHA-256 of `SKILL.md`.
In `save`, an empty `digest` creates a new skill and refuses an existing name.
A full `digest` replaces the text of the skill whose `SKILL.md` has that digest.
`source` is `panel` or `learn`.
A known guest refusal answers with exactly `error`, which is `exists`, `not-found`, `changed`, `limit`, `too-large`, or `invalid-request`.
Any other failure answers that the change was not confirmed and that the member must refresh.
The page never repeats a write automatically.

### Personal skills: file contract — 2026-10-21

This section closes the open decision on the guest operation names and frame fields (part A).
It is the contract between the host and lifecycle lane and the control plane lane.

#### Guest service and unit

The guest file service `guest/workspace_files.py` gets a second fixed root with `--skills-root /run/workspace/hermes/skills`.
The unit adds only that folder to `ReadWritePaths`.
The service does not get the rest of `/run/workspace/hermes`.
Before the service starts, the unit makes `/run/workspace/hermes` as the Hermes start does, in the root-owned workspace root.
It then makes the skills folder with mode 0700 when it is not there.
That second step runs as uid 1000 through `setpriv`, so a link that a bot puts in the Hermes home cannot give it root writes.
When either step fails, only the skills operations are unavailable.
The service opens the skills root for each operation.
The root must be a real folder of the service uid; else the operation answers `unavailable`.
Every path below the root opens with `openat2` and no links, magic links, or mount crossings, as for the home folder.

#### Guest operations

The version-1 envelope, the 128 KiB frame bound, and the closed error set stay the same.
Text travels as base64 `data`, so 64 KiB of any text fits in one frame.

| Operation | Fields | Result |
| --- | --- | --- |
| `skills_list` | none | `skills`, `count`, `limit` |
| `skill_read` | `name` | `name`, `data`, `digest`, `size` |
| `skill_save` | `name`, `data`, `digest` | `name`, `digest` |
| `skill_delete` | `name`, `digest` | `removed` |

`skills_list` reads at most 4,096 names of the root.
`count` is the number of direct child folders whose name does not start with a dot.
`limit` is 32.
`skills` holds at most the first 48 folders by name, with exactly `name`, `size`, `digest`, `state`, and `head`.
`head` is the base64 of at most the first 1,536 bytes of `SKILL.md`, from which the host reads the description.
`digest` is the SHA-256 of `SKILL.md`, or empty when it has none or it has more than 1 MiB.
`size` counts the bytes of all regular files in the folder.
The count stops after 4,096 items, 16 folder levels, or more than 256 KiB, and the skill is then `too-large`.
`state` is `too-large` when the skill has more than 256 KiB or `SKILL.md` has more than 64 KiB.
`state` is `invalid` when the folder has no regular `SKILL.md`, the file is not UTF-8, or the folder name is not an Agent Skills name.
A read, a save, or a delete accepts the folder names that Hermes accepts and that do not start with a dot.
A new skill accepts only an Agent Skills name.

`skill_save` with an empty `digest` makes a new skill.
It refuses with `limit` when the root already has 32 skill folders or more, and with `exists` when the name is used in any form.
It writes `SKILL.md` into a hidden staging folder and then moves the folder to its name with `RENAME_NOREPLACE`.
`skill_save` with a full `digest` replaces `SKILL.md` of an existing skill.
It refuses with `changed` when the current `SKILL.md` has another digest, and with `too-large` when the skill would have more than 256 KiB.
It writes a hidden file in the skill folder and then renames it over `SKILL.md`.
A bot can still change the file between the check and the rename; the check is not a transaction with bot work.
`skill_delete` refuses with `changed` when `SKILL.md` has another digest.
An empty `digest` deletes only a folder whose `SKILL.md` is absent or has more than 1 MiB.
It moves the folder to a hidden name first, and then removes it without following links or crossing mounts.
A removal that takes more than 4 seconds leaves the hidden rest, and a later delete removes it.
The guest skill tools of Hermes skip hidden names, so a bot does not see a staging or removed folder.

#### Host routes

The routes and bodies are the ones in the table above.
The status result of `POST /workspace/files/status` adds `skills`, a boolean for the image feature `workspace-skills-v1`.
`text` in a request or a result is at most 64 KiB of UTF-8.
A request body is at most 400 KiB, because JSON can escape characters.
`text` cannot have control characters other than tab, line feed, and carriage return.
The host checks the name, the size, and the front matter with `workspaces/skill_frontmatter.py` before the audit reservation.
Front matter must have `name`, equal to the folder name, and a `description`.
A host refusal of the text answers HTTP 422 with exactly `error` set to `invalid-skill` and `message`, a plain sentence that names the problem.
Nothing changes and no audit record is made for that refusal.
A known guest refusal answers HTTP 422 with exactly `error`.
A computer that is not awake answers HTTP 409 with the status result.
Any other failure answers HTTP 404 with the text that the change was not confirmed.
A list entry on the host has exactly `name`, `description`, `size`, `digest`, and `state`.
The host marks an `ok` entry `invalid` when its complete front matter breaks the Agent Skills rules.
The description is at most 200 characters on one line.

#### Audit on the host

The broker reserves the record before the guest call and records the exact outcome.
Save, delete, list and read each give their outcome to the audit sink, without the skill text.
A known guest refusal is recorded as refused.
A lost, invalid, or `unavailable` reply after a write starts is recorded as unknown.
No record holds the skill text.

### Personal skills: bot selection and use

The bot owner selects personal skills for a bot in the bot's Skills panel.
A bot can have at most 16 personal selections, in addition to its other selections.
A selection names the skill and keeps its description.
It does not copy the skill text.
The content service stores the selection under the owner's tenant, subject, and bot, as it stores other bot selections (ADR 0122).
Selection and removal use the chat edge with `private_chat` and the bot creator check, not `bot_authoring`.
A personal skill affects only the owner's own bots, so it needs no wider permission.
A recipient of a shared bot does not get the creator's personal selections.

`attached_skills.list` names the bot's selected personal skills with the source `personal`.
Their entries tell the bot to read the skill with the guest `skill_view` tool.
The host does not read the skill text into the list or into a host tool result.
The bot reads the file on its own computer as untrusted workspace content, as ADR 0024 and ADR 0112 state.
A skill never becomes a host system instruction, bot instructions, a tool grant, or an approval.
The list order is conversation attachments, then personal selections, then other bot selections, then the company library.
An earlier name hides a later name.

Bots on one computer are not isolated from each other.
Each of them can read, change, and list every file in the skills folder.
The guest `skills_list` tool still lists every skill in the folder.
The per-bot selection decides which skills the host list offers to a bot.
It is an application guard that guides the bot, not a boundary.

#### Implementation — 2026-10-21 (part B)

The chat edge has four actions with `private_chat`, and none of them needs `bot_authoring`.

| Action | Body | Result | Audit |
| --- | --- | --- | --- |
| `bot_personal_skills` | `bot` | the selections, each `name`, `description`, and `selected` | none (a read) |
| `bot_personal_select` | `bot`, `name`, `description` | the selection, or `refused` | the `bot` identifier |
| `bot_personal_remove` | `bot`, `name` | `true` | the `bot` identifier |
| `personal_skill_forget` | `name` | `removed`, the number of selections removed | no identifier field |

The content service checks the bot creator for the first three actions.
`personal_skill_forget` removes the name from every bot of the signed-in member, and the page calls it after a delete.
The content service keeps at most 200 characters of the description on one line.
A selection is not checked against the computer, because the host does not read the skills folder.
The panel shows a selected name that is not on the computer as "not on your computer", with Remove from bot.
The panel gets its Files token from `/desktop/authorize`, as Files does.
When the image has no `workspace-skills-v1`, the panel does not show "Your skills".
`attached_skills.list` marks a personal entry with `scope` `personal` and `read_with` `skill_view`.
`attached_skills.view` of a personal name answers a refusal that tells the bot to read it with `skill_view`.
A selected personal skill puts `attached_skills.list` and `attached_skills.view` first in the tool preload, as other offered skills do.

### Personal skills: compact Skills tab — 2026-10-21

The product owner reported on 2026-10-21 that the Skills tab of the chat panel did not show personal skills.
That tab showed only conversation attachments and catalog selections.
The tab now also lists the bot's personal selections from `bot_personal_skills`.
Each row has the scope label "Your skill · This bot" and Remove from bot.
Remove from bot calls `bot_personal_remove`, and the skill file stays on the computer.
The rows come from the selection store, so the computer does not need to be awake.
The order is conversation attachments, personal selections, and other bot selections.
When the personal read fails, the other rows stay and a small note says "Your own skills could not be loaded."
The tab shows "Your skills: N not used by this bot" when the member has personal skills that the bot does not use.
That line opens the Skills drawer at "Your skills".
The count comes from the Files skills list, so the line shows only when the computer is awake.
The tab reads that list only while the tab is on screen, and it never starts the computer.
Only the bot owner reads personal selections, and a shared bot recipient sees no personal rows and no count.
This note does not change the actions, the selection store, the audit, or authorization.
The tab adds no control.
The content service check of the owner stays an application guard.

### Personal skills: easy to find and added on save — 2026-10-21

The product owner reported on 2026-10-21 that the compact Skills tab of the bot "Inbox Triage" showed only "stocks · This conversation".
The computer was off and the bot used no personal skill, so nothing told the member that personal skills exist.
The bot owner now always sees a "Your skills ›" line in the compact tab.
When the computer is awake and the count is known, the line keeps the words "Your skills: N not used by this bot ›".
When the computer is off or the count is not known, the line shows "Your skills ›" with no count.
The line opens the Skills drawer at "Your skills", which offers Start computer when the computer is off.
The tab never starts the computer.
A shared bot recipient sees no line.

The owner also reported that a skill saved with /learn did not show in the Skills tab of the same bot.
A save wrote the file but did not select it for the bot, because selection was a separate step.
When the member saves a /learn draft, the page now also calls `bot_personal_select` for the bot of that conversation.
The page does this only when the member owns that bot.
The draft card then says "Saved and added to <bot>."
When the bot already uses 16 personal skills, the store refuses the selection, and the card says that the skill was saved but not added because of the limit.
When the selection fails after a successful save, the card says that the skill was saved but not added to the bot.
A new skill in the bot's Skills drawer has a "Use with this bot" checkbox that is on by default, and the member can turn it off.
The same rules and messages apply to that save.
A save and a selection stay two separate actions with two audit records.
This note does not change the selection store, the limit of 16, the audit, or authorization.
The content service check of the owner stays an application guard.

### Personal skills: audit

These actions reserve an audit record before the effect and record the exact outcome.

The actions are save from the panel or `/learn`, delete, select for a bot, and remove from a bot.
The audit sink never gets the skill text.
A refusal from the guest before the effect is recorded as refused.
Edits made in the terminal or by a bot with the file tools are not audited.

### Personal skills: company sharing

Company sharing stays on the existing publishing path.
A company administrator can author a company skill from the text, and it then follows ADR 0124 verification and publication.
A personal skill is not a tenant catalog entry and is never in the company catalog.

Dezk Enterprise covers this part; it is not in this repository.
A personal skill adds no permission, no tool, and no connector access.
Every action that a bot takes still passes the same permission, approval, egress, and audit checks.

### `/learn`

`/learn` asks the current bot to draft a personal skill from this conversation.
The member can add a short topic after the command, at most 200 characters.

1. The browser sends the chat action `learn` with the conversation and the topic (`private_chat`, the conversation owner).
2. The content service submits one ordinary turn of the owner with host-composed text, as the attachment reminder does (ADR 0091).
   The text asks the bot to write a skill and to call the host tool `personal_skills.draft` with `name`, `description`, and `text`.
3. The host tool checks the name, the front matter, and the 64 KiB bound.
   It stores the draft bound to the run owner, the bot, and the conversation, and it saves nothing on the computer.
   It answers the bot that the member will decide.
4. The chat shows a card with the full drafted text as plain text, and Save, Edit, and Cancel.
   When the name already exists, the card says so, and Save then replaces the skill only after the member confirms it.
5. Save calls the panel save route with `source` `learn`.
   Edit opens the text in the panel form before a save.
   Cancel removes the draft.

Only the member's Save makes a draft active.
There is no automatic save.
No host tool, chat action, or turn result lets a model save, edit, or delete a personal skill through the host.
A draft is not active, and no bot can read it through a host tool.
A conversation keeps at most four drafts, and a draft expires after 24 hours.
The draft is stored with the conversation's encrypted records and is removed with the conversation.

The `/learn` turn is a normal model call, so the host meters and accounts it.
It is a foreground turn that the member starts.
Hermes background learning, the curator, and `skill_manage` stay off (ADR 0112).

A bot with the file or terminal tools can still write a skill file itself, as ADR 0024 allows.
That write is a terminal edit: it is not a `/learn` save, and it is not audited.
The member's Save is an application guard and does not make the text safe.
The member can save text without reading it.

#### `/learn` implementation — 2026-10-21

The browser sends the chat action `learn` with exactly `conversation`, `request`, and `topic` (`private_chat`).
The topic is 0 to 200 printable characters on one line.
The edge submits one turn of the owner's with host-composed text that names `personal_skills.draft` and says that the bot must not write a skill file itself.
`personal_skills.draft` is a guest-called host tool of the `automation` class with exactly `name`, `description`, and `text`.
The worker offers it when the configuration has `host_personal_skill_tools`, which a guest-tools bot gets.
The tool calls the content effect `personal_skill.draft` of the admitted run.
The effect refuses a room turn.
When the text has no front matter, the effect adds front matter with the call's name and description.
The effect checks the text as the panel save does and answers a plain refusal that the bot can correct.
The draft is a content record of kind `skill-draft` of the turn that made it, encrypted under the owner's conversation key.
It is removed when its turn expires, when the member closes it, or 24 hours after it was made.
A conversation keeps at most four drafts, and a fifth call is refused.
The tool answers exactly `id`, `state` `pending`, and `name`, or exactly `refused`.
The turn records that answer, and the page shows a card for each pending draft.
The member's actions `learn_draft` and `learn_draft_close` (`private_chat`, the conversation owner) read and close a draft.
No content effect, tool, or chat action of the run reads, saves, or closes a draft.
Save on the card calls `POST /workspace/skills/save` with `source` `learn`, and then closes the draft.
When the name exists, the card asks the member to confirm, and Save then sends the digest of the current skill.
Edit opens the text in the "Your skills" form, where the member saves it.
Cancel closes the draft and saves nothing.
`personal_skills.draft` is an Ordinary host tool under ADR 0194, because the draft stays with the conversation's encrypted records.

#### Save failures on the draft card — 2026-10-21

The owner reported on 2026-10-21 that Save on a `/learn` draft card showed only "The change was not confirmed." and saved nothing.
The computer ran the personal skills image.
The request log of the host shows no `POST /workspace/skills/save` in that period.
It shows `POST /workspace/skills/list` answered 404 at 14:49, 14:51, 14:52, and 14:53 UTC, also after the owner restarted the computer.
`POST /workspace/files/list` and `POST /workspace/files/observe` also answered 404 in the same minutes.
The card read the list before Save, and the page mapped that 404 to the generic message.
The card and the panel call the list only when the status result has `skills` true, so the running image had `workspace-skills-v1`.
The old-image explanation is therefore not the cause of this report.
The edge answers 404 for every failure that it does not name, so the 404 does not tell why the guest call failed.
This note does not decide the guest cause; the guest file service state will show it.

The page now handles the skills routes as follows.

| Edge answer | Message | Class in the console |
| --- | --- | --- |
| 422 with `error` | the refusal message, as before | `refused` |
| 409 | "Your computer is not on. Start it to change your skills." | `off` |
| 404, and the status then has `skills` false | "Personal skills need a computer restart. Open Manage computer under the computer screen, choose Restart computer, then save again." | `restart` |
| 404 of a list or a read | "Files could not reach your computer. Try again." | `unreachable` |
| 404 of a save or a delete | "The change was not confirmed. Refresh before trying again." | `unconfirmed` |
| 403 after the one retry with a fresh token | "Your session or a security filter refused the save. Reload the page and try again." | `filter` |
| 413, or 400 of a save | "This skill is too large to send. SKILL.md can be at most 64 KiB." | `size` |
| 429 | "Files is busy with another change. Try again in a moment." | `busy` |
| 5xx or no reply | "Files could not reach your computer. Try again." | `unreachable` |

A 404 with the feature absent cannot hide a write, because the edge checks the image feature before the guest call.
A save that the member repeats after a lost reply cannot write twice, because a new save refuses an existing name and a replace refuses a changed digest.
The page still never repeats a write automatically.
The page refuses a `SKILL.md` larger than 64 KiB before it sends it.
Each failure writes one console warning with the route, the class, the HTTP status, and the edge error code.
The warning never holds the skill name or text.

The card reads the Files status when it opens and again before each Save.
When the status has `skills` false, the card shows the restart message, Manage computer (an internal issue), Check again, and Cancel, and it offers no Save.
Nothing is sent to the save route in that state.
A failed list no longer blocks Save.
The save then sends an empty digest, and an `exists` refusal makes the card read the current digest and ask the member to confirm the replace.
These are application guards in the browser; the edge and the guest still check every call.

#### Edge refusal classes — 2026-10-21

The cause of the 404 answers: Dezk Enterprise covers this part; it is not in this repository.

The edge now gives each refusal that it can tell apart a closed class.
A 404 answers exactly `error` with that class.
Each refusal writes one log line with the route, the HTTP status, and the class.
The class and the log line name no path, skill name, owner, or reply text.

| Class | Cause |
| --- | --- |
| `sign-in` | The login changed or admission refused it. |
| `not-current` | The computer state is not the current running generation. |
| `feature-missing` | The image does not advertise the feature of the route. |
| `not-live` | The provider does not confirm the running generation. |
| `generation-changed` | The generation changed during the call. |
| `audit-unavailable` | The audit sink refused the reservation or the outcome, or is not set up. |
| `audit-timeout` | The audit sink did not answer the reservation in time. |
| `computer-unreachable` | The host could not connect to the guest file service. |
| `guest-closed` | The guest closed the connection with no reply. |
| `guest-timeout` | The guest did not reply in time. |
| `guest-reply` | The guest reply did not have the closed shape. |
| `guest-<code>` | The guest replied with one of its closed error codes. |
| `invalid-request` | The host refused the request before the guest call. |
| `not-confirmed` | Any other failure. |

A refused Files start also logs one of `no-host`, `start-sign-in`, `start-not-held`, `start-busy`, `start-not-stopped`, `start-refused`, `start-state`, or `start-error`.
A start keeps its answer: the status result with HTTP 409 while the computer is not awake.
A known guest refusal of a change still answers HTTP 422, as before.
The page keeps its messages; the skills page writes the class into its console warning.
The classes are application guards and diagnostics, not a boundary.

### Skill commands — 2026-10-21

The product owner added skill commands to an internal change on 2026-10-21.
`/<skill-name>`, with optional text after it, asks the current bot to use one of its skills.

#### Which skills have a command

A skill has a command when the current bot can use it in this conversation.
The names come from the same reads as the compact Skills tab: `skills` (conversation attachments), `bot_personal_skills` (the owner's personal selections), and `bot_skills` (catalog selections for the bot).
The order is conversation attachments, personal selections, and catalog selections, and an earlier name hides a later name.
A shared bot recipient reads no personal or catalog selections of the creator, so only conversation attachments give that member a command.
A name must follow the skill-name rule: 1 to 64 lowercase letters, digits, and single hyphens.
A built-in command or alias always wins.
A skill with the name of a built-in command or alias gets no command, and it does not show in the list or in `/help`.
The match is exact and case-sensitive, as for built-in commands.
`/Daily-brief`, `/daily-brief2`, and the name of a skill that is not selected for the bot are sent unchanged as text.
When the member changes bot or conversation, the old skill commands go away before the new reads return.

#### What a skill command does

The composer sends one ordinary message through the same path as typed text.
The message has fixed wording: `Use your skill <name>.`, and the member's text, when there is some, on the next line.
The skill text is not put in the message.
The visible turn shows that wording, as the `/learn` turn shows its host-composed text.
So the turn itself says which skill was run, and the page adds no other label.
The composer status says "Asked the bot to use the skill <name>."

The command adds no tool, no permission, and no approval, and the server is not changed.
The bot gets no new structured hint.
`attached_skills.list` already names every skill that can have a command, because the command list comes from the same three sources.
A personal entry there tells the bot to read it with `skill_view`, and a catalog entry is read with `attached_skills.view`.
The bot then reads the skill as untrusted content, as the sections above state, and every action still passes the existing checks.

#### Paths that never run a skill command

These paths are the same as for built-in commands.
A proposed next step, Continue, a retried message, a queued message, a restored draft, and text from the server never run a skill command.
A retried skill command sends its earlier wording again as text, not `/<name>`.

#### List and help

The command list shows the skill commands after the built-in commands.
Each skill row has a mark: "Your skill" for a personal skill and "Skill" for a catalog skill.
The row shows the description, at most 120 characters on one line.
`/help` has a section "Skills of this bot" after the commands, with the same marks.
The list keeps the keyboard, phone, and screen reader behaviour of the built-in rows.
A long skill name wraps, so the list does not widen a phone page.

#### Compact tab tap target

The "Your skills ›" line of the compact Skills tab is at least 44 px high on a phone.

#### Not covered

This note does not change the skill stores, the selections, the chat actions, the audit, or authorization.
The skill command list is an application guard in the browser, not an authority.

### All personal skills have commands — 2026-10-21

The product owner decided on 2026-10-21 that every personal skill of the member has a command in a conversation with the member's own bot.
Before this note, only a personal skill that was selected for the bot or attached to the conversation had a command.
This note amends "Which skills have a command" and "What a skill command does" above.
Catalog skills keep the earlier rule: only an attached or selected catalog skill has a command.
A shared bot recipient gets no command for a personal skill.

#### Where the page learns the names

The names of personal skills are on the member's computer, and only `POST /workspace/skills/list` gives them.
The command list does not read the computer by itself.
It uses the lists that the page already reads: the compact Skills tab while it is on screen, the "Your skills" section of the drawer, and the `/learn` draft card.
The page keeps the last list in memory for the page session.
It does not clear the list when the computer goes to sleep, because the files stay on the disk.
A later list replaces it, so a deleted skill goes away at the next read.
The page does not keep the list in browser storage.
Before any list answers, for example when the computer is off since the page opened, only selected and attached skills have commands.
Then `/<name>` for any other name is sent unchanged as text, as before.
Only a skill with the state `ok` gets a command.
The order is conversation attachments, personal selections, catalog selections, and then the other personal skills.
An earlier name hides a later name, and a built-in command or alias always wins.

#### What the command does

The list marks such a skill "Your skill · attaches to this conversation".
When the member sends `/<name>` for it, the page first calls the chat action `skill_personal_attach` for the open conversation.
It then sends the usual message `Use your skill <name>.`, with the member's text on the next line.
The skill is not selected for the bot, and the next conversation of the bot does not offer it.
A reset of the conversation carries the attachment, as for other attachments.
When the attach is refused or fails, the page sends nothing, keeps the text, and shows the reason.
When the skill is already attached, for example from another page, the page only sends the message.
The status says "Attached your skill <name> to this conversation and asked the bot to use it."
The compact Skills tab shows the skill as "Your skill · This conversation" with Detach.
Detach calls `skill_personal_detach`, and the file stays on the computer.
A proposed next step, Continue, Retry, a queued message, and text from the server never attach a skill or run a command.

#### Chat actions

| Action | Body | Result | Audit |
| --- | --- | --- | --- |
| `skill_personal_attach` | `conversation`, `name`, `description` | `name`, `description`, `source` `personal`, `attached`; or `refused` | the `conversation` identifier |
| `skill_personal_detach` | `conversation`, `name` | `true` | the `conversation` identifier |

Both actions need `private_chat` and not `bot_authoring`.
The trusted login adapter supplies the owner; the body cannot name a tenant, an owner, or a bot.
The edge checks the conversation identifier before it reserves the record.
The content service accepts the attach only for the signed-in owner's current private conversation.
The bot of that conversation must be a bot that the owner created.
Another member's conversation, another company's conversation, a retired context, an unknown identifier, and a shared bot's conversation are not found.
The name follows the Agent Skills rule, and the content service keeps at most 200 characters of the description on one line.
One conversation holds at most 16 attachments in all, hub bundles and personal names together.
A seventeenth attach and a name that is already attached answer `refused`, and nothing changes.
The audit outcome of a refusal is `refused`, and the outcome of a not-found conversation is `failed`.
No record holds the skill text.
Delete of a personal skill (`personal_skill_forget`) also detaches it from every conversation of the owner.
The `skills` read of the conversation lists a personal attachment after the hub attachments with `source` `personal`.
The reminder of a personal attachment tells the bot to read the file with `skill_view`.

`attached_skills.list` names a personal attachment with the scope `personal` and `read_with` `skill_view`, only in that conversation and only for the bot it was attached with.
It comes first among the personal entries, before the bot's personal selections, and a name is listed once.
The host does not read the skill file, and `attached_skills.view` refuses the name as for a selected personal skill.
The bot reads the file with `skill_view` as untrusted content, as before.

#### Claim discipline

The command list and the session list of names are application guards in the browser.
The owner, conversation, and bot checks of the content service are application guards.
The audit emitter is an application guard; the open edition keeps no audit record (NullAudit).
The attachment is not isolation between bots of the member.

#### Not covered

- A command for a catalog skill that is not attached or selected.
- A command for a personal skill in a room or with a shared bot.
- A read of the computer only to fill the command list.
- A permanent bot selection from a command.

#### Required behavioral tests

1. The owner attaches a personal skill to their own conversation, and `attached_skills.list` names it there with the scope `personal` and not in another conversation.
2. A shared bot's conversation, another member's conversation, an unknown conversation, and another company's rows are not found.
3. The 16-attachment bound and a second attach of a name answer `refused`, and nothing changes.
4. Each attach and detach has its record, a refusal is recorded as refused, and no record holds the text.
5. A known unselected personal skill shows in the command list, its command attaches and then sends, and the Skills tab shows and detaches it.
6. With no list since the page opened, `/<name>` of an unselected skill is sent as text.
7. A shared bot gives no personal command, and a proposed or retried command never attaches.

### Claim discipline

| Control | Class |
| --- | --- |
| Command parser and its exact-match rule | Application guard in the browser |
| Chat edge and control-plane checks that a command reaches | Application guards, unchanged |
| Files edge authority for the skills routes | Application guard |
| Guest file service path rules for the skills root | Application guard in the guest; the guest is untrusted |
| Personal skill limits and name checks | Application guards |
| Per-bot personal selection | Application guard, not isolation between bots |
| Skill command list and its exact-match rule | Application guard in the browser |
| Personal skill attachment to one conversation | Application guard |
| Untrusted marking of skill text | Application guard |
| `/learn` draft store and the member's Save | Application guards |
| Separation between members' computers | Operating-system boundary (the microVM), unchanged |
| Effects that a bot takes after it reads a skill | Broker boundaries and host egress, unchanged |

## Changes to earlier decisions

Each item below is an explicit change to an earlier decision.
ADR 0157 is Accepted.
ADR 0122, ADR 0124, and ADR 0132 are Proposed, and this record treats their text as the current contract.
Each earlier record has a dated pointer note to this record.

- ADR 0122, line 29: selections come only from conversation attachments.
  Changed: a bot owner can also select personal skills on their computer, at most 16 for each bot.
- ADR 0122, line 38: the list has three sources.
  Changed: the order is conversation attachments, personal selections, other bot selections, and the company library.
- ADR 0124, line 81: the effective skill list holds attachments and eligible catalog selections.
  Changed: it also names the bot's personal selections, which the bot reads on its computer.
  A personal skill is not a tenant entry.
- ADR 0132, lines 23-24: the bot Skills panel shows attachments, selections, and one link.
  Changed: the panel also has "Your skills", with New skill, Edit, Delete, and selection for the bot.
- ADR 0157, line 215: in a restricting company, a skill reaches a run only as a verified, published catalog entry.
  Changed: Dezk Enterprise covers this part; it is not in this repository.

ADR 0024, ADR 0088, ADR 0091, and ADR 0112 have no conflict and are not changed.

## Consequences

A member can start a new conversation, stop a reply, or open a panel without the mouse.
Text that starts with `/` keeps its meaning unless it is exactly a command.
A member can keep a procedure as a skill on their computer and point chosen bots to it.
Personal skills are as durable as the computer disk, and a full computer reset removes them.
The panel works only while the computer is awake.
A bot can still read a skill that is not selected for it, and a bot can change a skill in the terminal without a record.
A model can propose a skill only as a draft that the member reads.
The skills routes need a guest image that advertises `workspace-skills-v1`.

## Rejected defaults

- Do not pass a command to Hermes or to the guest.
- Do not run a command from model output, a proposed next step, or a retried message.
- Do not refuse an unknown command; send it as text.
- Do not store personal skill text on the host.
- Do not require administrator or curator approval for a personal skill.
- Do not scan a personal skill on save.
- Do not save a `/learn` draft without the member's Save.
- Do not put skill text in the host prompt, bot instructions, or a tool grant.
- Do not describe the per-bot selection as isolation between bots.
- Do not audit terminal edits by watching the guest disk.

## Open implementation decisions

- The exact layout of the command list and the "Your skills" section within ADR 0178.
- The guest operation names and frame fields for the skills root.
- The exact host-composed `/learn` text.
- The control and the chat action for `/search`. Closed on 2026-10-21 by ADR 0204.

## Required behavioral tests

1. Each built command in the first set does what its control does and is refused where the control is refused.
2. Unknown commands, `/etc/hosts is broken`, and other text that starts with `/` are sent unchanged; `//help` sends `/help`.
3. A model-proposed `/new` and a retried `/new` are sent as text and do not start a new conversation.
4. The command list works with the keyboard, on a phone viewport, and with a screen reader name and live region.
5. A command with a missing or unknown argument does not send, keeps the text, and shows a plain message.
6. Dezk Enterprise covers this part; it is not in this repository.
7. A member creates, edits, and deletes a personal skill from the panel, and each change gives its outcome to the audit sink.
8. A selected personal skill is listed for that bot and not for another bot of the same member.
9. A personal skill survives a computer restart.
10. The 32-skill and size limits refuse with plain messages, and nothing changes.
11. An edit with a stale digest is refused, and the file stays as it was.
12. A shared bot recipient sees none of the creator's personal selections.
13. `/learn` shows the full draft, and no model call can save it; only the member's Save writes the file.
14. Dezk Enterprise covers this part; it is not in this repository.

## Resume command — 2026-11-03

The product owner asked for `/resume` on 2026-11-03.
`/resume` opens the Past conversations list of the open bot, the same list as the bot's ⋯ menu entry.
The member reopens a conversation from that list with its Reopen control.
The command takes no text.
It refuses in a room, with no open bot, and for a bot that has no Past conversations entry: a built-in assistant or a suspended bot.
The server checks are the checks of the menu entry; the command is an application guard, not an authority.
This section does not add reopening by title text.

## Recap command — 2026-12-28

Status: Proposed. The product owner has not accepted this amendment.

`/recap` shows the catch-up line of [ADR 0106](0106-member-conversation-list.md), "Where was I".
The same line shows by itself after an absence, so the command has a control with the same function.
The browser runs it. It sends no message, starts no model call and changes no conversation.
It takes the time that the line of this visit started at, or else the member's last message.
When nothing is new, the line says so.
