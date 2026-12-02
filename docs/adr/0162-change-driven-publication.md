# ADR 0162: Change-driven publication

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-14
- Decision owners: Control plane and security maintainers
- Builds on: ADR 0067 (not in this repository), ADR 0107 (not in this repository), and ADR 0159 (not in this repository).
- Tracking issue: An internal issue.
- Related: Internal issues.

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because the trigger change log, the PostgreSQL `LISTEN authority_change` driver, batched renewals, the fingerprint sweep, the node wake socket, and the session-store change records are built.
The 2026-10-15 amendment lets SQLite read the change log about every 900 milliseconds, not every second.
The 2026-10-22 amendment adds `django_session` update records from `tenancy/session_store.py`, and the delete trigger stays.
The PostgreSQL move an internal change that "Not covered" names is closed.
Move the stores, and an internal issue can reduce the room stage.

## Scope

This record changes how the control-plane publisher finds work.
The database records each change to a publication source.
The publisher reads those records and works only on the companies that changed.
On PostgreSQL a notification wakes the publisher.
This record keeps every fail-closed check.
It does not change what the node receives, the document or lease lifetimes, or any authorization rule.

## Context

The publisher runs a cycle every 5 s.
Each cycle does work for every company, whether or not a source changed.
After these changes the idle test install sends about 9,700 queries a minute for 13 companies and about 35 members.
The node poll costs about 7 queries every 2 s for each company.
The ADR 0159 fingerprint costs one large query for each company in each cycle.
Lease renewal, rooms, schedules and the skill catalog also run in each cycle.
This cost grows with the number of companies.
At 1,000 companies it would be hundreds of thousands of queries a minute.
On PostgreSQL each query is a round trip to a shared server (an internal issue).
The product owner decided on 2026-10-14 that idle cost must not depend on the number of companies.

## Decision

### Change log

A new table `publication_authoritychange` records changes.
Each row has an increasing id, a company, a source name and a time.
The table is append-only.
The publisher removes rows after it has processed them and they are one hour old.

A database trigger on each source table adds a row on each insert, update and delete.
The triggers also record bulk updates and direct SQL.
On PostgreSQL the same trigger sends `pg_notify('authority_change', <company>)`.
PostgreSQL delivers a notification only when its transaction commits.

The source tables are the tables in `SOURCES` in `publication/node_sources.py`, and `PlatformSkill` and `TenantSkillRevision`.
A table without a company column finds the company in the trigger.
A change to a table with no company, such as `PlatformSkill`, records a row for all companies.

The triggers ignore the columns that the publisher writes.
These are the lease columns of `DesktopEligibility`, and `node_revision` and `pending_barrier_revision` of `TenantAuthority`.
The publication output tables have no trigger.
Thus the publisher does not wake itself.

The `django_session` table has a trigger on delete only.
The web server updates sessions on many requests.
The idle and absolute sign-in limits stay time limits that the publisher calculates from the session.

One Python list defines each trigger: the table, the company expression and the ignored columns.
A migration creates the triggers from this list, with SQL for SQLite and for PostgreSQL.

### Publisher loop

The publisher keeps a cursor: the last change id that it processed.
When it wakes, one query reads the changes after the cursor.
The publisher then does the existing work for each changed company only.

On PostgreSQL the publisher keeps one connection that runs `LISTEN authority_change`.
A notification wakes the publisher.
A notification is only a signal; the change table is the record.
On SQLite the publisher reads the change table every second.

For each company the publisher keeps the next time limit of its sources.
These are the limits that ADR 0159 calculates, such as the end of a group membership and the sign-in limits.
The publisher wakes at the earliest limit and works on that company.

At start, after a lost connection, and every 60 s, the publisher reads the change table from its cursor.
Thus a lost notification delays a change by 60 s at most.

### Renewals

Node documents and sign-in leases have a lifetime of 30 s.
The publisher renews them in batches.
In each cycle one query finds the documents and leases that are due.
A small fixed number of queries reads their restriction marks and sessions.
The publisher signs the renewals in memory and writes them in one statement.
The number of queries for each cycle does not depend on the number of companies.

