# ADR 0141: Chat Message Attachments

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-09
- Decision owners: Product owner, model and agent, host and lifecycle, and security maintainers
- Builds on: [ADR 0129](0129-connector-results-as-workspace-files.md), ADR 0103 (not in this repository)

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because upload, `attachment.fetch` with host preload, 64 MiB files and images for image models are built.
[ADR 0145: File Previews in the Chat](0145-file-previews-in-chat.md) adds previews and downloads, which the scope excludes.
The open decisions on previews, the larger bound, and spool removal are answered.
After ADR 0200 (not in this repository), a company `anthropic` endpoint accepts images; the direct Anthropic profile is gone.
An internal issue can move the content store.

## Scope

This record lets a member attach files to a chat message so that their bot can read them.
It covers the upload, where the files are kept, what the message records, how the bot gets a file, and the audit.
It does not cover attachments in rooms (ADR 0133), on scheduled wakes, or on a shared bot's recipient conversation beyond the recipient's own computer.
It does not cover previews or downloads of an attachment from the chat page, or files larger than the guest's result-file bound.

## Context

A member's files reach a bot today through the member's own computer and through large connector results the host saves into the workspace (ADR 0129).
There is no way to hand a bot a file from the chat page.
The chat edge bounds a request body at 64 KiB, and the prompt must never carry file content as text.
The host already has one closed exchange that puts a whole file into the member's workspace: the ADR 0129 result-file offer, which runs inside a guest tool call and lands the file under `connector-results/`.

## Decision

### The upload

A member attaches files to a message from the composer, at most eight per message and at most 4 MiB each, of any type.
The chat edge stores each file in a private spool under the member's own subject, as the signed-in login names it, and records the file's name, size and SHA-256.
The upload needs the login's CSRF and origin like every chat action, and it gives its outcome fields, with the file name, to the audit sink.
A member's spool is bounded; the oldest files go first past 64 MiB.
The edge never reads the file as text and never puts it in a message.

### The message

The message carries only the attachment records: identifier, display name, the name the guest saves under, size and digest.
The edge resolves the identifiers the page sends to the member's own records, so another member's identifier, or an unknown one, does not exist.
The records are part of the stored turn, so a replay with the same request must carry the same records.
History shows the names and sizes; neither the digest nor the identifier reaches the page.
A scheduled wake and a room turn carry no attachments.

### The bot gets a file by asking

When the turn runs, the prompt names the attached files and their sizes and tells the bot to call `attachment.fetch` with a name.
Nothing from a file enters the prompt.
`attachment.fetch` is a guest-called programmatic read the host offers whenever a spool is configured.
The host answers it from the admitted message's own records: it reads the file from the spool, checks its size and digest, and offers it whole through the ADR 0129 result-file exchange, so the guest saves it under `connector-results/` with a name derived from the identifier and the file name.
The tool result tells the bot the path; the bot reads the file with its own file tools.
An unknown or malformed name is a repairable refusal that lists the attached names; nothing runs.
A file lands only in the computer that runs the turn: the member's own, or a shared bot's recipient's own.

### Audit and claims

The upload is audited at the chat edge; the fetch is audited as every host tool call is.
The spool, the record and the tool are application guards in the chat edge, the content service and the host channel.
The exchange into the workspace is the ADR 0129 one, with its claims.
File content is untrusted, like a tool result, and the prompt says so.

## Consequences

A member can hand their bot a document from the chat page without the computer's desktop.
The spool holds up to 64 MiB per member on the host, outside the workspace, owned by the model worker account.
The bot spends one tool call per file it reads.
Files above 4 MiB wait for a larger result-file bound in the guest.

## Rejected defaults

- Putting file content in the prompt, which would mix untrusted content with instructions and break the 64 KiB edge bound.
- Delivering files at the turn's start through a new guest frame, which needs a new pinned image before any file can be read.
- Writing into the workspace disk from the host outside the turn, which bypasses the guest's own checks.
- Keeping uploads in the browser until the turn runs, which loses them on reload.

## Open implementation decisions

- Previews and downloads of attachments from the chat page.
- Attachments on room posts, with the room's audience.
- A larger result-file bound in the guest, and whether images are offered differently.
- When a spool file is removed: after the conversation is reset, after a retention period, or on the member's request.

## Required behavioral tests

