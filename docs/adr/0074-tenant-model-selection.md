# ADR 0074: Tenant Model Selection

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-18
- Decision owners: Product, control-plane, and runtime maintainers
- Amended by: ADR 0200 (2026-10-20): no launch default remains; a company without a selection has no model.

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because tenant model selection is built as amended.
ADR 0200 (not in this repository) removed the launch default and the `local`, `a model host`, and `anthropic-direct` transports.
A selection names a registered endpoint, and a company with no selection ends the turn with `no-company-model`.
Selection needs the `MODELS` capability, which the company administrator and company owner roles hold.
Group and per-bot selections are built under ADR 0083 (not in this repository).

## Scope

This record extends ADR 0070 (not in this repository).
It adds an Admin tab to the Settings drawer where a security administrator selects the model transport the tenant's bots answer with and, for the local transport, which pinned resident model.
It makes the runtime follow that selection on the next bot turn without a restart, with the launch flags as the default while the tenant has selected nothing.
It does not add new transports, new resident models, per-user or per-bot model choice, or a model budget.
It does not load a resident model onto the host; the operator still prepares residents.

## Context

The product owner asked on 2026-09-18 for the model settings on the Settings → Admin pane.
Today the transport is a launch flag of the test install (`--model-transport local|a model host|anthropic-direct`) and the local resident is the launcher's `LOCAL_LLM_MODEL`, chosen among the pins in `workspaces/local_model.py` (a Qwen 3.8 and a Gemma 4 resident since 2026-09-18).
Changing either means restarting the world.
ADR 0070 already gives the shell one Settings drawer with per-tab roles and a pattern for runtime-followed tenant records: immutable revisioned rows written by an administrator, read by the runtime through a small registry served as the control plane's identity.
The local profiles and the Ollama transport resolved their pin at import, so one process could serve only one resident.
The model ledger and the audit record the profile version per round, and a ledger lives per run, so nothing pins a profile to a conversation.

## Decision

### An Admin tab, one immutable revision per change

The Settings drawer gains an Admin tab, visible to a security administrator (the role that registers keys).
The tab shows the current selection, or the runtime default when the tenant has selected nothing, and a form with the transport (`default`, `local`, `a model host`, `anthropic-direct`) and the resident model for the local transport, each pin with a short description.
Saving writes a `ModelSelection` row: organization, monotonic revision, transport, resident name, selecting administrator, time.
Rows are never edited or deleted; returning to the launch flags is a revision naming the `default` transport.
The resident name must be one of the pinned names; the transport must be one of the listed values; the server refuses anything else with a message and stores nothing.

### The launcher tells the page what it serves

The launcher exports the transports it can serve and its launch default to the web process.
The page marks a transport the launcher cannot serve as not served, names the launch default, and still saves such a selection, saying that bot turns fail until it changes.
Without that information the page marks nothing and names no default.

### The runtime follows the selection per turn

A model-selection registry, a process running as the control plane's identity, answers one question over one socket: the tenant's current transport and resident, or none.
The model fixture asks it before each turn and builds that turn's worker from the answer: the selected transport and resident, or the launch flags when there is no answer.
The worker configuration names the resident; the local profiles and the Ollama transport take the resident per instance, so the profile version, the request payload, the stream check and the preflight are the selected pin's, and a transport built for one resident refuses a request naming another.
A selection naming a transport the launcher cannot serve (a model host without its environment pins, Anthropic direct without its deployment profile) ends the turn before any worker starts with the fixed diagnostic `model-unavailable`, whose text tells the user to change the selection under Settings, Admin.
A registry that cannot answer ends the turn as any unreachable host service does; the worker never guesses.
A switch between turns shows as a different profile version, which the following rounds give to the audit sink; a turn already running finishes on the model it started with.

### Who may do what

Selection requires an active security administrator, checked in the view and again inside the service.
The selection carries no secret and grants nothing: the Anthropic transport still needs the registered key under ADR 0070 and the a model host transport its launcher-held key.

## Consequences

- A security administrator can move the tenant's bots between the pinned residents, the remote server and Anthropic from the page, and back to the launch default, with effect on the next turn.
- Django gains the `ModelSelection` table; the launcher gains a model-selection registry process beside the model-key registry.
- A launcher started local can serve a model host when its environment carries the pins; a launcher without them fails such a selection closed, per turn, with a fixed text.
- The import-time resident in `workspaces/local_model.py` remains the launcher's default and is what a worker serves when no resident is named.

## Rejected defaults

- Restarting the world to change the model: refused; the owner asked for a page setting.
- Deleting or editing the selection row to return to the default: refused; the rows are an audit trail like the hostname policy revisions, so the default is itself a revision.
- Letting the page refuse a transport the launcher cannot serve: refused; the page may not know what a later launcher serves, so the selection is saved and the turn fails closed with a fixed text.
- A conversation-level model pin: refused; the ledger records the profile per round and nothing today assumes one profile per conversation.
- Per-user or per-bot model choice, and a network administrator role for the tab: deferred; the security administrator already gates keys, and the request was tenant-wide.

## Open implementation decisions

- Whether the page should list which residents are loaded on the host now, which needs the launcher to report the gate's resident state to the web process.
- Whether the selection should also carry a per-tenant output or context budget once a model budget exists.

## Required behavioral tests

1. A security administrator's selection is a new immutable revision with the transport, resident and administrator; a second selection is the next revision; other tenants are unaffected.
2. A network administrator or member sees no Admin tab and every post is refused; a suspended administrator's post is refused.
3. An unpinned resident, a missing resident for the local transport, or an unlisted transport is refused with a message that names the rule, and nothing is stored.
4. The page shows the runtime default when there is no selection, the current selection afterwards, and the launch default and an unserved transport when the launcher reported them.
5. The registry answers the tenant's current selection or none, denies another caller, and refuses a malformed answer or one naming another tenant.
6. With no selection the fixture runs a turn on the launch flags; with a served selection it runs on the selection; with an unserved one the turn ends with `model-unavailable`; after a return to the default the next turn is the launch flags again.
7. The worker configuration's resident selects the profile and the transport for that pin; two turns with different residents carry different profile versions; a profile for one resident is refused on a transport for another.

## Acceptance

On a test install started local with the Qwen resident, a security administrator opens Settings → Admin, sees "Runtime default", selects the Gemma resident, and the next bot turn's audit round names the Gemma profile version; selecting a model host on a launcher without its pins fails the next turn with the fixed text; selecting the runtime default returns the following turn to Qwen.