### Node poll

The publisher process answers the node poll on a thread.
After each publication or renewal the publisher keeps the document in memory.
The poll answers from memory when no new change affects the company and no time limit has passed.
In all other conditions the poll does the complete check that it does now.

### Stages that depend on the content service

The room stage uses the change log for its rooms, room members and room bots.
It keeps its resend every 60 s.
Room turns, schedules and skill references come from the content service.
The publisher keeps one request for each of them in each cycle.
The skill catalog reads skill references within its 50 s window, not in each cycle.

### Safety net

If the publisher cannot read the change log, it treats every company as changed.
If a build fails, the publisher refuses the document, as it does now.

A sweep compares the ADR 0159 fingerprint of each company once every 5 minutes.
The sweep spreads the companies over that time.
A difference causes a publication and a log line that names the source.
Thus a missing trigger is found in operation.

A guard test traces the tables that the publisher reads in a full build, a poll check, a lease refresh, the room stage and the skill catalog.
The test fails if a traced table has no trigger.

Settings and environment values do not change while the process runs.
A change to them needs a restart.

### Relation to ADR 0159

The fingerprint leaves the cycle and the poll.
ADR 0159 keeps the fingerprint for the sweep, its table list and its time limits.

## Claim discipline

The change log, the sweep and the poll answer from memory are parts of an application guard.
They are not a security boundary.
They must not let a document pass that the complete check would refuse.
This record does not claim a security guarantee.

## Consequences

An idle system costs a few queries in each cycle, for any number of companies.
A change reaches the publisher within about one second on PostgreSQL.
On SQLite it reaches the publisher within about one to two seconds.
Each new source table must have a trigger, or the guard test fails.
CI must run the PostgreSQL triggers and notifications in a PostgreSQL job.
This job also tests the PostgreSQL form of the ADR 0159 fingerprint query.

## Tests

- A change to each source table makes one change row and a publication at the next wake.
- A write by the publisher to an ignored column makes no change row.
- A restriction reaches the next poll.
- A lost notification is found by the read every 60 s.
- A time limit that passes, such as the end of a membership or a sign-in limit, causes a rebuild or a revocation with no write.
- A missing trigger fails the guard test, and the sweep finds it.
- An error when the publisher reads the change log causes a full build.
- The cost of an idle cycle stays the same for 1, 10 and 50 companies.

## Not covered

- The move of the test install to PostgreSQL (an internal issue).
- A signal from the content service for room turns, schedules and skill references.
- A change to the document lifetime, the lease lifetime or the node poll interval.
- Logical replication or an external event bus.
- A security qualification.

## Change log implementation, 2026-10-14

Step 2 adds the table and triggers before the publisher uses them.
The trigger list is fixed for migration 0017.
A later schema change needs a migration that replaces the affected triggers.
A source update records both its old company and its new company when they differ.
A source update with no changed column makes no record.
On SQLite the update trigger uses a `WHEN` condition.
On PostgreSQL the combined trigger checks the same condition in its function.
An empty notification payload means that the change affects all companies.
The table records that case with a NULL company.

A PostgreSQL sequence assigns an id before the transaction commits.
A lower id can thus become visible after a higher id.
Pruning accepts the exact processed ids and keeps each row for at least one hour.
A high cursor alone does not permit removal of a lower id.
The publisher loop must also account for transactions that commit in this order.
The change table is not an audit record or an authorization source.
This step does not change the running publisher loop or its query count.

## Publisher loop implementation, 2026-10-14

The host driver has three calls: `step() -> None`, `wait() -> None` and `close() -> None`.
`step` finds work and publishes it through the existing company stages.
`wait` waits for a notification or the next timer.
`close` releases the listener connection.
The legacy publisher keeps its five-second cycle.

