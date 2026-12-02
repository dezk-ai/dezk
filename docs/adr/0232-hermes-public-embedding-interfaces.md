# ADR 0232: Drive Hermes Through Its Public Embedding Interfaces

- Status: Accepted on 2026-11-02 by the product owner
- Superseded in part by: [ADR 0243](0243-agentic-loop-on-the-host.md), sections 1 to 3 and slices 2 and 3
- Date: 2026-10-30
- Decision owners: Product owner, model and agent lane
- Issue: An internal issue
- Evidence: Hermes embedding spike results (not in this repository)
- Builds on: ADR 0024 (not in this repository), ADR 0068 (not in this repository), ADR 0230 (not in this repository), [ADR 0231](0231-guest-ubuntu-2604-python-314.md)
- Amends when accepted: ADR 0081 (not in this repository), [ADR 0096](0096-company-plugins.md)

## Note — 2026-11-04

The owner chose on 2026-11-04 to run the agentic loop on the host.
The owner accepted [ADR 0243](0243-agentic-loop-on-the-host.md) on 2026-11-05.
It supersedes sections 1 to 3 and slices 2 and 3 of this record.
Do not start slices 2 and 3 of this record.

## Scope

This record changes how the guest worker drives Hermes.
The host becomes an Agent Client Protocol (ACP) client of the guest's Hermes gateway.
One platform plugin replaces the patches of Hermes internals.
A host-written Hermes profile replaces the frozen configuration.
It records the owner direction of 2026-10-30 for an internal issue.

This record does not change the model path.
The host keeps the conversation history and calls the model, as ADR 0024 and ADR 0068 state.
It does not change the route proxy of ADR 0230, or guest egress.
It does not change the host browser relay.
It does not move the memory, cron, delegation or MCP client slices, which an internal issue tracks.
It does not claim a security boundary for any control inside the guest.

## Context

`guest/hermes/seams.py` names 28 Hermes modules, 26 names, 10 classes and 23 configuration keys that the adapter imports, replaces or sets.
Upstream says that internal import paths are not a stable API.
Each re-pin therefore needs adapter work, and two seams are gone in Hermes 0.22.5.
The spike results show the public interface for most seams and the gaps for the rest.

In Hermes 0.22.5 the ACP adapter and the API server are two front ends of one gateway daemon.
The daemon owns sessions and runs the agent.
In 0.21.5 the ACP adapter ran the agent in its own process.

## Decision

### 1. Turn transport: ACP over the turn's vsock stream

The guest worker starts `hermes acp` with its standard input and output on the host-opened vsock connection.
The host is the ACP client.
The closed call shape for one admitted turn is:

1. `initialize` with protocol version 1. The host offers no file system or terminal capability.
2. `session/new` with the workspace home as `cwd`.
3. `session/prompt` with the admitted text as one text block.
4. The host reads `session/update` notifications until the prompt response.
5. The host answers `session/request_permission` and `elicitation/create` itself, or refuses them.

Each admitted turn uses a new session.
The guest-local session copy in `state.db` is workspace data, not the authority for history.
The model rounds stay on the loopback facade, which the profile names as the only provider.

Failure semantics:

- A closed or malformed JSON-RPC stream ends the turn as failed. The host does not retry it on another stream.
- A prompt response with an error, or no response before the host's turn deadline, ends the turn as failed. The host then cancels the session.
- A model request that the bridge does not accept as a turn round fails that request. The facade refusal is unchanged.
- An agent-to-client call that the host does not offer gets JSON-RPC error -32601.

The gateway daemon lives for the generation.
The worker restarts it before a turn when the profile digest changed.
A cold start took 5.75 s in the spike and a warm turn 0.56 s, without model time.

### 2. One platform plugin on public hooks

The plugin the platform plugin uses only `PluginContext` registration:

- `register_tool` for each host tool the guest calls, under one host toolset.
- `register_tool` with `override=True` for `web_search` (ADR 0080), with the `tools.override` grant in the profile.
- A `tool_execution` middleware that answers a call that the host already ran with the host's exact content, by tool-call ID. The guest never runs that call. A host-run call without a delivered result fails closed.
- `transform_tool_result` through the bundled `security-guidance` plugin, as today.

