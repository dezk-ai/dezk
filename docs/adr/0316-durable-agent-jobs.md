# ADR 0316: Durable Agent Jobs for Crash Recovery, Background Work and Event Triggers

- Status: Accepted on 2026-12-19 by the product owner; phase 1 amended on 2026-12-19 and phase 2 amended on 2026-12-20 and 2026-12-22 and phase 4 amended on 2026-12-23 by the product owner
- Date: 2026-12-19
- Decision owners: Product owner, model and agent lane, host and lifecycle lane, control plane lane
- Issue: An internal issue
- Builds on: [ADR 0042](0042-scheduled-turns.md), [ADR 0243](0243-agentic-loop-on-the-host.md), [ADR 0262](0262-async-turn-workers.md), [ADR 0313](0313-unattended-problem-reporting.md)

## Scope

This record adds one durable unit of agent work: the job.
A turn becomes one attempt of a job.
The record covers these items:

- the state of a job, and how a worker resumes it after a crash;
- background jobs with their own model, time limit, spend limit, status and stop;
- how a finished job reports to the conversation that started it;
- external event triggers with deduplication;
- how quick member messages join into one turn;
- how a member message goes before background work;
- how a goal becomes one type of job.

This record does not cover these items:

- two turns in one conversation at the same time;
- a separate computer for each job;
- the async worker pools of ADR 0262, which stay as that record says;
- the source adapter of each event source: each connector has its own record;
- exactly-once delivery to an external system;
- agent memory and compaction;
- a completion check by a second model for goals.

This record does not start the work.
The phases at the end give the order.

## Context

### Current state

1. **Crash.**
   `WorkspaceBotDispatch.reconcile` in `workspaces/bot_dispatch.py` retires a turn whose dispatch began, and the member is told why.
   It puts back in the queue only a turn whose dispatch never began.
   A retired turn is never replayed.
   The model ledger keeps each round, keyed by the owner's subject, the message and the round number (`reserve_round` in `workspaces/model_ledger.py`).
   When a round with that key exists, the ledger returns its recorded status and makes no new model call.
   The recorded round must match the new request exactly, with its binding and its audit event.
   Nothing resumes a retired turn from these rounds.
2. **Subagents.**
   A `delegate_task` child runs inside its parent's turn (`run_task` and `run_delegation` in `workspaces/bot_turn_loop.py`, and `workspaces/model_delegation.py`).
   It uses the parent's round sequence, round limit, run deadline, model, profile and key.
   The run deadline is 300 seconds by default and 900 seconds at most (`DEFAULT_RUN_SECONDS` and `MAX_RUN_SECONDS` in `workspaces/model_protocol.py`).
   The parent waits for each child.
   The member cannot see or stop one child.
3. **Triggers.**
   A member message, a routine (ADR 0042), an agent message or a room starts a turn.
   The queue marks a routine or an agent message turn as `background` (`QUEUED_FLAG_SETS` and `enqueue` in `workspaces/dispatch_queue.py`).
   An interactive turn goes before a queued background turn, but it does not interrupt a running one.
   A member message to a conversation with a running turn can steer that turn (`steer` in `workspaces/chat_service.py`).
   No external event, such as a chat platform event, an email or a webhook, starts a turn.
4. **Goals.**
   The `goal` platform skill keeps an objective in the agent's Goals folder.
   It chains its runs as one-time routines with `cronjob_manage`.
   The host adds no continuation of its own.

### How pinned Hermes does it (0.21.5)

The design follows Hermes where Hermes has the same need.

- `tools/async_delegation.py`: `delegate_task(background=true)` returns a handle at once.
  The child runs on a daemon executor.
  On completion, an event goes to `process_registry.completion_queue`.
  The gateway reads that queue while the session is idle, so the result starts a new turn and never arrives in the middle of a turn.
- `tools/async_delegation_recovery_hints.py`: when the owner process stops before a child records its result, a recovery event carries the last lines of the child's transcript.
  The parent then decides to continue or to start the child again.
- `tools/delegate_tool_config.py`: the `delegation.*` settings give a child its own provider and model.
  A child has no wall-clock limit by default; a heartbeat check finds a child that does not move.
  At most 10 children run at the same time, and at most 3 background children (`_DEFAULT_MAX_ASYNC_CHILDREN`).
- `gateway/session_lifecycle.py`, `recover_interrupted_turns`: after a crash, an active-turn marker that is less than one hour old becomes `resume_pending` with the reason `restart_interrupted`.
- `gateway/delivery_ledger.py`: a reply has the states pending, attempting, delivered and failed.
  After a crash, a reply that was maybe sent is sent again with a visible recovered marker.
  The ledger never sends an unclear reply again without that marker.
- `gateway/platforms/webhook.py` and `webhook_coalesce.py`: a webhook route drops a repeated delivery identifier.
  It can also join quick events about one item: it sends only the latest event after a quiet window of 30 seconds, and at most 300 seconds after the first event.
- `gateway/run_inbound.py`: `busy_input_mode` sets what a new message does while the agent runs: `interrupt` (the default), `queue` or `steer`.
- `tools/process_registry_notifications.py`: completions that wait together become one batch and one reply.

Dezk differs from Hermes in three ways.
The host runs the model loop (ADR 0243), so the host, not the guest, owns the job.
Each attempt needs a new grant from a trusted adapter, because a job identifier is not authorization.
Each effect keeps its exact audit outcome, so a resumed attempt never runs a tool call again when its outcome is unknown.

## Decision

### 1. A job is the durable unit, and a turn is one attempt

The host keeps one record for each agent job in the controller's PostgreSQL records, beside the dispatch queue.
The record has these fields: job identifier, owner, agent, origin conversation, kind, state, attempt count, limits, trigger key, times and outcome.
The kinds are `turn`, `background`, `event` and `goal`.
The states are `queued`, `running`, `resume_pending`, `finished`, `failed`, `stopped` and `expired`.
This is a closed set.

Each member turn is a job of kind `turn`, so crash recovery applies to each turn.
Each attempt is one turn with its own run identifier and its own grant.
A trusted adapter issues the grant and checks the owner, the agent and the membership again at each attempt.
The owner of the job is the explicit run owner of each attempt.
The job record holds no conversation text, no tool result and no model output.
Content stays in the content service, and rounds stay in the model ledger.
So the control plane stays out of the data path of a run.

### 2. Resume after a worker crash

`reconcile` no longer retires a turn that began, when all of these conditions are true:

- the job is less than one hour old, as in Hermes;
- the job has had fewer than three attempts;
- the generation of the workspace is not fenced for a reason that ends its turns, such as a member's removal.

Instead it sets the job to `resume_pending` with a closed reason: `worker-exit`, `host-restart` or `generation-retired`.
The next attempt uses the same conversation and the same message key.
The ledger then returns each recorded round without a new model call and without new spend.
A tool call with a recorded result gets that result again, and the tool does not run again.
A tool call that started and has no recorded result has an unknown outcome.
The host does not run that call again.
The model gets a closed host note for it: the call, the text "outcome unknown after a restart", and a request to check the effect before it continues.
A brokered effect keeps its own audit outcome `unknown`, as it does now.
Each new effect of the attempt reserves audit capacity before it starts, as each effect does now.
The chat shows "Resumed after a restart" on a resumed turn.
A job that is too old, or has no attempt left, fails, and the member is told, as now.
These are application guards in the host.

Two ledger rules make this harder than a plain replay, and phase 1 decides them:

- A recorded round must match its binding and its audit event exactly, and a new attempt has a new grant.
  The attempt must carry the turn's binding from the job, or the ledger must accept a new attempt binding for the same turn and record both.