A PostgreSQL change-log read uses its own short transaction.
It takes a `SHARE` lock on the change table before it reads rows after the cursor.
This lock waits for earlier log inserts to commit or roll back.
It blocks new log inserts until the read ends.
The read thus cannot advance past an insert that is still uncommitted.
The lock has a one-second timeout.
The publisher releases it before it runs any publication or external call.
SQLite has one writer and needs no additional table lock.
Each read returns at most 10,000 records.

The cursor marks records copied into pending company work.
A failed company stays pending and is retried after five seconds.
Its last failure remains visible on idle ticks until a publication succeeds.
A failed initial publication thus cannot create the host readiness marker.
A new record for that company permits an earlier retry.
A process restart starts with a full publication, not a saved cursor.
Only old records whose company work succeeded can be removed.
A global record stays while any company work is pending.

The listener connects before the first read.
A notification is only a wake signal.
A new listener connection causes a full publication and a change-log read.
A read error causes a full source build for all known companies.
The existing node poll still checks its database sources.
No publication error permits stale authority or changes an expiry.

Step 4 retains the five-second maintenance pass for renewals and content-service state.
Source time limits can cause an earlier pass for one company.
Step 5 replaces the per-company renewal work with batches.
The fingerprint remains in its current path until step 8.
This slice does not establish the final idle query target.

The concurrent fix added a one-second node publication pass in the same host launcher.
This driver replaces that pass with source-change and time-limit work.
It keeps the withdrawal budget and the existing checked node fetch.
The authoring regression still disables an attachment after publication and observes its removal at the simulated two-second node poll.
The legacy and incomplete configurations keep their five-second full-cycle cadence.
The explicit `publish_nodes` helper keeps its audited outbox ordering and company failure scope.
This change does not qualify live withdrawal timing.

## Batched renewal implementation, 2026-10-14

Step 5 shares the source reads for unchanged eligibility and node renewals.
The company content stages run before the shared refresh, as they did before this change.
A failure in those stages excludes that company from the batch.
A failed batch returns to the existing company publication path.
One company failure does not stop another company.

The shared source set contains the locked eligibilities, sessions, schedule authorities and room-turn authorities.
It also contains the current room participants, published eligibility revisions and tenant restriction marks.
The existing source check functions read this set instead of repeating queries for each row.
A missing or conflicting source fails the same check.
A changed eligibility payload keeps the existing audit path.
Only an unchanged published payload permits a bulk eligibility renewal without a new audit event.
Superseded renewal records are removed within the same transaction.

A node renewal must have current full-build evidence under ADR 0159.
Its source time limit must still be in the future.
It uses the same candidate assembly and final source checks as an individual renewal.
The candidate must renew the stored document without a semantic change.
The publisher locks the publication rows after the tenant authority rows and checks that their bytes did not change.
It writes the complete documents and tenant revisions in bulk.
It retains each document's audit event.
The process updates its cache evidence only after the batch writes complete.
Each cache entry names the document hash, so a later outer rollback cannot authorize different stored bytes.

The document and eligibility lifetimes remain 30 seconds.
The shared writes can use more than one SQL statement when a backend parameter limit requires it.
The source fingerprints still run per company until step 8.
The content stages and the full maintenance pass remain until their later steps.
This step does not establish the final idle query target or qualify a security boundary.

## Node poll contract, 2026-10-15

The host passes the publisher's `node_poll_cache` to `NodePublicationService` as `cache`.
The cache implements `NodePollReader.get(node, tenant, world, *, epoch=None) -> bytes | None`.
The existing `DatabaseService` wrapper still recycles stale thread-local connections before and after each call.
The node, world and optional launch-company epoch come from trusted host configuration.
The request can name a company only on the existing authenticated host interface.
The service checks the peer uid and the closed request shape before it reads the cache.
A cache miss uses the existing binding resolution and checked database fetch.
No caller can put a document or company assignment into the cache.

