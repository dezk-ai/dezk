# ADR 0113: Member VM Recovery

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-26
- Decision owners: Product, runtime, and security maintainers

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because member Repair, Reset, and Restart are built.
Until 2026-11-12 another record had this number; it is now ADR 0285.
Cite this record by its file link.
The actions are in the Computers drawer, not the account page.
Amendment, 2026-11-21 (an internal issue): the actions are under Manage computer, in the Computer tab of the agent panel.
The member types `REPAIR` or `RESET` to confirm those actions; the Restart form fills in `RESTART`.
The API checks the mode name as the confirmation for all three actions.
An internal change moves the scripts that compose this path.

## Scope

This record adds a member-facing path to the existing repair and reset operations.
It does not add workspace deletion, provider logout, backup restoration, or a guarantee that a remote website invalidates its sessions.

## Context

ADR 0010 defines a full reset that retires the old disk generation and creates a fresh one.
ADR 0055 defines offline system repair that preserves verified home data.
The host has these operations, but the app offers neither to a member.

## Decision

The account page offers Repair system and Reset computer as distinct actions.
Repair replaces the writable system layer while preserving verified home data.
Reset removes guest files, installed software, browser profiles, and guest-local bot state.
Neither action removes platform conversation history, connector grants, audit records, or company settings.
Scheduled routines and queued platform turns remain and may use the new VM after maintenance.
The UI names these effects and requires an explicit confirmation for reset.
The member can select only the workspace derived from their authenticated active membership.
The client supplies no tenant, subject, workspace, generation, or disk identifier.
The trusted web adapter sends a closed command with a stable request identifier and member-derived owner to the host over a private authenticated channel.
The host checks the exact current owner, current generation, exclusive admission, and the audit reservation before changing storage.
An active bot turn or desktop window refuses the request as busy.
The host fences an idle running generation before repair or reset.
The host returns completed, failed, unresolved, or busy without claiming that an uncertain effect rolled back.
Retrying the same command resumes its exact durable operation.
The host reconciles a retained command after a lost browser response or controller restart.
The app reports the host result and permits a later retry or recovery check.
After completion, a later bot turn or desktop opening boots from the resulting generation.

The web owner check, confirmation, command validation, and exclusive admission are application guards.
Firecracker and host resource fencing use their existing operating-system boundaries.
This record does not qualify a deployment or publish a new security guarantee.

## Consequences

Reset is a destructive member action and must not be hidden behind a generic restart label.
Repair can fail when home data is incompatible or cannot be verified.
The app may show a busy or unresolved state while the host reconciles a prior operation.

## Rejected defaults

- Silently selecting repair or reset from a vague Reinstall button.
- Letting a client name a workspace or generation.
- Treating a closed browser tab as proof that a lifecycle command stopped.
- Claiming that removing local browser cookies signs out remote websites.

## Open implementation decisions

The first UI may require the member to release an active desktop or wait for a bot turn.
The exact duration and presentation of progress remain implementation choices.

## Required behavioral tests

1. The member can repair and reset only their own selected workspace.
2. A forged owner or stale command cannot select another workspace or generation.
3. Reset requires explicit confirmation and rotates the disk generation after fencing.
4. Repair preserves verified home data and replaces the writable system layer.
5. An active desktop, bot turn, or unavailable audit service denies before destructive change.
6. A lost response and exact retry converge on one outcome without attaching the prior generation.
7. The app shows busy, failed, and unresolved outcomes without reporting success.

## Member restart amendment — 2026-10-16

The Computers pane also offers Restart computer.
The member confirms that open apps close and unsaved work can be lost.
Restart preserves the existing disk, installed software, files, and browser profiles.
It does not repair, reset, or restore storage.
An active desktop or bot channel refuses restart as busy.
The member must release the desktop and wait for active turns first.
The same private command accepts `mode=restart` and `confirmation=RESTART`.
All other command and result fields keep their existing closed shape.
The trusted adapter still derives the owner and actor.

The host retains the existing exclusive maintenance claim across stop and boot.
Its durable context records mode, actor, source state, source generation, stopped generation, and disk generation.
The host reserves one stable audit event before stop or boot.
The host gives the outcome fields `owner`, `actor` and `command` to the audit sink.
Restart finishes with `outcome=created` only after verified boot.
Reset finishes with `outcome=retired`.
It fences the prior running generation and confirms resource retirement before boot.
It calls current preparation and ordinary disk boot with a command derived from the maintenance command.
That boot installs a new generation and its current network policy.
A fenced network generation never reopens.
An asleep computer starts through the same preparation path.

The admission call `complete_restart(claim, started)` releases only the exact maintenance claim.
The trusted `started` callback returns the independently verified running generation or denies.
The callback checks the derived boot command, preserved disk generation, running resources, and predecessor retirement.
The queue checks the current generation and absence of desktop and bot channels.
It retains the exact context and result as a command receipt.
An exact retry returns the receipt and never restarts a later generation.
A different actor or conflicting context denies.
A lost audit or boot reply leaves the command reserved until its exact outcome is checked.
The host reconciles retained restart commands after a controller restart.
The UI reports completion only after the host confirms the successor is running.
It shows progress, busy, and uncertain outcomes without claiming success.

These admission and command checks are application guards.
Existing process and network fencing remain operating-system controls.
This amendment does not add automatic restart after a policy change or qualify a deployment.
Required tests cover disk preservation, fresh generation, stopped startup, busy channels, owner swaps, unavailable audit, lost replies, controller reconciliation, and replay after a later boot.

