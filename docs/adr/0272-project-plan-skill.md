# ADR 0272: Project plans with a Gantt app, as a skill

- Status: Proposed
- Date: 2026-11-07
- Decision owners: Product owner, model and agent maintainers
- Issue: An internal issue
- Builds on: ADR 0138 (not in this repository), ADR 0267 (not in this repository), ADR 0270 (not in this repository)

## Scope

This record gives an agent project plans: tasks with lengths, dependencies, due dates, progress and people.
It gives the member a Gantt chart app that runs on the computer.
It covers the file format, the schedule rules, the helper, the app and the skill.

This record does not add resource allocation, levelling, costs, baselines or a calendar of holidays.
It does not add other dependency types than finish to start.
It does not make a person a Dezk member: a name grants no access and sends no message.
It does not add host code, a host table or a host tool.
It does not change `agent-todo`.
It does not decide how an app and a dashboard differ; that is an internal issue.

## Context

The owner asked for a project manager skill on 2026-11-07.
It must show a Gantt chart and track due dates, progress, the critical path and who works on what.
Hermes 0.21.5 has no project or Gantt skill.
`agent-todo` (ADR 0267) showed that a helper command that does the work, and prints the next step, works on Haiku 5.5 where long prose does not.
`agent-todo` is 11,818 bytes, near the 12,288-byte read page, so it has no room for plans.

## Decision

### 1. A separate skill with a helper and an app

The platform skill `project-plan` holds `SKILL.md`, the helper `plan.py` and the app `plan_app.py`.
The skill pins both files by SHA-256, and the agent copies them with `execute_code`, as `agent-todo` does.
The Project Manager template selects the skill.
Its keywords (ADR 0270) are Gantt, project plan, critical path, milestone, project timeline and who is working on.

### 2. One markdown file for each plan

```text
/run/workspace/home/projects/plan.py
/run/workspace/home/projects/<folder>/website-launch.md
```

```markdown
# Website launch
start:2026-11-09

- [~] T1 Design the pages days:5 progress:40 @dana
- [ ] T2 Build the site days:8 due:2026-11-27 after:T1 @lee @sam
- [ ] M1 Launch milestone after:T2

## Release

- [ ] T3 Test on phones days:2 after:T2 @lee
```

`<folder>` was eight random characters in the agent's note; since an internal issue (2026-11-12) the host names it after the agent, such as `projects/contract-desk` (ADR 0267 amendment of 2026-11-12).
A task has a T number and a length in working days.
A milestone has an M number and no length.
The marks are open, in progress, done and canceled.
People are free text (owner, 2026-11-07).
A plan holds at most 300 tasks, and a folder at most 64 plans.
A `##` heading starts a phase (owner, 2026-11-07).
A task above the first heading has no phase.
The helper gives each phase its dates, its progress, and whether it holds critical or late work.

### 3. The helper does every calculation

Days are working days, Monday to Friday (owner, 2026-11-07).
A task starts on the working day after all the tasks that it waits for, and not before its own `start:` date.
A milestone falls on the last working day of what it waits for.
The helper does a forward pass and a backward pass.
Slack is the late start less the early start, and the critical path is every task with no slack.
A canceled task takes no days.
`late` means that the planned finish is after the due date.
`behind` means that progress is more than 10 points under the share of working days that has passed.
Progress for the plan is weighted by task length.
The helper refuses a dependency loop, a missing task and a malformed line, and changes nothing.

The plan stays as entered: the helper does not move unfinished work to start from today.

### 4. The member changes tasks in the app or in the chat

`plan.py app` starts `plan_app.py` on a port from the folder name, checks it, and prints the `app.run` values.
The member opens it with Open beside the chat (ADR 0138), and only the member can reach it.
The app shows a Gantt chart, a task table and a view for each person.
The table changes one field at a time through `plan.py`, with the digest of the line that the page read.
A change from the agent and a change from the app use the same lock and the same file.
A routine only reports.
There is no read-only page for plans.

### 5. A simple look, after a review of monday.com

The owner chose these features on 2026-11-07, after a review of the monday.com interface:

- Bars and status cells have one colour for each state: done, in progress, late or behind, and not started.
- A dark outline marks the critical path, so that colour can show the state.
- A Color by choice colours bars by status, by person or by the critical path.
- Each person has a badge with initials and a colour from the name.
- A bar under the title shows the share of work in each state, weighted by length.
- Day, week and month zoom, and a Today button.
- Filters show one person's tasks or only late work.
- Phases are groups that the member can close, each with a summary bar.

The app does not let the member drag a bar to change its dates.

## Consequences

- No host change, so the feature ships with a skill sync.
- A plan cannot reach other people, because the app is not published.
- The schedule is only as good as the lengths and dependencies that the member gives.
- The Gantt chart stays on the plan dates when work slips; a later change can add a plan from today.
- The existing to-do helper test also checks the plan helper and app, so the change adds no test (ADR 0217, owner, 2026-11-07).
- A member who uses both skills has a to-do folder and a project folder.

## Alternatives

- Add plans to `agent-todo`. Refused: the skill has no room, and to-do items have no lengths or dependencies.
- Calendar days. Refused by the owner: plans are read in working days.
- People as Dezk members. Refused by the owner for now: free text needs no host lookup and grants nothing.
- A charting library. Refused: plain SVG works offline and adds no package.
- Drag to change dates. Refused: it is easy to change a date by mistake, and the table changes dates.

### 6. The Gantt app is open and current by default — 2026-11-07

The owner asked that the Gantt chart refresh after each change and show beside the chat without the member opening it.
After the agent makes a new plan, it starts the app without asking, and the page opens it beside the chat (ADR 0138 amendment of 2026-11-07).
The open app reads the plan again every four seconds while the page is visible, and redraws only when the plan changed and the member is not typing in a field.
It keeps the view, the filters and the scroll position.
