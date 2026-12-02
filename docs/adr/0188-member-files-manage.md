# ADR 0188: Member Files manage, move, and trash

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-19
- Decision owners: Host and lifecycle, control plane, and security maintainers
- Builds on: ADR 0185, ADR 0186, and an internal issue.
- Product decision: the product owner chose this file management on 2026-10-19.

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because the 7 manage routes, the 7 guest operations with `renameat2` `RENAME_NOREPLACE`, the `.trash` layout, the bounds, the audit outcome of each action, and the UI are built, with the image pin.
The ask-before-Trash amendment and the `confirm_trash` preference are built.
The file broker is the broker boundary; the path checks and bounds are application guards.
The text says that any other failure answers HTTP 404 with the text that the change was not confirmed.
Since an internal change the 404 body is `{"error": <closed class>}` (`not_found`), and the page writes "Change not confirmed. Refresh before trying again." (`UNCONFIRMED`).
A busy change answers HTTP 429 with `Retry-After: 2` (`change` in `workspaces/workspace_file_edge.py`).
The text names `WorkspaceFileManage` as the broker seam; no such class exists, and the broker is `WorkspaceFiles.manage` in `workspaces/workspace_files.py`.
The text says that a lost, invalid, or `unavailable` reply records unknown; for `trash_list` the code records failed (`manage`).
The open decisions say that multiple selection is separate work; [ADR 0191](0191-member-files-multiselect.md) built it.

## Scope

This record adds new folders, rename, move, a trash, restore from the trash, and permanent removal from the trash to member Files.
It applies only to the signed-in owner's visible home files, as in ADR 0185.
It does not add replacement of an existing name, copy, archive import, sharing, administrator access, or a version history.
It does not change upload, read, list, or start contracts, except that status adds one value.
It does not make the trash a backup or a recovery from bot changes.
It does not publish a security guarantee.

## Context

ADR 0186 lets the owner create new files only.
It excludes replacement, rename, delete, and new folders.
The product owner decided on 2026-10-19 that Files must also manage files and folders.
A delete must go to a trash first, with Undo, and with a Trash view that restores or removes for ever.
Files and folders can be deleted, and a folder goes with everything in it.
Move uses drag and drop, a folder picker for the keyboard and the phone, Rename, and New folder.
The owner's bots share the same computer and can change the same files at the same time.
A failed response cannot prove that a write did not occur.

## Decision

### Authority and feature

The trusted login adapter supplies the owner, as in ADR 0185.
Every operation requires the current published desktop permission and an awake computer.
An operation never starts a computer or obtains a desktop control slot.
The guest image must advertise `workspace-files-manage-v1`.
The status reply adds `manage` as a boolean for the current image and authority.
It is false when the computer is unavailable or off.
The page shows the manage actions only when that value is true.
Older images refuse every manage operation and keep their read and upload behavior.

### HTTP contract

Each route is `POST` with the checks of ADR 0185.
Each route requires same Origin, the current cookie, published CSRF, no query, and a closed JSON body.
No body can select a tenant, owner, workspace, endpoint, root, or run.
`generation` is the positive generation of the current listing.
`path` and `destination` are relative visible paths from the home folder.
`id` is a trash entry identifier of exactly 32 lowercase hexadecimal characters.

| Route | Body | Result |
| --- | --- | --- |
| `POST /workspace/files/mkdir` | `path`, `generation` | `generation` |
| `POST /workspace/files/move` | `path`, `destination`, `generation` | `generation` |
| `POST /workspace/files/trash` | `path`, `generation` | `generation`, `id`, `items` |
| `POST /workspace/files/trash-list` | `generation` | `generation`, `entries`, `more` |
| `POST /workspace/files/restore` | `id`, `generation` | `generation`, `path` |
| `POST /workspace/files/purge` | `id`, `generation` | `generation`, `removed`, `remaining` |
| `POST /workspace/files/empty` | `generation` | `generation`, `removed`, `remaining` |

Rename is a move to a new name in the same folder.
`destination` is the complete new path, not a folder.
`items` is the number of files and folders inside a trashed folder, and zero for a file.
A trash entry has exactly `id`, `path`, `kind`, `items`, `size`, and `trashed_ns`.
`kind` is `file` or `directory`.
`size` is the byte size of a file, and zero for a folder.
`entries` holds at most the newest 64 trash entries, newest first.
The bound of 64 keeps the longest reply inside the 128 KiB frame bound.
`more` is true when older entries are not in the list.
`removed` and `remaining` count trash entries.

A refusal before any guest call answers as ADR 0185 does.
A computer that is not awake answers HTTP 409 with the status result.
A known guest refusal answers HTTP 422 with exactly `error`.
The value is `exists`, `not-found`, `changed`, `limit`, or `invalid-request`.
A known refusal comes from the guest before its effect, so the item did not change.
Any other failure answers HTTP 404 with the text that the change was not confirmed and the member must refresh.
The page never retries a write automatically.
The page asks for Refresh after a failure.
Manage operations share the two response leases and the two worker slots of reads and uploads.

### Path rules

