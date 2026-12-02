# ADR 0195: Administrator stop run

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-19
- Decision owners: Product owner, control plane, and chat client maintainers
- Issue: An internal issue
- Builds on: ADR 0065 (not in this repository), ADR 0103 (not in this repository), ADR 0149 (not in this repository), and ADR 0178 (not in this repository).

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because the `activity_stop` session standing, the `activity:stop` operation, the closed edge action, the queue owner check, audit reservation before the cancellation, the member notice, and the page's Stop control are built.
The guards are capability checks through `has_capability` and `for_roles`, not `has_role` checks.
A login needs both `ACTIVITY` and `PEOPLE` (`issue_content_session` in `publication/conversations.py`).
Amendment, 2026-10-31: `publication/conversations.py` and its old-mode content session are removed.
Node authority grants the same standing as a node operation from the same capabilities (`publication/node_network.py`).
Under both role model versions, the company administrator, the security administrator, and the company owner hold `PEOPLE`.
Only the Activity viewer role holds `ACTIVITY`, so a company owner without that role cannot stop a run.
The Decision limits the saved profile rule to profiles saved before 2026-10-19.
The publisher applies it to every saved profile (`NodeNetworkPublisher.publish` in `publication/node_network.py`), so a profile cannot keep `activity:read` and remove `activity:stop`.
The owner amended required test 8 to the built rule: the page shows Stop only in the live one-hour range, and only for a lane with `since` (`canStop` in `frontend/src/activity-view.tsx`).
The Account notice stays an open product question, and it does not block this record.
A code defect records the audit outcome `failed` after a committed cancellation when the host stop raises an error other than `ProviderDenied` (`activity_stop` in `workspaces/chat_service.py`); this is follow-up (i) of the batch 4 review.
So the outcome rules "`failed` when the cancellation raised" and "A host stop that fails gets `stopping`" are true only when `queue.cancel` raises or the host failure is `ProviderDenied`.
An internal issue changed the Activity page polling and changes no rule of this record.

## Scope

This record lets an authorized administrator stop a running bot turn of another member of the same company from the Activity page.
It defines the permission, the wire shape, the audit record, the member notice, and the failure semantics.
It reuses the stop mechanics of the member's own Cancel.
It does not add Retry, Pause bot, or Wake computer.
It does not let an administrator read, change, or continue the member's conversation.
It does not stop a routine schedule, a computer, or a run that the content service does not hold as live.
It does not add a security boundary.

## Context

ADR 0178 gives the Activity page a lane for each bot, and says that the row actions need their own permission checks.
The product owner kept Stop run in scope on 2026-10-19, and deferred the other row actions.
The Activity viewer role reads metadata only, and an Activity read makes no audit record.
A member's own Cancel marks the turn in the dispatch queue, asks the host to stop the run, and names the cancellation as the turn's end.
The chat edge has the dispatch queue and the audit client.
The content service holds the live run table of each company, and checks the session standings.
The control plane is not in the data path of a run.

## Decision

### Permission

- A login may stop a run only when its membership has both the `ACTIVITY` capability and the `PEOPLE` capability.
- `ACTIVITY` comes from the Activity viewer role, and the Stop button is on the Activity page.
- `PEOPLE` is "Manage ordinary company members"; it already governs the suspension of a member, which stops that member's bots.
- Under role model version 1, `PEOPLE` comes from Company admin, Security admin, and Company owner.
- The capabilities come from the assigned roles through `has_capability`, so assigned roles compose; no scalar role is compared.
- The Activity viewer role alone is not enough, because viewing is not acting.
- A company administrator without the Activity viewer role cannot stop a run, because the page that names the run is not open to them.
- No new role and no new capability is added.
- The signed content session carries `activity_stop: true` only for such a login.
- A node session derives `activity_stop` from the published operation `activity:stop`.
- The publisher adds `activity:stop` only for a member with both capabilities.
- A saved operations profile from before 2026-10-19 admits `activity:stop` where it admits `activity:read`; a profile without `activity:read` removes it.

