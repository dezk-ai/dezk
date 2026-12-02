# ADR 0186: Member Files upload

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-19
- Decision owners: Host and lifecycle, control plane, and security maintainers
- Builds on: ADR 0185 and an internal issue.
- Extended by: [ADR 0188](0188-member-files-manage.md) for new folders, rename, move, and trash.
- Amended: 2026-10-19, compact upload and drop from the device (product owner).

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because create-only upload is built, with the compact Upload button and the drop from the device.
The upload accepts 0 to 67,108,864 bytes through `upload_open`, `upload_chunk`, and `upload_commit`, an `O_TMPFILE` stage, and a no-replace `link` publication, and it gives the outcome of each upload to the audit sink.
The file broker is the broker boundary; the 20-file limit of the page and the size limits are application guards.
The text says that the service keeps its fixed root, uid, no privileges, and address-family limits.
The main process keeps `User=ubuntu`, `NoNewPrivileges`, an empty capability set, and `AF_VSOCK AF_UNIX`, but since internal changes it also writes the Hermes skills and memories folders.
Three `+` `ExecStartPre` lines in `guest/workspace-files.service` run first: one makes `/run/workspace/hermes` as root, and two drop to uid 1000 with `setpriv` to make the two folders.
The record does not state the busy answer; a busy upload answers HTTP 429 with `Retry-After: 2` (`WorkspaceFileEdge.upload`).
An internal issue (drag and drop on Windows) can touch the drop from the device; the issue does not name Files.

## Scope

This record adds new-file uploads into an existing visible home folder.
It does not add replacement, rename, delete, new folders, archive import, or administrator access.
It does not change the 20 MiB preview limit.
It does not publish a security guarantee.

## Context

The owner can browse the current VM through the separate guest file channel.
That issue also needs upload into a folder, up to the 64 MiB attachment limit.
A bot can change a destination while a transfer is in progress.
A failed response cannot prove that a write did not occur.

## Decision

The trusted login adapter supplies the owner, as in ADR 0185.
The upload requires the current published desktop permission and an awake computer.
The browser names only a relative file path and the generation of its current listing.
An upload never starts a computer or obtains a desktop control slot.
The guest image must advertise `workspace-files-upload-v1`.
The status reply adds `upload` as a boolean for the current image and authority.
It is false when the computer is unavailable or off.
The page shows the upload form only when that value is true.
Older images refuse the upload and keep their existing read behavior.
This amends the read-only guest service of ADR 0185 only for this image feature.
The service can write the home mount but keeps its fixed root, uid, no privileges, and address-family limits.

### HTTP contract

`POST /workspace/files/upload` accepts only `application/octet-stream` bytes.
`X-Workspace-Path` is the percent-encoded relative destination path.
`X-Workspace-Generation` is the positive generation of the listing.
A Content-Length from zero through 67,108,864 is required.
Origin, cookie, published CSRF, no query, and current owner checks are unchanged.
No header or payload can select a tenant, owner, root, or endpoint.
Uploads share the existing two response leases and two worker slots with reads.
Each upload holds its response lease through body receipt and worker completion, including HTTP cancellation.
It receives bounded chunks into memory and checks authority during receipt.
It does not persist plaintext upload bytes on the host or route them through Django.
It calculates SHA-256 before the broker starts the guest transfer.
The response has `generation`, `size`, and `sha256` after a confirmed write and audit acknowledgement.
A failure says that the upload was not confirmed and asks for Refresh before retry.
The page never retries a write automatically.

### Guest contract

The version-1 closed envelope and frame limits remain unchanged.
One connection holds either one read snapshot or one upload for at most 60 seconds.
The fixed guest service uses these additional operations.

| Operation | Fields | Result |
| --- | --- | --- |
| `upload_open` | `path`, `size`, `sha256` | `handle` |
| `upload_chunk` | `handle`, exact `offset`, base64 `data` | `offset` after the write |
| `upload_commit` | `handle` | `size`, `sha256` |