The patch of `AIAgent._execute_tool_calls`, the replacement of the tool registry entries and the edit of `_HERMES_CORE_TOOLS` go.
`clarify` stays a host-completed call through the same middleware.

### 3. A host-written Hermes profile per generation

The host writes `HERMES_HOME/config.yaml` and `HERMES_HOME/SOUL.md` when the generation starts.
The profile sets the model provider, `platform_toolsets.acp`, the plugin lists and grants, `approvals.mode`, compression, tool search, the run budget and the turn limit.
It switches off every auxiliary model task, because the facade accepts only turn rounds.
It disables each bundled plugin that the platform does not use, by name.
The text-only mode is `platform_toolsets.acp` with only the host toolset.
Company plugins of ADR 0096 are directories under `HERMES_HOME/plugins/`, named in `plugins.enabled`.
The marker files and frozen readers go.

### 4. ADR 0081 guidance

Guidance text is the upstream text of the pinned stable release.
It is not pinned by digest.
Behavior tests on Claude Haiku 5.5 check it at each re-pin.

### 5. Re-pin cadence

The guest follows each upstream stable minor release, starting with 0.22.5 under an internal issue.
`scripts/check_hermes_seams.py` runs in CI against the candidate source before the image build.
Each slice of this record removes entries from `seams.py`.

## Control classification

Every control in this record runs inside the guest and is an application guard.
The profile, the plugin, the middleware and the toolset list are application guards.
A member's code in the workspace can change them, as Hermes SECURITY.md section 2.2 also states.
The operating-system boundary is the per-user microVM.
The broker boundaries are the host model gateway, the route proxy of ADR 0230 and host-enforced egress.

## Owner decisions — 2026-10-30

1. Workspace context files. The native behavior is accepted: Hermes reads `AGENTS.md` and similar files from the session `cwd`. The workspace is the member's own content, and bots that share a workspace are not isolated from one another.
2. The todo list bound. The native bound of 256 items is accepted. ADR 0081's bound of 16 items no longer applies once the native tool replaces the platform tool. It is not a security control.
3. File undo. The plugin keeps a model-called undo tool, under the decision: the preview shows the diff only, the restore uses `restore(safe=True)`, and skipped member edits are reported afterwards. It reads the checkpoint manager internals, so it stays a private seam.
4. Governed skill installs (ADR 0088). The platform keeps its provenance check as a small private patch until Hermes offers a hook that can refuse an install for its source. Native installs still run `skills_guard`.

Four seams have no public equivalent and stay private, under `guest/hermes/runtime/` or in the plugin: host reads inside `execute_code`, the empty standard input for kernel cells, the file undo tool and the skill provenance check.
They are not proposed upstream.

## Slices

1. After the re-pin: add the `acp` extra to the guest runtime and write the profile per generation. Remove the configuration seams.
2. The platform plugin: host tools, in-round results, `web_search`, `clarify`, guidance. Remove the tool execution and registry seams.
3. The ACP transport: the worker runs `hermes acp` on the vsock stream, and the host becomes the ACP client. Remove the agent construction seams.
4. Company plugins as profile plugin directories, with a daemon restart on a changed profile. Remove the plugin manager seams.
5. The owner's open decisions 1 to 4 and the two private patches.
6. CI runs the seam check on the candidate before each image build.

Each slice adds no tests net of the tests it removes (ADR 0217).

## Acceptance

- After slice 6, `seams.py` lists fewer than 10 entries.
- A re-pin to the next stable minor needs no adapter change.
- A real guest turn on Claude Haiku 5.5 runs through ACP with a host tool and an in-round host result.

## Consequences

- Hermes upgrades reach the guest with less adapter work.
- The guest runs a gateway daemon for the generation, which uses more guest memory than the single worker. The spike did not measure how much.
- The daemon starts a cron scheduler and a kanban dispatcher that the platform does not use; their toolsets stay off.

## Rejected alternatives

- The gateway API server as the transport. It needs a TCP listener, a key and an HTTP client in the guest, and it has no client call for approvals on the turn stream.
- ACP on Hermes 0.21.5. Its adapter runs the agent in process, and 0.22.5 replaces that model.
- One daemon per turn. Each turn would pay the 5.75 s cold start.