### Wire shape

The edge action `activity_stop` takes exactly `owner`, `bot`, and `since`.

```text
request = {"owner": <member subject>, "bot": <bot identifier> | null, "since": <number>}
reply   = {"state": "stopped" | "stopping" | "finished"}
```

- `owner` and `bot` are the keys of the bot's entry in the activity reply; `bot` null is the member's default assistant.
- `since` is the entry's `since`: the start time of the run that the administrator saw.
- The client never names a run identifier, so a run identifier is never the authorization.
- `stopped`: the host confirmed that the run stopped.
- `stopping`: the cancellation is recorded in the dispatch queue, and the host stops the run at its next check.
  Amended 2026-10-24, below: `stopping` is also the reply when a stop took effect but a reason that the host reported stays the turn's end.
- `finished`: the run ended before the stop; nothing changed.
- The activity reply adds `can_stop: true` for a login with the stop standing, so the page shows Stop only to that login.
- The edge action uses the `tenant_audit` deployment ceiling, as the other activity actions do.

### Steps

1. The edge resolves the login, and refuses a body of another shape.
2. The content service checks the `activity_stop` standing, takes the tenant from the login only, and finds the one unfinished live run of that member and bot whose start is `since`.
3. The edge reads the turn's owner record from the dispatch queue, and requires the same tenant and the same member.
4. The edge reserves an audit record before the effect.
5. The edge cancels the turn through the dispatch queue with an administrator attribution, under an eligibility check of the administrator's own current login and tenant.
6. The edge asks the host to stop the run, with the member's Cancel mechanics, and confirms the stop in the queue.
7. The edge records the exact outcome.

### Audit record

- The edge gives the audit sink its action `activity_stop`, the tenant and the subject of the administrator, and the identifiers of the member, the bot and the run.
- The open edition records nothing for this action (NullAudit).
- The outcome is `succeeded` for `stopped`, `unknown` for `stopping`, `refused` for `finished`, and `failed` when the cancellation raised.
  Amended 2026-10-24, below: a repeated Stop that answers `stopped` records `unknown`.
  Amended 2026-10-24, below: a Stop that answers `stopping` records `succeeded` when its stop took effect but the host's reason stays the turn's end.
- Amendment 2026-10-24: a Stop records the outcome of the cancellation that it made.
  The queue reports when its cancellation commits and whether this call made it.
  `failed` applies only when the queue cancellation raised before that commit.
  An error after the commit does not stop the action: the edge goes on to the host stop.
  An interrupt (a `BaseException` that is not an `Exception`) after the commit still reaches the caller.
  It records what is known: `succeeded` for a queued run that this Stop canceled or once its host stop returned, `unknown` while a run that this Stop canceled is stopping or once a repeat asked the host, and `refused` when this Stop changed nothing before the interrupt.
  For a cancellation that this Stop made, a host stop that returned gives `succeeded`, also when the queue confirmation then fails.
  The run's retirement then settles the cancellation.
  A host stop that raises, `ProviderDenied` included, gives `stopping` and `unknown`.
  A Stop of a run that is already stopping made no cancellation.
  It asks the host again, as a repeated Cancel does, and records `unknown`, because that request may end the run.
  The page text for `stopped` says that the member sees an administrator's stop.
  So every Stop answers `stopped` only when the administrator's stop is the turn's end.
  The confirmation returns the turn's stored end, read and checked in its own transaction.
  When the confirmation fails, its transaction changes nothing and the turn's end is not known, so the Stop answers `stopping`.
  A host reason stays the turn's end when the host recorded it before the Stop.
  It also stays when the run's retirement settled the cancellation before a confirmation did.
  Then a Stop whose stop took effect answers `stopping`.
  The Stop that made the cancellation still records `succeeded`.
  For a queued run, the commit already ended the run, but the reply is also `stopping`, because the reply set has no other value that does not name the administrator's stop.
  The page text for `stopping` says that the stop was sent, that the run ends soon or already ended for another reason, and that the activity list shows how it ended.
  So at most one Stop of a turn records `succeeded`: the one that made the cancellation, when its host stop returned.
  When that host stop failed and a later Stop's request ends the run, no record says `succeeded`; both say `unknown`, and the turn still ends `stopped-by-administrator`.
  A member's own Cancel has no audit record.
  A run that ended gets `finished` and `refused`.
  When the outcome cannot be recorded after a stop that took effect, the reply still says what happened, and the reservation reads as `unknown` (ADR 0103).
  These are application guards in the chat edge.
