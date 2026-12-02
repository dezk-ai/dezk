# ADR 0096: Company Plugins for Bots

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-24
- Decision owners: Product, control plane, runtime, model, and security maintainers

## Status review — 2026-10-24

The product owner accepted this record because the company plugin library, scan, delivery, and host admission are built.
[ADR 0125](0125-retire-legacy-company-skills.md) retired the company registry pattern for skills only; plugins still use it.

## Scope

This record lets a security administrator publish Hermes plugins that the guest worker loads for chosen teams.
It settles source, scanning, storage, audience, delivery, allowed extension points, tool classification, secrets, dependencies, and failure behavior.
It is step P4 of the Hermes plugins plan (not in this repository).
It does not let a member, a bot, or the model install a plugin.
It does not enable Hermes plugin discovery, the Hermes plugin index, or any bundled plugin beyond `security-guidance`.
It does not decide cross-tenant sharing, a plugin marketplace, or plugins in the host.

## Context

A Hermes plugin is a Python package that Hermes imports into the worker process and whose `register(ctx)` adds tools, hooks, middleware, prompt sections, providers, and adapters.
Hermes has no plugin sandbox.
A plugin's module body and `register` run arbitrary code with the worker's authority.

The worker runs as uid 1000, the same user as the workspace desktop and every bot's terminal, and that user has passwordless sudo in the guest.
`HERMES_HOME` and the durable package store are writable by that user.
Bots and successive tasks within one user's workspace are not isolated from one another (`security-claim.md`, not in this repository).
Since P3 the guest sets `HERMES_SAFE_MODE`, so Hermes discovery scans no plugin source, and the guest loads the one bundled plugin directly.

The guest's local tool surface is fixed in the image: `guest/hermes/protocol.py` declares it and `bootstrap.py` refuses an agent whose tool names differ.
The host checks only the shape of a guest's declarations and has no allowlist of guest-local tool names.
The broker reviews a guest tool by action class: `shell` requires a required reviewer, a listed non-reviewed tool passes, and an unclassified tool is refused only when the reviewer is required.

Guest-called host tools pass through Hermes dispatch, so a guest hook can change the guest's local copy of their results.
The host never accepts a guest copy of a host result: host-executed and host-called results come from the host transcript and carry the `host-observed` origin.

Hermes provides `tools/plugin_guard.py`, a static scanner built on the skill scanner, with safe, caution, and dangerous verdicts and bounds of 400 files and 10 MB.
Hermes installs community plugins by git clone without a content digest; its index states that indexed is not audited.

ADR 0092 gives company skills a tenant library of immutable revisions with a scan verdict, a digest, an audience of teams, and an enabled flag, answered to the runtime by the endpoint registry.
Bot versions are owner-authored and narrow tools by name; no administrator path publishes into them.

## Decision

### Library

A tenant holds up to sixteen company plugins, each an immutable revision per name.
A revision holds a name, a version, a description, the files map with its sha256 digest, the scan verdict and scanner version, the declared tools, the declared hooks, an audience, an enabled flag, and its author.
A plugin is at most 64 files, 64 KiB per file, and 256 KiB in total, so it fits one protocol frame and each file one protocol string.
The name is 1 to 64 lowercase letters, digits, hyphens, and underscores, and is unique within the tenant.
Changing files, tools, hooks, audience, or the enabled flag creates a new revision.
The audience is everyone or named active policy teams of the same tenant, as in ADR 0092.
Only a security administrator adds, changes, or disables a plugin.

### Source

The first source is an uploaded archive with `plugin.yaml` and `__init__.py` at its root.
The host unpacks it without following links, refuses absolute paths, `..`, special files, and anything over the bounds, and stores the files map.
A git source is an open decision; if added, it takes an exact 40-character commit from an operator-allowlisted host and is fetched by the host.
The Hermes plugin index is not a source.

### Scan

The host runs the pinned Hermes `plugin_guard` scanner over the stored files through the pinned skill hub runtime.
A dangerous verdict refuses the revision.
A caution verdict requires the administrator to acknowledge each finding, and the acknowledgement is recorded with the revision.
The scanner is an application guard and not a review; a clean verdict does not make a plugin safe.
On 2026-09-24 the pinned scanner gave a plugin that sends an API key out and pipes `curl` into a shell only a caution verdict.
An acknowledged caution therefore admits code the scanner flagged; the acknowledgement records who accepted it.

### Declared surface

