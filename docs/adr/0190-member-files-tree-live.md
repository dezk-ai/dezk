# ADR 0190: Live member Files tree

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-19
- Decision owners: Chat client and host and lifecycle maintainers
- Builds on: ADR 0185, ADR 0186, ADR 0187, and ADR 0189.

## Status review — 2026-10-24

The product owner accepted this record because the background folder check through the `page` route is built.
The page checks one folder each five seconds in turn, with a rebuild bound of 32 pages, 4,096 entries, and 15 seconds (`checkTree` in `frontend/src/workspace-files.tsx`).
The 2026-10-20 and 2026-10-21 notes are built: rows stay while a listing refreshes, and home retries after 1, 3, and 8 seconds (`RETRY_DELAYS`).
These checks are application guards; the file broker is the broker boundary.
No text item disagrees with the code.
An internal change changes the UI polling that drives this check.

## Scope

This record adds background listing checks to the visible Files tree.
It does not add a guest operation, image, HTTP route, write operation, or write history.
It does not change conversation file marks or room files.
It does not publish a security guarantee.

## Context

The active preview checks for changed bytes under ADR 0187.
The tree still needs Refresh before it shows a file that a bot creates.
The existing page contract can return a current directory revision.
That revision covers directory identity and metadata, not every file's content.

## Decision

### Existing closed seam

The page uses `POST /workspace/files/list` under ADR 0185.
Each call has exactly `path`, `after`, `revision`, and `generation`.
The generation is the positive generation of the current tree, including on the first background page.
The first page has an empty cursor and null revision.
Every continuation names the first page's revision and its returned cursor.
The existing browser `vmFiles` route fake is the UI test seam.
The trusted server adapter still supplies the owner.
No file names or bytes pass through the control plane.

### Background work

The existing shared status poll drives one folder check at most each five seconds per window.
The home folder and the loaded folders open in the visible tree are checked in turn.
A collapsed or unlisted folder is not read in the background.
A filter keeps its existing rule: it searches loaded entries only.
Checks stop when the tree is hidden, authority is uncertain, or an upload is busy.
Checks also stop during a file-management change, menu, name edit, move picker, or Trash view.
A changed management state invalidates an earlier check.
A check never starts a stopped computer.
The existing Files start behavior is unchanged.

The first page is read on each check.
If the revision and the first-page names are unchanged, the page keeps the later loaded pages and updates the first-page metadata.
The directory revision does not establish current metadata for files on later pages.
Those files get fresh metadata after a structural refresh or explicit Refresh.
File content still uses the independent digest checks of ADR 0187.

If the directory revision or first-page names change, the page rebuilds the previously loaded range before it publishes the result.
The rebuild stops when it has at least the old number of entries or reaches the end.
It uses at most 32 pages, 4,096 entries, and 15 seconds.
Each individual background request is bounded by the remaining time.
The page never mixes entries from two directory revisions during a rebuild.
An interrupted rebuild publishes no partial result.
A new partial listing can move an older file beyond the loaded range.
An already open tab can still download its known path at the current bound generation.
Opening a new tab still requires a current listed entry.
Neither rule grants server authority.

There is only one tree check in flight per window.
The active preview keeps its existing independent check.
Both use the existing two-request window queue and the existing two server worker slots.
A background page does not start while foreground work is queued.
The old listing stays visible while the check runs.
A changed result preserves the filter, open folders, selection, and unrelated file tabs.
It does not open or execute a new file.

### Races and removal

A response applies only to its original tree epoch, generation, and folder snapshot.
Refresh, paging, collapse, upload, and an uncertain session invalidate an obsolete result.
The page checks visibility again before publication.
An unchanged result does not replace the folder snapshot or reset focus.

A complete listing establishes which earlier entries are absent.
The page drops their cached subtrees and closes their file tabs.
A listed kind change also drops the old subtree or preview.
A partial listing does not prove that an absent name was removed.
The page does not close a tab solely because that name moved beyond the loaded range.
A paused preview retains its bytes until a known removal, an explicit read, or the existing authority-clearing rules apply.

A failed background check clears the affected folder and its cached descendants and previews.
It asks for Refresh instead of showing the old folder as current.
A failed home check clears the whole tree under ADR 0185.
The existing status check still determines awake, off, or unavailable.
No failed write is retried.

### UI

The tree says that visible folders update automatically.
The existing listed clock time remains a read time, not a write time.
More open folders and paged rebuilds can delay an update.
No counting age or bot attribution is added.
The phone, rail, and popped-out tree share the same store and checks.
The drag-and-drop upload and conversation marks remain unchanged.
2026-10-20 (owner): after a change, an upload, or a live update, the tree keeps its rows, header tools, selection, focus, scroll, and open folders until the new listing replaces them in place; only the first listing of a folder shows Loading…; a failed refresh after a change keeps the rows, says that they may be out of date, and gives Retry; the failed background check rule above does not change.
2026-10-21 (owner): the home listing recovers by itself from a transient failure.
A transient failure is a network error, an HTTP 5xx, a 429, a 403 or 404 while the computer is awake, a changed revision during paging, a refresh limit, or a changed generation.
The page tries again after 1, 3, and 8 seconds.
Before each retry, the page reads the status again, so a new generation is listed as a new tree.
While the page tries again, listed rows of the current generation stay with the out-of-date note.
When no rows are listed, a neutral line says that Files reconnects or that the computer restarted.
After the last retry, the page shows a plain error with the reason class and a Retry button.
A failed background check of the home folder follows this rule; after the last retry, the page clears the tree as the rule above says.
A failed refresh after a change keeps its rows after the last retry, as the 2026-10-20 note says.
A changed generation while the computer is awake clears the old tree and its tabs, and lists the new generation without a Refresh.
This changes the ADR 0185 rule that Files waits for Refresh after a changed generation.
A visible tree that loses the computer, for example while the service restarts, lists the home folder again when the status is awake again.
A hidden tab still waits for Refresh.
A 409 answer keeps the ADR 0185 behavior.
The page never shows rows of another generation as current, and every read and change names the generation.
Only lists are tried again; no change, upload, or read is tried again.
The browser console records the reason class only, not a path or a file name.
These retries are application guards; they add no route, operation, or security guarantee.

## Consequences

New bot-created files appear without Refresh while the tree is visible.
Each folder is a separate observed listing, not an atomic snapshot of the whole home folder.
Directory checks add bounded reads and guest scans.
The normal unchanged case needs only the first page.
The path checks and page rules are application guards.
The existing file broker remains the broker boundary.
The existing microVM remains the operating-system boundary.
No new security guarantee is made.

## Rejected defaults

Do not poll every folder concurrently, fetch file bytes to refresh names, or create a bot turn.
Do not renew compute authority, start a computer from a check, or retain an obsolete result after a change of authority.
Do not reset loaded pages on every tick or treat a partial page as proof of deletion.

## Open implementation decisions

A later guest notification protocol can reduce scans and improve update latency.
This record does not decide file-management operations under ADR 0188.

## Required behavioral tests

Show a newly created file without Refresh and remove an entry after a complete listing proves its absence.
Check open folders in turn and stop checking a collapsed folder.
Keep an unchanged tree, selection, and filter stable.
Rebuild loaded pages under one revision and reject a delayed obsolete result.
Do not treat an absent entry outside a partial range as deleted.
Close a removed subtree's tabs, including a paused preview.
Exercise a foreground paging race, upload, visibility loss, generation loss, and failed background check.
Verify the existing preview checks still run while the tree updates.
Verify the phone layout and request bound.
The existing broker and guest qualification remains applicable because their code and wire do not change.
Application tests do not qualify microVM isolation.
