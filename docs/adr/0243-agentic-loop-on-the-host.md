# ADR 0243: Run the Agentic Loop on the Host

- Status: Accepted on 2026-11-05 by the product owner
- Date: 2026-11-04
- Decision owners: Product owner, model and agent lane
- Issue: An internal issue
- Evidence: Hermes tool runner spike results
- Supersedes: [ADR 0232](0232-hermes-public-embedding-interfaces.md), sections 1 to 3 and its slices 2 and 3
- Amends: ADR 0024 (not in this repository), ADR 0230 (not in this repository) slices 7 and 9, the F2 line of `direction.md` (not in this repository)

## Scope

This record moves the loop of an agent turn from the guest to the host.
The computer runs tools and no longer drives the turn.
The notes move to the host, so a turn can start with no running computer.
The owner chose this on 2026-11-04: form 1 of an internal issue, stage 1, with the notes on the host.

This record does not cover durable turns or shared workers.
A worker crash still fails the turn, and each turn keeps its own short-lived model worker.
These are stages 2 and 3 of an internal issue, and the owner decides them after this work.
It does not cover sleep between rounds, which the owner dropped.
It does not change the model path, the route proxy of ADR 0230, guest egress or the browser relay.
It does not add a security boundary.

## Context

ADR 0111 gives the host the round order, the history, the model selection, the tool catalog, host tool execution, the audit and the budget.
The guest keeps only the driver: Hermes asks for each round through `guest/hermes/bridge.py`, and the host answers.
Under the bridge, Hermes builds a prompt that the bridge drops, and its memory, compression, parallel tools and provider adapters are off.
ADR 0232 chose ACP as the next transport, but its slices 2 and 3 are not built.
The computer waits for the host for 67% and 69% of turn wall time on two installs.

The stage 0 spike ran the 18 guest tools with no `AIAgent`.
It got the same results as the agent path in 23 of 24 cases, and the same tool catalog.

The ADR 0024 preload runs on every turn and reads the notes and the project context from the computer.
So today every turn needs a running computer, including a turn that calls no guest tool.
This is why the notes move.

## Decision

### 1. The host drives the turn

A new host loop runs in the per-turn model worker.
It builds each `model.respond` request and calls `ModelBroker.respond_v2`.
The request shape does not change, and the broker does not know which side built it.
So authority, review, audit, ledger and budget checks stay in one place.

For each round the loop does these steps:

1. Call `respond_v2` with the results of the last round as the `segment`.
2. Collect the text, the tool calls and the in-round host results from `deliver`.
3. Stop on a terminal outcome other than `tool_results_required` or `continuation_required`.
4. Run each outstanding guest tool through the runner, one at a time, in the model's order.
5. Run each guest-called host tool through the path of `serve_tool_call`.

The loop keeps the rules of `TurnBridge.complete` for corrective continuations and for call ID reuse.

A host-driven turn has no guest report for each round, because no guest asks for its rounds.
The runner reports at the start and the end of the turn, so a round without a report is not a `silent` gap.
The other observation gaps do not change.

### 2. A tool runner replaces the Hermes loop in the guest

`guest/hermes/tool_runner.py` replaces `worker.py`, `openai_server.py` and the turn framing of `bridge.py`.
Hermes stays in the guest as a library of tools.
The runner has no model client and no prompt.

The host-opened channel carries these closed frames:

| Frame | Direction | Meaning |
| --- | --- | --- |
| `tool.catalog` | guest to host | The tool declarations of this image, with their SHA-256. |
| `tool.run` | host to guest | Run one call: `call_id`, `name`, `arguments`, `task_id`. |
| `tool.result` | guest to host | The exact result for one `call_id`. |
| `tool.cancel` | host to guest | Stop the call with this `call_id`. |
| `turn.close` | host to guest | End the turn and release its processes and kernels. |

The existing guest-to-host frames stay while a `tool.run` is open: `tool.read`, the file transfer stages and `model.observation`.
Each `tool.run` runs on its own thread, because Hermes stops a call by thread ID.
The runner writes the pre-write checkpoint, the agent-write ledger and the result spill, which Hermes keeps outside its dispatcher.

