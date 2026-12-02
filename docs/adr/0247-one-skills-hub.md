# ADR 0247: One Skills Hub

- Status: Accepted on 2026-11-05 by the product owner
- Date: 2026-11-04
- Decision owners: Product owner, control plane, and security maintainers
- Issue: An internal issue
- Amends: [ADR 0124](0124-verified-skill-libraries-and-bot-selection.md), ADR 0234 (not in this repository), ADR 0241 (not in this repository)

## Scope

This record defines one skills hub for every client.
The hub holds each skill once, and each install pulls it when a member adds or updates it.

This record does not cover these items.

- It does not change company skills or personal skills.
- It does not add automatic updates. A member's click stays manual.
- It does not change how the pinned Hermes hub searches public sources.
- It does not add a Marketplace or a third-party publisher.
- It does not publish a security guarantee.

## Context

`Refresh skills` publishes the seeds of a release into each install.
It needs a release for each skill change, and an operator action on each install.

An install host reads only its own release bucket.
An install has no scanner.
Releases are checked by digest, and they have no signature.
An install does not hold its own calendar version.
A catalog selection pins a revision that is already in the install.

Pinned Hermes 0.21.5 has one index, a scanned local copy, a check that reports an update, and an explicit update (`hermes_cli/skills_hub.py`, `do_check` and `do_update`).

## Decision

### Owner decisions — 2026-11-04

1. One hub serves every client.
2. An install pulls a skill when a member adds it or updates it.
   There is no push and no publish step on each install.
3. The Admin assistant works like other agents.
   They have default skills, and their member can add or remove skills.
4. Work does not wait for an internal issue.

### The hub

The hub is static files under `https://dezk.ai/skills/`.
How the hub is written and served: Dezk Enterprise covers this part; it is not in this repository.

| Path | Content |
| --- | --- |
| `skills/index.json` | Signed list of the latest revision of each published skill |
| `skills/<name>/<revision>.json` | Bundle with all the files of one revision |

The index is an envelope with a key identifier, a payload, and an Ed25519 signature over the payload.
Each index entry holds the digest of its bundle, so the signature covers each bundle.
`workspaces/skill_hub_contract.py` defines the closed shapes.

- An index entry has the name, description, revision, digest, and required compatibility level.
- A bundle has the same fields, the scan verdict, and the files.
- An install refuses an unknown key, a bad signature, a digest that does not match, an oversized file, or a verdict other than `safe`.

The files are public to read, and they hold no client data.
An install uses no credential to read them.

### Signing and the trust root

The publisher of the hub holds the private key.
Dezk Enterprise covers this part; it is not in this repository.
An operations release pins the public keys in code, so the release manifest covers them.
Each entry has a key identifier, so a key can rotate over one release.
With no pinned key or no hub origin, the hub is off and the install shows only its local catalog.
The first key is `hub1`, pinned on 2026-11-04.

The signature is an application guard.
It proves that a holder of the key published the index.
It does not prove that a skill is safe.
The scan is a candidate gate, not a boundary (ADR 0124).

### Publishing

The publisher of the hub publishes the seeds that the build scan passed, and any other revision.
Dezk Enterprise covers this part; it is not in this repository.
A retirement removes the name from the index.
It does not change a copy that an install holds, as a retirement does not change a selection today.

### Compatibility

A skill that needs newer code names a required compatibility level.
Each skill has level 1 until the first skill needs more, and the level is then stored for each revision.
Each release has one `HUB_COMPATIBILITY` constant, which a change raises when skills can depend on it.
An install hides an index entry above its level.
This is simpler than a release number, which an install does not hold.

### Pulling

1. The skill catalog reads the index through a short cache.
   It merges the index with local rows, so a member finds a skill and sees Update available.
2. When a member adds or updates a skill, the trusted web process fetches the bundle.
3. It opens the envelope and checks the bundle.
4. It saves a local immutable `PlatformSkill` revision, or uses one with that digest.
5. The existing selection path selects it.

The fetch uses one configured origin and a bounded size and time.
A member, an agent, and a guest never supply the location.
The member's click is the acceptance.

If the hub cannot be reached, no new skill or update shows.
A selected skill keeps working, because the install holds its copy.

### Default skills

A release carries the first copy of each default assistant skill as a seed.
An assistant then has them with no click and no hub.
A later revision comes from the hub, as for any other skill.

### Amendment: one route — 2026-11-05

The owner reviewed the skills process on 2026-11-05 and chose one route.

1. A person merges a skill change.
2. The publisher of the hub publishes it to the hub. Dezk Enterprise covers this part; it is not in this repository.
3. A member clicks Add or Update.

An install has no skill step.

`Refresh skills` is removed.

Each install holds some skills with no click and no hub.
They are the default assistant skills and the product help guides, named by `RELEASE_SKILLS`.
Since 2026-11-08 (owner decision) the set also holds `agent-todo` and `project-plan`, beside `dashboard`.
A selection and a publisher cycle need a stable identifier for each one, so each is a `PlatformSkill` row and not a read from release files.
Database setup on a new install publishes them.
Each successful activation publishes them from the new release, and a failure there does not fail the activation.
These steps use the build scan, as `refresh_platform_seeds` does, and they keep a retirement.

This amendment has these consequences.

- An install that cannot reach `dezk.ai` has only the `RELEASE_SKILLS` set and the skills that it already copied.
- A skill reaches every install when the hub publishes it.
  Each skill has compatibility level 1 today, so nothing hides a skill that needs newer code.

