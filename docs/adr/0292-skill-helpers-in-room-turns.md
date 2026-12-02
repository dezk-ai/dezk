# ADR 0292: Skill helpers in room turns

- Status: Proposed; first slice is model-written files (amendment of 2026-11-16)
- Date: 2026-11-16
- Decision owners: Product owner, model and agent maintainers
- Issues: An internal issue (host tool), an internal change (`crm-room` skill)
- Builds on: ADR 0133 (not in this repository), [ADR 0243](0243-agentic-loop-on-the-host.md), ADR 0254 (not in this repository), ADR 0267 (not in this repository), ADR 0270 (not in this repository)

## Scope

This record lets a room turn run one pinned helper of a catalog skill on a copy of the room folder.
It adds one host tool, `room.skill.run`, one room profile entry, one skill metadata key and one check when staged files publish.
Its first user is the `crm-room` skill, which keeps a company's customer records in a room folder.

This record does not give a room turn a terminal, `execute_code`, a browser, network access, or a write or send tool of a connector.
It does not run a helper on the host.
It does not run the helpers of a member's personal skill.
It does not let a member's private agent read a room or its folder.
It does not add a shared company database or a store outside the room folder.
It does not add mail to customers from a room.
It does not add an interactive CRM screen, a form, or a CRM entry in the navigation; the first version is read only (owner, 2026-11-16).
It does not connect HubSpot, Salesforce or another CRM.

## Context

The owner asked on 2026-11-16 for a CRM in which each member shares customer updates through a chat room.
The owner decided that the CRM is a skill and not host code.
The owner then agreed that rooms need support for helper scripts, because a skill cannot add it.

Other agent platforms put the CRM in the team chat.
Salesforce binds a Slack channel to one record and keeps the channel history on the record.
HubSpot Breeze, Attio and Agentforce create and update records from plain words in Slack.
HubSpot shows the changes on a card before it writes.
In a shared channel these agents answer only when a person mentions them.
General agent platforms keep no CRM store; each member connects HubSpot or Salesforce through MCP with the member's own permissions.
Users report duplicate accounts, invented commitments and wrong deal stages from notes, and too many alerts.
Prompt injection through a shared channel or a web form took data out of Slack AI (2024) and Agentforce (2025).

The room folder (ADR 0254) is the only store that every member of a room can read and that agents can write.
Every current member can list and download it.
A room turn writes it with `room.files.write`, and a write publishes only when the answer posts.
File names are flat: a name is never a path.
A file that an agent writes is at most 256 KB, and the folder holds at most 200 files and 100 MB.
The last write of a name wins; nothing compares the version that a turn read with the version in the folder.

A room turn offers no terminal, file-change or skill-script tool (ADR 0133).
So a skill in a room depends on the model to write each record file correctly.
ADR 0267 found that this is not reliable for to-do lists, and moved every write into one helper, `todo.py`.

Each room turn has its own fresh room workspace, with no persistent disk, browser profile or owner state (ADR 0133).
Since 2026-11-14 the host fences its first generation with no boot, and a turn that does not need it never starts it (ADR 0243, amendments of 2026-11-14).
ADR 0243 already lets a tool that needs a computer start that workspace.

## Decision

### 1. The owner turns on a skill for one room

The room profile (ADR 0254) gets one new entry kind, `skill:<name>`.
Only the owner of the room agent sets it, as for the other profile entries.
Text in the room never changes the profile.
`<name>` is a catalog skill that the agent has selected.
A profile names at most 4 skills.

### 2. The skill pins its room helpers

A skill declares its room helpers in `SKILL.md`:

```yaml
metadata:
  dezk:
    room_helpers:
      crm.py: <sha256 of the file>
    room_files: crm-
```

`room_helpers` maps each helper file of the skill to its SHA-256.
`room_files` is one file name prefix.
A helper sees and changes only the folder files whose names start with that prefix.
A skill with no `room_helpers` key cannot run in a room.

### 3. The `room.skill.run` host tool

The host offers `room.skill.run` only in a room turn, and only when the agent's room profile names at least one skill.
The call is `{skill, helper, args, stdin}`.
`skill` is a skill of the profile, and `helper` is a key of its `room_helpers`.
`args` is a list of at most 32 strings of at most 2 KB each, and `stdin` is text of at most 48 KB.

For each call the host does these steps in this order:

1. It reads the helper from the catalog revision that the turn froze, and it refuses the call when the SHA-256 is not the pinned one.
2. It boots the turn's room workspace on the first call of the turn, and it uses the same workspace for later calls.
3. It copies in the helper, and the folder files that have the skill's prefix, as this turn sees them: its own staged version first, then the folder version.
4. It records the SHA-256 of each folder file that it copied, as the base of that file.
5. It runs `python3 -I <helper> <args>` in an empty working folder that holds the copied files, with `stdin` as standard input.
6. The run has no network, a limit of 20 seconds and a limit of 256 MiB of memory.
7. It returns the exit status, standard output up to 48 KB, and standard error up to 4 KB, marked as untrusted.
8. It reads each file with the prefix that the run added or changed, and it stages each one as `room.files.write` stages a write.
9. A file over 256 KB, a name that is not a flat file name, or a file past the folder limits is not staged, and the result names it.