- A failed reservation fails the action closed, and nothing is canceled.

### Member notice

- The turn's end is named with the closed diagnostic code `stopped-by-administrator`.
- The member sees this text in the conversation, under the answer: "A company administrator stopped this reply. Anything the bot had already started may have completed; check its steps before sending it again."
- The notice does not name the administrator, as ADR 0065 does not name a viewer.
- A reason that the host recorded before the stop stays the turn's reason, as for the member's own Cancel.
- The member's next history read closes a stopped turn as canceled, as for the member's own Cancel.

### Failure semantics

- A login without the standing gets 404.
- A member, a bot, or a run of another company gets 404, as if it did not exist.
- An unknown member, an unknown bot, a `since` that does not match, or a run that the live table no longer holds gets 404.
- A run that ended between the read and the stop gets `finished`.
- An audit reservation that fails gets 404 from the edge, and nothing is canceled.
- A host stop that fails gets `stopping`; the queue keeps the cancellation, and a later dispatch check refuses the run. A repeated Stop asks the host again (amended 2026-10-24).

### Claims

| Control | Enforcement point | Claim class |
| --- | --- | --- |
| Stop standing in the session | `publication/node_network.py` (`publication/conversations.py` removed by an internal issue) | Application guard |
| Standing check and live run lookup | Content service `activity_stop_target` | Application guard |
| Tenant and member match of the turn | Chat edge, from the dispatch queue owner record | Application guard |
| Cancellation | Dispatch queue eligibility of the administrator's login | Application guard |
| Audit reservation and outcome | Audit sink (the null sink in the open edition) | Application guard |
| Stopping the run | Host slot cancellation, as for the member's own Cancel | Application guard |
| Guest isolation | Not changed by this record | Operating-system boundary |

The stop does not make the guest stop at once; the host fences the run, and anything the bot had started may complete.

## Consequences

- An administrator with both capabilities can end a runaway or costly turn without the member.
- The member is told that an administrator stopped the reply.
- Every stop sends its exact outcome to the audit sink.
- The Activity viewer role alone stays a read-only role.

## Rejected defaults

- The Activity viewer role alone: viewing is not acting.
- A new Stop role: an existing capability already governs member bots.
- A run identifier on the wire: a run identifier is not authorization, and the activity reply does not carry one.
- Naming the administrator in the member notice: ADR 0065 does not name a viewer.
- A control-plane action: the control plane is not in the data path of a run.

## Open implementation decisions

- Whether the member's Account notice should say that an administrator can stop a run.

## Required behavioral tests

1. A login with both capabilities stops a running turn of another member, and the reply is `stopped`.
2. A login with the Activity viewer role only, or with `PEOPLE` only, gets 404, and nothing is canceled.
3. A member, a bot, or a run of another company gets 404.
4. The audit record is reserved before the cancellation, and the outcome names the actor, the member, the bot, and the run.
5. A failed audit reservation cancels nothing.
6. The member's history shows the plain notice, and the turn closes as canceled.
7. A run that already finished gets `finished`, and the audit outcome is `refused`.
8. The Activity page shows Stop only with `can_stop`, and only on a running or lost bot.

## Audit phase correction — 2026-10-25, parts 1 and 2

