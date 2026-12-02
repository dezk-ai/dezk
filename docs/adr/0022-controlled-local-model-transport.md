# ADR 0022: Controlled Local Model Transport

- Status: Superseded by ADR 0200 (not in this repository) on 2026-11-02 by the product owner (an internal issue)
- Date: 2026-09-08
- Decision owners: Product, runtime, identity, and security maintainers

## Scope

This record is a pointer.
ADR 0200 (not in this repository) states that the launcher no longer serves a local Ollama model or another built-in transport.
A company uses only its registered model endpoints.
ADR 0021 (not in this repository) and ADR 0200 state the current model transport contract.
The host-gate quiescence contract (not in this repository) keeps the gate rules that the 2026-10-25 amendment of this record described.
This record does not state a current contract.
It does not bind later work.

## History

The full earlier text (not in this repository) keeps the local Ollama transport decision, its 2026-09-16 applicability note, its 2026-10-25 amendment, and its required tests.
Note — 2026-11-02, an internal change: the owner set the status to Superseded by ADR 0200, the full text moved to `docs/history/` (not in this repository) with a history notice and corrected relative links, and this pointer replaced it.