The publisher process owns the cache and shares it with the poll thread.
It stores complete checked documents after successful company publication commits.
A commit callback carries a cache version, so a later invalidation also cancels a queued cache write.
A rollback cannot install uncommitted document evidence.
A lock protects each cache operation and no database call runs under that lock.
A source record removes affected entries before publication starts.
A global record removes all entries.
A notification suspends memory answers until the change-log read completes.
A read or listener error, reconnect, driver exception, or driver close removes all entries.
An unread change-log tail also suspends memory answers.
The publisher reads the log again after publication before it permits memory answers.
Thus a change that commits during publication cannot be hidden by the new cache entry.

The cache time limit is the first source, document or session time limit.
A monotonic limit also prevents clock rollback from extending this evidence.
A separate health limit ends after one second or at the next required log read or maintenance pass, whichever comes first.
The driver wakes at least once each second to renew this health evidence.
An idle PostgreSQL heartbeat needs no database query.
A stalled driver thus returns to the checked database path.
A failed company has no memory answer until a later successful publication.
Companies removed from the served set also lose their cache entries.
A new trigger records each change to `WorldAssignment`.
This table is also a fingerprint source.
The existing migration 0017 trigger registry stays fixed.

### Relation to accepted ADR 0159

ADR 0159 reads the fingerprint in each poll and observes a committed source change in that call.
This step replaces that synchronous poll read with the change-log evidence specified by ADR 0162.
This is an explicit change to that accepted decision, not a claim of identical observation times.
A source change becomes visible to memory answers when the publisher observes its change record or notification.
SQLite observes it through the one-second read.
PostgreSQL uses the notification and the catch-up read.
A memory answer can precede a concurrent committed change that the driver has not observed.
An idle heartbeat does not prove that no notification was lost.
The catch-up read remains necessary.
The health limit detects a stalled driver, not a lost notification.
The source and document deadlines still apply while a change is in transit.
The existing restriction and withdrawal timing budgets remain required tests.
The source checks remain application guards and this record does not claim a security guarantee.
This step does not remove the publisher fingerprints or change the content-stage cadence.
It does not cover live deployment or live timing qualification.

## Content-stage cadence implementation, 2026-10-15

Step 7 gives room and skill-catalog stages a change-log clock for each company.
This clock applies only while the node-mode change driver is in use.
Direct cycles and the legacy publisher retain their full source checks.
A direct full cycle also clears retained stage evidence before it runs.
A change to a room, room member, room bot, user or membership makes the next company pass read its room metadata.
A global change also clears the stage clocks.
An unchanged room set is read again at its 60-second resend time.
A failed read or send leaves the stage due for retry.
The clocks use monotonic time.

The publisher reads each global standing list once in a cycle and filters it by company in the existing checks.
Schedules and room turns keep separate lists.
A failed list read is shared as a failure for the rest of that cycle and retried in the next cycle.
Companies that do not need the failed room-turn list continue normally.
One database query finds the companies with room-turn authority history for the cycle.
The wire requests and replies remain unchanged.

A company with an unchanged catalog has no catalog work before its next 50-second check.
Each subject's exact reference list is read from the content service at most once in that window.
A database source change or source time limit causes current eligibility checks against the retained reference list.
A missing, retired, foreign, unverified or newly ineligible revision is still omitted.
A reference list from a failed or invalid read is not used as fresh evidence.
A new content-service selection waits for the next reference read, as the asynchronous authoring contract permits.
The existing reserve, commit, audit completion and confirmation order stays unchanged.
A failed member remains due for retry and does not stop another member.
Full source recovery clears stage clocks and retained reference lists.
Removed companies and inactive subjects lose retained reference lists.

Stage deadlines are included in the driver's next wake time.
The 60-second room resend and 50-second catalog refresh thus do not wait for the next maintenance pass.
This step does not add a content-service signal or change a catalog snapshot lifetime.
It does not remove the publisher fingerprint, establish the final idle query target or cover live deployment.
The source and publication checks are application guards and do not qualify a security boundary.

## Fingerprint sweep implementation, 2026-10-15

Step 8 removes fingerprint reads from unchanged work in the node-mode change driver.
The individual publisher and the shared renewal batch use the same observed source evidence.
Each entry names its binding, complete document hash and source time limits.
An observed company change removes that company's evidence before publication.
A global change removes all evidence.
A failed log read, reconnect or driver close also removes the evidence.
A direct cycle clears this driver evidence and retains its existing complete source path.

