# ADR 0124: Verified Platform and Tenant Skill Libraries with Bot Selection

- Status: Accepted on 2026-10-24 by the product owner (status review), with amendments from 2026-10-06 to 2026-11-14; cut to its current rules on 2026-11-19 (an internal issue)
- Date: 2026-10-03
- Decision owners: Product, control plane, model and agent, runtime, and security maintainers

## About this record

This record holds the current rules for the Platform and Company skill libraries, skill publication, and agent skill selection.
On 2026-11-19 each dated amendment was folded into the rule that it changed.
No rule changed.
The record now also names the owner decision of 2026-11-12, which the code applied and no record stated.

Text that later amendments replaced was deleted; Git history keeps it:

- The tenant migration design and its cutover inventory, which [ADR 0125](0125-retire-legacy-company-skills.md) superseded.
- The model-bound verification of 2026-10-08 and `subject_model`, which the "skills on every model" amendment of 2026-10-29 replaced.
- The two sentences on model restriction and on model-bound evidence for the ambient guide, which the same amendment replaced.
- The automatic the former guide skill offer of an internal issue to ordinary agents, which the readable managed catalog of an internal change replaced on 2026-10-28.
- The closed Admin assistant guide wire of an internal issue, which ADR 0241 (not in this repository) replaced for the host assistants.
- The the former guide skill to `dezk-help-admin` name transition of an internal issue, which ended on 2026-11-01.
- The `Refresh skills` action of an internal issue, which the owner removed on 2026-11-05 ([ADR 0247](0247-one-skills-hub.md)).
- The three-scope Skills Hub page with a Hermes scope, which [ADR 0132](0132-curated-skills-hub-customer-discovery.md) and [ADR 0269](0269-one-skills-page.md) replaced.
- Three clauses that the owner withdrew in the status review because they were not built: a company restriction of a Platform entry, administrator selections for tenant-managed agents, and company import from the Hermes hub.

Older text says bot; it means agent.

## Scope

This record covers the Platform library, the Company library, publication of a revision, and the selection of a revision for an agent.
It covers the catalog snapshot that the publisher sends to the content service, and the reads that serve a skill to a model turn.
It amends the automatic company-skill delivery of ADR 0092 and the selection sources of ADR 0122.

It does not change the tool authorization, the guest isolation, the connector approvals, or the skill-declared secret contract.
It does not put skill text into the privileged host prompt, and it does not qualify a plugin as a skill.
It does not cover the hub transport and signing ([ADR 0247](0247-one-skills-hub.md)), the Skills page ([ADR 0269](0269-one-skills-page.md)), the skill index and its discovery guidance ([ADR 0088](0088-governed-skill-distribution-and-promotion.md)), the host assistants' skills (ADR 0241 (not in this repository)), keyword loads (ADR 0270 (not in this repository)), or the help guide maintenance check (ADR 0265 (not in this repository)).

## Context

ADR 0092 served every enabled company skill to every run by a member of its audience.
That grew the model's skill list and preloaded tool hints that the agent did not need.
A static scan does not show that required tools, packages, network access or permissions work on Agent Platform.
The Hermes hub is useful for discovery, but its entries assume different execution environments.
This record lets an agent's owner choose a small set of skills for each agent from curated libraries.

## Current rules

### Libraries and provenance

- The Platform library holds the platform skill revisions of the release.
  Operator curation: Dezk Enterprise covers this part; it is not in this repository.
  An operator never gets a tenant membership through this library.
- The Company library holds revisions that the company's curators manage.
  Curation needs the `CATALOG` capability, which the company administrator and the company owner hold; a security administrator holds it only through the legacy role mapping.
- A Company entry is visible only to eligible members of its own company.
- An entry can come from the Hermes hub, a Platform entry, or files that the company writes.
  Promotion records the source identifier, source revision or digest, attribution, license, stored file digest, curator and review evidence.
- The host stores an immutable bounded copy of the files, so a run never fetches mutable hub content.
- Editing files creates a new revision.
- Each place that creates a revision refuses a bundle that cannot fit in one catalog request: the platform candidate, the hub copy, the seed sync and the company-authored skill.
  The limit is 393,216 bytes less 2,048 bytes; text that JSON escapes counts at its escaped size; the refusal names the size and the limit.
- The skill store still accepts a bundle of up to 256 KiB.

### Lifecycle and publication

- The states are candidate, verified, published and retired.
  Incompatible is a separate result for a target runtime profile.
- A scan by the pinned Hermes scanner is a candidate gate.
  It is an application guard, not a security boundary.