Every `path` and `destination` keeps the visible-home checks of ADR 0185.
No component starts with a dot, and the home folder itself cannot be a source or a destination.
The parent of every source and destination must open beneath the fixed root with no links, magic links, or mount crossings.
A source must be a regular file or a folder.
A source cannot be a mount point.
A destination name must not exist in any form, including a link or a special file.
No operation replaces an existing name.
The guest uses `renameat2` with `RENAME_NOREPLACE` for every move, trash, and restore.
A folder cannot move into itself or into a folder inside it.
A move of a folder takes its hidden contents with it.
A trash of a folder takes its hidden contents with it.
A new folder has mode 0700 and the guest uid.

### Trash layout

The trash is the folder `.trash` in the home folder.
It is hidden like every dot path, and Files never lists it in the tree.
Only the guest file service writes its own format there.
Each entry is a folder `.trash/<id>` with mode 0700.
It holds `meta.json` and the moved item as `item`.
`meta.json` has exactly `v`, `path`, `kind`, `items`, `size`, and `trashed_ns`.
`v` is 1, and `path` is the original relative path.
The service writes and syncs `meta.json` before it moves the item into the entry.
If the move fails, the service removes the new entry and reports the refusal.
The trash list reads at most 4,096 trash names and at most 4 KiB of each `meta.json`.
It leaves out each entry that has a bad name, bad metadata, or no `item`.
The trash and its metadata are application state in the guest.
Bots have the same uid and can read, change, or remove the trash.
The service treats the trash contents as untrusted input and validates them again for each operation.

Restore moves `item` back to the original path with no replacement.
The original parent folder must still exist.
If the original name exists, restore refuses with `exists`.
If the original parent folder is gone, restore refuses with `not-found`.
After a successful restore, the service removes `meta.json` and the empty entry folder.
Undo after a delete is a restore of the returned `id`.

Purge removes one trash entry for ever.
Empty removes every trash entry for ever.
Removal walks folders through descriptors opened with no link following and does not cross a mount.
It removes a link and does not follow it.
These two operations are the only permanent deletes in Files.
The page asks the member to confirm each one, and the confirmation states the item count.

### Bounds

A trash counts the items of a folder before it moves the folder.
The count stops at 20,000 items, 64 folder levels, or 4 seconds, and then the trash refuses with `limit`.
Nothing moves when the count refuses.
A purge or an empty removes for at most 4 seconds in each call.
The reply then says how many entries remain.
A remaining entry can be partly removed.
The page shows that items remain and offers the action again.
The page does not repeat it automatically.
The guest still accepts two connections, and one connection holds one operation at a time.
Paths keep the 1,024-byte and 255-byte component bounds of ADR 0185.

### Guest contract

The version-1 closed envelope and frame limits remain unchanged.
The closed error set is unchanged.
The fixed guest service adds these operations.

| Operation | Fields | Result |
| --- | --- | --- |
| `mkdir` | `path` | `{}` |
| `move` | `path`, `destination` | `{}` |
| `trash` | `path` | `id`, `items` |
| `trash_list` | none | `entries`, `more` |
| `restore` | `entry` | `path` |
| `purge` | `entry` | `removed`, `remaining` |
| `empty` | none | `removed`, `remaining` |

The version-1 envelope already uses `id` for the request, so the guest field for a trash entry is `entry`.
The broker maps the HTTP `id` to the guest `entry`.
The guest returns a known error before the effect when it can.
An `unavailable` error or a lost reply can follow a completed effect.

### Audit

`WorkspaceFileManage` is the broker seam.
It is constructed with the explicit trusted owner and generation.
The broker reserves one audit record before each guest operation.
Each manage action gives its outcome fields to the audit sink.
The fields are the workspace and generation.
It adds the path digest for mkdir and trash, the source and destination digests for move, and the entry `id` for restore and purge.
It contains no plaintext path and no file bytes.
The broker checks current authority before and after the guest call.
A refusal before guest work records refused.
A known guest refusal records failed.
A confirmed result records succeeded, also when a later login check prevents the HTTP success response.
A lost reply, an invalid reply, or an `unavailable` reply records unknown.
A failed audit acknowledgement withholds success and leaves the outcome unconfirmed to the caller.
Neither a late reply nor a replacement generation can cause an automatic second write.

### UI

The owner chose these interactions on 2026-10-19.
Files shows New folder in the header next to Upload, Refresh, and Collapse all.
New folder creates a folder in the selected folder, or in the home folder.
Each row has an actions menu with Rename, Move to…, and Move to Trash.
The same menu opens with the context menu of a row and with Shift+F10.
F2 renames the selected row, and the Delete key moves it to the trash.
Rename edits the name in place; Enter saves and Escape cancels.
Move to… opens a folder picker that the keyboard and a phone can use.
A file or a folder can be dragged onto a folder row or onto the home folder.
A drop target is highlighted while an item is over it.
A drop on its own folder or inside itself is not a target.
After a move to the trash, one status line says what moved and how many items it holds, with Undo.
Trash opens a list of the trash entries with the original path, the item count, and the time.
Each entry offers Restore and Delete for ever.
Empty trash removes all entries.
Delete for ever and Empty trash ask to confirm with the count.
After a change, the page lists the changed folders again.
After a failure, the page says that the change was not confirmed and asks for Refresh.
The page clears the menus and the Trash view on visibility, connectivity, login, or generation loss.
The phone and the popped-out tree use the same actions with 44 px targets.
The page uses WAI-ARIA menu, dialog, and tree patterns.