Status: Contract reviewed in an internal merge request and implemented.
This section records the implementation contract.
The required tests below must pass before merge.
It corrects the legacy default-failed rule in `activity_stop` and the blanket unknown result in `take_control`.
The earlier outcome rules remain in force except where this section explicitly replaces that rule.

### Scope and exclusions

The scope is proof of a failure before cancellation can change state and an honest unknown result when the commit is not known.
It includes a shared host-side audit receipt and tests that use the real eligibility refusal.
It does not add a reply field, wire status, stored outcome, schema, maker result, or automatic retry.
The existing `stopped`, `stopping`, and `finished` replies stay unchanged.
The repeated Stop residual and the other-reason end residual stay unchanged.
Queue PostgreSQL work, stored-end read cleanup, renaming, frontend work, flags, live fixtures, and deployment are outside this section.

### Why the earlier rule is wrong

`WorkspaceAdmission.transaction` calls the database commit before `WorkspaceAdmission.cancel` calls `committed`.
A commit can take effect and then raise, or an interrupt can occur before the callback.
The missing `committed` report is not proof that the queue did not change.
This section replaces every default-failed rule based only on that missing report.
An observed row or `in_transaction` value also does not identify which request made a change.
The caller must not use a later queue read to make a maker result.

The new `attempting` callback supplies a separate phase guarantee.
The queue calls it after the existing argument, owner, attribution, and eligibility checks succeed.
It calls it before the cancellation workspace lock, cancellation transaction, or target-state mutation path starts.
Queue construction can make existing schema and index metadata transactions before this point.
Those transactions do not cancel the target.
Every target-state mutation path in `WorkspaceAdmission.cancel` must pass this point.
The chat wrapper forwards the callbacks without replacing the existing identity recheck.
A failure proven to leave through an earlier guard can record `failed`.
This proof uses the checked call ordering and its tests, not callback absence from an arbitrary or legacy callee.
Once `attempting` is observed, an error without a complete commit report is `unknown`.
This rule is conservative for lock refusal and rollback before commit.
It does not claim those failures changed the target.
This slice does not add a commit hook to the general transaction context.
A commit report is positive evidence only.
A normal return that omits a required report is a protocol failure and records `unknown`.

### Closed internal call contract

The importable Protocol is in `workspaces/cancellation_audit.py`.
It defines the internal call shape before the producer and consumers are wired.

```python
from typing import Literal, Protocol

CancelState = Literal['canceled', 'canceling', 'retired']

class Attempting(Protocol):
    def __call__(self) -> None: ...

class Committed(Protocol):
    def __call__(self, state: CancelState, changed: bool, names: bool) -> None: ...

class CancellationQueue(Protocol):
    def cancel(
        self, owner: dict[str, str], turn: str, *,
        participant: bool = False, administrator: bool = False,
        attempting: Attempting | None = None,
        committed: Committed | None = None,
    ) -> CancelState: ...
```

The owner keys and turn identifier keep their existing validation.
The participant and administrator flags remain mutually exclusive.
The callbacks are trusted host callables, not request fields.
Existing callers can omit them.
Existing commit-only callers keep the same positive report and cannot claim no change from its absence.
The audited paths in this slice supply both callbacks.
`ChatCoordinator.cancel` forwards both as internal keyword arguments and keeps its public reply shape.
Its internal call is `cancel(cookie, run, *, strict=False, attempting=None, committed=None, require=None)`.
The trusted optional `require` callback checks the receipt after a normal queue return.
It runs before a content read or host request.
The audited Take control path supplies `receipt.require_committed`.
The callback records `unknown` before it refuses a missing or invalid report.
Unaudited callers can omit it.
`ChatCoordinator.cancel` requires `attempting`, `committed`, and `require` together, or none of them.
A partial set raises `ProviderDenied` after identity validation and before the queue is opened.
`ProviderDenied` is deliberate: this invalid internal shape uses the existing fail-closed refusal path.
It permits no cancellation or host request, and keeps the current client-error mapping.
This is a trusted internal argument guard; plain Cancel supplies none of these callbacks.
The queue validates the optional callbacks before the authorization check.
It calls `attempting()` once after authorization and before the first workspace-lock entry.
It calls `committed(state, changed, names)` once after the transaction returns and before lock release.
It keeps the current return value and triple meanings.
A new callback does not replace a current authorization, owner check, or queue check.