1. An upload without the login's CSRF or origin is refused, and a file over 4 MiB or with an invalid name is refused.
2. A submit naming another member's attachment, or an unknown one, answers not found; a member's own records join the message.
3. A replay with the same request and different records is refused.
4. History shows names and sizes only.
5. The prompt names the files and the tool, and contains no file content.
6. `attachment.fetch` with an attached name offers the whole file with its digest; an unknown name is a repairable refusal that lists the names.
7. A scheduled wake and a room turn refuse attachments.

## First implementation slice — 2026-10-09

- `workspaces/chat_attachments.py`: the spool, the record, the `attachment.fetch` executor and its host tool table, and the prompt note.
- The chat edge mounts `/chat/attachments` and resolves a submit's identifiers to the member's records.
- The content service stores the records on the turn and answers `attachment.list` to the host; the prompt carries the note.
- The model worker is configured with the spool and offers the tool.
- The composer attaches files; a message shows its files as chips.

Live check, 2026-10-09, Claude Sonnet 5: a member uploaded a 78-byte text file with a codeword on its second line and asked the bot to reply with it.
The bot called `attachment.fetch` with the file name, the host offered the file whole, the guest saved it as `connector-results/att-<id>-notes-q3.txt`, the bot read it with `read_file` and answered the codeword; the turn completed in 15 s.
Three host findings preceded it, each fixed the same day: the broker admits repairable refusals only from executors it knows, and the `attachment.list` handler sat first in the skill branch and then before the store was open.

## The host fetches the files first — 2026-10-09

The product owner chose on 2026-10-09 that a bot always receives the files on the message it is answering.
The bot no longer decides whether to fetch them; it could answer without reading a file it was sent.
On any turn whose message has attachments, the context names the files and declares `attachment.fetch` directly.
The host's opening round, the one the context preload already uses (ADR 0024 amendment 2026-10-07), calls `attachment.fetch` once for each distinct file name before the model's first round.
On a new conversation it follows the project context and notes calls.
Each fetch runs through the same executor, digest check, result-file exchange and audit as a fetch the model makes.
The calls are host-observed, marked as preload, and excluded from the checks that judge the model's own work.
The model then starts with each file saved in its workspace and its path in a tool result.
A thinking-preserving profile cannot take a tool call that the host wrote, so since 2026-12-29 it gets the result of each fetch as text after the member's message, as it gets the skills that the host reads.
It still makes no project context or notes call in the opening round.
Files on earlier messages are still fetched on request.
This amendment does not change the upload, the spool, or the size limits.

## Files up to 64 MiB — 2026-10-09

The product owner raised the attachment limit from 4 MiB to 64 MiB on 2026-10-09.
The guest's result-file limit is 64 MiB in image `attachment-64m-v1` (`d442adc5…`), derived from the previous pin by replacing `guest/hermes/bridge.py`.
The guest still writes each 1 MiB piece to disk as it arrives and checks the whole file's digest before keeping it.
The chat edge accepts uploads up to 64 MiB, and a member's spool holds up to 512 MiB, enough for one message of eight full-size files.
The connector result files of ADR 0129 share the guest limit.
This amendment does not change how many files a message carries or when the spool deletes files.

## Images for models that read them — 2026-10-09

The product owner chose on 2026-10-09 that a model which reads images sees the images attached to the message it is answering.
This amends "Nothing from a file enters the prompt" for images only.
The host reads the message's attachments from the spool with their digests checked and keeps those whose bytes are PNG, JPEG, GIF or WebP, at most four of at most 5 MiB each.
The type comes from the file's content, never its name.
After the alignment review, the broker adds them as image blocks before the text of the message they came with, on every round of that turn.
They are never written to the transcript, and an earlier message's images are not shown again; those stay files the bot can fetch.
Every image is still fetched into the workspace as a file, as any attachment is.
Only the direct Anthropic profile reads images today; any other profile gets the file alone.
Image content is untrusted, like any file content.
This amendment does not cover images in rooms, images the bot produces, or OpenAI-compatible and local models.

## Encrypted attachments and their lifetime — 2026-10-09

The product owner made the decisions below on 2026-10-09.
The section was built in slices.

Note of 2026-11-30: this repository describes slices 1 and 2 as the open edition builds them.
The open edition keeps the content key of each member in a key file on the same host ([editions](../editions.md), decision 4).
The content service reads that key in its own process.

### Encryption: one data key per file, wrapped by the member's key

