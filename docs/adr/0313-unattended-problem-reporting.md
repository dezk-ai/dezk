# ADR 0313: Structured Problem Reporting for Unattended Routine Runs

- Status: Proposed
- Date: 2026-12-09
- Decision owners: Product owner, model and agent lane, control plane lane

## Scope

This record adds a narrow host tool, `routine.report_problem`, for unattended scheduled turns.
An agent woken by a schedule can record a structured diagnostic when it meets a broken credential, a missing input, a failing tool, an environment issue, or an ambiguous task.
This record also records operational guidance on keeping semantic review checks scoped to high-stakes action classes rather than general read or shell rounds on frontier models.

This record does not add a database table, a new operator web page, or an automatic retry loop.
It does not offer `routine.report_problem` on interactive member turns or to delegated subagents.

## Context

Scheduled routines run without a member watching the conversation.
When a routine hits a missing file, a refused or expired credential, a silent tool failure, or an ambiguous prompt, the agent only mentions the failure in prose inside its final reply.
Members can miss those details in long routine replies, and operators have no closed, content-free signal of recurring harness or tool failures across unattended runs.

Separately, industry harness evaluations show that running an LLM reviewer on every intermediate tool call adds high token cost (~89% in published benchmarks) with no accuracy gain on frontier models.

## Decision

### 1. Closed host tool on scheduled turns only

The worker registers `routine.report_problem` (`workspaces/routine_problem_tools.py`) whenever `host_schedule_tools` is enabled on model protocol version 2.
`BotEffectsService.round_fields` includes `scheduled_turn: true` in the trusted host turn context only when the turn's recorded origin is `schedule`.
`ModelBroker._turn_host_tools` strips `routine.report_problem` from the turn's host tool table whenever `scheduled_turn` is absent.
`CHILD_BLOCKED_HOST_TOOLS` (`guest/hermes/protocol.py`) blocks `routine.report_problem` for delegated children.

### 2. Closed wire shape and bounds

The tool accepts one JSON object with no additional properties:

- `category` (required): one of `missing_input`, `credential_or_permission`, `tool_failure`, `environment`, `ambiguous_task`.
- `tool` (optional): ASCII tool identifier (`[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}`).
- `summary` (required): plain text, 1 to 512 UTF-8 bytes, with no NUL or control characters.

Malformed arguments return a structured refusal (`{"reported":false,"reason":"invalid-arguments",...}`) so the routine can correct its call or finish its answer.

### 3. Host enforcement, cap, and content-free operator logging

`BotEffectsService` handles the `routine.problem` content effect using only the admitted run's `grant` (`owner`, `conversation`, `message`, `run`), never model-supplied identity.
It verifies from the conversation store that the turn's origin is `schedule`, refusing any other turn fail-closed (`{"reported":false,"reason":"not-scheduled"}`).
It caps reports at 5 per turn (`MAX_REPORTS_PER_TURN`) by recording each accepted report atomically in the turn's `tenant_activity` rows (`operation='routine.problem'`, keyed by `call_id` for idempotent replay), returning `{"reported":false,"reason":"limit-reached"}` after the fifth call.
Each newly recorded call logs one closed, content-free line to operator stderr (`routine-problem: category=<category> count=<n>`), carrying no tenant summary text, no model-supplied tool identifier, and no secrets.
The structured tool call (including any optional `tool` name and `summary`) and result stay inside the turn's encrypted conversation transcript for the routine owner.

### 4. Reviewer scope guidance for frontier models

`ModelEndpoint.check_ending` remains off by default and is intended only for models that empirically stop early between steps.
Administrators configuring required `ActionReviewer` checks should target high-stakes effect classes (`connector`, `automation`, `computer-use`) rather than general `shell` or read-only tool loops on frontier models.

### 5. A run can end with nothing to report (amendment of 2026-12-17)

A routine that finds nothing new wrote a message at each run, such as "No new mail".
The host now tells each scheduled turn that it can answer with exactly `[SILENT]` when there is genuinely nothing new to report.
This is the rule and the marker of pinned Hermes (`cron/scheduler_prompt.py`, `gateway/response_filters.py`).
The instruction is in the wake message, so the cached system text of the conversation does not change.
It applies to each routine, with no setting.
A routine whose task asks for a message at each run still gets one, because the instruction says so.