A full source build reads one fingerprint before assembly.
This read establishes the sweep baseline and the raw source time limits.
It is not repeated in an unchanged maintenance pass or renewal batch.
A failed baseline read permits only the existing complete build and creates no reusable evidence.
The baseline includes platform and company skill revisions, so the sweep also detects a missing catalog trigger.
Each source has a separate digest for the diagnostic log.
The log contains the company and source names, not row values.

Each company has a stable phase in a 300-second interval.
A phase comes from the company id and uses monotonic time.
The first sweep is due within 300 seconds of the full build.
The loop includes the next sweep in its wake timers.
An unchanged sweep extends evidence for at most 300 seconds.
It does not extend the original source or compiled-policy time limit.
A source time limit has both a wall-clock limit and a fixed monotonic limit.
A sweep mismatch removes evidence and makes the company publication due at that wake.
It also makes its room and catalog metadata due.
A sweep read error has the same effect and retries after five seconds.
A failed complete build cannot restore evidence.

The driven time limit excludes the renewable eligibility lease column.
The renewal batch still checks each eligibility and its source before it extends that lease.
The node document and each session retain their existing expiry checks.
Absolute login limits, session limits and all other source and compiled-policy limits remain in force.
New full-build evidence becomes usable only after its transaction commits.
A version check cancels a delayed callback after invalidation or company removal.
A rollback cannot install a later source deadline, even when the stored document bytes did not change.
Renewal evidence also names the exact stored bytes, so a rolled-back renewal fails the hash check.

### Relation to accepted ADR 0159

Unchanged driven work now relies on observed changes instead of a synchronous fingerprint read.
This explicitly replaces that part of ADR 0159 for the change driver.
A missing trigger can therefore remain undetected until the safety sweep.
The source coverage guard and the existing withdrawal budgets remain required.
The complete database poll fallback also no longer reads or retains a fingerprint.
It checks the document against all its current sources on each call.
Only the publisher's shared memory cache supplies the normal poll fast path.
Direct publisher calls outside the change driver retain the ADR 0159 fingerprint path.

This step does not establish a final idle query rate.
The source evidence and sweep are application guards.
They do not qualify a security boundary or change a publication lifetime.

## Unchanged maintenance implementation, 2026-10-15

The live load check found that the five-second pass still selected every company.
This implementation separates shared maintenance from changed-company work.
The internal call is `maintain(tenants, pending, *, renew) -> set[str]`.
It returns the companies that need the complete publication path.
A callback error removes source and poll evidence and requires complete company publication.
The host driver interface does not change.

Maintenance reads the global standing lists and compares each company's entries in memory.
A changed list, missing source evidence or refused renewal selects the company for complete work.
Unchanged maintenance keeps existing memory poll entries.
The existing shared source checks and bulk writes renew healthy companies.
The driver reads its change log after maintenance before it renews poll health evidence.
Renewed poll bytes become usable only after commit.

The content-stage clocks have their own monotonic wake timer.
A room resend reuses the last complete room payload while source evidence remains current.
A catalog refresh still reads exact references in its 50-second window.
It reuses validated membership and skill data only when the reference list and profile are equal and the company has current source evidence.
This replaces step 7's database validation on each unchanged catalog refresh.
The reference RPC window remains 50 seconds.
Source changes, source deadlines, sweep mismatches and recovery remove this retained data.
A new or invalid reference list uses the complete validation path.
The audit and confirmation order stays unchanged.

No pending effect is skipped because its source document is unchanged.
This work does not change authorization, publication lifetimes, the host interface or an operating-system boundary.
These controls are application guards.
Live load and withdrawal timing remain acceptance gates.

## Poll health scheduling, 2026-10-15

