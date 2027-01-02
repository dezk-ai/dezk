# Platform Skill Seeds

These public source files are maintained bundles for the Platform scope of the Skills Hub.
Each install upgrade runs `refresh_platform_seeds --release-skills` for every seed of its release that passed the build scan, and keeps earlier revisions (ADR 0247).
On an install, a member adds or updates a skill from the hub, and the install upgrade publishes the scanned seeds of its release there.
A revision becomes readable only with a safe scan and a reason.
A `safe` scan is enough to publish a revision; synthetic qualification evidence is optional (ADR 0124).
A qualified publication, with that evidence, is offered only on the profiles that the evidence covers.
Published revisions become available for agent selection only on a compatible runtime profile.
Selecting one for an agent does not authorize a connector, network request, file operation, or external message.

A seed is not evidence that every model follows it or that its exact revision completed a real guest turn.

## Names

A platform skill name follows one rule.
`dezk-help-<topic>` and `dezk-help` are product help guides.
`dezk-admin-<task>` is a skill for a host assistant only; an extension can name other host assistant skills in the same way.
A member connector skill has the provider's name.
Every other skill has a plain task name with no `dezk-` prefix.
`agent-todo` keeps its name, because agents' notes and routine prompts name it.
`RENAMED_SKILLS` in `workspaces/skill_catalog_contract.py` maps each old name, so a member's stored assistant choice still applies.

## Edition tag

Each edition reads the one skills hub.
Each seed names the edition that it needs in `metadata.dezk.edition` of its `SKILL.md`: `open` for a seed that each edition can use, or the edition whose feature it needs.
A change of the tag raises the version of the seed.
An install of the open edition offers, lists and copies only a hub skill whose tag is `open`.
A hub skill with no tag fails closed there, so an operator who publishes a new open skill tags it `open`.
The tag is in the signed bundle, so the index shape does not change, and an older install ignores the key.
The tag is an application guard, not a boundary.
This section does not say which seeds have a tag.

## Dezk product guide

`dezk-help-admin` is the self-contained product guide for agent model choices, member computer sizes, company models, the Admin assistant, and skills.
Its source-to-section map is `dezk-help-admin.maintenance.json`, outside the published bundle.
The product and skill maintainers review that map when a listed workflow changes.
They update the guide and affected scenarios together; the new revision is published after a `safe` scan, as the publication rule above states.
The seed is not a claim that this revision is published or that a model follows its instructions.
CI and scenario checks do not publish it automatically.

## Dezk member help

`dezk-help` covers ordinary member workflows for agents, chats, files, skills, routines, connections, and the shared computer.
Its source-to-section map is `dezk-help.maintenance.json`, outside the published bundle.
Both manuals use the shared managed documentation search and read path without an agent selection.
Qualified selections remain separate from documentation reads.
No new publisher uses a reserved ambient guide offer.
The seed needs a scan and a qualification of its exact digest before qualified publication.
The qualification profile is `desktop-v1`; no broader profile evidence is claimed.
Review and update this help, its map, and affected scenarios when a mapped workflow changes.
The same publication and evidence limits stated above apply.

## Help guides for one topic

`dezk-help-rooms` and `dezk-help-skills` follow ADR 0265.
`dezk-help` and `dezk-help-admin` are the entry points and name these guides.
Each guide is one `SKILL.md` with a map beside it.

## Markdown documents

`markdown-documents` says how an agent lays out a Markdown file for the Dezk file view.
It uses the view's property card, contents list, status labels, callouts, task lists and code blocks.
It loads on its keywords only, and it needs no host code.

## Clean UI

`clean-ui` is an original Agent Platform skill that guides agents to remove redundant text, decorative chrome, and layout clutter when building interactive pages, web apps, and HTML artifacts.
It needs no host code and grants no tool, network, connector, publication, or computer-size permission.
Its guidance does not guarantee visual output quality on every model turn.

## To-do lists

`agent-todo` keeps lasting lists as markdown files on the computer (ADR 0267).
It needs no host code.
Its `todo.py` builds no page link of its own.
It loads an extension `todo_extension.py` from its own folder when one is there, and keeps the text as written when none is.
Since revision 2.2.0 an extension also adds its own options to `add` and `note`.
This seed has no extension, so its app shows no link and its commands take no extension option.

