# ADR 0281: Dispatch checks that do not wait for each other

- Status: Accepted on 2026-11-09 by the product owner
- Date: 2026-11-09
- Decision owners: Product owner for the target load; host and lifecycle, model and agent, and security maintainers for node dispatch
- Issue: An internal issue
- Implemented: sections 1, 3 and 4 and the pool of section 2 on 2026-11-09; the pool follows the node connection slots, see the implementation notes
- Amended: 2026-11-10 and 2026-11-12, accepted by the product owner; see [Current state of the amendments](#current-state-of-the-amendments)
- Related: [ADR 0056](0056-threaded-content-service.md), ADR 0107 (not in this repository), ADR 0198 (not in this repository), [ADR 0217](0217-zero-net-test-growth.md), [ADR 0262](0262-async-turn-workers.md), ADR 0276 (not in this repository), ADR 0279 (not in this repository)

## Context

The owner set the target load as 1000 active concurrent turns (2026-11-05).
ADR 0276 gives that as about 500 one-round text turns each second.

Stage 4a of `docs/history/results/host-loop-launch-benchmark-results.md` (not in this repository) ran whole text turns on many threads on free-threaded Python.
With 16 tenants and kept connections, the rate stopped at about 30 to 40 text turns each second.
The process used only about 3 of 32 cores.
79% of the thread time waited for node dispatch.

`NodeDispatchService` is served with no thread pool (`service_rpc.serve` with `threads=None`), so it takes one caller at a time.
`dispatch_handle` (`workspaces/node_process_operations.py`) also holds `core.lock` for each request.
A text turn makes 49 `check` requests: 40 from the content effects and 9 from the model session.
Each content effect reads the run again before each delivery step, so that a retired or sealed run stops at once.
One check takes about 0.5 ms of server time.
So the checks of one turn take about 25 ms, and one node gives at most about 39 text turns each second.
That is about 13 times under the target.

The test used the in-memory fixture records for node dispatch.
On PostgreSQL a check is probably slower, so the real limit is probably lower.

### What the lock protects

- `admit` reads the run, reads the node authority, and then writes the run in a second transaction. The lock keeps a second `admit` or a `renew` of the same run out of the gap between the two.
- `renew` and `retire` change the run record. `close` sets `core.db` to `None`.
- `check` and `live` change nothing. A check reads the drain state, the run and the generation seal in one read-only `REPEATABLE READ` transaction. Then it reads the node authority and compares the grant with it.

So the lock orders the writers, and it keeps a reader from seeing a closed service.
Two readers do not need to wait for each other.

## Decision

### 1. A shared lock for reads and an exclusive lock for writes

`check` and `live` take the dispatch lock shared.
`admit`, `renew`, `retire` and `close` take it exclusive.
A writer waits for the readers that hold the lock, and new readers wait while a writer waits.
So a stream of checks cannot hold back a `renew` or a `retire`.

### 2. A pooled dispatch server

The dispatch socket is served on a pool of 8 threads, as the content service (ADR 0056) and the node authority reader are.
The caller identity check stays first, before the lock.
The pool size is a constant in `node_world_runtime.py`, and the build measures 8 and 16.

### 3. One read transaction for each thread

The dispatch records give each thread its own transaction, with the `ThreadTransactions` mixin that `ConcurrentContentRecords` uses.
The connection bound of the node process role grows by the pool size.

### 4. What does not change

- Each check still reads the current run record and the current node authority. Nothing is cached.
- A check returns the state before a write or after it, never a mix of the two: the exclusive lock and the one read transaction give this. (Since the 2026-11-10 amendment the one-statement snapshot gives it, not the lock.)
- The number of checks for each turn, the callers, the refusals and the wire shape stay the same.
- `admit`, `renew` and `retire` stay in one order on one node.

## Current state of the amendments

- Status: Accepted by the product owner: items 1 to 3 on 2026-11-10; items 4 to 6 on 2026-11-12, after the first-principles review of database access (not in this repository) and the review of the code and checks of one turn (not in this repository) (decisions G and H).
- The security maintainers review each build before it merges.
- This section replaces six amendments of 2026-11-10 and 2026-11-12; the decisions do not change.
  It changes section 1 of the decision: `admit`, `renew` and `retire` no longer take the dispatch lock exclusive.
- The measurements and their contexts are in stage 4c of the host loop benchmark results (not in this repository).

### 1. Checks do not wait for writers (2026-11-10)

1. `check` and `live` take the dispatch lock shared, and they do not wait for `admit`, `renew` or `retire`.
2. `admit`, `renew` and `retire` also take the lock shared, so that `close` waits for them.
3. `close` and `generation.describe` take the lock exclusive. Multi-host fleet and generation operations: Dezk Enterprise covers this part; it is not in this repository.
   They wait for the checks and the writers, and new checks wait for them.

A check reads the run state in one statement, in one snapshot.
So a check that runs at the same time as a write returns the state before the write or after it, never a mix.
The snapshot gives this, not the lock.
The next check after a committed retire refuses.
`retire` returns without waiting for the checks that are running, so a check that started before the retire committed can still return the old grant after `retire` returned.

### 2. A writer lock for each workspace and for each run (2026-11-10)

1. `admit` and `renew` order on a lock for each workspace owner (the canonical owner of the claim).
   Writes of different owners do not wait for each other.
2. `admit`, `renew` and `retire` also order on a lock for each run.
   A writer that holds two locks takes the owner lock first and then the run lock.

These orders make the conflicting writes safe.
Two `admit` calls of one owner: the second sees the first and refuses ("stale or occupied").
Two `renew` calls of one run: the second sees the new grant and gives it as a retry.
An `admit` that retires the earlier runs of its owner is ordered with a `renew` of those runs.
A `retire` of a run that has no row yet writes a retired row (a tombstone); the run lock makes an `admit` of that run complete first, and the `retire` then ends it.
The locks are application guards in one process, not a security boundary.

### 3. Dispatch writes share the configuration row lock (2026-11-10)

1. The dispatch `admit`, `renew` and `retire` lock the configuration row of the store `FOR SHARE`, so they do not wait for each other in PostgreSQL.
2. Every other node process write transaction keeps `FOR UPDATE`: the node authority writes and a configuration change.
   Each of them waits for the dispatch writes that hold the row, and the dispatch writes wait for it.
3. A renewal that updates no row is refused.
4. Before the row lock, each write transaction takes a transaction advisory lock on one fixed key of the store (`PostgreSQLNodeProcessRecords.writer_key`).
   A dispatch write takes it shared (`pg_advisory_xact_lock_shared`), and every other write takes it exclusive (`pg_advisory_xact_lock`).
   A row lock has no queue, so with the row lock alone a stream of dispatch writes could keep a `FOR UPDATE` writer waiting until its `statement_timeout`.
   An advisory lock queues a new shared request behind a waiting exclusive one, so the writer's `lock_timeout` bounds its wait.
   The row lock stays, so an update of the configuration row from outside the service still waits.

The advisory lock is an application guard for order and fairness, not a security boundary.
An advisory key needs no table rights, so any role that can connect can hold it; the node process writers then are refused at their `lock_timeout`, and no write is wrong.
The row lock stays the lock that needs table rights. ADR 0276 has the same property for its tenant keys.

### 4. Dispatch state in memory with write-through (2026-11-12)

1. The node dispatch service keeps its runs and their renewals in memory, and writes through to PostgreSQL only what a restart needs.
2. A dispatch check reads memory, not the database.
3. A renewal does not write a row each time.
4. The admit insert, the restriction mark and the rollback state stay durable and synchronous.
5. A restart retires every run, so no run depends on a renewal row.

The change in code follows in its own merge request of an internal issue and is measured on the bench.

### 5. One node authority read for an admit and a renew (2026-11-12, decision H)

1. An `admit` reads the node authority once, before its write transaction, and makes the grant from that read.
2. A `renew` reads the node authority once, before its write transaction.
3. Neither reads the node authority again after its commit.
   That read found only a change that came during the `admit` or the `renew` itself; a later change is found by the run's next check, which no effect can go around.
4. A retried `admit` still compares its stored grant with the node authority, because it makes no new grant.
5. Each check of a run reads the node authority, as before.

A login that ends during an `admit` gets a grant, and the run's first check refuses that grant before any effect.
An `admit` reads only those runs of its owner that can change it: a run that is not retired, and a run of another generation.
These checks are application guards, not security boundaries.

### 6. A retired run row is deleted after 32 days (2026-11-12, decision G, option 1)

1. A run row gets its retired time (`retired_at`) when it retires. The first time stays.
2. The dispatch service deletes a retired run 32 days after that time, in batches of 512 and at most 8 batches in one minute, after a retire.
3. The database refuses to delete a run that is not retired, one with no retired time, and one that retired less than 32 days ago (`node_guard_runs_delete`).
4. The database refuses a change of a retired time, and a retired time on a run that is not retired.
5. A run that retired before this amendment gets the time of the first purge that sees it.

A retired run row is the fence against a second admit of its run.
A replayed admit can succeed only while the login of its claim is current; the longest login is the standing authority of a routine, 31 days, and a member's sign-in is at most 30 days.
So the table holds the runs of the last 32 days: at 500 turns for each second about 1.4 billion rows, which the purge of 4,096 rows for each minute cannot keep up with.
A claim with its own time, which an admit refuses when it is old, lets the retention be about one hour; that is a change of a closed wire shape, and an internal issue holds it.
Amendment 7 replaces items 2 and 3 of this decision: the time is one hour, and the claim shape does not change.
The delete guard is a database constraint on the dispatch role; it is not a security boundary against the schema owner.

### 7. A retired run row is deleted after one hour (2026-11-19)

1. A new grant needs a run deadline after the current time and at most `MAX_RUN_SECONDS` (900 seconds) after it.
   Before this amendment, a deadline that had passed was refused only through the grant lifetime check.
2. The dispatch service deletes a retired run one hour after it retired (`RUN_RETENTION_SECONDS`).
   The service refuses to start when this time is less than `MAX_RUN_SECONDS` and 30 minutes.
3. Migration `node_process` 0004 changes the delete guard (`node_guard_runs_delete`) to one hour.

An `admit` that finds a run row answers from that row: an exact retry gets its stored grant, and a retired run stays retired.
An `admit` that finds no run row makes a new grant, and item 1 refuses it when its deadline has passed.
The controller sets the deadline of an `admit` before it sends the `admit`, and the dispatch service gives the run its retired time after the `admit`.
So a replayed `admit` has a deadline at most 900 seconds after the run row was written, and the row stays for one hour after it retired.
The 30-minute margin covers a step of the wall clock and a clock difference between the controller and the dispatch service.

The run deadline is the time of the claim that asked for.
The controller already sets it, and the `admit` request already carries it, so the closed shape of a claim does not change.
A controller that makes a new `admit` with a new deadline for an old run is not a replay; the controller is trusted to make an `admit`, and the queue of the controller admits a turn only once (`state='queued'` to `'admitted'`).

A consequence: an `admit` of an owner's earlier generation is refused by a newer run row of that owner only while that row exists.
The controller's own generation check ("Host generation regressed") and the generation seals stay.
The deadline check is an application guard; the delete guard is a database constraint on the dispatch role, not a security boundary against the schema owner.

### Required tests of the amendments

- `test_live_by_message_follows_the_run_and_is_a_reader_question` (item 1): a `retire` completes while two checks hold the lock, a later check refuses, the two checks return the run as it was before the retire, and `close` waits for the checks.
- `test_admit_and_renew_have_one_record_and_exact_retry` (item 2): a `renew` held in its node authority read does not delay an `admit` of another workspace, and a second `renew` of the same run waits and then gets the grant of the first.
- `test_lost_admission_and_renewal_replies_do_not_duplicate` (item 2): a `retire` of a run whose `admit` is held waits, and then ends the admitted run.
- `test_queries_require_checked_transactions_and_fixed_page_bounds` (item 3): a write transaction blocks both `FOR UPDATE` and `FOR SHARE`, a dispatch write blocks `FOR UPDATE` but not `FOR SHARE`, a read-only transaction cannot be shared, and a new shared request of the advisory lock waits behind a waiting `FOR UPDATE` writer.
- `test_seal_is_per_group_and_has_immutable_command` (item 3): a real dispatch `retire` completes while a shared write is held.
- `test_run_retirement_and_spent_tombstone_cannot_rearm` (item 3): a renewal of a retired run updates no row and says so.
- `test_run_retirement_and_spent_tombstone_cannot_rearm` (amendment 7): the database deletes a run that retired two hours ago and keeps one that retired now.
- `test_lost_admission_and_renewal_replies_do_not_duplicate` (amendment 7): after its retired row is deleted, an `admit` of the run with a deadline that has passed is refused.

### Not covered by the amendments

- The node authority document cycle, and the node authority reads of the content service (decision F).

## Implementation notes

- `SharedLock` in `workspaces/synchronized.py` is the dispatch lock. `dispatch_handle` takes it shared for `check` and `live`, and exclusive for every other action. `close` takes it exclusive. (The 2026-11-10 amendments change this: `admit`, `renew` and `retire` take it shared; `admit` and `renew` order on the lock of their workspace owner, and `admit` and `retire` on the lock of the run.)
- The describe action already takes the lock with a 2 second deadline. It takes it exclusive, as before.
- The dispatch pool has `DISPATCH_THREADS` (8) threads at most, and at most one for each slot of the node connection budget. An install with the 2 slots of today runs 2 threads. More node slots for existing installs are a separate change.
- `ConcurrentNodeProcessRecords` gives each dispatch thread its own PostgreSQL transaction. `ThreadTransactions` moved from the content records to `workspaces/runtime_postgresql_records.py`.
- The fixture node records keep their one lock, but each thread has its own transaction flag.
- The row lock amendment of 2026-11-10 locks the configuration row `FOR SHARE` in a dispatch write and `FOR UPDATE` in every other write, after the store's advisory lock (`PostgreSQLNodeProcessRecords.writer_key`).
- Stage 4b of the same results file measured the built change with the fixture records.

## Expected rate

With 8 threads, the dispatch checks could take about 8 times the present rate, about 300 text turns each second for one node.
The node authority reader is the next pool: 49 reads of about 0.33 ms on 8 threads is about 490 text turns each second.
Stage 3e estimates about 250 text turns each second for the content writes of all tenants together.
These numbers are estimates from stage 4a, not measurements of the built change.
The build must measure the rate again with the dispatch records on PostgreSQL.

## Security

The shared lock is an application guard, not a security boundary.
The caller identity check and the controller identity check of each action do not change.
A check that runs at the same time as a `retire` can return the grant as it was before the retire.
The present service gives the same result when the check is the request before the retire.
The next check after the retire refuses, as now.
Revocation takes no longer than now, because every fence still reads the current records.

## Consequences

- Checks no longer wait for each other, so a turn waits less for dispatch when many turns run.
- The dispatch process uses more database connections.
- The lock has two modes, so its tests must show the order of a writer and the readers.

## What this does not cover

- Fewer checks for each turn. Each fence stops a retired run before a write, so a change there is a separate security decision.
- A cache of the node authority read or of the check result.
- More than one dispatch service for each node.
- The async turn workers of ADR 0262.
- Tool turns and room turns.

## Rejected alternatives

- Keep the check result for a short time. This makes revocation slower, and the fences exist to stop a retired run at once.
- Remove the lock from `check`. A check could then read `core.db` while `close` sets it to `None`. The shared lock costs little and keeps that order.
- One dispatch service for each tenant. Many tenants share a node (ADR 0107), and the writes of one node must stay in one order.

## Required tests

The change adds no tests net of the tests it removes (ADR 0217).
It extends the existing dispatch tests:

- Two checks of different runs overlap in time.
- A `retire` waits for a check that holds the lock, and the next check of that run refuses.
- A check that starts while a writer waits runs after the writer.
- A check after `close` refuses.

Each test must fail without the change and pass with it.
