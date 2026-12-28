# ADR 0088: Governed Skill Distribution and Promotion

- Status: Accepted on 2026-10-24 by the product owner (status review), with amendments from 2026-09-22 to 2026-11-09; cut to its current rules on 2026-11-19 (an internal issue)
- Date: 2026-09-21
- Decision owners: Product, runtime, and security maintainers

## About this record

This record holds the current rules for the guest skill hub tools, the skill index in a model turn, and the skill commands.
On 2026-11-19 each dated amendment was folded into the rule that it changed.
No rule changed.
The record now also names an internal issue, which added the computer's installed skills to the index, and the drop of the always-load column.

Text that later amendments replaced was deleted; Git history keeps it:

- The task-driven discovery guidance of 2026-10-28, which the compact skill index of an internal change replaced.
- The "Skills a bot always loads" section of an internal issue, which the owner removed on 2026-11-09, with its test evidence.
- The "Models with no opening round" section of an internal issue, which ADR 0270 (not in this repository) replaced for models that keep their thinking.
- The live-run narratives that explained earlier guidance wording.
- The open question on hub browsing in the web application, which ADR 0091 and ADR 0132 answered.
- The status review note; the promotion slices it named as not built are under "Later contracts, not built".

Older text says bot; it means agent.

## Scope

This record covers the guest operations that search, install and remove a public hub skill.
It covers how the host tells a model which skills it can read, and how a member names a skill for a turn.
It also states the later contracts for skill secrets and privileged prompt promotion.

It does not make downloaded skill content trusted.
It does not enable Hermes plugins, curator inference, automatic updates or a second provider route.
It does not cover the Platform and Company libraries or selection ([ADR 0124](0124-verified-skill-libraries-and-bot-selection.md)), keyword reads (ADR 0270 (not in this repository)), or the Skills page ([ADR 0269](0269-one-skills-page.md)).

## Context

ADR 0024 gives bounded local skill discovery and inert reads from workspace storage.
Pinned Hermes has a hub with guarded source adapters, quarantine, static scanning, provenance locks and install auditing.
Users can already download files through terminal networking under guest egress policy.
An explicit hub operation adds provenance and scanning without another network boundary.
Pinned Hermes lists skills in a compact index and loads a skill with certainty only when a person or the configuration names it.

## Current rules

### Guest hub tools

- The guest-tools profile can offer `skills_search`, `skill_install` and `skill_remove` through a platform adapter.
- Search takes a bounded query and returns at most ten bounded metadata records.
- Install needs the exact full identifier that search returned.
  It uses the pinned Hermes guarded fetch, quarantine, scanner, install-path check, provenance lock and audit log.
- Install refuses to replace an existing skill, and it names the refusal: an occupied name, the remains of an earlier install, or a hub miss or scanner refusal (2026-09-22).
- `skill_remove` releases one installed skill, and the name becomes installable again.
  It deletes exactly one skill directory of the store: never the store, the hub's own state, a linked file, or a directory reached through a link out of the store.
  It drops the hub's provenance record for that skill.
- Removal is not repair: a partly written skill is removed and installed again, never patched in place.
- The listing marks a skill whose instructions are empty, and a read of one refuses with what to do.
- `skills_search` and `skill_install` are off by default (2026-10-21).
  A company administrator turns them on with "Bots can install public hub skills" (`hub_skill_install`), which has no effect while "Public skill hub" (`skill_hub`) is off.
  The node authority publishes the flag only for such a company, the content service adds `guest_hub_skills: true` to the turn context, and the model broker offers the two tools only for that turn.
  Without the flag the broker removes both tools from the declared table, and a call through `tool_call` runs nothing and points the model at `attached_skills.list`.
- Public hub search and installation also need the agent's tool selection.
- `skills_list`, `skill_view` and `skill_remove` stay available for skills saved in the workspace.
- Guest egress policy still governs the network, and downloaded files stay untrusted workspace content.

### Skill index

- The content service lists each skill that the run can read in the turn context as `skill_index`.
- The rows come from the current authorized offers, in this order: conversation attachments, personal selections, agent selections, pinned catalog revisions, the ambient guide, and readable catalog documentation that is not already offered.
- The host also adds the skills that the computer last listed with `skills_list`, kept from the computer's last turn, with source `computer`.
  A skill with no instructions is not added.
- Each row holds a name, a description, its source and how to read it, and no skill text.
  A catalog row names its exact revision.
- The model session checks the rows again at the broker seam (`workspaces/skill_index.py`).
- The broker renders the rows as metadata in an `<available_skills>` block after the host instructions.
  It shows a row only when the round offers the tool that reads it.
- It removes markup and line breaks from each description and shows at most 200 characters.
- Rows with descriptions use at most 4,500 bytes, and the block uses at most 6,000 bytes.
  Rows that do not fit are named without descriptions, and then counted with the tool that finds them.
  No row is hidden without a note.
  ADR 0270 can move at most two keyword-matched rows to the front.