## Goals

`goal` tells an agent how to agree on one objective and a check with the member, and how to prove that it is done.
The agent proposes the goal with the `goal` host tool, and the member starts it on a card (ADR 0316 section 8).
The host starts each run as a background job, and it keeps the run limit and the budget.
The member resumes or clears the goal in the agent panel.
Before revision 2.0.0, the helper `goal.py` kept the goal in the agent's Goals folder, and each run scheduled the next one as a routine.
Such a goal continues until it ends, with the copy of the helper that is on the agent's computer.

## Memory tidy

`memory-tidy` finds old, repeated and conflicting entries in an agent's own note and in the member's profile (dezk-ai/dezk#363).
It reads the date of each entry from `workspace_notes`, checks old entries with `conversation_history.search`, and changes wording with `memory`.
It proposes each removal, and the member confirms it in a chat.
A member can run it each week as a routine.
The host keeps the date and the conversation of each entry in a record beside the note; the note text and its format do not change.
The host refuses a `memory` removal in a routine run or an agent message turn.
That refusal is an application guard, not a boundary: a patch can still change an entry.

## Migrate from Grok

`migrate-from-grok` guides a member from a Grok Bot export archive (config-first workspace-wide zip, single-bot zip, or account JSON) into Dezk agents, bounded memory indexes, `SKILL.md` skills, `.page.json` pages, simple web apps, and scheduled routines.
It bundles the stdlib-only helper `migrate_grok.py` to scan and redact secrets, split oversized memories into `~/context/`, flag stale routines, and extract an egress domain checklist.
It needs no extra authority and proposes new agents only through `bot.propose_create` approval cards.

## Project plans

`project-plan` keeps project plans as markdown files on the computer (ADR 0272).
Its helper `plan.py` schedules tasks in working days and finds the critical path, and `plan_app.py` shows a Gantt chart for the member alone.
It needs no host code.

## Customer records in a room

`crm-room` keeps a company's customer records as files in a room folder (ADR 0292).
Members post customer updates in the room, and the agent runs the pinned helper `crm.py` with `room.skill.run`.
The helper is the only writer of `crm-index.md`, one `crm-acct-<slug>.md` for each account, the contacts list `crm-contacts.md` with each person's emails, phones and social profiles, one `crm-log-<yyyy-mm>.md` for each month and the five read-only views that `metadata.dezk.room_views` lists: the board `crm-board.html`, `crm-view-due.html`, `crm-view-accounts.html`, `crm-view-owners.html` and `crm-view-contacts.html`.
It refuses near duplicate names and bad values for each change, and it does the counting for questions and the digest.
The agent's owner turns on "crm-room (skill helpers)" under Sources for the room; the helper runs in the room computer with no network.
Every member of the room can open the files; the room panel lists the views under Views, and the preview shows them as static pages.
A weekday routine posts a digest and changes no file.
It grants no connector, network, mail or schedule permission.
The seed needs a scan and a qualification of its exact digest before qualified publication.

## Admin assistant setup

`dezk-admin-mcp` and `dezk-admin-onboarding` are for the Admin assistant only.
They read the company's state and prepare proposals, and they do not appear in the hub.

## Help review

Each `dezk-*.maintenance.json` map names the sources and the workflow scenarios of each section of its guide.
`workspaces/test_skill_frontmatter.py` checks that each map names real sections, sources and scenarios.
When a mapped source changes, read the mapped section against the change and correct the section if it is wrong.

## Other platform procedures

`decision-brief` adapts the MIT-licensed Hermes `one-three-one-rule` procedure by Willard Moore.
It is only for the host assistants, with `source-summary`: an agent does this work without a skill.
It keeps the decision structure while allowing fewer than three options when fewer are viable.
Source: https://github.com/NousResearch/hermes-agent/blob/main/optional-skills/communication/one-three-one-rule/SKILL.md

`document-actions` adapts the MIT-licensed Hermes `document-to-action-items` procedure by Ben Barclay and Hermes Agent.
It extracts cited actions from documents already available to the agent and makes no external task write.
Source: https://github.com/NousResearch/hermes-agent/blob/main/skills/productivity/document-to-action-items/SKILL.md

`create-and-deliver-documents` makes PPTX decks (ADR 0273).
Its deck rules (one idea per slide, a title that states the point, and the source of each number) adapt the MIT-licensed Hermes `powerpoint` skill by Nous Research and the Apache-2.0 Hermes `pptx-author` skill by Anthropic, adapted by Nous Research.
The `documents.py` deck code is new; it copies no code from either skill.
Since 2.0.0 it builds themed Word and PowerPoint files from blocks, makes PDFs through the computer's LibreOffice, and checks pages with `documents.py check` (ADR 0273 amendment).
Sources: https://github.com/NousResearch/hermes-agent/blob/main/skills/productivity/powerpoint/SKILL.md and https://github.com/NousResearch/hermes-agent/blob/main/optional-skills/finance/pptx-author/SKILL.md

`stock-quotes-news` is an original Agent Platform procedure for sourced quotes and related news.
It requires a verified security identity, quote timestamp and session, publisher attribution, and explicit missing-data limits.
It has no provider-specific dependency and grants no market-data, trading, or alert permission.
Its `news_links.py` helper extracts observed article anchors without guessing headline slugs.
It names both browser tool forms, because computers on the `browser-hermes-names-v1` image use Hermes's `browser_*` names.
Its `market.py` keeps the member's shared quotes file, `/run/workspace/home/market/quotes.json`: a quote is recorded only as its quote page showed it, and `need` names the tickers to read again. Other apps on the computer read that file.

The adaptations do not add a tool, network access, or write permission.

## Security briefing

`security-briefing` is an original Agent Platform procedure for the Chief Security Officer template.
It reads the member's mail and files through the member's own connections and reports security alerts, advisories, suspected phishing, access changes and vendor notices by priority, with sources.
It checks advisories only against a software list that the member supplies, and it says "cannot tell" without one.
It has no helper file, and it grants no tool, network, connector or write permission.
It does not scan, test or change any system, and it does not send or change mail.
The seed needs a scan and a qualification of its exact digest before qualified publication.

`security-audit-review` reviews security evidence that the member supplies, such as configuration exports, scanner and benchmark reports, access reviews, policies and pentest reports.
It compares the evidence with a checklist that the member names, or with a short baseline, and marks each control Met, Gap, Partly or No evidence with its source.
It does not run a scan, a benchmark tool or a command against a system, and it does not repeat a secret that it finds.
It has no helper file, and it grants no tool, network, connector or write permission.
It does not cover scans or server audits.
The seed needs a scan and a qualification of its exact digest before qualified publication.

## Canned agent procedures

These seeds give the ready-made agents a procedure for their main task.
None has a helper file, and none grants a tool, network, connector or write permission.
Each change to mail, calendar or files still waits for the member's approval.
- `inbox-triage` (Inbox Triage, Sales Follow-up, Customer Success, Chief of Staff) adapts the MIT-licensed Hermes `email-inbox-triage` procedure by Ben Barclay and Hermes Agent, without its send and archive steps.
- `meeting-prep` (Meeting Prep, Chief of Staff) is an original procedure for a sourced meeting brief.
- `meeting-recap` (Meeting Prep, Chief of Staff, Project Manager) is an original procedure for a sourced post-meeting recap: decisions, task owners, open items, and optional follow-up drafts.
- `web-research` (Research Analyst, Market & Competitor Watch) adapts the MIT-licensed Hermes `grounded-citations` procedure by Hermes Agent and Teknium, without its ledger script.
- `competitor-watch` (Market & Competitor Watch) adapts the MIT-licensed Hermes `competitor-news-monitor` procedure by Ben Barclay and Hermes Agent; a Dezk routine replaces its cron job and state file.
- `contract-review` (Contract Review) extracts terms, dates and risks with clause numbers; it is not legal advice.
- `helpdesk-triage` (IT Helpdesk) sorts IT requests and alerts and suggests safe first steps.
- `candidate-screening` (Recruiter) compares candidates with job-related criteria only; a person makes every hiring decision.
Sources: https://github.com/NousResearch/hermes-agent/tree/main/skills/email/email-inbox-triage, https://github.com/NousResearch/hermes-agent/tree/main/skills/research/grounded-citations, https://github.com/NousResearch/hermes-agent/tree/main/skills/research/competitor-news-monitor
Each seed needs a scan and a qualification of its exact digest before qualified publication.

## Interactive charts

`interactive-charts` shows scatter plots, correlation heatmaps, 3D points and surfaces as a page in the chat.
Its `charts.py` helper turns a CSV into the chart data with the standard library and packages the page; `page.tsx` is the starter.
It uses the page-kit charts of ADR 0224 and grants no tool, network or file permission.
The seed needs a scan and a qualification of its exact digest before qualified publication.

## Artifact workflow skills

`build-and-share-app` builds and tests a small public workspace app and requests member approval for sharing.
Its `app.py` starter uses relative URLs and server-side SQLite state without cookies or browser storage.
Every visitor can read and edit its notes; it is not an authenticated company portal.

`dashboard` builds a general interactive page under ADR 0224: an explainer, a comparison, a calculator, a checklist or a report with tabs and filters.
Its `page.py` helper packages `data.json` and `page.tsx` into a page file for file.show, and `page.tsx` is a starter page.
It grants no permission, and a page has no network access.

`dashboard` holds every page procedure, and it adapts the MIT-licensed Hermes `live-dashboard` procedure by Teknium and Hermes Agent.
It keeps a page current with a routine, and a page that is not current says that it is a snapshot.
Its old names `dezk-page` and `dezk-dashboard` have no mapping in `RENAMED_SKILLS`; a member or an agent selects `dashboard` again.

`analyze-local-files` analyzes an exact set of supplied workspace files.
Its `inspect_csv.py` helper validates CSV shape and records hashes, row counts, missing cells, and bounded decimal totals.
It does not modify the originals or publish the inputs.

`create-and-deliver-documents` generates PDF, DOCX, or XLSX, reopens the format, and shows the validated artifact beside the chat.
Its `documents.py` helper preserves formula-like spreadsheet text and refuses existing outputs.
The starter PDF layout supports Latin text; other scripts need an available Unicode font and equivalent validation.

All three are original Agent Platform skills.
Revisions 1.0.6 and 2.2.3 of `analyze-local-files` and `create-and-deliver-documents` need a new qualification of each exact digest.
Required tool and effect permissions still govern selection and execution.

## Data Scientist candidates

`diagrams` is an original Agent Platform skill. Its `diagrams.py` lays out flowcharts, swimlanes, org charts and timelines in Python and writes SVG, a PNG drawn with Pillow, and an editable PowerPoint slide; its `labelled` kind puts callout labels with leader lines on a picture, and `grid` helps a model read where each part is; it copies no code from the Hermes `architecture-diagram`, `concept-diagrams` or `excalidraw` skills. For a quick diagram the skill has the agent write a Mermaid block, which the chat draws.

`data-analysis-2d` is an original Agent Platform skill. It also holds the heatmap rules, and the mesh and volume rules and the model training rules of the former `data-analysis-3d` and `model-training`.
They are source candidates; local package checks do not prove desktop-v1 qualification or model behavior.
Scan and qualify the exact bundles on desktop-v1 before publication.

The 2D bundle holds the shared project installer and full wheel locks for core analysis, mesh work, and CPU training.
The other three skills depend on that selected bundle.
The Data Scientist preset selects all four.
Each lock fixes every dependency and its SHA-256 for CPython 3.14 on Linux x86_64.
PyPI supplies the science and mesh wheels; the official PyTorch CPU index supplies one exact CPU wheel.
Packages install on first use in a project virtual environment, never in the guest image or system Python.

`analysis.py` is a bounded CSV starter for scatter, 3D scatter, complete surfaces, and Pearson heatmaps.
It delivers offline Plotly HTML, a Matplotlib PNG, trace data, its script, and a manifest.
The chat HTML preview stays inert; interaction is available in the downloaded HTML.
The skills grant no tool, network, connector, publication, or computer-size permission.