Failure semantics:

- A closed or malformed stream ends the turn as failed. The host does not retry a tool call.
- A `tool.run` with no result before the host's turn deadline gets a `tool.cancel`. The turn then ends as failed if the call does not stop.
- A `tool.result` for an unknown or repeated `call_id` ends the turn as failed.
- A guest result for a host tool stays forbidden, by `validate_request`.

### 3. The host holds the tool catalog

The build writes the catalog of each image, and the host reads it by image revision.
So a turn gets its tool schemas with no running computer.
`tool.catalog` at the first `tool.run` must match this copy for the tools that the image fixes, or the turn fails.
The owner relaxed this rule on 2026-11-04 for per-turn tools: MCP server tools, web search and the local MCP tools.
The host adds the MCP and web search stubs from its own records, because the broker admits an MCP call through the catalog bridge only for a stub in the turn's table.
A server can change or go away at any time, so a stub that differs only logs the difference, and a call to a removed tool returns an error.
The local MCP tools `mcp_list_tools` and `mcp_call_tool` depend on a file in the member's workspace, so the host does not know them before the computer starts. They join the later rounds.
Each MCP call still passes the route proxy, which checks the owner, the offered operations and the credential.
The catalog gate of the turn event stays.

### 4. The computer starts at the first guest tool

A turn starts with no channel to a computer.
At the first guest tool call the host starts or wakes the computer, opens the channel and checks `tool.catalog`.
The turn keeps the computer until the end of the turn, and the ADR 0041 idle window applies after that.
A turn that calls no guest tool does not start a computer.
Admission of a turn no longer needs a running generation.
The start time counts in the turn's run time.

A deferred turn claims the generation that its first guest call would boot.
This keeps one generation in the grant, the broker and the observations for the whole turn.
If the turn ends with no boot, the host proves this with an exact unbooted receipt from its signed journal.
A member's Cancel gives the same claim fields as dispatch and recovery, so a canceled turn with no boot also gets this receipt.
The admission row then returns to the last fenced generation, because each later admission compares the row with it.
Migration `controller_execution.0007_unbooted_turn_generation` permits this decrease.
It accepts a lower generation for a bot slot only when all of these conditions are true:

- The decrease is exactly two.
- The new row has no slot and no kind.
- The turn row changed to queued or retired in the same transaction.

The migration is an application guard on the row, not a proof that no guest booted.

### 5. The notes move to the host

The host becomes the only store of the three notes: the shared note, the user profile and the bot's own note.
The owner chose this over a host copy of files on the computer.

- The content service holds each note, encrypted with the conversation key class, per tenant, subject and bot.
- `memory` and `workspace_notes` become host tools with the same names, the same declarations and the same results as the guest tools.
- The budgets of ADR 0230 slice 7 stay. The `memory` semantics are those of Hermes `tools/memory_tool.py`.
- The notes view, `/remember` and `/memory` use host routes and work with the computer off.
- The preload reads `workspace_notes` from the host.
- Writes keep their transcript records.

A member's notes are shared by all their agents, but the setting of section 9 selects single agents.
So the migration has two parts:

1. While a member has no import record, the first turn on the host loop copies the files from the computer to the host, then writes the import record. The files stay on the computer, so an agent on the old path and the notes view still work.
2. When a whole company moves, one last copy runs, and only then the guest renames the files to `MEMORY.md.moved`, with a text that says where the notes are.

Between the two parts the host copy and the files can differ, for the agents on the list only.
Nothing is lost, because neither side deletes a note.

A process on the computer can no longer read or change a note.
A Hermes skill that uses the `memory` tool still works.
A skill that reads `MEMORY.md` as a file does not.

Deletion must cover the new store before this slice goes live.

Amendment, 2026-12-28 (Proposed; the product owner has not accepted it): [ADR 0317](0317-memory-from-member-messages.md) adds a second writer of the bot's own note.
The host saves lasting facts from the member's own messages there, only for an agent for which the member turned it on.