### Bots

Bots that share the owner's computer can create, change, move, and remove the same files at the same time.
Manage operations are not isolated from bots.
A listing can be stale when the member acts.
The guest checks the current names at the time of the operation and refuses a conflict.
It does not make an operation a transaction with bot work.
A bot can change or remove a trashed item.

### Amendment 2026-10-21: ask before Move to Trash

The product owner asked on 2026-10-21 that Move to Trash asks first.
This amendment changes the UI section above only.
Each Move to Trash asks first: the row button and menu, the context menu, the Delete key, and a multiple selection.
The question is inline in the Files view and is not a browser dialog.
It says "Move <name> to Trash?" or "Move N items to Trash?".
It says that Trash keeps the items and that Undo is available.
It has the buttons Move to Trash and Cancel, and the checkbox "Don't ask again".
Focus goes to Move to Trash.
Enter confirms and Escape cancels.
Focus then returns to the control that asked, or to the tree when that control is gone.
Cancel sends no request.
The phone uses 44 px targets.

"Don't ask again" is a member preference on the server.
It is the `confirm_trash` field of the member's text preferences row, next to the interface mode, so it follows the member across devices.
It applies to one membership, so another company of the same person still asks.
The bootstrap reply gives `confirm_trash` and `files_preferences_url`.
`POST /account/files-preferences` takes exactly `{"confirm_trash": <boolean>}` for the selected member, and refuses any other body.
A reply without the field asks, as the default does.
The Account Appearance page has the checkbox "Ask before moving files to Trash", which saves at once and turns the question back on.
If a save fails, the page keeps the saved choice and says so.

Delete for ever and Empty trash keep their own confirmations, and no preference can turn them off.
Undo is unchanged.
The question and the preference are application guards for the member's intent.
They are not authorization and change no route, audit record, or guest operation.
This amendment does not add a question for Move to…, Rename, drag and drop, or New folder.

Required behavioral tests for this amendment.
Each entry point asks first, Cancel and Escape change nothing, and Enter or Move to Trash moves the item with Undo.
"Don't ask again" skips later questions and stays after a reload.
The Appearance checkbox turns the question back on.
Delete for ever and Empty trash still ask when the question is off.
The question fits a phone with 44 px targets and readable text in the six colour schemes.
The server saves the choice for the selected member only and refuses a bad body.

## Consequences

Path checks, trash metadata validation, bounds, and UI clearing are application guards.
The guest systemd profile applies operating-system restrictions inside the guest.
It is not a tenant boundary.
The broker gates each owner-bound write through current authority and audit reservation.
The microVM remains the operating-system boundary between guests and the host.
The host verifies the protocol, not a compromised guest's report about its file system.
The trash uses the home disk, and trashed items count against its space until removal.
A new guest image needs fresh and retained-boot qualification before rollout.
The service, broker, and edge code can reach main before the image pin.
An image without `workspace-files-manage-v1` keeps `manage` false, so the page hides the actions.

## Rejected defaults

Do not overwrite an existing name, and do not rename automatically on a conflict.
Do not delete for ever without a trash, except Delete for ever and Empty trash.
Do not show the trash folder in the tree or allow a dot path in a request.
Do not follow links, cross mounts, or move outside the home folder.
Do not retry after an uncertain write, or claim that a failure means that nothing changed.
Do not mount guest disks, use SSH, create a bot turn, or put file bytes in the control plane.

## Open implementation decisions

Restore to another folder when the original folder is gone needs a later decision.
Automatic removal of old trash entries needs a later decision.
Copy, replacement, and multiple selection remain separate work.

## Required behavioral tests

Exercise every route with a foreign Origin, a bad CSRF token, an ended login, a query, extra and missing body fields, and a stale generation.
Refuse every route when the image has no `workspace-files-manage-v1`, and show `manage` as false.
Refuse hidden paths, traversal, the home folder, links, mount crossings, special files, and a folder moved into itself.
Refuse every existing destination kind for mkdir, move, and restore, and keep the existing item.
Show that a trash moves a folder with its contents and returns the item count.
Show that restore puts the item back and that Undo is a restore.
Show that purge and empty remove for ever and do not follow links.
Show that bounds refuse a trash before anything moves.
Show audit reservation before guest work and refused, failed, succeeded, and unknown outcomes.
Show that a lost reply records unknown and that the page asks for Refresh and does not retry.
Show that the trash list leaves out entries with bad metadata.
Verify New folder, Rename, F2, Delete, Move to…, drag and drop, the context menu, Undo, Trash, Restore, Delete for ever, and Empty trash in the browser.
Verify the phone layout and that the actions are absent when `manage` is false.
Qualify a fresh image and a retained cold boot with synthetic files while Hermes holds a turn.
Application doubles do not qualify the microVM boundary or a production deployment.