`silent_run` (`workspaces/connector_completion.py`) reads the marker.
The marker alone, on its own first or last line, or before a note counts.
Without its brackets, only the capital word `SILENT` or `NO_REPLY` as the whole answer counts, because "No reply." can be a result.
The other text can have at most 200 characters.
A longer answer is a report, and the host delivers it as written; pinned Hermes drops it.
The marker in the middle of a sentence is content.
The host reads it only for a completed turn whose origin is `schedule`.
In any other turn the text shows as the agent wrote it.

For such a run:

- The room post of the routine is not made.
- The chat shows "Nothing to report." in place of the answer, with the steps of the run.
- The Routines list says that the last run completed with nothing to report.
- The finish of the turn records one content-free activity row (`operation='routine.quiet'`), because the list has no conversation key.
- No alert is sent. A completed run sent none before, and an alert that the agent asks for with its alert tool is still sent.

An empty answer stays a failure (`model-answer-empty`).
Proposed amendment of 2026-12-28: the agent is first asked once more for its answer (ADR 0289), and a second empty answer fails.

A run with a failed step does not end silently.
The `silent_after_failure` row of the completion policy applies when the run called `routine.report_problem`, or when the latest result of one of its tools failed.
The agent is asked once for its report.
When it is silent again, or no round or correction remains, the turn fails and the member sees the failure.

A later success of the same call, with the same arguments, settles a failure.
A later success of the same tool with other arguments can be a corrected retry or unrelated work, and the host cannot tell them apart.
The `silent_after_retry` row then asks the agent once whether the later work did what the failed step was for.
The agent confirms the silence or writes its report.
A second silent answer settles the failures before the question, and no later one.
When no round or correction remains to ask the agent, the turn fails and the member sees the failure.

The host knows a failed result by its shape: an error field, an exit code that is not zero, a closed connector outcome, or an MCP error.
It does not see a failure that a tool describes only in free text.

A skill cannot do this, because a skill cannot stop the delivery of an answer.

## Control classification

- The marker, its reading, and the `silent_after_failure` and `silent_after_retry` rows are application guards. They do not prove that the run checked what its task asked, and the second row relies on the answer of the model.

- Gating `routine.report_problem` by `scheduled_turn`, verifying `origin == 'schedule'` in `BotEffectsService`, and capping reports per turn are application guards.
- Running `routine.report_problem` inside the host model broker and content service under the turn's admitted grant is a broker boundary.
- The per-user microVM remains the operating-system boundary.

## Consequences

- Unattended routine runs have an explicit, structured way to flag environment, credential, and task failures.
- Operators observe closed category and count fields without seeing tenant prose, tool names, or secrets.
- Interactive turns and delegated children see no extra tool in their declarations.

## Rejected defaults

- Offering `routine.report_problem` on interactive turns: adds an unnecessary tool declaration to every member chat turn where the member is already present.
- Logging `summary` to operator stderr: violates tenant content isolation and risks leaking sensitive workspace text into operator logs.
- Auto-creating a new database table before measuring usage: unnecessary schema growth while the encrypted turn transcript and closed operator telemetry cover the first slice.

## Open implementation decisions

- Surfacing `routine.report_problem` summaries as a badge on the Routines page can follow once routine runs emit real reports.

## Required behavioral tests

- `routine.report_problem` is absent from declared host tools on a non-scheduled turn and present on a turn with `scheduled_turn: true`.
- A direct `routine.problem` content effect on a non-scheduled turn returns `not-scheduled` fail-closed.
- Invalid categories, control characters, oversized summaries, or foreign fields return `invalid-arguments` without recording a report.
- Calls past `MAX_REPORTS_PER_TURN` (5) return `limit-reached`, including after clearing transient service state, while replaying an existing `call_id` with the same category returns its original count idempotently.
- Operator stderr logs record only closed `category` and `count` fields and never include `summary` or model-supplied `tool` text.
- Delegated children never receive `routine.report_problem`.
- A completed scheduled run that answers with the marker posts nothing to its room, and the chat and the routine list say that it had nothing to report.
- A silent answer after a failed step is corrected once, and a second one fails the turn.
- A silent answer after a failed step and other successful work of the same tool is questioned once, and a second one stands; without a round for the question, or after a later failure of this kind, the turn fails.
- The marker in a member's turn, or in the middle of a sentence, shows as text.
