# ADR 0262: Async Turn Workers With One Pool for Each Tenant

- Status: Accepted on 2026-11-05 by the product owner, as the direction of an internal issue
- Date: 2026-11-05
- Decision owners: Product owner, model and agent lane
- Issue: An internal issue
- Builds on: [ADR 0243](0243-agentic-loop-on-the-host.md)

## Scope

This record replaces one worker process for each turn with async workers.
It sets the end state, its rules and the order of the work.
It does not cover the guest, the computer lifecycle or provider rate limits.
It does not start the work: the rollout of ADR 0243 comes first.

## Context

ADR 0243 runs each turn in the host loop, in a new process that exits with the turn.
A turn waits for the model for most of its life, so most of these processes sleep.

The scripted benchmark of an internal change measured this on a 32-core host:

- The broker, ledger and audit reach about 340 turns a second, so they are not the first limit.
- A new sleeping worker uses about 45 MB, and a forked one about 5 MB. These are floors, because these workers ran no turn.
- A process with 200 turns and a 2 s model wait had a p50 of 8.1 s, because its service calls block the event loop.

`respond_v2` has about 70 synchronous calls to other services, and none is awaited.
Of these, 36 are authority checks, so database calls are not the only blocking calls.

## Decision

### 1. No blocking call in the turn path

An async worker makes no blocking call to a database or a service on its event loop.
This covers authority, ledger, audit, content, policy and credential calls.

### 2. One pool for each tenant

Each tenant has its own worker pool, and a pool serves only that tenant.
A process never holds keys or conversation text of two tenants.
A crash in a pool ends only that tenant's turns.

The owner chose this over a shared pool on 2026-11-05.
A shared pool costs less for many small tenants, and it would put several tenants in one address space.

### 3. Control classification

Each tenant's pool is an operating-system process boundary between tenants.
All pools run under one service account today, so this boundary is process memory and not a user account.
Inside a pool, the separation between members and turns is an application guard.
Today a member's turn has its own process, so this is a weaker boundary between members of one tenant.
This record states that change. It does not claim a security guarantee.

### 4. Failure

A worker that exits ends its turns as failed, and each turn then follows the existing recovery.
A turn that does not stop is ended by the host. A pool does not depend on a turn's good behaviour.

## Order of the work

1. Replace the 0.1 s authority poll while a turn waits for a guest with a signal from the host.
2. Find what takes about 1.7 s in the launcher before a worker starts, and reduce it.
3. Put each outside call behind one async interface. At first it can use a thread pool.
4. Move the stores to async PostgreSQL, the ledger first.
5. Split `respond_v2` into smaller steps during this work.
6. Run many turns in one process for each tenant, and measure with an internal issue.
7. Remove one process for each turn.

A preloaded parent that forks one worker for each turn is a permitted step between these.
It keeps a process for each turn and lowers memory.

## Consequences

- Memory and start cost for a waiting turn fall to a small part of today's.
- A defect in one turn can affect other turns of the same tenant.
- Connection use must fall with the process count, or PostgreSQL backends become the limit.

## Open implementation decisions

- How many pools a large tenant has.
- The exact form of the host signal in step 1.