The live idle check found database fallbacks after shared maintenance was deployed.
A deterministic concurrent poll test reproduces a gap at the health deadline.
The driver starts a source read or company selection when the previous health evidence ends.
Even a short successful check thus requires checked database polls while it runs.
The ordinary 200-millisecond retry wait can also pass the next required health check.

The driver now begins scheduled log reads, maintenance and heartbeats 100 milliseconds before their health limit.
The existing health limit stays at one second or the next required log read or maintenance time, whichever comes first.
The lead time changes when a check starts; it does not extend health evidence.
The retry wait floor cannot cross the early health wake time.
A slow check still loses the previous health evidence at its original deadline.
A source, document or session deadline still refuses expired memory answers.
A source time limit is not treated as passed before its actual time.
The SQLite driver can read the change log about every 900 milliseconds instead of every second.
A PostgreSQL idle heartbeat still needs no query.
These checks are application guards.
This change does not qualify a security boundary or alter an authority lifetime.

## Due renewal selection, 2026-10-15

The complete idle trace shows repeated eligibility source reads before leases need renewal.
The change driver now calls `refresh_eligibilities(..., due_only=True)` only for companies with current unchanged-source evidence.
A shared query first checks for live leases whose `valid_until` is less than `now + renew_below`.
If none are due, the call reads no session payload and opens no write transaction.
If leases are due, the existing locked source checks and audit rules apply to those leases only.
The locked selection repeats the due filter and reads tenant authority only for its selected companies.
An equal cutoff remains not due, as in the existing renewal rule.
Direct and legacy callers keep the default complete source checks for every live lease.

A source record, passed source limit, changed standing list or missing proof still selects complete company work.
This change does not use a due date as proof that a source is current.
A source change that arrives during maintenance is still observed by the post-work change-log read.
The source checks remain application guards.

For driven node renewal, one shared query still reads and validates the exact stored document bytes on every maintenance pass.
This check detects missing, changed or rolled-back bytes even when the remembered document is not due.
An unchanged pass with no due candidate opens no write transaction and reads no node source batch.
A due candidate enters the existing eligibility-first lock order.
The locked document bytes must still match the selected bytes before a write.
The driver proof must still be current after candidate assembly.
A concurrent document write or an expired proof refuses the renewal.
Direct node-renewal calls keep their candidate and source reads in one transaction.
Source batches remain local to their own transaction.
They are not shared across eligibility and node transactions.
Document and lease lifetimes, restriction barriers, audit order and poll health limits are unchanged.
This work does not qualify a security boundary or change the host interface.

## Shared metadata timer work, 2026-10-15

The real-clock PostgreSQL check found separate metadata passes for staggered company deadlines.
Each pass required another checked change-log transaction.
The change driver now does timer-based metadata work in its shared five-second maintenance pass.
It refreshes room copies, exact references and catalog snapshots that become due before the next pass.
The cutoff is the start of shared maintenance plus five seconds.
It does not move a source, document, session or health deadline.
A source change still permits immediate company work.

This changes step 7's separate metadata wake timers and its minimum interval between reference reads.
An unchanged reference list can now be read up to five seconds early.
The maximum reference age stays fifty seconds.
The room resend limit stays sixty seconds.
The saved deadlines still start at the actual successful read or send.
The early cutoff applies only to unchanged shared maintenance and is cleared after success or failure.
Direct and legacy cycles keep their existing timer checks.
A failed stage remains due for the next pass.
The driver still reads the change log after shared work before it renews memory poll health.
The source checks, audit order and failure recovery remain application guards.
This change does not cover a node wake signal or qualify a security boundary.

The regressions cover staggered RPC completion times at 1, 10 and 50 companies.
They use the driver's wait calculation instead of fixed one-second steps.
Separate real-clock PostgreSQL measurements remain required evidence.