The administrator declares, for each revision, every tool the plugin registers with its exact name, JSON schema, and action class.
The action class is `shell`, which the broker reviews as it reviews the guest terminal, or `guest-local`, which the broker treats as a non-reviewed guest tool under ADR 0051 only after the administrator confirms the tool touches nothing outside the guest.
The platform does not take a plugin's own annotations or manifest as its classification.
A tool name may not equal a guest-local, guest MCP, host, or tool-search name, or another published plugin's tool name for the same audience.
The administrator also declares which of the allowed hooks the plugin registers.
A plugin tool name is lowercase letters, digits, and underscores with no dot, so it cannot equal a host tool name, which always has one.
Each object in a tool's parameter schema must set `additionalProperties` to false, as the model protocol requires of every declaration.
A plugin declares at most eight tools.
The host reads `plugin.yaml` with Hermes's own manifest parser in the hub worker, which also runs the scanner; the control plane imports no plugin code and no Hermes code.

A company plugin may register only these extension points.

| Extension point | Effect |
| --- | --- |
| `register_tool` without `override` | A guest-local tool with the declared name and schema. |
| `pre_tool_call` hook | May block or modify a guest-local tool call. |
| `post_tool_call` hook | Observes a tool call and its result. |
| `transform_tool_result` hook | May replace the guest's copy of a tool result. |
| `transform_terminal_output` hook | May replace terminal output. |

Every other registrar, hook, middleware kind, capability, and `ctx` service is refused, including tool overrides, `llm.*` and `gateway.*` capabilities, system prompt sections, context engines, memory, model and secret providers, platform adapters, approval transports, slash and CLI commands, skills, `ctx.llm`, `call_mcp`, and `inject_message`.
The host owns each of those.

### Delivery and loading

The endpoint registry answers the runtime with the enabled current revisions a subject receives, by team membership at the time of the ask, and with one revision's files by name and revision.
At turn admission the host names the turn's plugin set as name, revision, and digest, and sends the files of each revision over the turn channel.
The guest writes them under a turn-private directory outside `HERMES_HOME`, checks each digest, and loads each plugin through Hermes's own `PluginManager._load_plugin`, so Hermes's tool-override policy and rollback on a failed `register` apply.
Plugin discovery stays off.
After `register`, the guest compares the plugin's recorded registrations with the declared surface and unloads the plugin if any registration is undeclared or differs.
At turn end the guest unloads every company plugin through `PluginManager.unload`, which removes its recorded registrations.

Wire contract, fixed on 2026-09-24 before the P5c code:

- The content service adds an optional `plugins` list to its `agent.context` answer, in the registry's `company_plugins` shape without files.
  A new broker action, `agent.plugin`, returns one revision's files in the registry's `company_plugin` shape, checked against the digest.
- At turn start the broker freezes the turn's set in name order while the files total at most 1 MiB; a plugin whose files are unavailable, changed, or over the total is not offered.
- The turn frame gains an optional `plugins` list: each entry is `name`, `revision`, `digest`, `hooks`, and `tools` as closed function declarations built from the declared name, description and parameters.
- Immediately after the turn frame the host sends one frame per entry, in order: `{"operation": "plugin", "schema": 1, "name", "revision", "digest", "files"}`.
  A frame that would exceed the protocol's 576 KiB bound is not sent and its entry is not offered.
- The guest reads exactly that many plugin frames before it creates the agent, and refuses the turn on a missing, reordered, or digest-mismatched frame.
- The guest pins each loaded plugin's tools as direct tools, so tool search never defers them, and declares each with the turn's declaration, not the plugin's own schema text.
- The broker admits a round's guest declaration that equals a frozen plugin declaration exactly, alongside the pinned table, and reviews it by its declared action class for every round of the turn.
- A plugin that fails to load simply leaves its tools undeclared; nothing on the host depends on the guest's report.
- The turn's plugin entries also stay within the 32 KiB bound on tool declarations.

P5c implemented this contract on 2026-09-24 (results (not in this repository)).

The digest check and the surface comparison are compatibility guards.
They are not boundaries against the workspace user, who can already change the worker's files and memory.
Module-level effects of a plugin, such as threads or patched functions, can outlive its unload and reach later turns of other bots in the same workspace.
This is the same property as any code a bot runs in the shared workspace.

### Host admission of plugin tools

The broker keeps a closed table of the guest's fixed local tools and adds the declared tools of the turn's plugin set.
The fixed part is implemented (P5a): the table is `guest/hermes/protocol.py`, compared byte for byte.
A guest declaration outside that table, or with a schema that differs from the declared one, denies the round regardless of reviewer mode.
A declared plugin tool is reviewed by its declared action class; there is no unclassified plugin tool.
A bot version's tool list narrows plugin tools as it narrows other guest tools.
Hooks cannot be narrowed per bot, because they run in the shared worker.