- Each publication needs a `safe` scan verdict.
- A company administrator publishes a company candidate directly, with no qualification evidence (2026-10-29).
- Verification stays available and optional.
  It is a quality check and a compatibility finding for the tested profile, not a security boundary.
- A company administrator verifies company-specific behavior with only authorized company fixtures and grants.
- An image, tool contract, dependency or skill-file change invalidates the affected verification claim until the evidence is renewed.
- Verification evidence records the exact bundle digest, the guest image and tool contract revisions, required executables, packages and host operations, network assumptions, grants, a reproducible synthetic test and its result, the tester, the date, and known limits.
- Evidence can name the models it was tested on in `model_families`.
  The names record the test and do not restrict (2026-10-29).
  The Skills pages show them as "Tested models".
- Skills work on every model.
  A published revision is offered, selected and compiled into the catalog for every member and agent, whatever model the turn uses.
- A published revision with evidence is offered only on the profiles of that evidence.
  A published revision with no evidence is offered on every profile.
- A platform product help guide in `PRODUCT_HELP_GUIDES` with a `safe` scan is offered on every profile, also when its evidence names only another profile, such as the Admin assistant's (owner, 2026-11-12).
- Unverified platform candidates: Dezk Enterprise covers this part; it is not in this repository.
- A direct Hermes attachment that a conversation still holds stays labeled unverified unless that exact bundle and profile passed verification.
- An install holds every platform seed of its release with no click (ADR 0247).
  Hub publication: Dezk Enterprise covers this part; it is not in this repository.
- A published platform revision is accepted for every agent that selected the skill.
- A member's Add or Update click accepts a hub revision for that member's company (ADR 0247).
- Retirement or a security withdrawal blocks affected selections after the current publication reaches the content service.
  A company can retire only its own entry.
- All selection and publication changes use the existing identity, audit and publication rules for privileged configuration changes.
- Only the company's curators see drafts and use the Company mutation controls; other members cannot.

### Selection

- An agent's owner selects an eligible exact revision for an agent that the owner owns.
  The selection stores the scope, the catalog identity, the revision and the digest.
- Selections are bounded by the per-agent limit of ADR 0122 and are unique by skill name within an agent.
- A company administrator sets the audience of a Company entry to everyone or to named active policy teams.
  The audience controls discoverability and selection; it does not put a skill into a run.
- A selected Company revision stays until a member presses Update or removes it.
  A new Company revision does not replace it silently.
  The only exception is the reselect below, when the selected revision no longer exists.
- A selected Platform skill uses its newest published revision (owner, 2026-11-14).
  - The stored selection keeps its exact revision, and the owner check and the repair do not change.
  - The publisher also sends the newest published revision of each selected platform name, when it is newer, under the same member, profile, scan and evidence checks.
    A revision that fails the check is not sent, and the agent keeps its selected revision.
  - The snapshot uses that newest revision for the turn, a read by name and the Skills list, when it is eligible for the turn's profile and tools.
  - The Skills list shows the revision that the agent uses, so it offers no Update for a platform skill that follows.
  - This rule does not cover company skills, hub installs on the computer, or an Update all action for company skills.
- `catalog_skills.view` with the name of a skill that the agent selected reads the revision that the agent uses, as `attached_skills.view` does, and shows `selected: true`.
  When a newer published revision exists and the member can read it, both reads add an `update` field that names both revisions and tells the model to ask the member to press Update.
- `catalog_skills.view` with the name of a skill that the agent did not select reads the newest readable revision, the same revision that the skill index lists.
- When a selected revision no longer exists, the page selects the current revision again, once for each agent and skill, with the owner-checked selection action.
  It does not replace a revision that still exists.
- The content service marks a selection unavailable only when it read the catalog and that read shows the selection as unavailable.
  When the catalog read or the current node answer fails, the row says that the skill details are temporarily unavailable, and the page selects nothing.
- The host resolves eligibility, publication, compatibility and the current owner at each list and view.
  A retired, disabled, incompatible or newly ineligible selection shows as unavailable and supplies no skill text or preload hint.
- The host never falls back to another skill with the same name.
- A conversation attachment can shadow a selected skill of the same name for that conversation (ADR 0122).
- An owner's private selections do not transfer to a recipient of a shared agent.
  A cross-tenant recipient never receives a source company's private skill.
  A Platform selection reaches another company only after that company's eligibility and compatibility checks pass.

### Effective skills and the readable catalog

- The effective skill list holds the conversation's attachments, the agent's eligible selections, and the agent's personal selections (ADR 0202).
  A personal skill is untrusted workspace content on the agent's computer and is never a catalog entry.