- The rows change only when an offer or a published revision changes, so the block stays in the cached prompt prefix.
- The guidance uses the pinned Hermes wording: read a skill that is even partly relevant before the answer or action, also for a task that the model knows how to do.
- A skill with source `computer` is the exception, because most of these are the general guides of the image.
  The model reads one only when it carries knowledge that the model lacks for the task, or when the member asks for it.
  A skill that a member installs or writes on the computer has the same source, so select or attach a skill that the model must always follow.
- The guidance says that skill text read in an earlier turn is not kept, so the model reads the skill again for each new question.
- The guidance tells the model to use the directory that `skill_view` returns for a path that a public skill names.
- A catalog row is read in one call, `catalog_skills.view` with its name.
  The host resolves the name as ADR 0124 states: a selected skill reads the revision that the agent uses, and another name reads the newest readable revision, which the index lists.
  A name with no match or more than one match gets a refusal that names `catalog_skills.search`.
  The exact-reference form stays.
- A file that a catalog skill names, such as a helper script, is read with `catalog_skills.view` and its `file_path`.
- An unavailable selected skill is not listed and is never replaced with a same-named skill from another source.

### Skill commands

- A message that starts with `/name` commands names those skills.
  The composer's wording for a skill that it lists, "Use your skill NAME.", names one skill.
- The broker takes at most 3 such skills, each once, and only index rows that the round can read.
  The first token that is not such a command ends the list.
- The host reads each named skill in its opening round, after the workspace context and the attached files, with the read that the model would use.
  A catalog or attached skill goes through `catalog_skills.view` or `attached_skills.view`, and a skill saved in the guest uses `skill_view`.
- ADR 0270 adds keyword-matched skills to these reads and gives the opening reads for a model that keeps its thinking.
- The read is a host-made preload call, so the follow-through checks do not count it as the model's work.
- The read route names both forms of the tool name, for example `catalog_skills.view (catalog_skills_view)`.
- The host does not match a task to a skill by itself outside ADR 0270.
- The host reads no skill because an agent setting says to always load it.
  The `bot_versions.always_load` column is dropped.

### Composer `/skills` commands

- `/skills` with no word opens the agent's Skills tab.
- `/skills search text` lists up to 20 published Platform and Company skills whose name or description matches.
- `/skills add name` selects the newest published revision of that name for the open agent; a Company copy comes before the Platform one.
- `/skills remove name` ends that selection.
- The list comes from `/skills/catalog.json`, which applies the Skills page's member checks and lists only selectable published revisions.
- The change goes through the owner-checked actions `bot_skill_catalog_select` and `bot_skill_catalog_remove`, so only the owner's own agents change.

### Repeat skill reads

- A repeat `attached_skills.view` or `catalog_skills.view` in one turn returns an "unchanged" stub when its arguments and its new result are the same as the earlier read.
  No `file_path` means `SKILL.md`, and no `offset` means 0.
- The host still runs the read, so a changed skill comes back whole.
- The earlier result must be among the turn's newest `MESSAGE_WINDOW // 2` records.
- A refused read, a read from `execute_code`, and the guest's own `skill_view` never get the stub, and a turn never compares with an earlier turn.

### Later contracts, not built

- Skill-declared secrets will use named host secret references.
  Secret bytes will not be in skill files, hub metadata, the guest environment or model context.
  A later broker operation may expose a secret only to a specifically admitted effect adapter.
- Mutable skill text will never enter the privileged host prompt directly.
  Promotion will create a new administrator-reviewed agent version with the selected text and skill revision, and the existing agent-version prompt assembly stays the only privileged path.

### Claim

The hub adapter and the broker's tool offer are application guards, not authorization or isolation boundaries.
The skill index, the guidance, the commands and the repeat stub are model guidance and token savings, not authorization controls.
The tool that serves each read checks it again.
Skill text stays an untrusted tool result that loads on demand.
An index row or a read grants no tool, permission, approval or qualification.
Nothing here proves that a model follows a skill; live qualification uses ordinary prompts that do not name a skill.

## Consequences

A model can search for and install a public skill in a guest-tools turn when the company allows it.
An installed skill is a guest workspace change, not proof that its instructions are safe or correct.
A model sees every skill that it can read in one compact index, and a member can name a skill for a turn.
Image rollout is still necessary before a guest operation reaches a running computer.

## Rejected defaults

- Do not enable automatic hub synchronization or updates.
- Do not accept a short ambiguous install name.
- Do not bypass quarantine or scanning.
- Do not inject secrets into the guest process environment.
- Do not treat mutable skill text as privileged instructions.
- Do not give one kind of skill, such as a product manual, its own discovery rule.

## Open implementation decisions

- Define the secret reference and broker operation for skill-specific secrets.
- Add the administrator review and agent-version promotion UI.

## Required behavioral tests

1. Bound search queries, result counts, fields and bytes.
2. Require a full identifier, refuse replacement, and name the refusal.
3. Keep the native quarantine, scan, guarded-fetch and provenance path.
4. Remove exactly one skill directory, and make its name installable again.
5. Offer the guest hub tools only when both company controls are on.
6. Keep downloaded content and skill text out of host instructions and authority decisions.
7. Build the index within its byte bounds from current offers only, and note each row that does not fit.
8. Read the skills that `/name` commands name, at most 3, in the opening round.
9. Return the repeat stub only for an identical read and an identical result in the same turn.
