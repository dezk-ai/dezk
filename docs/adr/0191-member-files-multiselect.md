# ADR 0191: Member Files multiple selection

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-19
- Decision owners: Chat client and host and lifecycle maintainers
- Builds on: ADR 0188 and ADR 0190.
- Product decision: the owner requested multiple selection for delete and move.

## Status review — 2026-10-24

The product owner accepted this record because multiple selection is built.
The page selects up to 100 rows by checkbox, modifier, range, Space, and Select all (`PICK_LIMIT` in `frontend/src/workspace-files.tsx`).
Move and Move to Trash run one at a time over the existing routes, stop on the first failure, and Undo runs in reverse order.
The guest image and the wire did not change, and each change gives its outcome to the audit sink of its route.
The [ADR 0188](0188-member-files-manage.md) amendment adds the ask-before-Trash question to a multiple selection; this record does not contradict it.
No text item disagrees with the code, and no open issue changes this record.

## Scope

This record adds multiple selection to the member Files tree for Move and Move to Trash.
It does not add multiple permanent deletion, copy, replacement, a guest operation, or an image.
It does not change the owner, generation, audit, or path contracts.
It does not publish a security guarantee.

## Context

ADR 0188 provides one-item Move and Trash routes.
It left multiple selection for later work.
The owner now requests that work.
A sequence of these routes is not one transaction.
A failed reply can follow a completed effect.

## Decision

### Selection

The manageable tree has a checkbox for each file and folder.
Checking a row does not open it.
Ctrl-click or Cmd-click toggles a row.
Shift-click selects the visible range from the last selection anchor.
Space toggles the focused row.
Ctrl-A or Cmd-A selects the visible loaded rows, up to 100.
The toolbar says how many rows are selected and offers Move, Move to Trash, and Clear selection.
A plain row click retains its existing open behavior and clears the multiple selection.
The phone uses the same checkboxes and actions with 44 px targets.
A read-only image has no selection controls for management.

The selection is separate from keyboard focus and open preview tabs.
It can hold at most 100 visible loaded paths.
A changed filter or collapsed folder removes rows that are no longer visible from the selection.
Authority, visibility, connectivity, generation loss, and explicit Refresh clear the selection.
A proven removed or changed-kind row clears its selection under ADR 0190.
A background listing never selects a new row.

### Actions

The existing closed routes are the seam.
Move sends `path`, `destination`, and the current `generation` to `/workspace/files/move`.
Trash sends `path` and the current `generation` to `/workspace/files/trash`.
Undo sends a confirmed trash `id` and the current `generation` to `/workspace/files/restore`.
The existing browser `vmFiles` and `vmManage` fakes prove the client side.
No body supplies a tenant, owner, root, or guest endpoint.
Each individual request retains broker authorization and gives its outcome to the audit sink.

A selected folder includes its descendants.
A selected descendant of another selected folder is not sent again.
The action snapshots the remaining paths before the first request.
Each path must still have a manageable entry in the current bound listing.
Move uses the existing destination picker and keeps every source name.
The destination cannot be inside any selected source or a current parent of any source.
Duplicate destination names in the selection refuse before the first request.
Existing destinations are never replaced.
The guest remains responsible for current names, conflicts, and path checks.

The client sends one change at a time.
It rechecks its original epoch and generation before every request and after every result.
The client does not start another change or upload during the sequence.
Background folder checks pause during the sequence.
The client reports progress and confirmed results.
It stops at the first refusal or uncertain result and does not retry or roll back automatically.
The error names the failed item, the confirmed count, and the count not attempted.
An uncertain item is not reported as unchanged.
Its selection is cleared, and the page asks for Refresh before another attempt.
Confirmed source changes clear their previews and cached subtrees.
Changed loaded folders are listed again after the sequence.

Delete means Move to Trash, including through the Delete key and a selected-row menu.
Dragging a selected row moves the effective selection together.
A menu on an unselected row acts on that row only.
Rename and New folder remain one-item actions.
Undo restores the confirmed trash entries in reverse order, one at a time.
If Undo fails, it stops and reports the confirmed restore count.
An uncertain restore is not retried.
The remaining entries can still be inspected through Trash.
The existing one-item Trash actions retain their labels and behavior.

### Boundaries

Selection, normalization, and progress rules are application guards.
The existing owner-bound file broker is the broker boundary.
The existing microVM is the operating-system boundary.
A UI selection is not authorization.
A batch is not isolated from the owner's bots.

## Consequences

The member can move or trash several files and folders with one action.
The page can report partial completion without repeating an uncertain write.
A batch can need up to 100 individual changes and later listing reads.
The guest image and wire do not change.
The current guest qualification remains applicable.

## Rejected defaults

Do not add a bulk guest route, overwrite conflicts, continue after a failed write, or call a sequence atomic.
Do not trash a selected child twice or imply that Undo is guaranteed.
Do not allow hidden filtered selections to cause unexpected changes.

## Open implementation decisions

Copy and multiple permanent deletion remain separate work.
A transactional guest batch is not part of this record.

## Required behavioral tests

Select with checkboxes, pointer modifiers, a range, Space, and Select all.
Keep focus separate from selection and preserve normal opening.
Exercise phone controls and no horizontal overflow.
Move selected files and folders and normalize a parent with its selected child.
Refuse invalid destinations and duplicate names before a write.
Trash several items and Undo confirmed entries.
Stop after a known refusal and after a lost reply without sending later items.
Stop on generation or visibility loss while a change is pending.
Clear hidden, removed, and stale selections.
Preserve single-item actions, uploads, and automatic folder and preview checks.
Application tests do not qualify microVM isolation.