Each raw chunk is at most 65,536 bytes.
Paths retain the visible-home checks of ADR 0185.
The parent must already exist and must open beneath the fixed root without links or mount crossings.
The guest stages bytes in an unnamed temporary file in that parent file system.
It verifies exact length and digest and syncs the file before publication.
It checks the current parent path against the held directory identity before publication.
A single hard-link operation publishes the unnamed inode with no replacement.
Any existing name, including a directory, link, or special file, refuses the commit with `exists`.
The closed guest error set adds `exists` for that refusal.
Disconnect, timeout, or refusal closes the unnamed stage and leaves no partial destination.
A lost commit reply can leave a complete destination.
A guest service crash can also leave a complete destination after publication.
The protocol makes no claim of a transaction with concurrent bot work or power-loss durability.

### Authority and audit

`WorkspaceFileUploads` is the broker seam.
It is constructed with the explicit trusted owner and generation.
The broker gives the outcome fields of the upload to the audit sink before any guest operation.
The fields are the workspace, generation, path digest, content length and content digest.
It contains no file bytes or plaintext path.
The broker checks current authority before and after each staging operation and before commit.
A host clock also bounds the transfer to 60 seconds before commit, even if the guest ignores its own deadline.
A confirmed commit records succeeded, including when a later login check prevents the HTTP success response.
A commit sent without a valid reply records unknown.
An `unavailable` commit reply also records unknown because publication may have completed.
A known refusal or staging failure records failed.
A refusal before guest work records refused.
A failed audit acknowledgement withholds success and leaves the outcome unconfirmed to the caller.
Neither a late reply nor a replacement generation can cause an automatic second write.

### UI

The product owner replaced the upload form with a compact upload on 2026-10-19 (amendment).
The Files header has an Upload button next to Refresh and Collapse all.
The button uploads into the selected folder, into the folder of a selected file, or into the home folder.
Its label names that destination.
The member can also drop files from the device on a folder row or on the tree.
A drop on a file row goes into the folder of that file.
A drop on the tree outside a row goes into the home folder.
The drop target is highlighted while files are over it.
A drag that holds no files is not a drop target.
The choice in the device file chooser or the drop is the explicit submission.
The page sends one file at a time, at most 20 files for each choice or drop.
The page refuses a hidden name or a file over 64 MiB before it sends anything.
The first failure stops the files that remain, and the page names how many it did not send.
One status line shows the progress or the confirmed result or the failure.
The Upload button title states that files are shared with the member's bots and existing names are never replaced.
After success the destination listing is refreshed without opening or executing the file.
Upload progress and messages are cleared on visibility, connectivity, login, or generation loss.
The Upload button and the drop target exist only when the status `upload` value is true.
The phone and popped-out tree use the same button with 44 px targets.
The HTTP and guest contracts above are unchanged.

## Consequences

Path and frame checks and UI clearing are application guards.
The systemd profile applies operating-system restrictions inside the guest.
It is not a tenant boundary.
The broker gates the owner-bound write and reserves audit capacity before the effect.
The microVM remains the operating-system boundary between guests and the host.
Bots sharing the owner's guest can see and change uploaded files.
The host verifies the transfer protocol, not a compromised guest's report of its file system.
A new guest image needs fresh and retained-boot qualification before rollout.

## Rejected defaults

Do not overwrite, auto-rename, extract archives, or auto-execute uploads.
Do not mount guest disks, use SSH, create a bot turn, or put file bytes in the control plane.
Do not retry after an uncertain write or claim failed means no destination exists.

## Open implementation decisions

Replacement needs a later explicit conflict contract.
Directory creation, resumable uploads, and archive import remain separate work.

## Required behavioral tests

Test empty, multi-chunk, maximum-size, and over-limit uploads through the installed guest channel.
Refuse hidden paths, traversal, symlink parents, mount crossings, and every existing destination kind.
Exercise concurrent same-name commits and parent replacement.
Refuse stale generations, foreign identity, wrong Origin and CSRF, revoked sessions, and absent audit.
Test revocation during receipt, staging, and commit, plus lost replies and failed audit acknowledgement.
Verify canceled requests retain capacity until their workers end.
Verify the Upload button, drops on a folder, a file row, and the tree, progress, conflict message, refreshed destination, and phone layout.
Verify that the Upload button and the drop target are absent when `upload` is false.
Qualify a fresh image and a retained cold boot with synthetic files while Hermes holds a turn.
Application doubles do not qualify the microVM boundary or a production deployment.
