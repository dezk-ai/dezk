---
name: migrate-from-grok
description: "Migrate Grok Bot agents, memories, skills, routines, artifacts, and simple apps into Dezk from a workspace-wide export zip, single-bot zip, account JSON, or browser sign-in."
version: 1.1.4
author: Dezk
license: MIT
metadata:
  dezk:
    keywords: [migrate from grok, grok migration, grok bot, import grok, move from grok, grok export]
    edition: open
---

# Migrate from Grok Bot

Guide the member through moving their Grok Bot workspace into Dezk with the fewest manual steps.
This skill grants no tool, connector, network, or permission of its own.
Never ask for passwords, API keys, OAuth tokens, TOTP seeds, or payment cards in chat.
Never bypass a CAPTCHA or anti-bot gate on `grok.com`; fall back to the zip export if one appears.

## Prepare the helper

Copy `migrate_grok.py` with `execute_code` before running it (never retype it):

```python
from hermes_tools import copy_skill_files, host_read
skill, tool = "migrate-from-grok", globals().get("tool") or "catalog_skills.view"
target, names, save_as = "/run/workspace/home/grok-migration", ["migrate_grok.py"], {}
try:
    hashes = {name: host_read(tool, {"name": skill, "file_path": name})["sha256"] for name in names}
    result = copy_skill_files(skill, str(target), hashes, save_as, tool)
except Exception as error:
    result = {"error": f"{type(error).__name__}: {error}"}
print(f"Stop: {result['error']}" if result.get("error") else result)
```

## Step 1: Get the export

Ask the member whether they already have an export archive attached.
If not, give them the **config-first workspace-wide export prompt** to paste into their main Grok Bot chat (produces a lightweight ~100 KB zip covering every bot without binaries or scratch logs):

```text
Please create a secret-free, config-first migration backup of my entire Grok Bot workspace (all bots/teammates on this computer, not just yourself).
Create a folder called `grok-workspace-backup` containing:
1. README.md: an index of every bot/teammate found, what you could access vs. what requires running an export inside that specific bot's own chat, and a table of all redactions.
2. shared/memory.md: shared user profile, shared preferences.md, and all shared memory files/logs.
3. shared/connectors.md: every connected service/account, connector ID, URL, required access, and whether it currently needs re-authentication.
4. shared/apps.md: every Grok Bot App, Postgres database, webhook, or Grok Studio artifact in the workspace.
5. bots/<bot-slug>/: for EVERY bot/teammate you can inspect, include agent.md, memory.md, skills/*.md (including Teach-a-Task steps as numbered procedures), and routines.md (verbatim prompt, trigger type, exact cron/event filter, timezone, delivery destination, and actual active vs. retired/paused status — explicitly flag stale `enabled: true` flags). If a bot is not fully readable, include bots/<bot-slug>/README.md listing what is missing.
6. files-manifest.md: durable working folders and files on the computer (no binaries, PDFs, images, or scratch logs; keep the zip under 2 MB).

Do NOT include passwords, TOTP seeds, API keys, OAuth tokens, meeting passcodes, unsubscribe URLs, cookies, session strings, payment cards, tax IDs, or .env files. Replace secrets with `[REDACTED: description]`.
Zip `grok-workspace-backup` and attach it here.
```

Also accept:
- a **targeted per-bot delta zip** for any bot marked `partial` in the workspace export;
- a **single-bot zip** (`<Bot>/agent.md`, `memory.md`, `skills/`, `routines.md`, `connectors.md`);
- xAI's full-account **`prod-grok-backend.json`** export (never copy raw chat transcripts into memory);
- an optional **browser-handoff pull from `grok.com`** if egress allows: open `grok.com` for the member to sign in directly (no passwords in chat) and pull exports onto the computer, stopping immediately and falling back to zip upload if a CAPTCHA or block appears.

## Step 2: Inspect, scan, and stage

Run the helper on the uploaded archive:

```bash
python3 /run/workspace/home/grok-migration/migrate_grok.py inspect <archive-path> --out /run/workspace/home/grok-migration/staged
python3 /run/workspace/home/grok-migration/migrate_grok.py convert-skills /run/workspace/home/grok-migration/staged /run/workspace/home/grok-migration/skills-out
```

Report plainly before changing anything:
- Every **quarantined** `.env`/unsafe file and the **`redaction_total_matches`** count alongside **`redaction_files`** and **`redactions_by_kind`** (never print secret values or mix file counts with match counts).
- Each bot found, its **completeness** (`full` vs `partial` — tell the member which partial bots need a quick 1:1 delta export if they want full current memory), and its exact **`memory_status`** string verbatim so oversized memories (`OVER 16 KiB`) are never described as under 16 KiB.
- Every **suggested built-in platform skill** (`stock-quotes-news`, `inbox-triage`, `dashboard`, `build-and-share-app`, `diagrams`, `create-and-deliver-documents`, `agent-todo`, `web-research`, `analyze-local-files`, `markdown-documents`).

Note: `inspect` prints a compact summary by default and writes the full details to `/run/workspace/home/grok-migration/staged/report.json`. Pass `--full` only when you need the complete JSON on stdout.

## Step 3: Propose new agents (one click each)

