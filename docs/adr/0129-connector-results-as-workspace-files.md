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

## Not Covered

This record does not save results of GitLab built-in or browser tools.
It does not prune `connector-results/`; the member or a bot deletes files there.
It does not raise the model's 16 KiB tool result bound.
It does not verify a server's result beyond the service's existing bounds.