- The round that was in flight at the crash blocks the next round ("Model round already active").
  It settles as unknown and keeps its reservation, as the ledger does now for an unknown attempt.

A replayed round must build the same request.
This is already a rule of the broker, and phase 1 adds a test that proves it for a resumed attempt.

#### Amendment of 2026-12-19: continue, not replay

The product owner amended phase 1 on 2026-12-19, in two decisions.
This amendment replaces the replay of section 2 for phase 1.

Reason.
A recorded round binds its run, its run deadline and its own audit event.
A new attempt has a new run, a new deadline and new audit events, so it cannot build the same request.
A result of a guest tool becomes durable only when the next round records it.

Decision 1: the next attempt continues from the recorded rounds.
It does not send a recorded round again.
The ledger operation `resume_turn` moves the ledger turn to the new attempt.
It may change only the `run`, `generation`, `session_epoch`, `run_deadline` and `consumers` fields of the binding.
It requires the same `owner`, `conversation`, `message`, `bot_version`, `statement_version`, `session_digest` and `permission_revision`.
Missing, invalid or changed identity fails closed.
The turn keeps the bindings of its earlier attempts in `previous_bindings`.
Each recorded round keeps the binding under which it ran.
Provenance and model input evidence accept the binding of the current attempt and of each earlier attempt of the same turn.
`resume_turn` settles the round that was in flight as `unknown`.
That round keeps its reservation, and the turn expects the next round.
This is a separate operation; `finish_round` with `unknown` still ends a turn.
The broker then gives the host loop a plan: the next round number, the corrections and final continuations that the earlier rounds took, and the call identifiers that the turn has seen.
Each call of the last recorded round that has no recorded result gets the closed note "Outcome unknown after a restart".
The broker accepts that note for a host tool only from that attempt, for that round and call.

Decision 2: each attempt has its own run identifier.
The first attempt runs under the turn identifier, which is the member's message.
Attempt n, for n from 2 to 3, runs under `uuid5(RESUME_RUN_NAMESPACE, "<message>/attempt-<n>")`.
`RESUME_RUN_NAMESPACE` is a fixed UUID in `workspaces/dispatch_queue.py`.
The reason is that node dispatch keeps a retired run identifier for about one hour, and the dispatch policies of a run are used once.
Node dispatch, the dispatch policies and the request cache label do not change.
The turn row keeps the message as its identifier.
Each channel row stores the turn beside its slot, and each queue path that used the slot as the turn reads the stored turn.
The database check that lets an unbooted turn return its workspace row to the host generation also reads the stored turn (controller migration 0018).
The host keeps its running turns by turn identifier, and it finds the slot of a later attempt through that attempt's turn.
Thus the host does not reconcile the slot of an attempt that runs, and it does not count the attempt as a second turn.
The model ledger namespace of a later attempt is the namespace of its turn (`ledger_run` in `workspaces/model_ledger_launch.py`).
The attempts of a turn thus share one allocation, one budget and one record history, and the next attempt reads the rounds of the earlier attempts.
The sweep closes a namespace only after the last attempt of its turn can end: `2 * MAX_RUN_SECONDS + RESUME_SECONDS` and one hour.
The queue checks the resume window when it resumes a turn, and the attempt can then wait in the queue.
Thus the launcher starts a later attempt only when the turn's namespace exists and the attempt can end before the sweep may close it.
Otherwise the turn ends as an interrupted turn, for example after a long outage.
The chat, Stop and Take control still name the turn.

The queue row holds the closed record `resume: {attempt, reason, since}`.
The record of a job's turn adds `crashes`, its count of crash resumes (section 3, choices of slice 2b).
`since` is the time of the first interruption; the queue holds no start time of a turn, and a run is at most 15 minutes long.
Phase 1 uses one reason: `host-restart`.
The host gives it only for a held slot that an earlier process dispatched.
A turn with a stored end is not resumed.
These are application guards in the host and the ledger, not a security boundary.

Phase 1 does not cover these cases; such a turn ends as an interrupted turn, as before:

- a turn that called `delegate_task`;
- a turn on the guest loop (the host loop is now the only turn path);
- a turn that ran beside a desktop;
- a crash while a round sends its output, so that the round recorded output after its request;
- a crash after the next round recorded input other than the results of all the calls of the round before (slice 2b covers those results, see section 3).

A Stop from Activity that names the run of an attempt that already ended is not found, where a first attempt reports that the run finished.

### 3. Background jobs

`delegate_task` accepts `background: true`, as in Hermes, so a Hermes skill that uses it works without a change.
The host then makes a job of kind `background` and returns a handle at once: the job identifier and the state `queued`.
The parent turn continues.

A background job runs as its own turn in its own slot, keyed by workspace, agent and job.
Its slot counts toward the limit on agent turns that run at the same time in one workspace.
Its transcript stays under a child message key, as a child transcript does now.
It never enters the conversation transcript or the member's answer.

A background job has its own limits:

- **Model.** The agent's settings name a model for background work. When they name none, the job uses the agent's model. A call cannot name a model that the agent's settings do not permit.
- **Run time.** A new bound for background jobs: 30 minutes by default, 4 hours at most. The turn bound of `MAX_RUN_SECONDS` does not change.
- **Rounds.** Each attempt has the round limit of a turn.
- **Spend limit.** Each job has a spend limit, and it is required. The member's and the company's own spend limits stay where they are, and they also apply.
- **Count.** At most 3 background jobs of one agent run at the same time, as in Hermes. More jobs wait in the queue.
- **Heartbeat.** A job whose last round ended more than 10 minutes ago, and which does not wait for a model or a tool, is stopped as stalled.

The member sees each job in the agent panel: its state, model, run time, spend and last step.
The member can stop a job there, through a trusted adapter, and the stop is audited.
The agent gets one host tool, `jobs`, to list, read and stop only the jobs that it started.

#### Amendment of 2026-12-20: phase 2

The product owner amended phase 2 on 2026-12-20, in two decisions.
This amendment replaces the parts of section 3 that it names.

Reason.
Each turn grant has a run deadline of at most `MAX_RUN_SECONDS` (900 seconds).
Node dispatch, run retention and the namespace sweep also use that bound.
Thus one attempt cannot run for 30 minutes or 4 hours.
Hermes 0.21.6 also changed `delegate_task`: each top-level delegation runs in the background, the `background` argument is ignored, and the argument `action` (`list`, `steer` or `stop`) controls the running children.

Decision 1: a background job runs as a chain of attempts.
Each attempt is one turn with the usual run deadline of at most 900 seconds.
When an attempt reaches its run deadline before the job ends, the host queues the next attempt.
The next attempt continues from the recorded rounds, as the amendment of section 2 says.
Its resume reason is `run-deadline`.
A job attempt that a crash stops uses the reasons of section 2.
The job's run time limit bounds the sum of its attempts, not one attempt.
The default limit is 30 minutes.
Until the namespace sweep reads the job records, the limit is at most 2 hours, because the attempts of a turn share one ledger namespace (section 2).
The limit of 4 hours applies after that change.
The resume limit of 3 attempts applies only to the crash reasons of section 2.

Decision 2: the tool follows Hermes 0.21.6.
`delegate_task` accepts `background: true`, and a call without it runs in the turn, as now.
The amendment of 2026-12-22 below changes the call without it on a member's own turn.
`delegate_task` also accepts `action` with the values `spawn` (the default), `list`, `steer` and `stop`.
`list`, `steer` and `stop` act only on the jobs that this agent started for this owner.
`steer` gives a running job a note for its next round, as a member's steering note does.
There is no separate `jobs` host tool.
The member still sees and stops each job in the agent panel (section 3).