The same check found staggered lease and node-document renewals after metadata passes were combined.
The unchanged driver now uses `coalesce=True` for both renewal batches.
If no lease is due, the lease selector still returns without a write transaction.
If one is due, the locked batch checks all healthy peer leases and renews them together.
If no checked node document is due, node renewal still performs only its stored-byte read.
If one is due, the batch checks and renews the other healthy node documents with it.
This replaces due selection's exclusion of fresh peers when a batch is already required.
It prevents startup timing from creating a separate repeated batch for each company group.
Direct callers keep their existing selection unless they explicitly request this driver option.
Node coalescing requires current driver source evidence.
Eligibility coalescing requires the unchanged-source due selector.
Every selected row still passes the existing locked source checks and restriction barriers.
A lost source follows its existing revocation path.
Each renewal keeps its existing thirty-second lifetime and audit rule.
Tests cover early peer renewal, lost peer sources, equal issue times and a subsequent pass with no write transaction.

## Authenticated node wake contract, 2026-10-15

The private PostgreSQL timing check found that the two-second node poll prevents some sub-second installations.
A new host-local wake signal starts a checked node fetch after publication work.
The two-second recovery poll and every authority lifetime stay unchanged.
This adds a wake path; it does not put a source database in the node runtime.

The host creates a dedicated `wake.sock` beside the node reader socket.
The socket belongs to the fixed node runtime and its configured world.
Its service accepts only the publisher uid supplied by the trusted launcher.
The publisher checks the node service uid with Unix peer credentials.
The closed request is `{"action": "node.wake"}`.
The reply is `true` only after the service schedules a refresh.
The reply does not acknowledge installation.
The request cannot name a company, owner, run, revision or document.
It wakes the fixed node's existing served-company set.
The internal seam is `NodeWakeTarget.request() -> None` in `workspaces/node_wake.py`.
The node event implements that seam.
The publisher sender also exposes `request()` and coalesces pending signals on one worker.
No database call or node fetch runs in the wake request handler.

The publisher schedules a signal only after a publication or renewal commits and its driver finishes post-work change-log handling.
An outer rollback schedules no signal.
A source change observed during publication retains the existing invalidation checks.
The signal never carries authority and never permits an unchecked memory answer.
The node fetches through its existing authenticated publication source.
Installation, source refusal, expiry, restriction barriers and applied receipts keep their existing checks.
A successful wake reply alone cannot satisfy a publication barrier.

The sender bounds each RPC to half a second and does not block the publisher driver.
A failed, refused, unavailable or lost wake grants no authority.
A failure leaves the normal poll as recovery and a later signal can try again.
Repeated signals use one pending event, not an unbounded queue.
A signal during a fetch remains pending for the next fetch.
Shutdown wakes the waiting node loop so it can stop.
Configurations without the new optional host wiring keep their existing periodic refresh.

Required tests cover peer and closed-shape refusal, coalescing, signals during refresh, prompt shutdown and recovery polling after signal loss.
Publisher tests cover commit ordering, rollback and a source change during publication.
Real PostgreSQL trials must bracket actual node installation at all previously failing source-commit phases.
The complete idle query count must remain independent of the new wake request count.
These controls are application guards.
This contract does not qualify an operating-system boundary, physical network withdrawal or hostile-peer isolation.

## Login session changes, 2026-10-22

This amendment changes the "Change log" rule for `django_session`.
The delete trigger stays.
The session engine `tenancy/session_store.py` now records some updates in the change log.
It records an update only for a session that a live `DesktopEligibility` names.
It records the update when a value that `source_is_current` reads changes.
These values are the user, the password hash, `company_membership`, `desktop_epoch`, `auth_at`, `auth_method` and the expiry.
It also records an update when the activity stamp `auth_seen` moves earlier or is removed.
It does not record an update that only moves `auth_seen` later or encodes the data again.
The engine writes the change row and, on PostgreSQL, the notification in the transaction of the session write.
A rollback removes both.
The engine reads the stored session row under a row lock before it writes, so the comparison is exact.

The ADR 0159 fingerprint now compares the session key, the expiry and the same values.
It does not compare the encoded session data.
The idle and absolute time limits still come from the complete stamps.
Every lease renewal still reads the complete session.