The shared receipt records the attempt phase before any other reporter work.
It records positive commit evidence before it copies or checks the triple.
An incomplete or invalid triple gives no state-specific success claim.
A callback error or interrupt propagates; it must not turn uncertain cancellation into `failed`.
The receipt makes at most one outcome-write attempt and marks that attempt before the write.
It adds no durable state and does not retry an uncertain write.
Each caller still selects its own outcome and owns its existing audit-write error handling.

### Phase and reservation table

| Event | Cancellation knowledge | Audit and effect rule |
| --- | --- | --- |
| Initial identity, owner, or target check refuses before reservation | No cancellation was attempted. | Preserve the existing refusal and write no outcome. |
| Audit is absent in `take_control` | Preserve the existing optional-audit path. | Make no audit call. |
| Audit is absent in `activity_stop` | No cancellation is allowed. | Refuse before the queue action. |
| Reservation raises any exception or interrupt | No cancellation is allowed. | Propagate it and make no outcome call. |
| A real identity or eligibility recheck refuses after reservation and before `attempting` | The verified queue path has not entered its mutation stage. | Record `failed` once and propagate the original refusal. |
| The attempt phase starts, but no complete commit report arrives before an exception or interrupt | A commit may have taken effect. | Record `unknown` once and propagate. |
| A normal return lacks the required callback sequence or a complete valid triple | The internal contract was not met. | Record `unknown` and raise `ProviderDenied` through the existing error path. |
| A complete commit report arrives | The transaction committed. | Apply the caller-specific tables below. |
| A later read shows the row unchanged or changed | That read does not prove this request's outcome. | Do not replace `unknown` from an unacknowledged commit. |

The new `unknown` row explicitly replaces `activity_stop`'s current default `failed` for an attempted but unacknowledged commit.
It does not claim that every error before the commit callback means the transaction failed.

### Queue-exit table after a complete commit report

This table covers queue close and workspace-lock release errors before the host request.
`Exception` and an interrupt outside `Exception` have different existing behavior.

| Queue result or event | `take_control` | `activity_stop` |
| --- | --- | --- |
| Normal queue return | Continue its current strict cancellation path. | Continue its existing state decision. |
| Close or unlock raises `Exception` | Record `unknown` and propagate the original queue error. | Log the error and continue from the acknowledged triple. |
| Close or unlock raises an interrupt; `changed=False` | Record `unknown` and propagate. | Record `refused` and propagate; this Stop has not asked the host. |
| Close or unlock raises an interrupt; `changed=True`, `state='canceled'` | Record `unknown` and propagate. | Record `succeeded` and propagate; the queued turn was canceled by this Stop. |
| Close or unlock raises an interrupt; `changed=True`, `state='canceling'` | Record `unknown` and propagate. | Record `unknown` and propagate; the host stop has not completed. |
| Commit is known but the triple is incomplete or invalid | No narrower outcome is proved. | Record `unknown` and propagate the protocol failure. |

An acknowledged commit followed by `Exception` must not fall into the unacknowledged-commit rule in `activity_stop`.
The state-specific interrupt outcomes keep the accepted 2026-10-24 amendment.

### Normal and host-stage outcome table