Other choices of phase 2:

- A child transcript is in the memory of the worker now.
  A background job therefore keeps its task and its transcript in its own hidden conversation in the content service.
  The job record keeps only the identifier of that conversation.
- A worker reaches only the content service, not the controller records.
  The host therefore copies the state of each job to the content service at each change, so that `action: list` can read it.
  The controller record stays the source of the state.
- A background job runs in a parallel slot of its agent.
  Where the workspace cannot admit a parallel turn, `background: true` is refused with a clear tool result, until phase 3.
- A job ends when the member's sign-in authority ends, as a routine does.

#### Implementation choices of 2026-12-21: phase 2, slice 2

Slice 2 has two parts.
Slice 2a makes background `delegate_task` work from the call to the end of one attempt.
In slice 2a, a job has one attempt.
An attempt that reaches its run deadline ends the job as `failed`, with the code of its turn.
Slice 2b adds the chain of attempts of decision 1 and the retention of 7 days.
Background jobs were off until the member could stop a job in the agent panel (slice 4).
They are now on by default, as the choices of slice 4b say.

These choices apply:

- Each task of a call is one job.
  The job identifier comes from the message, the call and the task index, so a repeated call makes no new job.
- The task is stored encrypted under the key of the conversation that started the job, as an agent message is (ADR 0260).
  The wake writes the task as the first turn of the hidden conversation, under the job's own bound authority.
- A job takes its own standing authority, as a routine and an agent message do.
  That authority stands until the job's run time limit plus 1 hour.
- An agent has at most 9 jobs that have not ended, and a call for more jobs gets the result `busy`.
  At most 3 jobs of one agent run at the same time; the admission keeps more in the queue.
  These are application guards.
- The round limit of a job applies to all its attempts together, because the attempts share one ledger turn.
  This replaces "Each attempt has the round limit of a turn".
- A job's turn is a background turn with the guidance for a background task.
  It delegates nothing and starts no job, as a Hermes child does not.
- A room turn, a read-only turn and an assistant turn start no job.
- The host copies the state of a job to the content service when it queues the job and when it settles the jobs of its owner.
  The controller record stays the source of the state.
- The end of the job's turn sets the job's state.
  A turn that ends with no diagnostic gives `finished`.
  A stop by the member or by an administrator gives `stopped`.
  Another diagnostic gives `failed`, with that code.
- A job that waits longer than its run time limit before it starts expires with the code `job-time-limit`.
- A job that the host does not settle before its authority ends fails with `job-time-limit`, so that no job wakes its owner's host without end.
- When an agent is suspended or deleted, each of its jobs that has not ended gets a stop request.
  The owner's host cancels the job's queued or running turn and ends the job as `stopped`, with the code `agent-unavailable`, in one transaction.
  The host then copies that end to the content service.
  A job that ended before the stop keeps its own end.
  A job whose agent is not available when the host wakes it fails with the code `agent-unavailable`.
- A job's run time counts from the time that the content service records the job, by the clock.
  The host stores the same time on the controller job, so the content service, the queue and the model count to one end.
  The run time thus includes the wait in the queue and the waits between attempts, so it is stricter than the sum of attempts in decision 1.
  This replaces the earlier choice to count from the first start: the queue already expires a job that waits past its run time, and the worker can read only what the content service gives it.

Choices of slice 2b, the chain of attempts:

- An attempt of a job runs up to `MAX_RUN_SECONDS`, and not past the end of the job's run time.
  An attempt of at least 60 seconds starts also near that end.
- The content service gives the job's turn the end of the job's run time (`job_deadline`).
  An attempt that ends more than 60 seconds before the job ends pauses, and a later attempt continues the turn.
  The last attempt paces its rounds and gives a final answer, as a turn does.
- A paused attempt binds no time pacing in the ledger.
  It pauses before a round, where the turn would otherwise get its wrap-up notice.
  Its round timings are those of its own grant, so an attempt never pauses before a round of its own.
  The model sees the time that is left for the job, not for the attempt.
- The attempt pauses after the guest results of the next round are recorded and before that round is reserved.
  The next attempt sends those recorded results again, and no tool runs again.
  An attempt whose run deadline passed before its next round, for example during a long tool, pauses with nothing recorded.
  The calls of the last round then get the note of section 2.
- The worker reports the closed code `run-deadline`.
  The host stores no end for it and puts the turn back in the queue with the resume reason `run-deadline`.
- The queue resumes a job's turn until 60 seconds before the job's run time ends, and for at most 32 attempts (`JOB_ATTEMPTS`).
  The resume record of a job's turn counts its crash resumes, and at most 2 crash resumes stay allowed, so that the limit of 3 attempts holds for crashes.
  The 1-hour window of section 2 does not apply to a job's turn; the job's run time bounds it.
- When the queue cannot resume a paused attempt, the turn ends with `job-time-limit` at the end of the job's run time, and with `turn-interrupted` when no attempt is left.
  The job then fails with that code.
- A round that is still running at the run deadline fails as before, and the job fails with the turn's code.
  These are application guards in the host, the queue and the worker, not a security boundary.

Slice 2 does not include the report of a finished job (section 4, slice 3).
It does not include `action` with `list`, `steer` or `stop`, or the agent panel (slice 4).
It does not include the model for background work or the spend limit (slice 5).

#### Implementation choices of 2026-12-21: phase 2, slice 4

Slice 4 has two parts.
Slice 4a gives the agent `action` with `list`, `steer` and `stop`.
Slice 4b adds the jobs and their stop to the agent panel, and the help text for background work.
Background jobs stayed off until slice 4b was complete.

These choices apply to slice 4a:

- `delegate_task` uses the argument names of Hermes: `action`, `subagent_id` for the job identifier, and `message` for the note.
  A call without `action`, or with `spawn`, starts tasks as before.
- Only a turn that may start a job can control jobs.
  So a room turn, a read-only turn, an assistant turn and a job's own turn control none.
- The content service takes the owner and the agent from the turn's grant.
  A job of another owner or another agent appears not to exist.
- `list` gives at most 20 jobs: the jobs that have not ended first, then the newest.
  It gives each job's state, its age, its run time limit and its outcome code.
  It gives the first 200 characters of the task only in the conversation that started the job, so a list shows no text of another conversation.
- `steer` writes a note of at most 4 KiB to the job's own turn, with the store and the limit of a member's steering note (8 notes).
  The job reads it at its next round.
  The host tells the job that the note comes from the main agent, because it is not the member's word.
  A job that has no turn yet, that ended, or that writes its final answer refuses the note with a closed reason.
- `stop` records a stop request with the code `stopped-by-agent`, as the suspension of an agent does, and the owner's host ends the job.
  The first request keeps its code.
  The result says `stopping`, because the job ends after the call.
- Each note and each stop has a reservation in the turn's audit before the write.
- These are application guards in the model broker and the content service, not a security boundary.

These choices apply to slice 4b:

- The jobs of the agent are in the Routines tab of the agent panel, above the routines.
  The section shows only when the agent has jobs, so the panel has no new tab.
- The section shows at most 20 jobs: the jobs that have not ended first, then the newest.
  It shows each job's task, state, run time and run time limit, its models, its cost and, while it runs, its last tool call.
  A failed or expired job shows the text of its closed outcome code.
- The content service takes the owner from the login and the agent from the open conversation.
  A job of another owner or another agent appears not to exist.
- The chat edge adds the cost.
  The queue counts the attempts of a job, each attempt is a run, and the edge adds the usage of those runs.
  It uses the usage reader of the answers, so the cost is the estimate that the member sees under an answer.
  The panel says "cost not metered" for a model with no price.
  When the usage or a job's content cannot be read, the job still shows, and the member can still stop it.