### 6. Other preload reads

Amended on 2026-11-05.
The first text said that `project_context` stays a guest tool and starts the computer.
The owner asked to move `project_context` and `skills_list` to the host, so this section replaces that text.

The files stay on the computer, and the host never reads the workspace disk.
On a turn with a computer, the host sends `context.export` before the first model round and before a model round that follows a guest tool.
It cannot wait for the end of the turn, because the content service refuses a note write after the turn finishes.
The runner answers with the results of `project_context` and `skills_list`, with no arguments.
Each result is at most 16 KiB. A failed result or a larger result is empty.
The host keeps each result in the encrypted note store, so deletion covers it.
Each result is a `bot` note of a fixed identifier that names no agent, because a new scope needs an incompatible migration of the closed scope check.
A model call never names these notes.
On a later turn with the computer off, the host gives the model the stored result, and the preload includes `project_context`.
The result keeps the `untrusted-workspace` label that the guest gave it.
With a running computer, the guest answers, as before.

This copy has these limits.
It is an application guard for speed only, and it is not a security boundary.
A file change after the last turn with a computer, such as an edit on the desktop, is not in the copy until the next such turn.
A `project_context` call with `paths` starts the computer.
A read with no stored copy starts the computer.
`skill_view` starts the computer, because this copy does not hold skill text.
So does a `skill_view` preload of an always-loaded or commanded skill.

### 7. Delegation

The host runs delegated children as loops of the same turn, on the existing round sequence and lanes of ADR 0230 slice 9.
The children run one after the other for now, because the runner runs one call at a time.
So a delegation takes longer than on the guest path, where Hermes runs up to three children together.
Each child has its own `task_id`.
`ChildBridge`, `install_delegation` and the Hermes delegation tools go in the last slice.

### 8. One loop

The owner decided on 2026-11-05 that the Admin assistant moves to the host loop.
They move as the assistant bots of ADR 0209 (not in this repository), and `TurnLoop` does not gain a way to suspend across page requests.
An assistant bot waits for the page inside a round, through its answered tools, so its needs fit.
Interactive messages move first, and ADR 0209 phase 3 then removes the interactive use of `_rounds` in the assistant modules.
Assistant routines stay on the control-plane path of ADR 0209 section 7 for now, so `_rounds` stays for them until a later decision.

### 9. Rollout

Both paths run side by side until the switch.
With the default off, a list of agents for each company selects the path, and an agent that is not on the list keeps the old path.
The owner decided on 2026-11-05 that every launch runs every agent on the host loop by default, and `--no-host-loop-default` turns that off.
The first list is not read while this default is on.
A computer on an image with no tool runner stays on the old path until it boots a current image.
The owner chose a list of agents on 2026-11-04, after one company setting put every member of a shared company on the path during the first live test.
The first list and the old path go in the last slice.

A second list names the agents whose turns begin with no computer.
With the default off, an agent must be on both lists.
The owner first decided on 2026-11-05, from the slice 9 results on an internal issue, that deferring stays off by default and on only for chosen agents.
The owner reversed that on the same day: every launch defers by default, and `--no-defer-default` turns that off.
The list is not read while this default is on.
Typing does not start a computer for a deferred agent.
The reason is host memory: a running computer costs about 680 MB, so a turn with no guest tool should not hold one.
It saves computer time on a turn with no tools, and it costs a boot on the first tool turn after idle, which measured about 11 s before the boot work of an internal issue.
This list is a lasting choice per agent, so the last slice does not remove it.
When the last slice removes the first list, the second list needs no first list.

### 10. Seams

The private Hermes names of the runner go into `seams.py`, and `scripts/check_hermes_seams.py` checks them.
A re-pin still needs this check, and ADR 0232's target of no adapter change for a re-pin does not hold.
The re-pin cadence of ADR 0232 section 5 stays.

## Control classification