- Unselected catalog entries are not in `attached_skills.list` or `attached_skills.view`.
- Only effective skills contribute bounded tool preload hints under ADR 0119.
  Hints are intersected with the owner's current permissions and executors, and they never grant an operation.
- The publisher also sends the newest visible safe revision of each readable skill, marked `catalog_readable=true`.
  The readable Platform state is `published`.
  A readable Company revision is published and admits the member's active teams.
  A newer retired revision removes the entry, and no older revision is used.
- `catalog_skills.search` takes an optional query of at most 200 characters and an offset from 0 to 256, and it returns at most ten metadata rows and a continuation offset.
- Each search row names the scope, catalog id, exact revision, digest, name, description and verification status.
  Search covers only the current authenticated subject publication.
- `catalog_skills.view` reads one exact readable revision by the scope, catalog id, revision and digest of a search row, or by name as the Selection section states.
  It takes an optional relative `file_path` and byte `offset` under the existing file bounds.
- A documentation read creates no attachment, selection, preload hint or installation, and it does not qualify a skill for execution.
- The content service derives the owner, agent and conversation from the admitted run, and the model never supplies a tenant, member, model or runtime profile.
- Every read checks publication freshness and audience again.
- A missing, expired, foreign, retired, unsafe or conflicting publication supplies no text.
- An unavailable service does not fall back to a public or same-name source.

### The ambient guide marker

- The publisher no longer marks a revision `ambient_guide`, so ordinary agents get no ambient guide row.
  An agent reads the help guides through the readable catalog, as any other skill.
- The content service still accepts the optional marker, with default `false`.
  A true marker is valid only for the platform `dezk-help-admin`, and a scoped `attached_skills.view` with `scope=platform` reads only that marked row.
- The host assistants read their platform skills under ADR 0241.

### Runtime seam

- The trusted adapter derives the tenant, subject and agent from the authenticated channel and the run record.
  Neither the client nor the model supplies a tenant principal to select or read an entry.
- The control plane publishes bounded versioned catalog and eligibility data before a run, and it is never called from a running turn.
- The publication seam carries closed `PublishedSkillRevision` records through the `PublishedSkillCatalog` Protocol.
  A record holds the scope, catalog identity, immutable revision, name, digest, bounded files, audience, lifecycle state, required capabilities and verification-profile identifiers.
  The optional `ambient_guide` and `catalog_readable` markers default to `false` when an older publisher omits them.
- The selection seam carries closed `BotSkillSelection` records with the agent, the catalog scope and identity, the pinned revision and the digest.
- The guest-facing list and view calls carry no tenant or subject selector.
- Unknown fields, duplicate effective names, conflicting digests, an unavailable snapshot or an ineligible revision give a bounded refusal or an unavailable marker with no file content, and they disclose no foreign names or counts.
- A catalog revision and digest identify content and are not authorization.
- During a signed-in selection action, the content service makes one authoring lookup over the peer-authenticated local registry channel.
  The closed request names `tenant`, `subject`, `scope`, `catalog_id`, `revision` and `profile`.
  The closed reply holds the active team identifiers and one exact `PublishedSkillRevision`.
  The registry refuses a draft, retired, foreign, ineligible, digest-conflicting or profile-incompatible revision without its content.
  The content service validates the reply again and pins the revision and digest under its own owner check.
  Until the publisher sends that revision, or the keep below applies, it is unavailable to a model turn.
- After a selection succeeds, the content service keeps the exact resolved revision for at most 100 seconds, the lifetime of the publisher's snapshot.
  - It adds the revision to the subject's snapshot only while the snapshot cannot use it, and only when the subject has a current snapshot.
  - The kept revision replaces the documentation-only entry of the same skill and keeps its readable flag and assistants.
  - A read does not end it early; while the publisher's snapshot holds the revision with a verified profile, that record is used.
  - Each read checks the merged snapshot again.
  - An ambient guide is never kept this way.
- The publisher sends each revision in one request line.
  The content service admits a line of up to 393,216 bytes from the publisher's uid only, and 65,536 bytes from every other caller.
  The socket server reads the peer uid before it reads the line, so the longer limit applies to the publisher alone.
  The publisher leaves out a revision that does not fit, logs its name and revision, and publishes the rest.
- The publication limit is 256 records, and explicit selections come first when it is reached.
- The publisher cache identity includes the readable revision identity, state, digest and verification.

### Owner capabilities and guest executors