- The member's stop is a request with the code `canceled-by-member`, and the owner's host ends the job, as for the agent's stop.
  The first request keeps its code.
  The chat edge reserves an audit record that names the job before the stop, as it does for the cancel of a routine.
- The page reads the jobs with the routines and when the section comes into view.
  While the section is visible, the page reads them every 5 seconds when a job has not ended, and every 15 seconds otherwise, because another conversation or a routine can start a job.
- These are application guards in the chat edge and the content service, not a security boundary.
- The first live run on 2026-12-21 found three defects, which are corrected.
  A task with no context was refused, because the model broker sent an empty context that the content service does not accept.
  The host asked for due work only while no turn ran, and a job is itself a turn, so a running job kept the state "queued" and no stop reached it.
  The host ended a stopped job in its queue and not the job's running turn.
  Now the host also asks for due work while turns run, and a stop ends the running turn as a member's cancel does.
  Routines and agent messages of other conversations also do not wait for the end of a running turn (ADR 0300).
- Slice 4b did not turn background jobs on, because the defects above were open.
- A second live run on 2026-12-21 showed a job, its panel entry, its stop and its report on a real install.
  The stop ended the job after 4 seconds, and its shell loop wrote nothing more.
  Background jobs are now on by default for a workspace image that runs parallel turns.
  The host reads the running image at each turn, because on another image the member's turns would wait for the job.
  The launcher setting `DEZK_BACKGROUND_JOBS=0` turns them off for a deployment.
- The report names the usual ends of a job in words, and another end by its closed code.

#### Implementation choices of 2026-12-21: phase 2, slice 5

Slice 5 has two parts: the spend limit, and the model for background work.
The amendment of 2026-12-22 adds the setting for another spend limit.

The spend limit:

- Each round of a job records its estimated cost with its timing on its ledger row, at the rates that the model has at that time and with the cache reads that the provider counted.
  A company's own rates apply where it set them.
- The rounds of a delegated child, a summary and an ending check are model calls of the job too.
  Their cost goes on the newest recorded round of the job, so a later attempt counts it.
- Before each round after the first, the host adds the cost of all attempts.
  When the limit has no room for one more usual round and then the answer, that round is the final round, as at the time limit.
  The ledger binds the limit that chose the final round, and the notice to the model names it, so the report says which limit the job reached.
  A usual round costs at most 1.5 times the most expensive of the last three rounds.
  A large round makes the estimate larger, so a job can stop well before its limit.
  The model answers with what it did and what remains, and the report carries that answer.
- A round with no recorded cost counts at its token count with no cache read, and a round with no token count counts its reservation.
  Costs that cannot be read count as a reached limit.
- The limit is an estimate and not an exact cap.
  A job can pass it by the cost of one long round, of the calls that run at the same time in delegated children, or of a call that failed with no token count.
- The checks of a tool call by another model are not part of the job's spend.

The spend limit setting (amendment of 2026-12-22):

- The owner of an agent sets the spend limit of each background job of that agent in Edit agent.
  The page offers 0.50, 1, 2, 5, 10 and 20 US dollars.
  The content service accepts each whole number of millionths of a US dollar up to 20 US dollars.
- An agent with no choice uses the default of 1 US dollar.
- A job keeps the limit that the agent had when the job was made.
  A later change applies to later jobs.
- A person who uses a shared agent gets the default for their own jobs.
  The choice of the agent's owner does not apply to that person, because the spend is that person's.
  That person cannot see or change the owner's choice.
- The setting is an application guard, not a security boundary.

The model for background work:

- Edit agent has a second model list, for the agent's background jobs.
  It offers the models that the member's groups allow, and its default is the agent's own model.
- The pick is a preference and never a grant, as the agent's own pick is.
  The control plane checks it when the member saves it and at each publication, and leaves out a model that is no longer allowed.
  The jobs then use the agent's own model, and Edit agent says so.
- The settings that the control plane publishes to the node have an optional entry `jobs` for each member, beside the entry `bots`.
  A release from before this change refuses a document with that entry, so a rollback needs a new publication.
- The host asks the content service whether the conversation of a run is a job's own, and then selects the model of the agent's jobs.
  Each attempt of a job selects it again, with the provider key and the limits of that model.
- The agent's own effort applies only to its own model.
  A job on another model uses the effort that the company set for that model.
- The ledger binds a turn to one model.
  A change of the model while a job runs thus ends that job at its next attempt, about 15 minutes after the last one started.
- The `delegate_task` call has no model argument, so the agent cannot select a model for a job.
- These are application guards in the worker, the host and the control plane, not a security boundary.

#### Amendment of 2026-12-22: background work is the default on a member's own turn

A model seldom started a background job when nothing but the `background` argument named it.

- On a turn that a member's own message started, a `delegate_task` call without `background` starts background jobs, as in Hermes 0.21.6.
  `background: false` runs the tasks in the turn, and the text of the tool permits it only for short work that the reply needs.
  Hermes ignores that argument; Dezk obeys it.
- The instructions of such a turn have a section about long work.
  It tells the model to decide first whether the request is long, and to give long work to `delegate_task` before any other tool call.
- A routine, a report of finished jobs and each other turn that no member's message started keep the earlier rule: a call without `background` runs in the turn, and the instructions have no such section.
  No member waits for these turns, and a report that started jobs by default could start the next one again and again.
- A turn that can start no job keeps its declaration without `background`.
- The content service names a member's turn in the turn context with `member_turn`, from the recorded origin of the turn.
  The model and the guest cannot set it.
- The measurement used 24 requests, simulated tool results and the first five rounds of each run.
  On GPT-6 Luna the earlier text started a job in 2 of 20 runs that needed one.
  The new text started one in 28 of 28 such runs, and in none of 20 runs that needed an answer in the turn.
  On a small local model the new text started one in 9 of 14 such runs, and in none of 10 other runs.
  The measurement does not show the quality of the finished work, or the choice of other models.
- The choice stays the model's.
  These texts are guidance and not a security boundary.

#### Proposed amendment of 2026-12-28: a job's write approval reaches its member

This amendment is Proposed.
The product owner has not accepted it.

A background job and a goal can call a Write tool of an MCP server, and the call waits 240 seconds for the member's approval.
Its card is in the job's hidden conversation, which no chat opens, so the member never saw it.

- A request that starts to wait raises the alert `write-approval`, for each turn: the member's own, a routine, a job or a goal.
  The alert ends when the member approves or denies the request, or when it expires.
- A request of an unattended turn that expires raises the alert `write-approval-expired` once.
  An unattended turn is one without `member_turn`.
- The worker passes that mark to the connector service from the trusted turn context, and the service stores it beside the proposal.
  The model and the guest cannot set it, and it authorizes nothing.
- When the turn, job or goal ends while its request waits, the worker withdraws the request, whatever ended the turn.
  The request becomes `refused`, so its card and its alert end at once, nobody can approve it, and no expiry alert follows.
  The worker can withdraw only the exact call of its own owner and run, and only while the call waits.
  An approval at the same moment has one winner, and a withdrawn call is never sent.
- A failed poll alone withdraws nothing, because the turn can ask again.
  A later attempt has its own run and repeats no call, so it needs no request of an earlier attempt.
- A worker that is killed withdraws nothing, and its request expires as before.
- An alert and its push name no connector, tool or argument.
  The push holds only the event and its kind.
- The push of an unattended turn goes at once.
  The push of the member's own turn goes after 15 seconds, and a decision before then cancels it.
  No service knows whether a member looks at the chat, so the decision is the signal.