The host loop and the runner are application guards.
The broker boundary is unchanged: the host model gateway, the route proxy of ADR 0230 and host-enforced egress.
The operating-system boundary stays the per-user microVM.
Each turn keeps its own model worker, so this record does not move member state into a shared process.
The notes store is application data under the content service's database rules.
A guest process can no longer change a note, but this is a change of location and not a security claim.
The host applies the Hermes `untrusted_tool_result` wrapper to web, browser and MCP results, because Hermes's agent loop no longer runs. The wrapper is guidance to the model and an application guard.

## Consequences

- Loop fixes ship with a host release, not a guest image.
- A turn that calls no guest tool and has no skill preload needs no computer.
- Notes work with the computer off.
- The guest round trip for each round goes, and the guest no longer runs a local HTTP facade. The ADR 0024 preload stays, and the host runs it.
- The first guest tool of a turn on a stopped computer pays the start time, in the turn. An internal change reduces it.
- A bot with an always-loaded skill starts its computer on each turn.
- Parallel guest tools stay off, as they are today.

## Rejected defaults

- Hermes on the host, form 2. Hermes `SECURITY.md` calls it a single-tenant personal agent, and member-influenced code would run on the host.
- ACP in the guest (ADR 0232). It keeps the loop in the guest and adds a daemon.
- A host copy of the notes. The owner chose one store.
- Sleep between rounds. It saves at most 2% to 13% of awake time.

## Open implementation decisions

- Whether the import of a large note set fits one frame, or needs the file transfer stages.
- The exact text of `MEMORY.md.moved`.
- Whether the turn's run time starts again at the computer start. The default is no.

## Slices

1. The tool runner and its frames, beside the bridge.
2. The host loop, for a turn with a running computer, behind the setting.
3. File transfer and programmatic reads under the host loop.
4. Cancel and deadlines.
5. Delegation.
6. The catalog at build time.
7. The notes on the host, with the import.
8. The computer starts at the first guest tool.
9. Qualification on Claude Haiku 5.5, then the other model families.
10. The assistant loops.
11. Removal of the old path, the first list and the bridge.

Each slice adds no tests net of the tests it removes (ADR 0217).

Amendment, 2026-11-06: room turns run on the host loop before slice 11, because slice 11 removes the old path that they used.
A room turn keeps its own fresh guest for now, so a room read still starts that guest.
That guest has none of the member's files, so a room turn does not import notes and does not save context.
To start no guest, a turn needs the unbooted proof of section 4. That proof reads a fenced generation, and a fresh workspace has none, so this needs its own design.

Amendment, 2026-11-14 (part 1): a room workspace boots one time, not two.
Before, the first turn of a fresh room workspace booted a desktop generation 1, then stopped it, and then booted generation 3 for the agent.
Measured on 2026-11-13, the two boots were 15.4 s of a 30.0 s room turn, and the model was 1.5 s.
Now the host fences generation 1 of a fresh room workspace with no boot (`LocalWorkspaceStore.fence_unstarted`).
The journal then holds what the stopped desktop boot left before: state stopped, generation 2, generation 1 fenced.
The turn's own preparation is the only boot, and every later check of this section reads the same journal as before.
The store makes the change only when all of these conditions are true:

- The journal is stopped at generation 0, and it records no fence, retirement, boot mode or agent participation.
- The backend observes that no part of generation 1 exists (`unstarted_retirement_confirmed`).

The change is an application guard over the authenticated journal.
The observation is local, and it is not signed component evidence.
After this change a fenced generation 1 can name a generation that never ran.
This amendment adds and removes no boundary.
The next part lets a room turn defer, so that the unbooted proof of section 4 applies and the turn starts no guest.
It does not cover a room turn that fails before its answer.

Amendment, 2026-11-14 (part 2): the host can run a room turn with no computer.
A room's computer is text-only, so the host builds its table: the catalog bridge only (`room_tool_catalog`), and the host adds the room's own tools as before.
A room turn reads none of the member's saved context (`_saved_context`), with a computer or without one.
Before, a room turn read the member's saved `skills_list`, although it did not show it to the model.
With no computer, a room turn is preloaded as with its fresh computer, so it gets no round that reads only the notes.
A room turn freezes no company plugin, because a text-only computer loads none.
These are application guards in the host model broker.
This part changes no room turn's boot: the host still refuses to defer a room turn until the next part.