A helper never deletes a folder file in this version.
The turn's answer then posts under the rule that it has today.
An answer that read a connector waits for the owner's review, and its files publish only on approval.

### 4. A file that changed after the copy is not saved

When the staged files of a turn publish, the host compares each base with the SHA-256 of the file in the folder.
When they differ, the host does not publish that file, and the post names it as not saved because the room changed it.
A file that `room.files.write` staged keeps the current rule, so a model write with no base still replaces the file.
The next turn runs the helper again on the new version.

### 5. Security claims

A helper runs in the turn's room workspace, never on the host and never in the owner's workspace.
The separation of that workspace from the owner's workspace is an application guard over workspace placement until ADR 0058 (not in this repository) qualifies the room workspace (ADR 0133).
After that qualification it is an operating-system boundary.
The refusal of a skill that the profile does not name is a broker boundary, as for the other profile refusals.
The SHA-256 check, the prefix rule, the size limits and the base-version check are application guards.
The run has no network: the room workspace gets a deny-all egress policy for the run, through the host-enforced user egress policy.
The helper reads room text, and room text is untrusted.
A helper is fixed code, so a prompt in a post can make wrong records but cannot make a network call, a send, or a write outside the room folder.
Every member of the room can read every file that a helper writes.
A company that must keep one account away from some members puts that account in its own invitation-only room.

### 6. Cost

Only a turn that calls `room.skill.run` starts its room workspace, so it pays one cold boot.
A turn that only reads or answers starts no computer, as today.
The limit of 50 turns of one owner in one room in one day stays.

## First user: `crm-room`

The platform skill `crm-room` keeps customer records in a room folder.
Its helper `crm.py` is the only writer of the files that start with `crm-`.
It uses the Python standard library only.

| File | Content |
| --- | --- |
| `crm-index.md` | One table: account, owner, stage, value, next step, due date, last update. |
| `crm-acct-<slug>.md` | One account: fixed header fields, contacts, open next steps. |
| `crm-log-<yyyy-mm>.md` | Lines that are only added: date, account, member who reported it, update, post. |
| `crm-board.html` | The pipeline as a board: one column for each stage, one card for each deal, late next steps marked, the total of each stage. |
| `crm-view-<name>.html` | Fixed views: one for each member who owns accounts, `closing-this-month` and `overdue`. |

The commands are `update`, `new-account`, `fix`, `ask`, `digest` and `rebuild-index`.
`new-account` lists near matches of the name in the index and makes no account when one matches; the agent then asks the member.
`rebuild-index` makes the index again from the account files and the log.
Each command that changes a record also writes the board and the views again.

### A read-only screen

The owner chose a read-only screen for the first version on 2026-11-16.
The room's Folder pane and the file chips under a post already open a folder file in the file preview (ADR 0145).
The preview shows Markdown with its tables, CSV as a table, and HTML in a frame with no scripts and no forms.
So the board and the views are static HTML that `crm.py` writes, with no script, no form and no outside link or resource.
Each answer that changes a record has a chip that opens the board; the preview says when the folder copy changed after that post.
A member changes a record only with a post.
The board has no filter or search, because the preview runs no script; the fixed views take their place.
An interactive screen, for example a room app that runs a skill's app on its folder and sends each edit through the pinned helper, is a later decision.

A member writes `@<agent> Acme: call with Dana, wants pricing by Friday, deal about 40k` in the room.
The agent runs `crm.py update` and shows the exact change in its answer.
The answer is the record of the change that every member sees, and the log line names the member who wrote the post.
A member corrects a change with `@<agent> fix: …`.
When the agent is not sure which account a post names, it asks and changes nothing.

A room routine (ADR 0254) runs `crm.py digest` on weekdays and posts one message.
The digest lists next steps that are due or late, accounts with no log line for 10 days, and the accounts that changed on the day before.
The routine changes no record.

Mail to a customer stays in the member's private chat, with the member's own mail connector and its approval card.
The skill `sales-follow-up` writes the draft there.

### Limits of the first version

- A member's private agent cannot read the room or its folder, so a member copies customer context into a private chat.
- The folder holds about 190 accounts in one room.
- A busy room can reach the limit of 50 turns of one owner in one day; a second member then adds their own agent with the same skill.
- A room routine pauses when the room's members change, and its owner approves it again.
- Members correct records only through posts, because members cannot write to the folder.
- The screen is read only and has no filter or search.

## Alternatives considered

- Let the model write the record files with `room.files.write`.
  ADR 0267 found model-written records unreliable, and nothing checks the format.
- Run the helper on the host.
  The host would run code on room text with no operating-system boundary, against the rule that workspaces have no host filesystem access.
- Give room turns a terminal and `execute_code`.
  This gives the model any command, not one pinned helper, and ADR 0133 removed these tools on purpose.