- A push about a waiting request lives only for the time that the request has left.
- The open chat of the agent shows a waiting card of the agent's other conversations, with a line that says so.
  The alert of a hidden conversation already opens the current chat of its agent.
- The 240 seconds stay, because the guest waits at most 300 seconds.
  A later approval of an expired request is not part of this amendment.

### 4. A finished job reports to the conversation that started it

When a job finishes, fails or stops, the host puts one completion event in the queue of the origin conversation.
The event has a closed shape: job identifier, state, a summary of at most 4 KiB, and the paths of the files that the job wrote.
The event starts a new background turn of the agent in that conversation.
It never arrives in the middle of a turn.
When the agent is busy, the event waits in the queue.
Completions that wait together go into one turn, as in Hermes.
A completion turn can answer `[SILENT]` (ADR 0313) when the result needs nothing from the member.
A failed or stopped job always reports.

The event has the states pending and delivered.
After a crash, a pending event is delivered again with a visible recovered marker.
When the origin conversation was deleted or has expired, the event goes to no other conversation, and the job record says so.
The summary is model output, so each prompt treats it as untrusted data.

#### Implementation choices of 2026-12-21: phase 2, slice 3

- The content service makes a job's report pending in the same update that records the job's end.
  The job row holds the report's state (`pending`, `delivered` or `undeliverable`) and the turn that carries it.
- The owner's host asks for the waiting reports (`job.reports`) after it copies the job states, and the runtime wakes an owner whose report waits, as it does for a pending job.
  `job.report` writes the waiting reports of one origin conversation as one turn there, with the origin `job-report`, and the host queues that turn as background work.
  One turn carries at most 3 reports, because an agent runs at most 3 background jobs at the same time.
  The queue keeps the turn behind a running turn of the agent, so the report never arrives in the middle of a turn.
- The turn's text names each job, its state and its closed outcome code, its summary and the files that its write calls named.
  The summary is the job turn's answer, cut to 4 KiB.
  The file paths come from the job turn's work entry, at most 8 with a count of the others.
  The host writes the identifiers, the states and the codes; the summary and the paths are the job's own output, and the prompt frame says so.
- A report turn can end with `[SILENT]` only when each of its jobs finished.
  The page hides the answer of such a turn as it hides a quiet routine run.
  A report turn with a job that failed, stopped or expired stays visible, also when its answer is `[SILENT]`.
- A report is delivered when its turn ends, at the host's `schedule.continue`.
  A retry of `job.report` returns the turn that is written and has not ended, so the host queues one turn.
  Before it returns or delivers a turn, `job.report` links every report that the turn's own record carries, in one transaction.
  So a write or a link that stopped part way repeats no report in another turn.
  When the turn ended and its end was not recorded, the next `job.report` records its reports as delivered.
  A crash of the report turn uses the resume of section 2, with its resumed marker.
  A report turn that a crash stopped before the host queued it is queued on the next pass; the model has not seen it, so it gets no marker.
  This replaces the recovered marker of the event that this section names.
- A job keeps its bound authority while its report waits, within the job's standing time (its run time and 1 hour).
  A report that cannot go in that time ends as `undeliverable`.
  A report whose origin conversation was deleted or has expired also ends as `undeliverable`, and goes to no other conversation.
  A suspended agent takes no report turn; its reports wait.
- A report turn has the agent's full tools, as a routine turn has.
  It is not read-only: the job is the agent's own work, which the member asked for.

### 5. External event triggers

An event source is an adapter in trusted host code, for example a webhook endpoint, a mailbox check or a chat platform event.
The adapter authenticates the source with that source's own signature or token.
It maps the event to one owner and one agent only through a stored subscription.
The event payload never names a tenant, an owner or an agent.
A subscription with missing, invalid or conflicting identity refuses the event.

A member makes a subscription, or confirms one that the agent proposes.
A subscription names the source, a filter, the agent, the target conversation, the key for deduplication and a coalescing window.

The host keeps each delivery identifier of a subscription for 7 days and drops a repeat.
Quick events with the same coalescing key join: the host keeps only the latest event, after a quiet window of 30 seconds by default, and at most 300 seconds after the first event, as in Hermes.
An event makes a job of kind `event`, which runs as a background turn in the target conversation.
The event text is untrusted outside content, as a connector result is.
Each subscription has a rate limit, 60 jobs an hour by default, and the spend limits apply.
These are application guards.

This record defines only the job seam.
Each source adapter has its own record, its own credentials and its own egress rules.

#### Amendment of 2026-12-28 (Proposed): the signed webhook

Status of this amendment: Proposed. The product owner has not accepted it.
It builds the first slice of this section: one general source, a signed webhook, and the subscription. The page names a subscription an event trigger.
It has no adapter for a connector, a mailbox or a chat platform.

Decision 1: only the member makes a subscription, in the agent's Routines panel, through the chat edge with the member's session.
To make it is to approve its instruction, its event types and its limits. No model reaches these actions, so an agent cannot propose one yet.
The subscription gives the owner, the agent, the instruction and the authority. The event gives only its text.

- The approval stands for 30 days, as its standing authority (ADR 0053) does. Then the subscription pauses, and the member resumes it. A resume has a new authority.
- An agent has at most 8 subscriptions and a member at most 32. An assistant takes none.
- The target conversation is the agent's current conversation, as for an agent message. A new one is made when there is none.
- A pause and a deletion drop the event that waits and stop the runs that the subscription started.
- Each receipt and each start checks the subscription, the agent and the authority again.
  So a pause, a deletion and a suspended agent stop it at once, and the end of the membership stops it when its authority goes, which is the next publisher cycle.

Decision 2: the content service checks the signature, over the raw body, before anything reads the body.

- The form is that of Standard Webhooks: `webhook-id`, `webhook-timestamp` and `webhook-signature` with HMAC-SHA256. The time may differ from the host's by 300 seconds.
  GitHub signs no time, so its own form is not accepted.
- The host makes the secret and shows it once. It is kept with the instruction in the content service, encrypted under the member's conversation key.
  This is the proposal for the open decision on where a source keeps its secret. The control plane and the audit records never have it.
- An unknown, a paused and a badly signed subscription give the same 404 and the same text. Such a request leaves no row.
  The time of the answer can show that a subscription is active, because only then does the host open its secret. Its identifier is random (122 bits), so nobody can find one by trying.
- The route is `POST /chat/hooks/<id>` on the chat edge that exists. There is no new listener.
  It needs no sign-in: the signature is its only credential. The edge bounds the body (32 KiB), the time to read it, the rate of a client address and the requests at one time.

Decision 3: the bounds of this section, in the content database, so a restart changes none of them.

- A delivery identifier is kept for 7 days as a digest. A repeat gets the same 202 and starts nothing.
- All events of one subscription have one coalescing key. The quiet window is 30 seconds and the longest wait is 300 seconds; the member cannot change them.
- The member sets the runs in an hour, at most 60, and the spend of a run, at most the agent's own limit for a job. An event over the hour's limit is dropped, and the panel says so.
- One subscription takes at most 600 deliveries in an hour. More get 429.
- An event that could not start within one hour is dropped, and the panel says so.

Decision 4: the event text is data.

- The turn's text is the member's instruction. The event is a field of its own, cut at 16 KiB, and the model reads it in the untrusted-content frame of a connector result.
  The frame comes from the stored turn, so a replayed round builds the same request.
- The turn runs in the member's conversation with the job's time and spend limits. It makes no report, and it stays when the job record goes.
- The turn cannot start a background job, message an agent, propose or cancel a routine, set a goal, install a skill from a public hub, or change the saved notes.
  A later turn reads the notes, so a hostile event could otherwise act long after it.