| State or event | `take_control` | `activity_stop` |
| --- | --- | --- |
| A normal strict cancellation returns | Keep `succeeded` and the current later `ready`, `absent`, or `pending` result. | Use the rows below. |
| This Stop cancels a queued turn and names the administrator end | Preserve its existing behavior. | `succeeded`; reply `stopped`. |
| This Stop cancels a queued turn but an earlier reason stays | Preserve its existing behavior. | `succeeded`; reply `stopping`. |
| This Stop changes an admitted turn; host stop raises `Exception` | `unknown`; preserve strict propagation. | `unknown`; reply `stopping`. |
| Host stop raises an interrupt | `unknown`; propagate. | `unknown`; propagate. |
| This Stop changes an admitted turn; host stop returns; confirmation finds the administrator end | Preserve normal `succeeded`. | `succeeded`; reply `stopped`. |
| This Stop's host stop returns; another end stays or confirmation raises `Exception` | Preserve the existing post-commit error result if it propagates. | `succeeded`; reply `stopping`. |
| This Stop's host stop returns; confirmation raises an interrupt | Preserve post-commit `unknown` and propagation. | `succeeded`; propagate. |
| A repeated Stop has `changed=False` and asks the host | Preserve the existing take-control behavior. | `unknown`, even if this host request ends the run. |
| A repeat confirms the administrator end | Preserve its existing return. | Reply `stopped`; outcome stays `unknown`. |
| A repeat has another end or failed confirmation | Preserve its existing return or propagation. | Reply `stopping`; outcome stays `unknown`. |
| The run already ended and this Stop changes nothing | Preserve its existing result and audit behavior. | Reply `finished`; outcome `refused`. |

No row adds a stored maker result or changes the closed Stop replies.
For `take_control`, this slice changes a proven failure before cancellation can mutate from `unknown` to `failed`.
It also rejects a normal return with a missing or invalid internal report as `unknown` with `ProviderDenied`.
This is an internal protocol failure; valid producer calls keep the existing replies.
Its existing normal and later-exception outcomes remain as shown.

### Outcome-write failure table

| Write event | `take_control` | `activity_stop` |
| --- | --- | --- |
| Outcome write raises `Exception` after normal cancellation | Preserve propagation of the audit error. | Log it and keep the actual Stop reply. |
| Outcome write raises `Exception` while a cancellation error is propagating | Preserve the current audit-error precedence. | Log it and propagate the original cancellation error. |
| Outcome write raises an interrupt | Preserve propagation of that interrupt. | Preserve propagation of that interrupt. |
| Outcome acknowledgement is lost | Make no retry or second write attempt. | Make no retry or second write attempt. |

An unfinished reservation keeps the existing ADR 0103 unknown interpretation.
The helper must keep these different caller policies.

### Required behavioral tests

1. End the administrator login from the audit reservation callback.
   Run the real queue and its real eligibility check.
   Require one `failed` outcome, unchanged admitted state, no host stop, and the original refusal.
   Do not replace `WorkspaceAdmission.cancel` for this case.
2. Exercise a real take-control identity or eligibility refusal after reservation and before the attempt marker.
   Require one `failed` outcome and no cancellation mutation or host call.
3. Use a private queue connection proxy whose commit performs the real commit and then raises.
   Require no commit callback, a persisted cancellation from a fresh connection, one `unknown` outcome, no host request, and the original error.
   Cover both `Exception` and an interrupt outside `Exception`.
4. Raise before the real commit after the attempt marker.
   Require `unknown` without claiming that the unchanged row proves failure.
5. Raise on queue close or lock release after a complete commit report.
   For `activity_stop`, require `Exception` to log and continue to the host decision.
   Require interrupts to keep the three state-specific outcomes in the queue-exit table.
6. Keep the existing host failure, confirmation failure, queued cancellation, repeated Stop, earlier end, and audit-write failure cases.
   Assert one reservation and at most one outcome-write attempt per action.
7. Prove callback order after argument and eligibility checks and before workspace-lock entry.
   Prove the existing commit triple arrives only after a successful transaction return.
   A malformed or missing report must not produce a state-specific success claim.
8. Keep the exact owner, tenant, standing, and no-audit refusal cases.
   Make no model call and use no live fixture.

These are application guards and audit evidence in trusted host code.
The queue callback contract adds no broker or operating-system boundary.
The implementation tests above prove the real queue refusal and commit-acknowledgement cases in a private test store.
They are not live deployment or isolation qualification.