Before this change the sweep reported `source=session` after most sign-ins and page activity on a test install on 2026-10-22.
The cause was the session write that follows each authorization and the activity stamp.
These writes did not change publication, but the raw data differed from the build's baseline.
A real in-place change, such as a concurrent request that writes an older copy of the session, waited for the next lease renewal or the sweep.
It now reaches the publisher at the next wake.

A sign-in on a new session key was already published at the next wake by the eligibility trigger.
Tests in `publication/test_session_publication.py` cover a sign-in after an idle end, sign-out, page activity, a sign-in again on the same key, an older copy written over the session, an earlier activity stamp and a rollback.

This amendment is an application guard.
It does not change a lease, document or sweep lifetime, or an authorization rule.
It does not cover session writes that bypass the session engine, such as direct SQL.
Each lease renewal still reads them, and the sweep finds a change to a compared value.

## Publication-local hostname compilation, 2026-10-25

A complete company publication can compile identical hostname sources for many subjects.
The compiler call remains `compile_hostname_policy(source: dict) -> dict`.
A build can reuse a fresh compiler result only for an identical complete source.
The key is the canonical complete source, including `evaluated_at` and `expires_at`.
The map exists only within one `NodeNetworkPublisher.publish()` call.
It contains no authority evidence and is not used across builds.
Each member still calls `generation_policy_source` with its own current team applicability.
Each member still receives its own subject authority binding.

The existing per-subject retained result takes precedence.
If its semantic source matches and its expiry is still in the future, that subject keeps that result.
A fresh result for a different subject cannot extend the retained result's earlier expiry.
Only a subject without a valid retained result can read the publication-local map.
A miss calls the existing compiler and records its result only after success.
Each chosen policy still contributes its own expiry to the source bound.
The existing complete candidate and fresh post-audit source checks remain unchanged.

| Event | Result |
| --- | --- |
| Invalid subject or source | The existing failure propagates. |
| Valid per-subject retained result | Keep that result and its earlier expiry. |
| Identical complete source already compiled in this build | Reuse that fresh result. |
| Different complete source or time fields | Compile separately. |
| Compiler refusal | Propagate the refusal and record no reusable result. |
| Candidate, source or audit refusal | Keep the existing transaction failure and cache invalidation behavior. |
| A later build | Start with an empty publication-local map. |

Tests must compare complete published policy bytes with independent compilation.
They must cover distinct team sources, time fields, retained earlier expiry, compiler failure, and a later build.
This optimization is an application guard implementation detail.
It does not change the one-second health, five-second maintenance, or restriction timing bounds.
It does not qualify live timing, a broker boundary, or an operating-system boundary.

## Test cohort amendment, 2026-10-29

An internal issue records the owner decision to cut the slowest tests.
The driver and renewal cost regressions in `publication.test_idle_maintenance` and `publication.test_renewals` now use cohorts of 1, 5 and 20 companies instead of 1, 10 and 50.
A cost that grows with each company still changes the query count between the cohorts, so the check still finds it.
The other cohort tests of this record keep 1, 10 and 50 companies.
This amendment does not change a publication contract or a timing bound.

## Skill catalog on its own thread, 2026-11-08

The owner chose this option on 2026-11-08.
In a test, 16 parallel member page reads filled the content service.
The skill catalog stage sends one content request for each revision, and each request waited for a content slot.
The stage took 34 s, and the publisher cycle took 40 s.
Node documents and sign-in leases live 30 s, and this cycle renews them, so the documents lapsed.
Every node read of the company was then refused, member page reads failed, and a running computer was lost.

With node authority, the publisher now sends the skill catalog from its own worker thread.
The loop asks the worker for a company and continues; the worker keeps only the newest request for each company.
The request carries the loop's metadata flags of that moment, so the catalog cadence is the same as before.
The worker keeps its own stage name, so the cycle timings stay those of the loop.
The standing schedule and room lists stay in the loop, because node documents depend on them.

The skill catalog grants no authority, and the content service's copy expires on its own.
A late catalog therefore only delays new skills; it never extends a lease.
This amendment does not change a lease lifetime, a document, or a restriction rule.
