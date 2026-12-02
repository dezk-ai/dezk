# ADR 0092: Company-Shared Skills

- Status: Superseded by [ADR 0125](0125-retire-legacy-company-skills.md) on 2026-10-24 by the product owner (status review)
- Date: 2026-09-23
- Decision owners: Product, control plane, runtime, and security maintainers

## Scope

This record is a pointer.
[ADR 0125](0125-retire-legacy-company-skills.md) ends the automatic delivery of the company skill library to runs, without a tenant migration phase.
The registry answers empty, the old change routes answer 404, and the stored rows and revisions stay for recovery.
[ADR 0096](0096-company-plugins.md) company plugins still use the team audience and the registry pattern that this record defined, as ADR 0096 states them.
This record does not authorize serving these rows to a run.

## History

The full earlier text (not in this repository) keeps the company skill library decision and its status review of 2026-10-24.
Note — 2026-10-25, an internal change: the full text moved to `docs/history/` (not in this repository) with a history notice and corrected relative links, and this pointer replaced it.