- When a selected skill declares required capabilities, the content adapter reads the current node owner's operation set through `SkillCapabilityReader.skill_capabilities(owner) -> tuple[str, ...]` (2026-10-06).
  The owner comes from the authenticated content session or checked run grant, and has exactly the tenant, subject and workspace UUID fields.
  The reader checks the current company binding, matching owner, applied revision, restriction high-water mark and expiry through the `node.owner` call.
  A missing reader supplies no capabilities, and an invalid, conflicting or expired node answer refuses selection or supplies no skill text.
  A skill with no required capabilities stays eligible without a reader.
  The catalog never infers owner operations from a skill's own requirements.
- Selection and each list or view repeat this binding, so a withdrawn operation cannot stay through an earlier selection.
- A requirement that starts with `tool:` names a guest executor and is checked against the trusted launch declaration `skill_runtime_tools`.
  The closed declaration holds only `tool:terminal` and `tool:file`, and the launcher supplies them only when its real `guest_tools` mode is on.
  Missing configuration means no executors, a profile name alone supplies none, and a malformed declaration refuses the service configuration.
  An unknown `tool:` requirement stays incompatible, also when a node operation has its name.
- Other requirements are checked against the owner's current node operations.
  A node operation cannot satisfy an executor requirement, and neither can fabricate the other.
- A failed owner read refuses a skill with mixed requirements, also when the executors are available.
- These checks do not authorize host filesystem access, device access, connectors, browser effects or guest networking.
  Guest tools work in the user workspace.

### Interfaces

- A revision's detail shows its source, verification state, tested models, requirements and limits.
  The Manage view keeps the exact revision, digest and scan label (ADR 0269).
- A detail view shows bounded, escaped skill text and never runs embedded HTML or scripts.
- A deep link never substitutes an object identifier for authorization.
- An unavailable selection stays visible with a repair action.
- Every mutation returns a visible success or refusal.
- Operator console: Dezk Enterprise covers this part; it is not in this repository.

### Claim

The catalog, verification, eligibility, selection, capability and snapshot checks are application guards.
The existing broker and operating-system boundaries still govern effects and guest execution.
A skill stays untrusted content and an untrusted tool result.
Selection or a read grants no file, network, connector, device or publication permission.

## Consequences

An agent's owner chooses a small set of skills for each agent, and the company library does not go to every run.
A published platform revision reaches every agent that selected the platform skill, with no Update click.
Company selections stay pinned until a member updates them.
Unselected entries stay readable as documentation and do not add to the effective list.

## Rejected defaults

- Do not treat a Hermes publisher label or a static scan verdict as proof that a skill works here.
- Do not inject every enabled company or platform skill into every agent.
- Do not move a selected Company revision without a member action.
- Do not let an operator act as a tenant member or read company-private skill files by default.
- Do not copy a company skill into the Platform library without an explicit authorized publication and data review.
- Do not let a selected skill or preload hint grant a tool, connector, network destination or device permission.
- Do not substitute another source when a selected revision is withdrawn.

## Open implementation decisions

- Set the maximum platform library size and the candidate and evidence retention periods.
- Decide whether a company administrator can require a skill on a managed agent that its owner cannot remove.
- Choose a transport that sends a revision larger than one request line in parts.
- Bound the memory that the content service holds for each member's snapshot.

## Required behavioral tests

1. A company administrator cannot change a platform entry.
2. A company administrator publishes a company revision for eligible teams, and a foreign company and an ineligible member see no entry.
3. A candidate with no safe scan cannot be published.
4. A published revision without evidence is offered on every profile and model, and a revision with evidence only on its profiles; a help guide is offered on every profile.
5. An agent's owner selects, updates and removes an eligible revision, and only that revision appears in a later list and view for that agent.
6. A selected platform skill uses its newest eligible published revision; a selected company skill keeps its revision until Update.
7. Unselected entries give no effective list row or preload hint, and their documentation reads qualify nothing.
8. Retirement, team removal, incompatibility and catalog expiry remove a selection's runtime access with no same-name fallback.
9. A failed catalog or node read marks no selection unavailable and moves no selection.
10. A new selection is readable at once, and stays readable for its full keep time across repeated reads.
11. A revision too large for one request line is refused at creation, or left out by the publisher without failing the other revisions.
12. A withdrawn capability or executor makes a requiring skill unavailable, and node operation names cannot satisfy an executor requirement.
13. A company member who is not a curator sees no draft and cannot use the Company mutation controls; a foreign member sees no entry.
14. A shared-agent recipient receives no creator-private or foreign-company skill, and a platform selection only under the recipient's own authority.
