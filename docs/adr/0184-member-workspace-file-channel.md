# ADR 0184: Member workspace file channel

- Status: Superseded by ADR 0185 (not in this repository) on 2026-10-24 by the product owner (status review)
- Date: 2026-10-18
- Decision owners: Host and lifecycle, control plane, and security maintainers
- Issue: An internal issue

## Scope

This record is a pointer to the historical spike contract.
ADR 0185 (not in this repository) replaces it with the owner-only read-only Files product slice.
ADR 0185 keeps the separate host-opened vsock channel, the closed version-1 wire, the owner-bound broker, and audit reservation before guest work.
ADR 0185, [ADR 0186](0186-member-files-upload.md), ADR 0187 (not in this repository), and [ADR 0190](0190-member-files-tree-live.md) decide the open decisions of the spike.
The file broker is the broker boundary, and the path checks are application guards.
This record does not state a current contract.

## History

The full earlier text (not in this repository) keeps the spike contract, its closed wire, and its status review of 2026-10-24.
The spike results (not in this repository) record the evidence.
Note — 2026-10-25, an internal change: the full text moved to `docs/history/` (not in this repository) with a history notice and corrected relative links, and this pointer replaced it.