### Secrets, network, and dependencies

A plugin receives no platform credential, connector token, or configuration value.
A revision whose manifest declares `requires_env` or `optional_env` is refused.
A plugin reaches the network only through the generation's hostname policy, like any guest code.
A revision whose `python_dependencies` names a distribution outside the pinned guest runtime is refused, and nothing installs a plugin dependency.

### Failure behavior

An unreachable registry yields no company plugin for that turn and never fails the turn or grants anything.
A plugin whose digest, import, `register`, or surface check fails is unloaded; its tools are not declared and the turn continues.
The guest reports each load outcome as a guest-declared observation.
A hook that raises or times out follows Hermes: a `pre_tool_call` timeout blocks the call, and other hook failures skip the hook.

### Audit and activity

The host records the turn's offered plugin set as a host-observed fact before the first round.
The activity view names each offered revision and shows the guest's load outcome labelled as reported by the guest.
Both parts are implemented (2026-09-24): the broker records the frozen set as `conversation.plugins` before the guest receives it, and a turn whose record fails offers no plugin; the guest's `plugin` observations are recorded as `conversation.plugin-loads` and shown as reported by the guest.
Every plugin tool call is recorded like any guest tool call, with its declared action class and review outcome.

## Consequences

An administrator can give a team a guest-local tool or a result filter without a new guest image.
Each plugin's tools appear only in its audience's turns, and a disabled or changed plugin is absent from the next turn.
The host gains an allowlist of guest-local tool names, which also closes the current gap for a guest that declares an unknown tool.
The guest image must load plugins through Hermes internals that `guest/hermes/seams.py` then names.
Plugin code has the worker's full authority inside the guest.
It can read the conversation held in the worker's memory, the workspace, and guest-local tool results, and it can send data out wherever the hostname policy allows.
A plugin hook can change what the model sees from guest-local tools and terminal output, but never the host's record of a host tool result.

This record differs from the roadmap's P5 wording, which attached a plugin revision to a bot version.
Bot versions are owner-authored, so publication follows ADR 0092's team audience, and a bot narrows plugin tools through its tool list.

This record adds files to the guest filesystem at turn start.
ADR 0091's rule against writing attached skills into the guest filesystem is about skill text, which the host can serve as tool results; plugin code must be importable.

## Rejected defaults

- Do not enable Hermes plugin discovery or load a plugin from `HERMES_HOME`, a project directory, or a package entry point.
- Do not let a member, a bot, or the model add, enable, or install a company plugin.
- Do not use the Hermes plugin index or an unpinned git reference as a source.
- Do not accept a plugin's own tool annotations as its action class.
- Do not declare a guest tool that is not in the fixed table or the turn's declared plugin surface.
- Do not give a plugin a credential, a configuration secret, or a dependency installation.
- Do not describe the scanner, the digest check, the surface comparison, or a `pre_tool_call` block as a security boundary.
- Do not claim plugins are isolated from one another or from other bots in the same workspace.
- Do not run plugin code in the host or the control plane.

## Open implementation decisions

- Whether plugin files travel with every turn or are cached by digest in the guest.
- Whether a git source is added, and the operator allowlist for it.
- A team administrator's authority over their own team's plugins.
- Whether the `security-guidance` hook moves onto the same loading path.

## Required behavioral tests

1. Revisions are immutable; the audience names this tenant's active teams only; a member cannot add a plugin.
2. An archive with a link, a `..` path, a special file, or an oversize file is refused; a dangerous scan verdict is refused; a caution verdict needs a recorded acknowledgement.
3. A revision without an action class for every declared tool, with a reserved or colliding tool name, with `requires_env`, or with an unpinned dependency is refused.
4. A subject receives everyone's plugins and their teams' plugins; a suspended member and another tenant receive none; an unreachable registry yields none and the turn completes.
5. The guest loads only files whose digest matches the turn's set, never loads a plugin planted in `HERMES_HOME/plugins`, and unloads company plugins at turn end.
6. A plugin that registers an undeclared tool, a different schema, a refused hook, a middleware, a prompt section, or a tool override is unloaded and its tools are not declared.
7. The broker denies a round that declares a guest tool outside the fixed table and the turn's plugin surface, in every reviewer mode.
8. A `shell` plugin tool is reviewed like the guest terminal; a `guest-local` plugin tool is not reviewed; a bot version's tool list removes a plugin tool.
9. A `transform_tool_result` hook changes a guest-local result the model sees and cannot change a host tool result the host records.
10. The activity view names the offered revisions and the guest's reported load outcome.
