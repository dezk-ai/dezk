# ADR 0125: Retire Legacy Company Skills

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-03
- Decision owners: Product, control plane, model and agent, and security maintainers
- Supersedes: [ADR 0092](0092-company-shared-skills.md), by the product owner decision of 2026-10-24 (an internal issue)

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Table disposition amendment — 2026-10-26

The scoped ADR 0210 amendment (not in this repository) supersedes this record's storage-retention requirement for CompanySkill and TenantSkillMigration.
Their current tables and model declarations can be removed through a new normal Django migration.
Keep curated legacy provenance and its lifecycle, and applied migrations.
The old delivery, authoring and cutover paths remain unavailable.
The retention statements below describe the earlier disposition.
This amendment authorizes no live migration or recovery-artifact deletion.

## Status review — 2026-10-24

The product owner accepted this record because legacy company skill delivery has ended.
The add, update, and enable routes answer 404, the registry answers empty, and only attachments and selected exact catalog revisions reach a turn.
This record supersedes [ADR 0092](0092-company-shared-skills.md) (batch 2, answer 11).

## Scope

This record ends support for the pre-catalog company skill library.
It supersedes the automatic delivery and tenant migration phase in ADR 0092 and ADR 0124.
It does not change Hermes conversation attachments, guest-installed skills, plugins, or the authorization of any tool.

## Context

The old company library delivers every enabled skill to every eligible member's bots.
Its static scan does not establish compatibility with Agent Platform.
The Skills Hub now has verified, published platform and company revisions that a bot owner selects explicitly.
Keeping both paths presents two meanings of a company skill and adds irrelevant instructions to model turns.

## Decision

The host serves only conversation attachments and eligible exact revisions selected for the current bot.
It never lists, reads, or preloads a pre-catalog company skill during a model turn.
The customer Skills Hub shows only curated company revisions and no legacy migration controls.
The old company skill authoring and enablement endpoints no longer accept mutations.
An administrator may stage tenant-authored text in the curated Company catalog after the host scanner checks it.
The staged candidate requires separate synthetic verification and publication before bot selection.
The old company skill rows remain stored for operational recovery.
Their enabled flags have no effect on model turns.
There is no tenant cutover operation or compatibility interval.
Existing bot selections of verified revisions remain pinned and continue through their current eligibility checks.
The trusted runtime derives tenant, subject, and bot from the authenticated channel and run record.
The catalog and selection checks are application guards.
The existing broker and operating-system boundaries continue to govern effects and guest execution.

## Consequences

An old company skill that was never verified and selected is unavailable to bots after deployment.
Administrators must publish a verified company revision before owners can select it.
The old rows remain available to operators for a deliberate recovery procedure.
The Skills Hub has one company skill model with an exact revision and evidence.

## Rejected defaults

- Do not silently copy an old company skill into the verified library.
- Do not mark an old static scan as a passed compatibility test.
- Do not use an old enabled flag as authority to expose skill text.

## Open implementation decisions

The retention period for dormant old rows will follow the repository's data retention policy.

## Required behavioral tests

1. A member with an enabled old company skill sees no old row in the Skills Hub or bot skill list.
2. A model turn cannot list, view, or preload an old company skill even when its old row remains enabled.
3. The old company skill add, update, and enable routes refuse mutations.
4. A published verified company revision selected by a bot owner remains available only to that bot and an eligible member.
5. A foreign tenant cannot discover an old row or a curated company revision.

## Retired code cleanup — 2026-10-24

Remove the retired authoring helper and obsolete live-check mode.
Keep the dormant models, tables and audit registration under the retention rule above.
The retained CompanySkill model refuses ordinary save and validation calls.
TenantSkillMigration remains historical marker storage; this slice adds no model-level write guard to it.
Existing curated revisions with legacy provenance retain their verification, publication and withdrawal lifecycle.
New staging cannot select an old CompanySkill source.
Ordinary model insertion also refuses new curated revisions that claim legacy provenance.
The guard permits the lifecycle of existing historical revisions.
Dormant legacy audiences are historical references and do not block group retirement.
Group retirement keeps the inactive Team row and its identifier, so those references remain stored.
This clarifies ADR 0083 for the retired library only; current curated, connector, plugin and network dependencies still block removal.
Any deliberate recovery must check current audience eligibility before a new curated revision can be published.
Recovery cannot reactivate the old delivery path or use its enabled flag as authority.
This is an application guard, not a database write boundary.
It does not restrict historical migrations or authorize a new runtime delivery path.
Table deletion is a separate change after deployed data readiness and the required retention amendment are resolved.
No destructive migration is included in this code cleanup.
A fresh database alone does not waive the current row-retention contract.

Removing the mode does not change catalog verification, recipient selection or approvals.
No live check is run by this work.

The legacy-source creation check is an application guard in normal validation and save hooks.
Direct bulk_create, QuerySet.update and raw SQL do not call those hooks and are outside this guard.
The supported staging API still rejects old sources independently.
Out-of-band database deletion or driver failure remains a database error; it is not converted to an input-validation error.