## Consequences

- A skill can change with no release.
- An install gains one more outbound request, and ADR 0234 changes for it.
- Installs on old releases do not show skills that need newer code.
- A stolen signing key could publish a skill to every install that a member then clicks.
  It could not change a selected skill, and it grants no tool or authority.
- Seeds stay in the repository for defaults.

## Note: a held digest is not an update — 2026-11-06

An install does not offer or copy a hub digest that it already holds in any revision.
The hub's revision numbers cannot rank a hub entry against an install's own numbers.
As a result, a hub that returns to an earlier digest does not move an install back.
A new hub revision with the changed text does that.

## Note: an update has a higher skill version — 2026-11-28

The hub can lag a release.
On a new install, the release seed of `project-plan` had version 1.0.25, and the hub still had version 1.0.24.
The install had never held the hub text, so the note of an internal issue did not stop it, and the catalog offered the older text as an update.
The hub row also replaced the release row in a search, so the release checkout did not find the skill.

An install now offers a hub text of a skill that it holds only when the hub text has a higher version than the newest revision of the install.
The version is the `version` value of the `SKILL.md` frontmatter, or `metadata.version` as in the help guides, as dotted numbers.
The install reads the version of the hub text from its checked bundle once for each digest.
A text with no version, or the same version, is not an update, and the next release brings it.
A hub copy does the same check again before it saves a revision.
A search lists the install's own revision, so a hub row never hides it.
Only the read of the Update check, by exact names, gets the newer hub revision in place of the install's row.
A selection pins its revision, so it stays valid in each case.
This is an application guard.

A skill that is not held yet shows as before.
The hub's revision numbers still do not rank anything.
This note does not add a version check to CI.
On 2026-11-28 two seeds have no version.

## Note: the edition gives the hub location — 2026-11-28

The hub at `dezk.ai` publishes skills that need features of one edition only.
That edition gives the hub origin and its pinned keys as a part, and the other edition has no pinned origin or key.
So, as this record says for a release with no pinned key or no origin, that edition reads no hub and shows only its local catalog.
An edition that has its own hub later pins its own origin and key.
This note does not change the hub files or the publication.
The owner decision of 2026-11-28 below replaces this note.

## Note: one hub for each edition, with an edition tag — 2026-11-28

The product owner decided: "We should have a single hub and tag skills as being for the commercial release when necessary."
This decision replaces the note of an internal change above.

- Each edition reads the one hub at `dezk.ai`, with the origin and the key that `workspaces/skill_hub_contract.py` pins.
- A skill that needs a commercial feature has `edition: commercial` under `metadata.dezk` in its `SKILL.md`.
  Every other platform seed has `edition: open`.
- The tag is in the signed bundle, and the index entry does not change.
  The index entry shape is closed, so a new index field would make an older install refuse the whole index.
  An older install ignores an unknown frontmatter key.
- An install of the open edition reads the tag from the checked bundle once for each digest, before it offers the text.
  It offers, lists and copies only a text whose tag is `open`.
  A text with no tag, another tag, or a bundle that it cannot read fails closed.
  A hub copy checks the tag again, in the locked transaction, on the bundle that it saves.
- The commercial edition takes each text, as before.
  It supplies an extension part that accepts each text, and the open edition supplies no such part.
- The version rule of an internal issue does not change.
- A tagged seed raises its version, so the hub publishes it as a new revision.
- The tag is an application guard, not a boundary.
  It does not stop a member who copies the text of a skill by hand.

The publisher of the hub publishes the tags. Dezk Enterprise covers this part; it is not in this repository.
Until then the hub holds only untagged texts, and an open install is offered no hub skill.
A new open skill has the tag `open`, or an open install does not offer it.
This note does not change the hub files, the index shape or the publication.

## Rejected defaults

- Push to each install.
  The owner rejected the extra layers.
- A live read at each skill use.
  A hub outage would stop agents.
- A release number in each skill.
  An install does not hold one.
- The install's TLS connection as the only check.
  A write to the hub folder would then reach every install.

## Open implementation decisions

- The private key file and its rotation steps.
- The cache life of the index.

## Required behavioral tests

- Hub publication: Dezk Enterprise covers this part; it is not in this repository.
- An install adds a hub skill, and the agent reads the same digest.
- An install with no hub connection keeps each selected skill working and shows no update.
- A tampered index, a tampered bundle, an unknown key, and a wrong digest are refused, and no local row is written.
- An entry above the install's compatibility level does not show.
- A retired skill leaves the index, and a selected copy keeps working.
- A member's assistant has its defaults with no hub, removes one, and adds one.
- A skill on an assistant grants no tool, read, or approval.
- A guest cannot make the install fetch another location.

## Amendment: every platform seed is a release skill — 2026-11-10

The owner decided that each install holds every platform seed of its release with no click.
A company that was rebuilt then had only some of the release skills.
Its catalog lacked seven skills that the release checkout reads, until a member copied them from the hub.

`refresh_platform_seeds --release-skills` now publishes every seed of the release that passed the build scan.
The install setup and each activation run it, so a new or rebuilt company holds the whole platform catalog.
The `RELEASE_SKILLS` list is removed.
The flag stays, because the install scripts of each release pass it.
The hub keeps third-party skills and the skills that companies author.
Agents still load only the skills that are selected for them, so a larger catalog does not change a turn.
An operator retirement still stands, and a seed that the build scan refused is still left out.

This amendment does not change how an assistant-only skill is offered, or the hub's own publication.