Amendment, 2026-11-14 (part 3): a room turn starts no computer.
The host defers a room turn as it defers any other turn, when the agent's turns defer (section 9).
The fresh workspace was fenced unstarted at its first use (part 1), so the turn claims generation 3, and the unbooted proof of section 4 reads the fenced generation 1.
When an unbooted room turn ends, the host deletes the stopped workspace with no stop, as it deletes a released one.
A room turn binds no browser service.
This replaces the last sentence of the amendment of 2026-11-06: the design that it asked for is parts 1 to 3.
A room turn that starts no computer has no operating-system separation in play.
ADR 0133's rule that the owner's files never become inputs to a room answer then rests on application guards in the host model broker (part 2).
The broker refusal of an operation outside the room profile stays a broker boundary.
A tool that needs a computer and a company plugin can still start the text-only computer; neither is offered to a room turn.
`--no-defer-default` is the switch back for every turn, rooms included.

Amendment, 2026-11-06: the owner told this work to proceed.
Slice 11 runs in three stages.
The first stage removes the first list and the launch option, so every turn asks for the host loop.
A computer on an image with no runner stays on the old path until the second stage.
The second stage removes the old branch of the channel and the broker, so a turn with no runner fails closed.
The third stage removes the guest bridge on a new image, because the tool runner imports from `bridge.py`.
The second list stays, as section 9 says.

Amendment, 2026-11-06 (stage 3): the guest worker now serves only a turn that names the host loop, and it refuses any other turn.
This stage removes the Hermes loop from `guest/hermes/worker.py`, `bootstrap.py` and `bridge.py`.
It also removes `guest/hermes/openai_server.py`, the loopback model listener and the guest copy of delegation.
The tool runner keeps `bridge.py` for the turn's channel, the host calls of a tool, the copy tools and the tool table checks.
The qualification probes now drive the runner's frames, so they test the runner and not the removed loop.
The source change has no effect on a computer until an image holds it.
The pinned image keeps the old code until the next image.
A derived image holds the changed files and also keeps the unused `openai_server.py`, and a full build drops that file.

Amendment, 2026-11-06: the host side of the old path is removed.
The `delegation` turn field, the `host_driven` context field and the two delegation image labels no longer select anything.
The two delegation labels stay in the pinned image revision, and no check reads them.
A computer with no runner now fails when the broker builds the turn, with the same message.
The host loop keeps the host's round ledger, its replay and its follow-through corrections, because each host round uses them.
The broker no longer calls the observation `round_complete` check, because a host-loop turn never called it.

## Required behavioral tests

- A real guest turn on Claude Haiku 5.5 with a guest tool, a host tool and an in-round host result completes through the host loop, with the same transcript records as the old path.
- A turn that calls no guest tool on a stopped computer completes, and no computer starts.
- The first guest tool of a turn on a stopped computer starts the computer, and the turn completes.
- A closed stream during a `tool.run` fails the turn, and the tool call is not sent again.
- A `tool.cancel` stops a running `terminal` call and a running `execute_code` cell.
- At `turn.close` no process of the turn stays, except one that the call asked to persist.
- A guest result for a host tool is refused.
- After the import, a note written with `memory` is visible at the start of the next turn, with the computer off.
- A process on the computer cannot change a note.
- Deleting a workspace removes its notes.

## Note — 2026-11-12

The content service keeps the value that a prompt reads here; see the note of 2026-11-12 in ADR 0260 (not in this repository).

## Note — 2026-11-14

The dispatch tick does not wait for startup capacity for a turn that starts with no computer.
When the early capacity check refuses, the host asks the same deferral rule that dispatch uses.
If that rule defers the turn, the turn dispatches, and the attach boot waits for capacity in its own bounded wait.
This is an application guard. It is not a security boundary.
If the computer state changes between the tick and the dispatch, the dispatch can still prepare an ordinary boot, and that boot uses the same bounded wait.