The chat edge encrypts each upload with a new 256-bit data key when the upload arrives.
It uses AES-GCM over pieces of 1 MiB.
Each piece is bound to the tenant, the subject, the file identifier, the piece number and whether it is the last piece.
The edge sends only the data key, the file identifier, the size and the digest to the content service, in the `attachment.wrap` action under the login of the member.
The content service encrypts the data key under the content key of the member, as it encrypts a transcript record.
It keeps the wrapped key beside the file record.
Then the edge discards the data key, and the spool holds only ciphertext.
To get a file or show an image, the model worker asks the content service for the key of that file with the `attachment.key` action.
That action is limited to the records of the admitted turn.
The worker decrypts the file piece by piece and checks the digest.
When a wrapped key is deleted, the ciphertext cannot be read, also where a copy of the file stays.

### Where the files are

The spool is in the persistent state root, beside the content store, so a restart keeps it.

### Lifetime

- A file that no sent message holds is deleted after one hour.
- A sent file stays as long as the turn that it came with.
- When the daily expiry run expires a turn, it deletes the wrapped keys of the files of that turn in the same step.
- Then the run removes those files from the spool.
- A reset of a conversation does not delete files.
- A full quota deletes the oldest files of the member first.
- A request for a deleted file gets the answer that the file is not available.

### Claims

The edge and the model worker see the plain bytes of a file while they use it, as they see message text.
The key file is on the same host as the spool.
Thus the encryption protects a copy of the spool without the key folder.
It does not protect against root, the service user, a compromised edge or a copy of the full state root.
These are application guards, not an operating-system boundary.

### Decisions

1. A sent file stays as long as its turn, as the transcript does.
2. A full quota deletes the oldest files of the member first, and does not refuse new uploads.

### Required behavioral tests

1. The spool holds no plain bytes of an uploaded file, and the decryption of a changed or moved piece fails.
2. `attachment.key` answers only for a file on the message of the admitted turn, under the login of the member; the file of another member and an unknown file are not found.
3. A file request and an image read decrypt the full file and check its digest.
4. An unsent upload is deleted after one hour, and a sent upload stays after a restart.
5. When a turn expires, its wrapped keys and its files are deleted.

### Slice 1 — 2026-10-10

Slice 1 builds the encryption, the persistent spool and the deletion of unsent uploads after one hour.

- The edge seals each upload with a new data key in AES-GCM pieces of 1 MiB before the spool gets it.
- The associated data of each piece names the tenant, the subject, the file, the piece number and whether it is the last piece.
- The content service keeps the data key in the `attachment_keys` table, encrypted under the content key of the member.
- The associated data of the wrapped key names the tenant, the subject, the file, its size and its digest.
- The `attachment_wrap` and `attachment_key` actions of the edge run under the login of the member.
- `attachment_key` gives the member a preview of their own file.
- The `attachment.key` action of the model worker answers only for a file that the user record of the admitted message lists, with the same size and digest.
- When the content service did not keep the key of a file, the edge removes the file before it writes the record.
- The submit marks its files as sent after the message is stored.
- The edge sweeps the spool every five minutes.
  The sweep deletes unsent uploads that are one hour old.
  It also deletes each file that was stored before this slice, because those files are plain and have no key.
  Thus messages that were sent before this slice lose their files.
- The quota and the sweep remove files but keep their wrapped keys; a key without its ciphertext opens nothing.
  Slice 2 deletes the keys and the files with the turn.

Slice 1 does not build the deletion with the turn.
It is an application guard, not an operating-system boundary.

### Slice 2 — 2026-10-10

Slice 2 makes a sent file stay as long as its turn.

- When a message is stored, the content store records which message holds each attached file.
- When a turn expires, the same transaction deletes the wrapped key of each file of the turn that no live message holds.
  A file that a later message sends again stays until the turn of that message expires too.
- Each expired file gets a tombstone that names its member, conversation and turn.
- After the run expires turns, it removes the spool file of each attachment that has a tombstone.
  It opens the spool folder of each member without following links, and it removes only identifier names.
  A file that an interrupted run did not remove opens nothing, because its key is gone; the next run removes it.

The tombstones of the content store name the files of each expired turn.

Slice 2 does not cover:

- files that were sent before this slice, which have no recorded message and keep their keys until the quota of the member removes the file;
- the wrapped keys of unsent uploads, which the hourly sweep keeps after it removes the file.

It is an application guard, not an operating-system boundary.

### Auditor access, slice 3 and files sent before slice 2

Dezk Enterprise covers this part; it is not in this repository.

### Not covered

This proposal does not cover files a bot writes into its workspace, connector result files, or the workspace disk itself.
It does not change the size limits or which models see images.