## Stopped maintenance completion — 2026-10-19

This amendment corrects the reset admission checkpoint and adds a failed restart result.
It does not authorize automatic disk repair.
The maintenance reservation uses the provider journal revision.
The idle admission checkpoint uses the last independently fenced guest generation.
These values can differ after reset, because a journal revision need not start a guest.

`complete_reset(claim, stopped)` releases the exact reset claim.
`fail_restart(claim, stopped)` releases the exact failed restart claim.
The `MaintenanceStopped` protocol takes the retained claim and returns the idle admission generation.
The trusted callback checks the exact command, stopped journal, resulting disk generation, and independent predecessor fencing.
A failed restart also proves retirement of the exact derived boot generation.
The queue checks the owner, context, reservation, absence of channels, and current provider revision.
The idle generation must be nonnegative and less than that provider revision.
The queue stores the context and terminal status in a command receipt before release.
An exact retry returns that status and cannot act on a later generation.
An invalid callback or conflicting command leaves the claim reserved.

The reset audit must finish as retired before release.
The failed restart audit must finish as failed before release.
An uncertain audit result retains the claim.
A restart whose exact boot is left starting can fence that boot through the ordinary provider stop method.
A different boot command, disk generation, or uncertain fencing result refuses completion.
The host never reports a failed boot as a successful restart.
These are application guards that use the existing audit broker and operating-system fencing controls.

Before a writable disk mapping is returned, the host checks its block read-only flag.
An unexpected read-only mapping is closed and refused before guest start.
The host does not make a protected disk writable as part of normal boot.

Required tests cover reset followed by desktop and bot admission, reset before first boot, failed boot fencing, failed audit replies, restart receipts, foreign claims, and an unexpected read-only mapping.
A real microVM check must also boot, complete chat, stop, and boot again.

## Member feedback — 2026-10-21

The product owner reported on 2026-10-21 that "Restart computer gives zero feedback".
This amendment changes only how the member page shows a restart, a repair, or a reset.
It does not change the request, the reply, the typed confirmations, or the command retry rules.

When the member chooses an action, the action button shows as pressed.
Its confirmation shows directly below the buttons, scrolls into view, and receives focus.
For a restart, focus goes to the Restart now button.
For a repair or a reset, focus goes to the typed confirmation field.

While the request runs, a progress block shows the action name, an elapsed time, and the usual duration.
The progress block has a pulse mark, which stops under `prefers-reduced-motion`.
The action buttons and the confirmation are disabled until the reply.
The computer status under Manage computer and the Files status mark show the action as it runs.
That state comes only from the request that this page sent.
The drawer reads the existing read-only computer state again every 5 s during the request and once after it.

A completed request shows a success message and, where the desktop is available, an Open its desktop button.
A failed request shows its message as an alert.
An unconfirmed, busy, or unresolved reply shows a retry message, and Retry same request sends the same command again.

These are presentation changes in the client.
They are not an application guard, a broker boundary, or an operating-system boundary.
The host admission and the command checks above stay the only enforcement.

Required tests cover focus on the confirmation, a slow request with the elapsed time, success, failure, and retry messages, reduced motion, phone width, and contrast in the six colour schemes.

## Stopped maintenance generation in PostgreSQL — 2026-10-31

This amendment applies the 2026-10-19 stopped maintenance completion to the PostgreSQL controller store (an internal issue).
It does not change the fencing proof, the receipt, the audit order, or the admission checks above.
It does not change the SQLite controller store, because an internal change removed SQLite controller admission.

The `controller_execution.preserve_workspaces` trigger refused every decrease of a `workspaces` row generation.
A reset, or a failed restart, stores the last fenced generation, and that value can be lower than the reserved journal revision.
So the completion failed closed, and the repair claim stayed reserved.
A monotonic value is not correct.
Desktop and bot admission compare the row with the last fenced generation, so a higher row refuses every later admission.

Migration `controller_execution.0006_stopped_maintenance_generation` replaces the trigger function.
The function still refuses a change of store, workspace or owner.
It accepts a lower generation only when all of these conditions are true:

- The old row holds a repair slot (`kind` is `repair`).
- The new row has no slot and no kind.
- No repair claim exists for that workspace and command.
- A repair release receipt exists for that workspace, command and owner.
- The current transaction inserted that receipt.
- The receipt names the new generation.
- The receipt has the status `completed` or `failed`.

Only `WorkspaceAdmission._complete_stopped_maintenance` writes this shape.
A plain repair release keeps the generation and writes no status.
A restart completion stores a higher generation.
A receipt from an earlier transaction does not permit a decrease.
Every other decrease still refuses.

This keeps fencing safe for these reasons.
The queue checks the trusted fencing callback, the owner, the context and the provider revision before it writes.
The same transaction writes the receipt, deletes the claim and lowers the row.
The trigger checks those writes in that transaction, so a lower generation cannot appear without its exact proof.
The trigger is a database guard and an application guard.
It is not a broker boundary or an operating-system boundary.

The migration changes the controller catalog fingerprint.
A runtime process checks the fingerprint at its first transaction.
A runtime with the earlier fingerprint refuses the migrated schema, and a runtime with the new fingerprint refuses the earlier schema.
Apply the migration and the release together while the controller is stopped.
The root selected controller marker also records the catalog fingerprint.
A host marker that names the reviewed earlier fingerprint, and that matches the selection in every other field, is replaced once with the current fingerprint.
The runtime replaces it only after it verifies the migrated catalog with the current fingerprint.
A marker with any other difference still refuses.