- Every tool that asks the member still asks. An approval that the member gave earlier for an agent and a tool also applies in an event's turn, as it does in a routine's.

All of these are application guards in the edge and the content service, not a security boundary.

Open items of this amendment:

- Whether an event's turn must ask again where the member approved a tool before.
- Whether an agent may propose a subscription that the member confirms.
- Whether the webhook needs a record of its own, as this section says of each source adapter.
- Whether the member gets a sign that deliveries with a bad signature arrive. Now only the sender sees the 404.

### 6. Quick member messages join into one turn

When a turn of a conversation is admitted, the host takes each member message of that conversation that waits in the queue into the one turn, in order.
So messages that a member sends before the turn starts do not start one turn each.
While a turn of the conversation runs, a new member message steers that turn, as now.

### 7. A member message goes before background work

A member message to an agent goes before that agent's background work.
When the agent runs a background turn in the same slot, such as a routine, an event, a completion or a goal run, the host stops that turn at the next round boundary.
It does not stop a tool call in the middle.
The job goes back to `queued` with the reason `preempted`.
The member's turn then runs.
After it, the job resumes by replay, as section 2 says, so its completed rounds cost nothing again.
A job is preempted at most 3 times; after that it runs to its end before the next member turn of that agent.
A background job in its own slot (section 3) is not stopped: it runs beside the member's turn.
Background work never stops a member's turn.

### 8. A goal is one type of job

A goal becomes a job of kind `goal`.
The objective text stays in the agent's Goals folder, so the job record holds no content.
When a goal run ends and the goal is not done, blocked or at its limit, the host queues the next attempt after the goal's wait.
The skill then no longer schedules one-time routines for the chain.
The member pauses, resumes, edits or clears a goal in the agent panel, through a trusted adapter.
The job's spend limit is the goal's budget, and the attempt limit is the goal's run limit.
Until the host has goal jobs, the `goal` skill works as it does now.

#### Amendment of 2026-12-23: a goal is a chain of background jobs

The product owner accepted this amendment on 2026-12-23.
Slice 1 is built: the record, the chain, both limits, the end report, and the report and the cost of a run.
Slice 2 is built: the proposal, the card, Start, Resume and Clear, and the smaller skill (`goal` 2.0.0).
A live run on 2026-12-23 with a test agent and one model without a price did these steps: a proposal with no run before Start, three runs with a stop at the run limit and a resume, a complete goal, and a clear that stopped an active run in 6 seconds.
Each of the four decisions had a reserved and a succeeded audit record.
The run did not test the budget, because the model has no price.
In that run the agent chose the published old skill first; the new revision takes its place.
A second live run on 2026-12-23 used a model with a price and a budget of 1 US cent, in a new conversation that did not name a goal or a skill.
The host loaded the new skill, and the agent proposed the goal with one call.
Six runs reported progress, and then three short runs used the rest of the budget with no report, so the goal ended as `no-progress` and not as `budget`.
After the report, the agent went on with the work of the goal by itself, outside the budget.
The two rules below about the rest of the budget and about the report turn correct this.

This amendment replaces the parts of section 8 that it names.
It also removes the dependency of phase 4 on phase 3.

Reason.
Section 8 was written before background jobs existed.
It keeps the objective only in a file in the guest, so the host cannot build the prompt of a run, and the member cannot edit the goal in the panel.
The agent can also change that file.
A goal run in the origin conversation would hold the agent's slot, so it would need the preemption of section 7 first.

How Hermes does it (`hermes_cli/goals.py`, 0.21.1).
A goal has a turn budget (20 by default) and an optional contract: outcome, verification, constraints, boundaries and stop condition.
After each turn, an auxiliary model reads the last answer and returns done, blocked, continue or wait.
Blocked pauses the goal at once.
A failed judge call means continue, and the budget is the limit.
Hermes continues in the same session, because its host serves one person.

Decision 1: each run of a goal is one background job.
The run has its own hidden conversation, run time limit, attempts, crash resume, model choice, stop and retention, as section 3 says.
It runs beside the member's turns and does not stop them.
The controller job has the kind `goal`.
The next run starts only when the run before it ended, so a goal has at most one run at a time.
A run does not see the chat.
It gets the objective, the check, its run number, and the summary of the run before it (at most 4 KiB).
It reads the current state of the files itself.

Decision 2: the host keeps the goal.
The content service has one goal record: owner, workspace, agent, origin conversation, objective, check, limits, state, runs used, cost and times.
The objective (at most 4,000 characters) and the check (at most 1,000 characters) are encrypted under the key of the origin conversation, as a job's task is.
This replaces "The objective text stays in the agent's Goals folder".
The controller record still holds no content.
The states are `proposed`, `active`, `paused`, `blocked`, `limited`, `complete` and `cleared`.
This is a closed set.
An agent has at most one goal that has not ended for each owner.

Decision 3: only the member starts a goal.
On a turn that a member's own message started, the agent can propose a goal with one host tool, `goal`.
The proposal shows a short card with the objective, the check, the run limit and the budget.
Nothing runs until the member confirms the card through a trusted adapter.
A routine, a room turn, a report turn, a job and a goal run cannot propose a goal.
The model cannot confirm, resume or edit a goal, or raise a limit.

Decision 4: how a run ends.
A goal run has the `goal` tool with one action, `report`, and three results: `progress`, `complete` or `blocked`, with a text of at most 4 KiB.
The host takes the goal and the run from the grant of the turn, not from an argument.

| End of the run | What the host does |
| --- | --- |
| `progress` | Starts the next run after the goal's wait. |
| `complete` | Ends the goal as `complete`. |
| `blocked` | Sets the goal to `blocked` at once, as Hermes does. |
| No report, or the job failed or expired | Counts a run with no progress. The third in sequence sets the goal to `blocked`. |
| The member stopped the run | Sets the goal to `paused`. |

A goal that has no run or no budget left becomes `limited`.
When a run ends with no report and the rest of the budget is less than the cost of that run, the budget also counts as used.

Decision 5: both limits are required.

- The run limit is 10 by default and 100 at most.
- The budget is 5 US dollars by default and 50 US dollars at most.
- The wait between runs is 1 minute by default and 24 hours at most.
- The spend limit of a run is the smaller of the agent's job spend limit and the budget that is left.
- The budget is an estimate, as the job spend limit is, and it can pass by the same amounts.
- A model with no price has no cost to bound. The run limit and the run time bound such a goal, and the panel says that it is not metered.
  Before a start or a resume, the card and the panel say that the budget will not stop the goal, and after how many runs it stops (product owner, 2026-12-24).
- The member's and the company's own spend limits stay where they are, and they also apply.

Decision 6: the member controls the goal in the agent panel.
The goal is above the background jobs and shows only when the agent has one.
It shows the objective, the state, the runs used, the cost and the last result.
The actions are Pause, Resume, Edit and Clear, and each one is audited before it takes effect.

- Pause starts no new run. The run that is active continues, and the member can stop it in the list of jobs.
- Resume can raise the run limit and the budget.
- Edit applies to the next run.
- Clear ends the goal and stops its active run.

The product owner decided on 2026-12-23 to build Resume and Clear first.
Pause and Edit wait until a member needs them.
Until then, the member clears a goal and starts a new one in place of an edit.
A goal still becomes `paused` when the member stops its run or its agent is not available.

Decision 7: a goal reports only when it needs the member or ends.
A run that made progress sends no report to the chat.
The goal makes one report when it becomes `complete`, `blocked` or `limited`.
The report uses the report turn of section 4, and it is never `[SILENT]`.
The host tells the agent to do no more of the goal's work in that turn, because only the member can resume the goal.
This is an instruction to the model, not a control: the report turn keeps the full tools of the agent.

