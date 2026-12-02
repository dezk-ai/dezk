# ADR 0130: Catalog Skill Bundles

- Status: Accepted
- Date: 2026-10-04
- Decision owners: Product owner, control plane, and security maintainers

## Scope

This record lets an administrator author a Skills Hub company skill with supporting files and a list of tools to preload.
It covers the authoring form, the stored revision, the scan, the digest, verification evidence, delivery, and preload hints.
It does not change catalog publication, bot selection, or the states of a revision under ADR 0124.

## Context

Authoring a company skill in the Skills Hub accepted only SKILL.md.
Real skills carry scripts, data, and references beside SKILL.md.
The live skill check had to write those files into the workspace by hand.
The catalog, the snapshot, the scanner, and the preload reader already handle a bundle of many files.
Only the authoring form limited a candidate to one file.

## Decision

The authoring form accepts supporting files as path and text rows, as uploaded text files, or both.
An upload may name a folder, which prefixes each uploaded file's path.
The form takes at most 16 uploads, and each upload is at most 64 KiB.
An upload must be UTF-8 text, because every skill file is text.
The form also takes a "Tools to preload" field of comma- or line-separated tool names.
The host builds the ADR 0119 sidecar `tool-preload.json` from that field, with at most 16 exact names.
SKILL.md and `tool-preload.json` come only from their own fields and are refused as supporting files.
A path given twice, or a row with text but no path, is refused.

The bundle keeps the store's existing limits for every company skill bundle.
A bundle holds at most 64 files.
One file is at most 64 KiB, and the whole bundle is at most 256 KiB.
A path has at most four segments of letters, digits, dot, dash, and underscore.
SKILL.md is required.

The pinned Skills Hub scanner reads every file of the bundle, including the sidecar, before a candidate is stored.
A refused or failed scan stores nothing.

The revision digest is the SHA-256 of the whole bundle, every path and every text.
Changing any file, adding one, or removing one gives a new revision with another digest.
Verification evidence names that digest, so evidence for one bundle never verifies another.
Publication and the snapshot check the digest of the whole bundle again.

Files reach the guest as for every catalog bundle.
`attached_skills.view` lists the bundle's other files as `linked_files` and reads any one by its path, in bounded parts.
The text is marked untrusted.
The host does not write a skill's files into the workspace; ADR 0091 records that the host cannot write into a guest.
A skill that needs a script in the workspace tells the model to read the file and save it there.

The preload sidecar of a selected, published revision feeds `preload_hints` for that bot's turns.
A preload hint only ranks tool schemas the turn may already see.
It grants no tool, no permission, and no approval.

A revision that holds only SKILL.md stays valid and keeps its digest.

## Consequences

Administrators can publish a skill that carries its own scripts and data.
The live skill check publishes its fixtures with their files and preload lists through the catalog.
It no longer writes `finance/*` into the workspace in catalog mode.
A model that runs a skill script first saves it into the member's workspace, where bots sharing the workspace can read it.
The scan, the digest checks, and the authoring rules are application guards.
They are not an operating-system boundary.
A scanned file is still untrusted text, and the scanner is not a guarantee that it is safe.

## Rejected defaults

Writing a published skill's files into the workspace at selection or at turn start was rejected.
The host cannot write into a guest without a model turn, as ADR 0091 records.
Binary supporting files were rejected because the store, the scanner, and the bounded view handle text only.
A separate digest for SKILL.md alone was rejected because a changed script must be a new revision.

## Open implementation decisions

The authoring form shows three path and text rows; more files come through uploads.
Editing one file of an existing revision is left to a later change; an administrator authors a new revision.

## Required behavioral tests

Authoring with rows, uploads, a folder, and a preload list stores every file and the sidecar.
The scanner receives every file of the bundle.
The digest covers the whole bundle, and a changed supporting file gives another digest.
SKILL.md or the sidecar as a supporting file, a path outside the store's pattern, a duplicate path, an oversized file, non-UTF-8 upload, and a bad preload name store nothing and call no scanner.
A published bundle's supporting file is listed and read through the snapshot, and a changed file fails the snapshot's digest check.
The live check's catalog bundles match what the Skills Hub stores from the same fields.

## Not Covered

This record does not add binary files to skills.
It does not run, install, or execute a skill's files on the host or in the guest.
It does not change the platform catalog's import path or the retired company library of ADR 0125.
It does not let a preload list add a tool or bypass approval.
It does not make a scan verdict a security guarantee.

## Platform guide amendment — 2026-10-27

The closed guide contract applies.
ADR 0124 gives its current state in [The ambient guide marker](0124-verified-skill-libraries-and-bot-selection.md#the-ambient-guide-marker).
The platform guide uses a self-contained SKILL.md under the smaller assistant text limit.
Its scope-specific reads add no supporting-file or reference-reader API.