- Keep the CRM in a company-shared app (ADR 0138) on one member's computer.
  Only that member's agents can reach its data, and it stops when that member leaves.
- Add a structured room store with a schema that the host checks.
  This is host code for each kind of record; a pinned helper keeps the record rules in the skill.

## Open points

- The room workspace image must have `python3`, and the slice must confirm it.
- The slice must confirm that the deny-all egress policy applies to a room workspace that boots for a helper.
- Whether a member's personal skill can declare room helpers is a later decision.
- Whether a member's private agent can read the rooms of that member is a separate decision.

## Amendment, 2026-11-16: measure model-written files first

A trace of the code on 2026-11-16 found that sections 3 and 5 need more than one host tool.

- A room computer is text-only: the guest turns off every local tool (`guest/hermes/tool_runner.py`), so no path runs a command in it.
  The guest file service reads and writes files but runs no command.
- The guest has no mode that runs one command with no network; a room computer has the company's ordinary egress policy.
- A host tool runs in the broker and cannot reach the guest's turn stream.
- A turn reads the current skill catalog at each call; no skill revision is frozen for the turn.
- ADR 0133 says that a room turn offers no skill-script tool, so this record must amend ADR 0133 when the host tool is built.

So section 3 needs a guest runner in the image, a no-network run in the guest, a new broker path and a frozen skill read.
That is several changes, with a new guest image.

The owner chose on 2026-11-16 to measure first.
`crm-room` version 0.1 writes its files with `room.files.write`, with small fixed templates, and adds log lines only with `append`.
It has no `crm.py`, no board and no fixed views; the folder preview shows `crm-index.md` as a table.
A live check measures how often the agent writes the files correctly.
The host tool of sections 2 to 4 is built only when that check shows that model-written files are not reliable enough.
The first code of section 1 and of the pins in section 2 is on a branch, not merged.

## Amendment, 2026-11-16: the skill must reach the room turn

The second live check found that a room turn could not read `crm-room` from the catalog, so the first check passed only because the skill text was in the owner's room notes.
ADR 0133, amendment of 2026-11-16, lets a room turn read the agent's platform skills and company-wide skills.
`crm-room` 0.1.2 adds the keywords that a first post uses, such as "lead" and "accounts", so that the host preloads the skill.

## Amendment, 2026-11-16: how a room turn runs a helper

The owner chose on 2026-11-16 to build the runner in full after the second live check.
A transcript record between the host and a computer holds at most 16 KiB, so the helper, the files and the changed files do not travel in a tool result or a programmatic read.

- The model calls the host tool `room.skill.run`; the profile admits it only when it names a skill (section 1).
- The room computer relays the call as a streamed call with closed `tool.room_skill.*` frames, as `file.show` streams bytes.
- The host builds one bundle of at most 1 MiB: the pinned helper, read and checked through the content service, and the folder files with the skill's prefix, read in pieces.
- The guest pulls the bundle in pieces of at most 1 MiB, each checked by SHA-256, and the whole bundle by its SHA-256.
- The guest runs `python3 -I <helper>` in an empty folder through `unshare --map-root-user --net`, with a 20 second, 256 MiB and file size limit; the guest worker is an ordinary user, so the run takes its own user and network namespaces (image `1a4f5664`).
- The guest streams back at most 2 MiB: the exit code, the output, and the files with the prefix that the run added or changed.
- The host stages each file in pieces of 40 KiB, with the base it sent (section 4); a new file expects no file.
- The tool result, and so the transcript record, holds only a short summary of the run.
- A run refuses when this answer already changed a file with the prefix, so the base always names a folder version.

Section 3's step list is replaced by this list; the limits of section 3 stay.
ADR 0133 is amended on the same date: a room turn offers this one helper tool, and still offers no terminal, file or `execute_code` tool.

## Amendment, 2026-11-17: room views

The owner said on 2026-11-17 that a folder of record files is not friendly to read.
The owner chose a Views section in the room panel in place of browsing files.
The screen stays read-only, as the decision of 2026-11-16 says.

A skill with room helpers can name its views in `metadata.dezk.room_views`.
The value is a mapping of file to title, in the order that the panel shows them.
It holds 1 to 6 views.
Each file is an HTML file under the skill's `room_files` prefix.
Each title is 1 to 40 characters of plain text.
A declaration that is not exact gives no views, and the skill stays usable.

`crm-room` 0.3 names four views: Pipeline (`crm-board.html`), Due and late, All accounts, and By owner.
`crm.py` writes each view again after each command that changes a record.
A view is static HTML with no script, no form, and no outside link or resource.

The room panel shows the Views section first when an agent in the room reads such a skill.
It shows a view only when its file is in the folder.
A view opens beside the room in the file preview of ADR 0145, which runs no script, and it follows folder changes.
The folder list folds the files under the prefix into one line, which opens to the list.
A post that saved record files shows the skill's views as chips, not each file.

A member changes a record only with a post to the agent.
The views give no search and no filter, because the preview runs no script.
The Views section is a display choice; it is not a security control.
This amendment does not decide an interactive screen.