Decision 8: authority.
A goal that is `active` has its own standing authority, as a routine has (ADR 0053).
So a goal continues after the member signs out.
Each run is one job with its own bound authority, and the host checks the owner, the agent and the membership again at each run.
A goal that is not `active` has no standing authority, and a resume makes a new one.
A suspended agent's goal becomes `paused`.
The goal of a deleted agent or an erased member is removed.
A goal that ended is removed after 7 days, as a job is.

Decision 9: the skill gets smaller.
The `goal` skill tells the agent how to agree on an objective and a check with the member, and how to do the completion audit.
It no longer schedules routines, and `goal.py` is retired.
A chain that the old skill started continues on routines until it ends; nothing converts it.

Why this needs host code and not only a skill: the member's confirmation, the controls and the limits must not be in the guest, where the agent can change them.

Slices:

1. The goal record, its chain of runs, both limits and the end report. Off by default.
2. The confirmation card, the panel with its actions, and the smaller skill. Then a live run on a test agent, and goals are on by default.
3. A completion check by a second model, in its own amendment.

Until slice 3, the agent itself decides that the goal is complete.
The completion audit of the skill is guidance, and an agent can be wrong about it.
Slice 3 must decide which model checks, whose key pays, and what occurs when the check and the agent do not agree.

The objective, the check, the summaries and the reports are untrusted data in each prompt.
They give no permission and never name a tenant.
All checks here are application guards in trusted host code, not a security boundary.

Notes from slice 1:

- The report of a run is its result only. The answer of the run is its summary, cut to 4 KiB, so the model does not write the same text two times. This differs from decision 4, which gives the report a text.
- The model worker reads the cost of a run from the model ledger at the end of its turn, and gives it to the content service under the grant of the run. The per-turn usage record of the open edition is not used, because it is not in each edition and a failed write of it is ignored.
- A run with no recorded cost, for example after a crash or a stop, counts its whole spend limit.
- The last report of a run stands. A run that ended takes no report.
- An agent with a limited tool list also has the report on a goal's run, because the report gives no capability.
- The tool is there only where the host runs background jobs.

Notes from slice 2:

- The tool has one declaration for a member's own turn (`propose`) and one for a goal's run (`report`). Another turn and a delegated child do not have it. The content service checks the origin of the turn again.
- An agent with a limited tool list can propose a goal only when its list has the tool.
- The card is on the turn that proposed the goal, and the panel shows the same goal. Decline on the card clears a goal that has not started, and does nothing to a goal that has.
- The host never makes a standing authority stand again after it ended. So each resume names a new authority in the goal's record.
- Resume asks for new totals. When the run limit is used up, the page adds 10 runs. When the budget is used up, it adds the size of the current budget, and 5 US dollars at most, so that a small budget stays small (product owner, 2026-12-23). The highest limits still apply. The host refuses a total that is lower than before or that has no room for a run.
- Clear ends the goal and asks for the stop of its active run in one transaction.
- The panel shows the goal that has not ended, or else the newest goal when it is complete.
- Start, Decline, Resume and Clear are one member action, `goal_decide`. Its audit capacity is reserved before the action, and its outcome is recorded.
- A goal with runs and no recorded cost shows "cost not metered".

Open item of this amendment:

- Whether a run can start its own background jobs. This amendment says no, as for each job.

Behavioral tests:

- A proposed goal runs nothing before the member confirms it, and a turn that no member started cannot propose one.
- Another owner's or another agent's goal appears not to exist.
- `progress` starts exactly one next run, also when the host stops between the end of a run and the start of the next.
- `complete`, `blocked`, the run limit, the budget and the third run with no progress each end the chain and make one report.
- A goal continues after sign-out, and stops when the membership ends or the agent is suspended.
- Resume and Clear apply as decision 6 says, and each has its audit record. Pause and Edit get the same test when they are built.

#### Amendment of 2026-12-28 (Proposed): wait for a model provider

Status of this amendment: Proposed. The product owner has not accepted it.
It extends sections 2, 3 and 8.

Reason.
A model round tries a rate limit, an overload or an outage again after 2, 8 and 20 seconds, and then its turn failed.
A background job, a goal's run and a routine lost their work, also when the provider named the time to come back.
Three such runs blocked a goal with `no-progress`.

Decision 1: a background job and a routine wait for a temporary refusal, and then continue.
These codes are temporary: `provider-rate-limit`, `model-service-error`, `provider-unreachable` and `model-connection-failed`.
Every other refusal, such as a wrong key, no credit or an unknown model, ends the turn at once with its message, as before.
A member's own chat turn does not wait. It fails as before and says why.

The model worker decides only whether the turn can wait.
It says no when the round already gave output, in the last round, and for a turn that a later attempt cannot continue (section 2).
The refused round keeps its own end in the ledger, and the turn expects the next round (`finish_round` with `wait`).
A round that the provider refused or that was never sent gives its budget back. A round that timed out keeps its reservation.
The next attempt continues from the recorded rounds, as the amendment of 2026-12-19 says.

Decision 2: the queue holds the time and the bounds (`provider_wait` in `workspaces/dispatch_queue.py`).
The resume record has the provider's code as its reason, and it adds `until` and `waits`.
Until that time no reader of the queue sees the turn as work, so it holds no slot, no worker and no computer.
The record is in the controller database, so the wait survives a restart. The job is `resume_pending`.

- The provider's own reset time counts: `Retry-After`, or else the last reset of the limits that have nothing left.
- Without one, the wait starts at 60 seconds and doubles, to at most 10 minutes.
- Each wait has jitter, so that the turns that one limit stopped do not all come back at once.
- A job waits only within its run time, which counts from its creation. A reset after that ends the job at once with the provider's code.
- A routine's turn waits for at most 25 minutes after its first interruption, because the authority of a routine that ran once stands for 30 minutes.
- At most 4 turns of a workspace that are not jobs wait, so that its queue of 8 turns keeps places for the member.

Decision 3: a refusal is no goal run without progress.
A goal's run that ends with a temporary code gives its number back and does not count as a run without progress. Its cost counts.
The goal starts its next run after 2.5 to 5 minutes, and later after a longer time, to at most one hour. The spread keeps goals that one outage stopped from starting together.
After 24 hours of refused runs in sequence, the goal is `blocked` with `provider-unavailable`.
A refusal that does not pass blocks the goal at once with `provider-refused`.
The goal record has one new field, `waiting_since`: the time of the first refused run in sequence.
A goal run's job takes its identifier from the run before it, because a number can now occur again.

Decision 4: the member sees the wait.
The job, the goal and the routine's turn say "Waiting for the model provider, tries again at" and the time.
Stop and Clear work while they wait.

These cases do not wait: a turn that called `delegate_task`, a delegated child, a room's turn, a turn beside a desktop, and a model call that summarizes a long conversation.
All of these are application guards in the host, the queue and the content service, not a security boundary.

Open items of this amendment:

- Whether the wait counts in a job's run time. This amendment says yes, so a job can wait for less than 30 minutes in total.
- Whether a routine may wait for longer, which needs a longer authority for a routine that ran once.

#### Amendment of 2026-12-28 (Proposed): background work asks the member

Status of this amendment: Proposed. The product owner has not accepted it.
It extends sections 2, 3 and 8, and it uses the wait of the amendment above.

Reason.
A job, a goal's run and a routine could not ask a question.
Their turn ended with the question as its answer, or the agent guessed. The member then had to start the work again.

