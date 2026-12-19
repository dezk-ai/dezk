# ADR 0129: Connector Results as Workspace Files

- Status: Accepted
- Date: 2026-10-04
- Decision owners: Product owner, model and agent, and security maintainers

## Scope

This record lets the host save the whole result of a large MCP connector read as a file in the member's workspace.
It covers the wire exchange between host and guest, the file location, and the tool result the model receives.
It does not change how a connector read is authorized, called, given to the audit sink, or bounded by its connector service.

## Context

A connector tool result is cut to 16 KiB before the model sees it.
A GitLab MCP server answered a list of sixty open issues, and the model saw one.
A larger tool result would fill the model's context and still cut long lists.
The product owner chose to keep the whole result in the workspace, where the model reads only what it needs.

## Decision

When an MCP read's result is truncated for the model, the host keeps its whole text for that call.
The MCP connector service bounds that text at 320 KiB, which one connector reply frame carries.
A guest that supports it marks its `tool.call` with `result_files: 1`.
The host then offers the whole result before it records the tool result.
The offer is `tool.result_file.offer` with `transfer`, `name`, `size`, and `sha256`.
The guest pulls it with `tool.result_file.chunk` frames of at most 1 MiB, and the host answers each with `tool.result_file.data`.
The guest writes a new file at `connector-results/<name>` under `/run/workspace/home`.
It writes a private temporary file, checks every piece and the whole digest, and links the file in only when all checks pass.
It refuses an existing file, a symbolic link, and a directory on another filesystem.
It ends with `tool.result_file.finish`, or with `tool.result_file.error` and a closed reason.
The host then records and sends the tool result, which it alone authors.
That result is the usual preview plus a `saved_to` field with the path, the size, the item count of a JSON list, and how to read it with `execute_code`.
When the guest did not save the file, `saved_to` says the whole result was not saved.
A guest without the capability, and every non-MCP tool, keeps the truncated result.

## Consequences

Connector results now persist in the member's own workspace under `connector-results/`.
They are the member's own data, read under the member's own credential.
They follow the workspace's deletion like any other workspace file.
They are untrusted content, as the tool result is.
The model reads a large result in parts instead of asking the server again.
Bots that share the member's workspace can read these files, because bots sharing a workspace are not isolated from one another.
The exchange is an application guard in the host channel and the guest bridge.
It is not an operating-system or network boundary.

## Rejected defaults

A larger tool result for the model was rejected because it fills the context and still cuts long lists.
Host-side paging through a new read tool was rejected by the product owner in favour of a workspace file.
A guest that rewrites the tool result into a preview and a path was rejected because the host verifies the transcript against the result it sent.

## Open implementation decisions

The 320 KiB service bound follows the connector reply frame and may move if that frame changes.
Pruning old files under `connector-results/` is left to a later decision.

## Required behavioral tests

A truncated MCP read is kept whole once and is not kept when the model receives it whole.
The host offers the whole result, serves it in pieces of at most 1 MiB, and records `saved_to` with the relative path only after every piece was served.
A guest error or an early finish leaves `saved_to` saying the result was not saved.
An out-of-order or oversized piece request ends the channel.
The guest saves the offered bytes in pieces, refuses a digest mismatch and an existing file, leaves no temporary file, and returns the host's tool result unchanged.
A guest without the capability receives the truncated result as before.

## Amendment, 2026-12-19: every tool result that one record cannot hold

A turn record holds at most 32 KiB of a tool result.
Before this amendment, only a connector read with its own file kept a larger result.
A guest tool result over the bound was cut, and a guest-called host tool result over the bound was replaced by a refusal.
The model then called the tool again, or it continued without the data.

Decision:

- The guest tool runner saves a guest tool result that the record cannot hold with the spill of Hermes.
  Hermes already did this for a result over its own threshold (100,000 characters).
  The runner now uses the record bound as the threshold.
  The model gets the start of the result and the path of the file, and it reads the part that it needs.
  `read_file` keeps its pinned threshold, so a saved result never makes a new saved result.
  A failed save gives the start of the result and says that the result was not saved, as Hermes did before.
- A guest-called host tool with no file of its own offers a result that the record cannot hold through the exchange of this record.
  The record keeps the first 4,000 characters as `preview`, `untrusted: true`, and `saved_to` with the path and the size.
  The file name is the tool name and 8 hexadecimal characters of a digest of the request and the call, with `.txt`.
  A model can repeat a call ID in a later turn, and the guest does not replace a saved file.
- The maximum size of a saved host result is the guest's bound of 64 MiB.
  A larger result keeps the refusal of before.
- Old files are removed as before.
  `connector-results/` keeps the newest 50 saved results and none older than 30 days.
  Hermes removes its spill files by its session retention.
- A path that cannot reach the computer keeps the cut or the refusal of before.
  This applies to a host tool that runs in the round, a batch of concurrent host reads, a host web tool, and a turn without a running computer.

Agents that share a computer can read the files of one another.
This is a property of a shared computer, not a new exposure, and the saved text is untrusted content, as the tool result is.
The change to the guest runner takes effect with the next guest image.

## Not Covered

This record does not save results of GitLab built-in tools, or of browser tools that the host runs in the round.
It does not prune `connector-results/` beyond the newest 50 saved results and 30 days; the member or an agent deletes other files there.
It does not raise the model's 16 KiB tool result bound.
It does not verify a server's result beyond the service's existing bounds.