Use `bot.propose_create` to emit a card under your reply for each bot the member confirms they want to create:
- Preserve substantive standing instructions from each bot's sanitized `agent.md` (up to **8,192 UTF-8 bytes**); omit only secrets or oversized reference tables that belong in `~/context/<slug>/memory.md`, rather than collapsing the role into a short blurb.
- If a source bot name contains an obvious spelling typo, point it out in your summary and suggest the corrected spelling while keeping its `~/context/<slug>/memory.md` path mapped.
- Pass a matching `icon` slug from the report when present.
- Pass a one-sentence `reason`.
- Do **not** call `bot.propose_create` until the member chooses which bots to import.
- Emit a card for **every** confirmed bot in the same turn and compare the emitted card count against `bots` in the summary before finishing.
- If `bot.propose_create` returns `{"refused": "too-many-pending"}`, pause proposing further agents, tell the member to click **Create agent** or **Decline** on existing pending agent cards first, and resume proposing the remaining agents in batches once slots are free.
- Tell the member to click **Create agent** on each card they want.
- For updating the current agent's own instructions, use `bot.propose_instructions`.

## Step 4: Stage bounded memory and to-dos

Dezk enforces a **16 KiB** hard limit per memory file and auto-reads only the start:
- `USER.md`: first **1,400 chars**.
- Shared `MEMORY.md` and per-agent `MEMORY.md`: first **2,200 chars**.

Once the member confirms the import, run `install-context` in the **same turn** as proposing agents:

```bash
python3 /run/workspace/home/grok-migration/migrate_grok.py install-context /run/workspace/home/grok-migration/staged ~/context
```

When a migrated memory exceeds these limits (real Grok exports often reach 19 to 33 KiB):
- Confirm `install-context` copied the **full dossier** into `~/context/<agent-slug>/memory.md` (and `~/context/shared/memory.md`); it skips any file that already exists unless the member asks to replace it (`--overwrite`).
- Check `skipped_existing` and `skipped_unsafe` in the `install-context` output. Do **not** install a memory index pointing to any skipped dossier; resolve each conflict with the member first (merge, rename the destination slug, or re-run with `--overwrite`).
- For installed dossiers only, put the compact indexed summary from `staged/memory/shared-MEMORY.md` (and per-bot `staged/memory/bots/<slug>/MEMORY.md`) into `USER.md` / `MEMORY.md` with explicit file pointers.
- Move open checklists (`todos` in `report.json`) into the `agent-todo` skill rather than memory.

## Step 5: Convert skills, pages, and simple apps

- Review converted `SKILL.md` folders under `skills-out/` (`<= 64 KiB` each) and tell the member which ones belong as personal skills and which should be shared with their team.
- For each converted skill the member wants as a personal skill, call `personal_skills.draft` with its `name`, one-sentence `description`, and full `SKILL.md` text so they get a 1-click **Save** card under your reply (never say a skill is installed while it only sits in `skills-out/`).
- If `convert-skills` sets `uses_curl: true`, rewrite any `curl` or `wget` step to use `web_search` (for public web info such as weather or news) or Python `urllib.request` (for allowlisted HTTP endpoints) before calling `personal_skills.draft`, because Dezk computers do not ship `curl` or `wget`.
- For Grok Pages or Studio visuals, convert read-only dashboards to **`.page.json`** using the `dashboard` skill and show them with `file.show`.
- For stateful Grok Bot Apps, check `app_issues` in `report.json` and use `build-and-share-app`:
  - port Postgres schemas to SQLite on the computer (or connect to a company database over an internal network);
  - replace `localStorage`, `sessionStorage`, `document.cookie`, and service workers with server-side state;
  - rewrite `/api/...` paths to relative `./api/...`;
  - bind `127.0.0.1` port `1024`–`65535` with an explicit argv command, then preview with `app.run`.

## Step 6: Migrate routines safely

Never recreate a routine blindly from cached config:
- **Skip** every routine with status `retired`, `paused`, or `stale-enabled` (even when raw config says `enabled: true`).
- **Ask for explicit confirmation** on every `unverified` routine before calling `cronjob_manage`.
- Create each agent's routines inside **that newly created agent** (after the member clicks **Create agent** and **Open agent**), not on `Assistant`.
- After creating a routine, remind the member they can test-fire it immediately with **Run now** in the agent's Routines panel.
- Move any routine prompt longer than **2,000 UTF-8 bytes** (or multi-step procedure) into a `SKILL.md` skill and reference it from the short routine prompt.
- Start migrated routines in **draft or read-only shadow mode** beside Grok Bot for 1 to 2 weeks.
- For **event-driven routines** (Slack, Teams, GitHub, email, Linear, Sentry, PagerDuty, webhooks), explain that Dezk routines are schedule-based today and offer two plans:
  1. a repeating 5 to 15 minute polling watcher routine backed by a cursor script that stays silent when nothing changed; or
  2. a small authenticated web app (`build-and-share-app`) that writes validated events to a queue.

## Step 7: Deliver the manual click-list

Print one short, actionable checklist covering:
1. **Extracted egress allowlist**: every domain in `report.json["egress_domains"]` so an admin can allow needed APIs (and route internal hosts through an internal network if configured).
2. **Connections to reconnect**: group `report.json["connectors"]` into multi-account mail/calendar/drive connections (one connection per account bundles mail, calendar, and files; note tool-count limits and withholding unused accounts from agents), office suites, chat connectors, remote MCP servers, coding repositories, and services without native connectors (such as X and Finance).
3. **Browser logins**: add needed website sign-ins outside chat (never pasted into conversation).
4. **Files to copy selectively**: remind the member to review `files-manifest.md` and copy only active reference folders instead of old batch logs or duplicates.
