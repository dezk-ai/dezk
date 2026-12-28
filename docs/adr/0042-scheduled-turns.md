# ADR 0042: Scheduled Turns — the Guest Proposes, the Host Wakes

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-12
- Amended by: [ADR 0053](0053-standing-schedule-authority.md) (a schedule runs on standing authority; signing out does not end it; the thirty-minute login limit made the login binding expire wakes within half an hour)
- Amended by: ADR 0230 slice 8 (not in this repository) (a private turn creates a routine directly through Hermes's `cronjob_manage` name)
- Decision owners: Product owner, with security and runtime review

## Status review — 2026-10-23

The product owner accepted this record because scheduled turns are built and in daily use.
[ADR 0053](0053-standing-schedule-authority.md) standing authority replaces the rule that a schedule ends at sign-out with `session-ended`.
The dated amendments describe current behavior.
An internal issue can move `workspaces/schedule_store.py`.
An internal issue can change the room routine and relay details.
An internal issue can change scheduled-turn continuation.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
A guest may propose a schedule and the host must own durable execution.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Weekday and local window recurrence — 2026-09-28

The fixed `every_seconds` interval cannot express a weekday or business-hours schedule.
The existing `schedule.propose` tool accepts either `due` for a one-time or fixed-interval rule, or `calendar` for a local window rule.
The forms are exclusive.
A calendar proposal contains `prompt`, `every_seconds`, and `calendar` with exactly `weekdays`, `start_local`, `end_local`, and `timezone`.
Weekdays are distinct integers from 0 for Monday through 6 for Sunday.
Local times use 24-hour `HH:MM` notation, with the end included when it falls on an interval slot.
The start must precede the end on the same local day.
The time zone is any valid IANA name installed on the host, such as `Asia/Kathmandu`, `Pacific/Auckland`, or `America/New_York`.
Abbreviations such as `CST` are refused because they do not identify one civil-time rule.
The interval is an integer multiple of 60 seconds from five minutes through 24 hours.
The host chooses the first matching slot no sooner than 60 seconds after proposal and no further than 30 days away.
After a wake, the host chooses the next matching slot strictly after the fired slot and the current clock.
The next-slot search examines at most 31 local dates so a jurisdiction that skipped a civil date can reach the next weekly occurrence.
Missed slots are skipped without replay.
A nonexistent local time during a daylight-saving advance is skipped.
An ambiguous local time during a daylight-saving retreat fires once at its first occurrence.
An omitted `until` keeps the rule recurring until its owner cancels it or its standing authority ends.
An explicit `until` for a recurring rule may be at most 365 days after proposal.
One-time due times remain capped at 30 days.
The host stores one schedule and one standing authority for the whole rule, rather than one schedule per occurrence.
The proposal remains a reviewed brokered effect, and the host's validation of the calendar fields is an application guard.
This amendment does not add arbitrary cron syntax, holiday calendars, cross-midnight windows, or a new authority path.
Required behavioral tests cover the weekday 09:00–17:00 hourly rule, weekend skip, daylight-saving changes, missed-slot skip, malformed or conflicting fields, bounded first due and end, and owner-scoped listing and cancellation.

## Private routine wording — 2026-10-11

The product owner asked for this after a GUI sweep on 2026-10-11.
A private routine needs no approval, but a model told the user to approve a card that never appeared.
The result of a private `schedule.propose` now carries a host note saying the routine is active, needs no approval, and has no card.
A routine that posts to a room keeps its approval note.
A calendar rule whose window holds a single slot is shown as one time, such as "Mon–Fri at 9:00 AM", not as a window with an interval.
The stored rule is unchanged: a single weekday time is still a short window with one slot.
Pausing and resuming a private routine is not added here, because private schedules have no paused state; that needs its own contract.

## One time a day, and refusals the model can correct — 2026-10-11

This amends the calendar proposal above, which required `every_seconds` with every calendar.
On 2026-10-11 a request for "every weekday at 9:00" came as a calendar with `start_local` equal to `end_local` and no `every_seconds`.
The host treated the missing field as a malformed proposal, so the turn ended with "A host service refused the operation" instead of a result.
A calendar whose `start_local` equals `end_local` is now one slot a day, and its interval is stored as one day.
A window whose end is after its start still needs `every_seconds`; without it the result is refused with a reason that names both forms.
A proposal missing `prompt`, or missing both `due` and `calendar`, is now also a refused result rather than a denial.
A proposal with a field outside the closed set is still denied, because the host tool never sends one.
These are application guards in the content service, not a broker or operating-system boundary.
This does not add cross-midnight windows or several times a day without an interval.

## Pausing and resuming a private routine — 2026-10-12

The product owner asked for this after the GUI sweep on 2026-10-11.
The private routine wording amendment above left pausing out because private schedules had no paused state.
This amendment adds one.
It does not change an accepted decision; this record is still Proposed.

A pending repeating schedule may be paused by its owner and resumed by its owner.
A one-time schedule cannot be paused; its owner cancels it instead.
Only the owner's page controls pause and resume, through the `schedule_pause` chat action.
The model, the guest and a room member have no pause or resume path.
A pause is not a new state.
The schedule stays `pending` and records when it was paused.
So a paused schedule still counts toward the pending limits, keeps its standing authority, keeps its prompt under retention, and can still be canceled by its owner or by the model.
Suspending or deleting the bot still ends it.
The host never offers a paused schedule as due, and a wake that races a pause is refused as not due.
A paused schedule never expires as missed, because it is never offered.
Resuming does not replay missed slots.
The next due time is the first slot after the resume, computed from the stored rule as after a wake.
If that slot is after the schedule's explicit end, resuming ends the schedule as expired with the reason `ended-while-paused`.
A pause or resume of a schedule that is not pending, not the owner's, or not in the named conversation is refused as not found.
Pausing a paused schedule, or resuming a running one, changes nothing and returns the schedule.
The page and the model's list both show a paused schedule with `paused` and the time it was paused.
A routine that posts to a room keeps its room approval while paused; the room's own paused state, which waits for the owner to approve the room again, is separate.
Room routines that members set up in a room are not covered.
Each pause and resume gives the schedule and its direction, `pause` or `resume`, to the audit sink.
These are application guards in the content service and the chat host, not a broker or operating-system boundary.

## Editing a private routine — 2026-10-19

An internal issue asks that the owner edit a routine without deleting it and asking the bot again.
This amendment adds one owner edit path.
It does not change an accepted decision; this record is still Proposed.

The owner may edit a pending private routine from its page, through the `schedule_edit` chat action.
The owner may change the task, the timing, the end and the time zone.
The timing is one time, a plain interval, or a weekday calendar rule, as a proposal allows.
An edit uses the same bounds as a proposal, and it checks them from the time of the edit.
So the first run of an edited routine is at least one minute later and at most 30 days later.
The routine keeps its identifier, its run history, its proposer provenance, its standing authority, its room relay, its continuation limits and its preload hints.
A paused routine stays paused, and it must keep repeating.
The model, the guest and a room member have no edit path.
The model's list shows the edited task at the next turn.

Each pending schedule has a revision, which starts at 0.
Each saved edit adds one to it.
The page sends the revision that its form shows.
An edit from an older revision changes nothing and returns `conflict` with the current routine.
The page then asks the owner to load the current settings before a new save.
A wake, a pause, or a change of continuation limits does not change the revision.

The `schedule_preview` chat action returns the routine that an edit would make, with its next run, and records nothing.
The page shows that next run before the owner saves.
A bound that refuses an edit or a preview returns `refused` with plain text and the field at fault, in a successful response.
The page shows that text beside the field.
A routine that is not pending, not the owner's, or not in the named conversation is refused as not found.

An edit applies from the next wake.
A turn that a wake already submitted keeps the task that it was given.
A continuation of that turn uses the fixed continuation text, so it does not receive the edited task.
A wake that starts before the edit saves runs the earlier task once.
If that wake was the last run of a one-time routine, the routine ends as fired.

A naive time is read in the chosen time zone.
A calendar rule names its own zone, and that zone becomes the routine's zone.
A whole-day interval keeps its local time across a daylight-saving change, as a proposal does.
A calendar slot that a daylight-saving change skips is not used, and an ambiguous slot uses its first occurrence.

An edit does not extend the standing authority of ADR 0053.
That authority keeps the end it had at its first enrolment.
A routine that the edit moves past that end waits or expires as missed, as an unedited routine does.
This is a known limit, not a new grant.

Each edit gives the schedule to the audit sink.
An edit that a bound or a newer revision refuses records the outcome `refused`.
A preview changes nothing and has no audit record.
Both actions use the `schedules` capability.
These are application guards in the content service and the chat host, not a broker or operating-system boundary.

This amendment does not cover room routines that members set up in a room.
It does not add a routine name; the page still labels a routine from its task.
It does not let the owner change preload hints, the bot, the conversation or the room.
It does not add schedule types, permissions or bot access.

The behavioral tests for this amendment are these.

- An edit keeps the identifier, run history and limits, and adds one to the revision.
- An edit from a stale revision is a conflict and changes nothing.
- Each bound refuses an edit with its field, and the page text has no tool field names.
- Another owner, another conversation, or an ended routine is refused as not found.
- A turn that a wake submitted before the edit keeps its earlier task.
- A changed time zone reads the new local time and keeps it across a daylight-saving change.
- A paused routine stays paused and must keep repeating.
- A preview records nothing.
- The chat action refuses any other request shape before the content service.
- The audit sink gets the outcome of each edit, `succeeded` or `refused`.

## Routine names — 2026-10-22

An internal issue gives each private routine an optional short name.
Many routines start with similar text, so a label from the first sentence of the task is hard to tell apart.
This amendment replaces the clause of the 2026-10-19 amendment that says it does not add a routine name.
That clause stays true for the 2026-10-19 change.

A name is plain text on one line.
The host removes spaces at the start and at the end.
A name has a maximum of 60 characters.
The host refuses a control character, a bidirectional control character, and a line or paragraph separator.
An empty name is no name.
A name need not be unique.
The page tells the owner when another routine of the same bot has the same name, and it does not refuse it.

The bot can suggest a name with the optional `name` argument of `schedule.propose`.
The host checks a suggested name with the same rules.
A refused name refuses the proposal with a reason that the model can correct, and the host records nothing.
The bot can read the name in `schedule.list`.
The bot cannot change a name, because the bot has no edit path.

The owner sets, changes, or removes the name with `schedule_edit`.
The `spec` of `schedule_edit` and `schedule_preview` can contain `name`.
A `spec` without `name` keeps the current name, so an older page does not remove a name.
An empty `name` removes the name.
A name edit adds one to the revision, as every edit does.
A name edit from a stale revision is a conflict and changes nothing.
A refused name returns the field `name` and plain text for the form.
A preview shows the name and records nothing.

A routine with no name keeps the label from the first sentence of its task.
All routines from before this amendment have no name.
The host does not make a name for them.

The page shows the name in the routines list, the Edit, Pause and Cancel controls and their accessible names, the cancel confirmation, and the edit form.
A woken turn records the name that its routine had at the wake, and the page shows "From a routine" and that name above the task.
A continuation of that turn records the same name.
An owner alert for a scheduled run that paused at its limits quotes the name, or a short form of the task when there is no name.
A private routine that posts to a room keeps its name with its room relay.
A successful edit updates that relay name.
Each post that the relay shares shows the name that the routine had when the post was made.
A relay pause alert or a relay end alert names the routine when it has a name.

The name is untrusted text from the owner or from the model.
The page shows it as text and never as markup.
The name is a label.
It is not an identifier, and it gives no authorization.
Each action continues to find a routine by its identifier, its owner, and its conversation.

The schedule store adds a `name` column with no default value.
It adds the column when it opens a store that does not have it, as it does for the earlier columns.
The room store adds a `routine_name` column to `relays` and a `shared_routine` column to `posts` in the same way.
The recovery evidence of the schedule store lists the new column.
The name stays local with the task and is not in the schedule metadata, because it is not executable content.
A recovery projection keeps the local name.

These are application guards in the content service, the chat host and the page.
They are not a broker or operating-system boundary.

This amendment does not cover room routines that room members set up in a room.
A name that a room turn suggests is not kept.
This amendment does not add search or filter of routines by name.
It does not show the name in the company activity view of ADR 0178, because that view shows metadata only and never owner text.
It does not add a name to the room routines list.

The behavioral tests for this amendment are these.

- A proposal with a name keeps the trimmed name, and a proposal without a name has none.
- A name that is too long, has a control character, or is not text is refused with the field `name`, and nothing is recorded.
- A name with markup is kept as text, and the page shows it as text.
- The owner sets, changes and removes a name, and each edit adds one to the revision.
- A name edit from a stale revision is a conflict and changes nothing.
- An edit without a name keeps the name.
- A preview shows the name and records nothing.
- The model cannot reach the edit or preview action.
- An older store gains the column, and its routines have no name.
- The routines list and the controls use the name, or the first sentence when there is no name.
- The woken turn shows its routine name, and a turn without a name shows only "From a routine".
- A room relay post and a relay pause alert use the name, and a rename changes later posts only.
- The edit form warns about a duplicate name for the same bot.

## Shared routines UI — 2026-10-23

The owner asked on 2026-10-23 for one routines UI for bot routines and for the Admin assistant routines.
The page now draws a private routine with the shared component set of the page.
The bot panel keeps its Routines view.
The list item shows the name, the schedule, the next run of a repeating routine, and the paused state.
Its controls are Edit, Pause or Resume, and Delete.
Delete is the earlier Cancel control with a new label.
It asks first in the shared confirmation of the page, and the host action is still `schedule_cancel`.
The edit form is the shared editor; it offers once, an interval, and chosen days, as before.
A private routine has no Results or Run now control, because its runs are turns in its conversation.

This is a page change.
The host rules, the actions, and the store do not change.
This section does not cover room routines.

## Direct creation through the Hermes cron name — 2026-11-02

The owner decided on 2026-10-30 that the model's own Hermes cron tool creates the host schedule directly, with no proposal step.
ADR 0230 slice 8 (not in this repository) records the tool, its schema and its schedule forms.
This amends the rule "a guest may propose a schedule" for a private member turn.
In a private turn the model creates a routine with `cronjob_manage`, lists it and removes it.
The routine belongs to the run owner, the bot and the conversation of the grant.
The host still records it, still checks every bound of this record, and still fires it.
Each wake still runs under the owner's current standing authority of ADR 0053.
A private routine needed no approval before; that does not change.
The model still cannot pause, resume or edit a routine; only the owner can, on the page.
A room turn keeps `schedule.propose`, `schedule.list` and `schedule.cancel` and the room routine approval of ADR 0133.
The content effect names `schedule.propose`, `schedule.list` and `schedule.cancel` stay as the worker's wire contract.

## Amendment of 2026-12-28 (Proposed): a check before a routine's run

Status of this amendment: Proposed. The product owner has not accepted it.
It extends the sections "Editing a private routine" and "Direct creation through the Hermes cron name", and it applies to the room routines of ADR 0133 (not in this repository) too.

Reason.
Many routines run often and usually find nothing, and each run costs a full model turn.

Decision 1: a repeating routine can have one optional check, `new-messages`.
Before a due run the host looks for something new where the routine runs, with no model call.
For a private routine that is a message of the member in the routine's conversation.
For a room routine that is a post in its room that the agent's owner may read.
When there is nothing new, no turn starts and nothing is posted. The routine moves to its next due time.
The host makes the check itself (`workspaces/routine_checks.py`). It never runs code that a model or a member wrote.
A routine with no check behaves as before.

Decision 2: the check has the routine's authority and no more.
A private check runs only after the due poll has found the routine's standing authority (ADR 0053), and it asks that authority for the history of that one conversation.
It reads the positions and the origins of turns or posts, never their text.

Decision 3: a doubt runs the routine.
The host skips a run only when all of these are true:

- The routine has already run in this conversation or room with this check.
- That run completed. It did not fail, did not stop at its limits and reported no problem. A room's run posted its answer.
- Nothing is new after that run.
- The next due time is still in the longest time without a run.

The turns that the host starts itself are not new: the runs of routines, the reports of background jobs and the messages of other agents.
In a room, the answers of a routine and the answers that it asked other agents for are not new. So routines do not wake each other.
A check that fails runs the routine. After three such runs in sequence, the member gets one alert, or the room gets one notice, and the list says that the check does not work.

Decision 4: the longest time without a run is part of the check.
The member or the agent chooses it: longer than the time between two runs, and at most 30 days.
The default is the first of 1, 7 and 30 days that is longer than the time between two runs.
The last run before the end of a routine is never skipped.

Decision 5: the routine's row holds the position of the last run, never content.
The position moves only when a run was accepted: in the same transaction as the next due time.
A crash before that leaves the routine due, so no change is lost. The worst result is one more run.
An edit of the routine or of its check removes the position, so the next due time runs.
The row also holds when the last check was made and how many runs it skipped since the last run.
The run's prompt does not name the skips, so a replayed round builds the same request.

Decision 6: the member and the agent both set, see and remove the check.
The member uses the routine's edit form. In a room, the agent's owner uses the routines list, and the approval card shows the check.
The list says what the check waits for, when it was last made, and how many runs it skipped.
The agent sets the check when it creates the routine.
In a private turn it can also set or remove the check later, with the action `update` of `cronjob_manage` and the content effect `schedule.check`.
This is the one part of a routine that the model can change. Every other edit, pause and resume stays with the owner.
A run cannot change the check of the routine that started it, as it cannot cancel that routine.

These signals were looked at and are not part of this amendment:

| Signal | Why not now |
| --- | --- |
| A new item in a connected service, such as mail | It is the most useful one. A connector read needs the authority of a running turn and its model account. A read with no turn needs its own decision. |
| A changed file in the workspace | The host can read the files only from a running computer. The computer is usually off when a routine is due. |
| A web page | A fetch needs a running turn, and most pages change on each read. |
| A room's posts for a private routine | A private run cannot read a room, so the check would have more authority than the routine. |

Limits:

- A changed room folder, room setting or agent note with no post is not new to the check. The tool description and the edit form say what the check does not see.
- The check does not know what the routine's task needs. A wrong choice delays work for at most the longest time without a run.
- These rules are application guards in the content service, not a security boundary.

Open items of this amendment:

- Which connector reads may run with no turn, under which authority, and who pays for them.
- Whether the agent should offer the check itself when a routine often has nothing to report.

Behavioral tests:

- A checked routine is skipped with nothing new, and it runs after a new message, after a failed run, in another conversation and at the longest time. A routine with no check runs each time.
- A room routine is skipped with nothing new. Its own answers and the posts that its owner may not read are not new.
- A check that this version cannot make runs the routine and is reported once.
- The agent sets and removes the check, no other field, and not from the routine's own run.
- Only the agent's owner changes the check of a room routine.

## Scope

This record defines the `schedule.propose` operation that ADR 0024 (not in this repository) left undefined, together with `schedule.list` and `schedule.cancel`, and the bot-initiated turn they produce in the conversation contract of ADR 0021 (not in this repository).
It is an internal issue and builds on the guest-called host tools of an internal issue and the held bot generation of [ADR 0041](0041-persistent-bot-generation.md).
It does not add event wakes (provider push) or delegated standing authority; both are named below as later records.

## Context

Hermes schedules work through its own cron or by polling in its loop.
Neither exists here: ADR 0024 disables Hermes cron and forbids background inference, the guest has no clock authority, and a turn is bounded at 120 seconds and eight rounds.
Yet "every weekday at 8:00 summarise overnight mail" is the product, and a turn that must wait cannot be a turn that loops.

Everything a scheduled turn needs already exists for a typed one: a login session that is published to every consumer while it stands, a dispatch queue that admits one turn per workspace under that session's eligibility, a grant per turn, a reviewer per action, and a content store whose every message names its requester.
What is missing is only the *time*, and the time must belong to the host.

## Decision

### Three host tools, reviewed as automation

The model sees `schedule.propose(prompt, due? | calendar?, every_seconds?, until?)`, `schedule.list()` and `schedule.cancel(id)` beside its other tools.
They are guest-called host tools (`tool.call`): the guest's loop asks, the host executes, and each call is first reviewed by the required action reviewer under the `automation` class like a shell command or a connector read.
The host tool table is bounded at 24 declarations for the provider (the guest's own declarations and the host's table each stay within 16).

### A proposal is a content effect of the admitted turn

The host executes a proposal as an effect of the turn's grant: owner, conversation, login session and permission revision come from the grant, never from the model.
The content service checks every bound before recording anything: earliest wake 60 seconds, first-due horizon 30 days, repeat interval at least 300 seconds, prompt at most 2000 bytes, eight pending schedules per conversation and thirty-two per owner.
The record names the proposing run.
A schedule the model cannot express within those bounds is refused with the reason; the model cannot widen them.

### The host wakes; a wake is an ordinary turn

The chat host's dispatch tick asks the content service for due schedules every five seconds.
For each, the service first checks that the proposing login still stands with every consumer; a schedule whose login has ended is expired (`session-ended`), and one missed by more than an hour is expired (`missed`), both recorded, neither run.
The rest are submitted as user-side messages of their conversation with origin `schedule` and the stored prompt, and the host enqueues each under that login's eligibility with the same context a typed turn carries.
From there nothing is special: admission, preparation, grant, run deadline, reviewer, budget, ledger, audit and citations are the user turn's.
A repeating schedule re-arms at its next period after the wake, never several times for missed periods, and retires at its end time.
The wake's idempotency key is the schedule and its due time, so a retried wake after a lost reply submits nothing new.

### Attribution

The requesting principal of a scheduled turn is the schedule, and the history and the model both say so ([ADR 0039](0039-trusted-run-attribution.md)): the page marks the turn "Scheduled wake", and the model's context presents it as "a schedule you proposed earlier", not as the owner typing.
The authorizing subject is unchanged: the owner whose login the schedule was proposed under.

### What a schedule cannot do

- Run when its owner is logged out. A schedule outlives no login. Durable delegated authority for schedules (a standing grant that survives logout, with its own consent and revocation) is a later record; until then a schedule due after logout expires and the history shows it.
- Wake the guest itself. Hermes cron stays disabled; there is no guest-side timer; a modified shim can propose nothing the reviewer and the bounds do not admit and cannot enqueue a turn (ADR 0024 test 11).
- Escape the workspace queue. A wake waits FIFO behind user turns and the desktop like any turn, and runs in the held generation or boots one (ADR 0041).
- Name another owner, conversation or session. All three are the grant's.

## Consequences

- "Do this later" and "do this every morning" become one reviewed tool call, and the wake costs a warm turn (about five seconds on a test install) when a session is held, or a boot when not.
- The content service gains a schedule store and two host-side actions; the chat host gains a five-second poll; the model worker gains one tool lane. The guest image is unchanged.
- The owner sees and can cancel schedules through the model today (`schedule.list`, `schedule.cancel`); a page control listing pending schedules with cancel is the next step and is not part of this record.
- An internal issue's question — whether an existing scheduler is reusable behind these contracts — is answered for now by how little the contract needs: a store, a bound, a poll, and the existing turn. A scheduler that carries its own authority model would have to give it up to fit here.

## Rejected defaults

- **Enabling Hermes cron in the guest.** The guest would decide when it runs, with no admission, grant, reviewer or audit for the wake.
- **A host cron that runs the model directly.** Bypasses the workspace queue and the login's eligibility; a wake would be a second dispatch path with its own authority story.
- **Running a schedule under a standing grant now.** Needed eventually, but it is a consent and revocation design of its own; expiring on logout is the honest first rule.
- **Polling inside a turn.** Bounded away already; the instructions tell the model that waiting is a proposal.

## Required behavioral tests

1. A proposal is bound to the grant's owner, conversation and login; the owner's browser cookie cannot reach the effect; every bound is refused with its reason.
2. A due schedule is submitted as a turn of its conversation with origin `schedule` under the proposing login, and the queue holds it with that login's context; a foreign owner, an ended login, or an unavailable content service queues nothing.
3. A repeating schedule re-arms once per wake, never bursts, and retires at its end.
4. A schedule whose login ended is expired at its due time and never run; one missed by more than an hour is expired.
5. The wake's idempotency key makes a retried wake submit nothing new.
6. The schedule tools are off unless the launcher enables them, and are declared as guest-called automation; the merged table is bounded.
7. Live: the model proposes a wake 90 seconds out, the reviewer records the proposal, the host wakes the conversation on time, the answer appears marked as a scheduled wake, and no user action occurred in between.

## Acceptance

This record is accepted when tests 1–6 pass in the suite, test 7 is recorded on a test install, and the product owner confirms the bounds and the expire-on-logout rule.