Decision 1: the agent asks with `clarify`, as in a chat turn, and the member sees the same card.
In a job's or a routine's turn the call does not end the turn. The turn waits, and the member's answer becomes the result of the same call.
The agent can give each question a `default`: what it does without an answer.
The report turn of a job, a room's turn and a delegated child do not wait: for them `clarify` stays as it was.
A job's or a routine's turn that cannot wait gets a closed result, and the agent goes on without the member or ends with a clear report.
This is a turn that called `delegate_task`, that asked 3 times, that is in its last round or that has too little time left.

Decision 2: the question and the answer are content, and the wait is a queue record.

- The content service keeps the question and the answer, encrypted, beside the turn. The grant of the turn names the turn.
- The turn goes back to the queue with the closed reason `member-answer` and with `until`. It holds no slot, no worker and no computer. The job is `resume_pending`.
- The queue record has no text of the question or of the answer.
- An attempt that starts while the question is open, for example after a crash, waits again until the same time.

Decision 3: only the member answers.

- The answer comes through the authenticated chat request `question_answer`. The content service checks the login, the owner, the agent and the number of the question.
- No tool, event, page or other agent has a path to it.
- The first answer stands. A second click or a retry changes nothing, and a late answer is refused with a message.
- The edge stores the answer first and then ends the wait. When it stops between the two, the next read of the page ends the wait, and at the latest the end of the wait does.
- The answer is text for the agent. It is not an approval, and each approval keeps its own path.
- The next attempt starts as each later attempt does. The host checks the membership, the agent, the permissions and the spend limit again.

Decision 4: the bounds.

- All questions of one turn wait at most 24 hours together. One turn asks at most 3 times. A question that could wait for less than 5 minutes is not asked.
- The wait does not count in the job's 30 minutes or in the times of a crash resume. The resume record adds `paused` for this.
- A turn waits for an answer only while fewer than 4 turns of the workspace wait: routine turns of either wait, and jobs that wait for an answer. Otherwise the turn ends with `question-limit`.
- A routine that runs once waits for about 25 minutes, because its authority stands for 30 minutes.
- The authority of a job has a fixed end, so this end is 24 hours later. The content service still ends a job that asked nothing at the earlier time, and its authority ends with it.
- The model ledger keeps a run namespace open for 24 hours more, because a later attempt writes to it.

Decision 5: the end of the wait without an answer.
The work goes on with the stated defaults when each question has one, and the agent says so in its answer.
Otherwise the work ends with `question-expired` and a clear message.
A goal's run that ends this way counts as a run without progress.

Decision 6: the member learns about the question.
The question raises one alert of the kind `clarification-required` on the existing path. The alert has no text of the question.
The answer or the end of the turn resolves the alert.
The question is in the chat of the conversation that started the job or that has the routine, and in the list of background jobs.
Stop and Clear work while the work waits.

All of these are application guards in the host, the queue and the content service, not a security boundary.

Open items of this amendment:

- The values: 24 hours, 3 questions, 5 minutes and 4 waiting turns.
- Whether a goal's run that got no answer counts as a run without progress.
- Whether the alert shows the text of the question.

### 9. Rules that stay

- A trusted adapter creates the tenant principal of each attempt. The client, the model and an event never supply it.
- A job identifier is not authorization.
- Each attempt has an explicit run owner.
- Missing, invalid or conflicting identity fails closed.
- Jobs of another tenant appear not to exist.
- Audit capacity is reserved before each privileged effect, and its exact outcome is recorded.
- The control plane is never in the data path of a run.

All checks in this record are application guards in trusted host code.
This record adds no security boundary and changes none.
The tenant process boundary of ADR 0262 does not change.

## Phases

1. **Resume a crashed member turn.**
   `reconcile` sets `resume_pending` in place of retire, within the window and the attempt limit.
   The next attempt continues from the recorded rounds under its own run (amendment of 2026-12-19 in section 2), settles the round that was in flight, adds the note for each unknown outcome, and shows the resumed marker.
   A fixture stops the worker in the middle of a turn and proves that no model round and no tool call runs twice.
   The existing records give the count of retired turns before and after.
   This slice needs no new table: the queue row and the ledger hold its state.
2. **The job record and background `delegate_task`.**
   Own limits, status and stop in the agent panel, `delegate_task` with `action`, and the completion event (amendment of 2026-12-20 in section 3).
3. **Member messages first.**
   Preemption of background turns, and joined member messages.
4. **Goal jobs.**
   The host continues goals, and the member controls goals in the agent panel.
5. **Event triggers.**
   Subscriptions, deduplication and coalescing, and then one source adapter for each connector.

## Consequences

- A worker crash no longer loses a turn's work or its spend.
- Long work leaves the limit of one turn, and the member can see it and stop it.
- A background job can use a faster or a cheaper model than the agent's main model.
- More state is durable, so replay must stay deterministic.
- After a restart, the model must judge each unknown outcome; a wrong judgment can repeat an effect that the model starts again itself.
- More background jobs at the same time can use more spend; the required spend limit bounds each job.

## Alternatives considered

- **Raise the turn bound for subagents.**
  Rejected: the member still cannot see or stop a child, and the child still uses the parent's model.
- **A separate workflow engine.**
  Rejected: it adds a service in the data path, and the ledger already keeps each step.
- **Run the whole turn again after a crash.**
  Rejected: it repeats tool effects and spend.

## Open implementation decisions

Phase 2 decides the first three items as follows (2026-12-20):

- The host keeps a finished job record for 7 days.
  It removes the records of a member or an agent at once when that member's content is erased or the agent is deleted.
  The hidden job conversation and the copy of the job state in the content service follow the same rules.
  So `action: list` shows no job that the host removed, and no task or transcript of a job stays after its record.

Implementation choices of the retention (slice 2b, 2026-12-21):

- The content service removes jobs when a host asks for its due jobs (`job.due`).
  It removes each job that ended 7 days ago.
  It erases the job's hidden turn first and deletes the job row, with its encrypted task, second.
  So a pass that stops leaves only a row that the next pass removes.
  One pass removes at most 32 jobs, oldest end first.
- An agent's deletion removes each ended job of the agent at once, also a job that finished or failed before.
  A job of the agent that ends after the deletion goes when it ends: at the host's copy of its stop, or at a wake that finds no agent.
  These removals read the state `deleted` of the agent.
  Each pass also removes the ended jobs of a deleted agent, so it retries such a removal that did not complete.
- A stop of a suspended agent ends its jobs with `agent-unavailable`; these jobs stay for their 7 days.
- A member's erase already deletes the member's job rows and turns (`erase_member` and the member's turns).
- The host deletes the controller jobs that ended 7 days ago, at most once an hour, from its job tick.
  A controller job holds no task or transcript: only identifiers, limits, the state and the end.
  So the controller job keeps its 7 days also after an agent's deletion or a member's erase.
  This refines the rule above, which removes the records at once.
- The hidden conversation keeps its agent mapping row after its turn expires, as a conversation does after the company's expiry.
  That row holds no content.
- The removal runs only while a host runs.
  A record can thus stay longer than 7 days on an install where no computer runs.
- These are application guards in the content service and the host, not a security boundary.
- The default run time is 30 minutes (amendment of section 3).
- The default spend limit is 1 US dollar, and a job can set at most 20 US dollars.
  The spend limit bounds the sum of the job's attempts.
  A model with no price has no cost to bound, so section 3's required spend limit does not apply to it.
  The rounds and the run time bound such a job, and the agent panel shows that the job is not metered.
- A background job uses the provider key of its model choice.
  The host checks the member's model policy again for that choice.
  There is no separate key setting.

These items stay open:

- Whether joined member messages need a short timer, or whether the queue at admission is enough.
- Where each event source keeps its signature secret. The amendment of 2026-12-28 in section 5 proposes it for the webhook.
