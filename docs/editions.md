# Dezk Community Edition and Dezk Enterprise

This document is the public summary of the decision record that divides Dezk into two editions.
That record is not in this repository.
Comments and documents in this repository cite it as `docs/editions.md`, with the number of the decision, for example "docs/editions.md decision 2e".
Each numbered decision below has a heading with that number and a stable anchor, for example `#decision-2e`.
A citation of an amendment or of the owner decisions of a date points at the [Amendments](#amendments) list.

## Scope

This document covers these items:

- the two editions, and what each edition has;
- the two repositories and the direction of their dependency;
- the licence, the contributions and the names;
- the extension points and the registries that an extension uses (`workspaces/extensions.py`);
- the security rules of each edition, and the class of each control.

This document does not cover these items:

- the design of a feature of Dezk Enterprise;
- prices, customers, internal hosts, people or the records of the private tracker;
- the full text of each decision, its history or the private evidence of its reviews;
- the plan of the work and the work that is not released.

It states design rules, not security guarantees.
A control below is an application guard, a broker boundary or an operating-system boundary, and the text says which.

## Decisions

<a id="decision-1"></a>

### Decision 1: Two editions

Dezk Community Edition (short name: Community) is the open edition.
Dezk Enterprise (short name: Enterprise) is the commercial edition.
Enterprise is the same core with the plugins of the `dezk_enterprise` package.

| Area | Community | Enterprise |
| --- | --- | --- |
| Host-driven agent loop, tools, Hermes guest | Yes | Yes |
| Firecracker computers, placement, idle stop and cold start, turn classes | Yes | Yes |
| Computer density: admission by measured use, rest, zram, a shared system image, pressure levels, hibernation (decision 2e) | No | Yes |
| Snapshots, managed wake, restore, computer backup | No | Yes |
| Companies, roles, teams and the cross-tenant rules | Yes, one company by default | Yes |
| Many companies in one install, and the operator views | No | Yes |
| Sign-in with a password and an authenticator | Yes | Yes |
| Single sign-on (OIDC) and SCIM | No | Yes |
| Published apps, rooms, routines, web search, provider host tools, the Admin assistant | Yes | Yes |
| Administrator API keys for an outside MCP client of the Admin assistant | No | Yes |
| Model ledger | Yes | Yes |
| Company rates of models, for the cost tier and the cost estimate of each turn | Yes | Yes |
| Usage page, spend caps, list prices and billing | No | Yes |
| Encryption at rest of conversation content and computer disks | Same-host key files (decision 4) | Yes, with a key management service |
| Model provider keys and connector tokens | A simple secret store on the host (decision 4a) | The key management service |
| Connectors: route proxy, MCP servers without OAuth, write approvals | Yes, with a plain call log | Yes, with a call audit |
| OAuth of any kind: OAuth sign-in to MCP servers, delegated connector tokens, sign-in through an outside identity service | No | Yes |
| Connectors of the product to office suites, with delegated access | No | Yes |
| Member alerts and Web Push | Yes | Yes |
| Operational metrics and dashboards | No | Yes |
| Audit records | No: a null audit sink (decision 5) | Yes |
| Retention | Deletion after a set number of days | Yes, with backup and restore |
| Skills hub: read the index and check its signature | Yes | Yes |
| Signing of hub publications, usage reports and audit checkpoints | No | Yes |
| Cloud fleet and infrastructure modules | No | Yes |
| Host-enforced egress policy: hostname gateway and network observation | Yes | Yes |
| More hosts in one install | No: Community runs on one host | Yes |
| Move of a computer to another host, drain and rebalancing | No | Yes |
| Desktop application and device features | No | Yes |
| Stored website sign-ins for agents, auditor views, regulated modes | No | Yes |
| Admin security policies: network rules, tool and app policy, approvals | Yes | Yes |
| The ordinary company controls, set one at a time | Yes, except the public link controls (decision 2f) | Yes |
| Sharing with people and teams of the company | Yes | Yes |
| Public links of apps, pages and files | Yes, for 7 days (decision 2f) | Yes |
| Administrator control of public links, and email invites to outside people | No | Yes |
| Security profiles: presets of the company controls and their drift check | No | Yes |
| VPN and private network in the computer | No | Yes |
| Operations console | No | Yes |

A later decision can move an area from Enterprise to Community.
Community sends no usage report and no telemetry.
Community has no operator web pages: an operator of a Community install acts with management commands on the host.
Each command that makes a change requires the operator account and a reason.
Community has no operator log that you can read.
A sign-in policy change stays in the company's sign-in policy history, with the operator and the reason.
The audit, key management, backup, wake and restore database members are commercial, and Community does not have them.

<a id="decision-2"></a>

### Decision 2: Two repositories, one direction

The public `dezk` repository holds Community.
It starts with one import commit and no earlier history.
It runs, tests and ships with no commercial code.

The private `dezk-enterprise` repository holds Enterprise.
It holds a read-only copy of `dezk` at one pinned commit, at the same paths as in `dezk`.
The file `dezk.lock` names that commit and its tree.
A pin tool of that repository writes the copy and fails when a file of the copy differs from the pinned commit.
`dezk-enterprise` copies `dezk` code without a change, and it does not patch or fork it.
It adds its features as plugins (decision 3).

A change that crosses the boundary uses two reviews: first a `dezk` pull request for the contract, then a `dezk-enterprise` merge request for the implementation.
A maintainer of `dezk` can run the `dezk-enterprise` suite against a reviewed commit of a `dezk` pull request.
A decision record about open code is written in `dezk`.
Community has no service tiers.

Some decision records in this repository also describe parts of the commercial edition.
The export cuts those parts, and it puts a short note in their place.

<a id="decision-9"></a>

#### Decision 9 of the cutover: the package names

The distribution of this repository is `dezk`.
The commercial repository builds `dezk-enterprise` on top of it.
The Python packages keep their names: `workspaces`, `tenancy`, `publication`, `control_plane` and `schema_authority`.
Use a dedicated Python environment for Dezk, because these names can conflict with other packages.

#### Open code and the commercial features

The seams of the open code are registries (see [The registry seam](#the-registry-seam)), and an extension fills them.
Most seams are feature neutral.
Some stored and wire names stay the same in both editions, because both editions read one database schema and one wire contract.
The allow entries of the vocabulary check name each such name and its reason.
The open checks `scripts/check_open_imports.py`, `scripts/check_open_content.py` and `scripts/check_open_vocabulary.py` read the shipped tree.
They are review aids, not security boundaries.

#### A guest image for each edition

Community has its own desktop guest image.
The build makes it from this tree, with no VPN client and with the guest files of this tree.
The image release gives checksums, the notices and a source offer for its GPL and LGPL packages.

<a id="decision-2a"></a>

### Decision 2a: Licence, contributions, names and hosting

- `dezk` uses the Apache-2.0 licence.
- Each outside contribution has a developer certificate of origin sign-off (`Signed-off-by`) on each commit, and CI checks it.
  There is no contributor licence agreement.
- The open edition is Dezk Community Edition, and the commercial edition is Dezk Enterprise.
  The name Dezk alone means the product and the `dezk` core that both editions install.
- The `dezk` repository is a public GitHub project, `github.com/dezk-ai/dezk`.
  Issues, pull requests and CI for Community are on GitHub.
  The owner chose GitHub as the source on 2026-12-02 ([2026-12-02](#amendments-2026-12-02)), and the former GitLab copies are archived.
- The footer of the public pages of Community is a software credit.
- Some paths and names in the guest images and on the disk of a host keep a former internal name of the project.
  They are internal paths, not product names.

<a id="decision-2b"></a>

### Decision 2b: Connectors, alerts and compiled modules

- Community has the route proxy, the MCP servers that need no OAuth, and the write approvals.
- Community has no OAuth.
  An MCP server with a plain key keeps that key in the secret store on the host.
  The key never goes into the guest.
- The connectors of the product to office suites, their routes, their write operations and their approvals are commercial.
  Open code reads them through a provider, and Community has empty tables there.
- The platform skills that need such a connector are commercial, and this tree does not hold them.
- The member alerts are open: the alert notifier and Web Push.
- A Dezk release can compile some modules.
  Only commercial modules are on that list, so each module of this tree ships as source.
- This tree holds no commercial module, and no feature flag turns on a commercial feature.
  A code path that only an extension starts is behind a registry seam, and without the extension the open edition refuses it.
- Each open text of a text slot that people read is a complete sentence, label or line, and an extension replaces all of it by its key.
  A value of the page, such as a count or a role name, is a placeholder in the text, such as `{count}`.
  A server template does the same: an extension block gives the whole sentence, and without the block the template shows its own sentence.
  A model badge has one render and one text for each place of a page, and the open pages name no model class.
  No text slot holds a CSS class or a selector.
  A view of an extension closes the Admin assistant and an open room with a window event (`VIEW_OPENED`, `frontend/src/assistant-about.tsx`).

<a id="decision-2c"></a>

### Decision 2c: Decisions after the completeness review

- Single sign-on and SCIM are commercial.
- The desktop application and the device features are commercial; Community uses the web UI.
- Community runs on one host.
  The move of a computer to another host, drain and rebalancing are commercial.
- Usage tracking is commercial: the Usage page, the spend caps, the list prices and the billing.
  Decision 2g gives Community a smaller record for the line under each answer.
- Many companies in one install is commercial.
  The open installer makes one company, and Community has no screen or tool that adds a company.
  The open core does not refuse a second company, so the tenancy code and the cross-tenant rules stay one code path that both editions test.
- The open packages keep their names.
- The project publishes the prebuilt guest image and guest kernel with each release, and their build scripts are open.
- Operational metrics are commercial.
- The ordinary company controls are open, and an administrator sets each one.
  The security profiles are commercial.
- VPN and private network features are commercial.
  The host-enforced egress policy and the admin security policies are open.
- Community checks the signature of the skills hub index with the public key.
- Both editions read one skills hub.
  Each skill names its edition in its `SKILL.md`: `commercial` when it needs a commercial feature, `open` in all other cases.
  Community offers and copies only a skill tagged `open`, and it refuses a skill with no tag or with another tag.
  This is an application guard, not a security boundary.
- The stored website sign-ins for agents, billing, the auditor views and the regulated modes are commercial.

<a id="decision-2d"></a>

### Decision 2d: The open usage ledger (withdrawn)

An earlier design gave Community a usage ledger.
Decision 2c withdrew it.
Community records no usage ledger and publishes no cap on spend.
Decision 2g is not this ledger.

<a id="decision-2e"></a>

### Decision 2e: Computer density is commercial

- The basic lifecycle is open: the idle stop, the cold boot from the member disk, the turn classes, the out-of-memory scores and the guest memory budget of the host reserve.
- The density is commercial: admission by measured use, rest, the soft limit and zram, a shared system image, the pressure reader of host memory, hibernation and automatic moves.
- The extension point `ComputerDensity` separates them (decision 3).
  Its open default charges the declared memory, never rests a computer, boots the root image, and derives the level from the declared charges against the guest memory budget.
  So a full open host stops its longest-idle computer and starts a queued turn.
- The open level reader is an application guard on when an idle computer stops.
- The Community install guide gives the number of small computers that a host holds.

<a id="decision-2f"></a>

### Decision 2f: Sharing audiences, and public link controls in Enterprise

- In both editions, a member can share apps, pages, files and agents with specific people and teams of the company.
  Apps, pages and files can also go to the whole company.
- In Community, a public link of an app, a page or a file is always allowed, and it stops 7 days after it became public.
  The owner gives a link a new life when the owner makes it public again.
- Community does not show the company controls `public_links` and `public_app_wake`, and it refuses a write that changes them.
- The administrator control of public links, the longest life of a link and email invites to outside people are commercial.
- The expiry of a public link is an application guard.

<a id="decision-2g"></a>

### Decision 2g: The open per-turn usage record

- Community shows the tokens and the cost under each agent answer.
- The cost uses the company's own rate of the model.
  A model without a company rate shows its tokens and no cost.
- The store is one table, `turn_usage`, in the content service database.
  A row is one model call: the tenant, the member, the conversation, the turn, the run, the model, the time and the token counts, and the cost when a rate exists.
  A row holds no prompt, no reply and no key.
- The content service takes the owner, the conversation, the turn and the run from the grant of the run, never from the request.
- A failed write does not fail the turn.
- The record has no reservation, no cap, no payer and no read of a period.
  A company rate is an estimate for cost control, not a bill and not a control.

<a id="decision-3"></a>

### Decision 3: Extension points

The core declares each extension point as a Python `Protocol`, and Community gives an open default.

| Extension point | Community default |
| --- | --- |
| `AuditSink`: reserve, annotate, finish, ping | `NullAudit`: a new unique event identifier for each reservation, and no record |
| `ContentCipher` | Encryption with same-host key files (decision 4) |
| `SecretStore`: model provider keys and connector tokens | Files in a private host folder (decision 4a); they never go into the guest |
| `KeyRetirement` | Not used |
| `DeliveryRecorder` | Writes the transcript record |
| `RetentionPolicy` | Deletes rows and files after a set number of days |
| `HostSet` (point `hosts`, formerly `capacity`) | The one host of the install |
| `ComputerDensity` | Declared memory, no rest (decision 2e) |
| `FeatureSet` | No feature group |
| `ServiceSet` | The open services |

When Enterprise is installed, each of its required plugins must load.
If a required plugin does not load, the service does not start.
It never uses the open default in place of the plugin.
In Enterprise, the release manifest names the edition, and a service does not start when the `DEZK_EDITION` setting and the manifest do not agree.
The plugin load check is an application guard, not an authorization boundary.

The frontend source of Community has no commercial module.
Each frontend bundle that reads a slot imports its extension entry as `@extensions/NAME` (`frontend/vite.extensions.ts`).
A tree without the extension resolves each entry to `frontend/src/no-extensions.ts`.
That module registers no slot entry, so each slot renders nothing and each slot text is the open text.

<a id="decision-4"></a>

### Decision 4: Encryption at rest with same-host key files

- Community encrypts conversation content and computer disks with keys in files on the same host (`workspaces/local_keys.py`).
- There is one key for each member and one key for each computer disk, and no fixed key.
- Each key is one file with mode 0600 in a folder with mode 0700, which its service user owns.
  The store refuses to start when the folder gives access to the group or to others.
- Community has no key management service, and it makes no claim of protection at rest.
  Anyone who can read the key folder on the host can read the data.
  Use an encrypted disk or volume for the host.
- The encryption with same-host key files is an application guard, not a key management service and not a protection at rest.

<a id="decision-4a"></a>

### Decision 4a: The open secret store

- The open `SecretStore` keeps model provider keys, web search keys and the pasted plain keys of company MCP servers in files of a private folder on the host.
- It also keeps the seeds of the sign-in authenticators.
- It does not keep website sign-ins, network keys, conversation keys or disk keys.
- The secrets stay on the host and never go into the guest.
- The files have no encryption of their own.
  The documentation says so, and the file modes and the service user are the operating-system part.

<a id="decision-5"></a>

### Decision 5: Security rules for each edition

- Each privileged effect goes through the `AuditSink` before it starts, and the sink gets its outcome.
- The open sink keeps no records, so Community makes no audit or non-repudiation claim.
- The tenancy rules, the run owner rule, the identity rules and the egress rules are the same in both editions.
- Community runs the hostname egress component with no window records; the window events go to the null audit sink.
- The system repair of Community keeps a repair journal for idempotency and revalidation.
  The journal is an application guard, not an audit record.
- The fake workspace provider is a test double in both editions, not an isolation boundary.

<a id="decision-6"></a>

### Decision 6: Plan of the work

The record gives the plan of the work that makes the two editions.
This summary does not give the plan.
A citation of a plan step or a phase of the record points here.

## The registry seam

`workspaces/extensions.py` declares the registries of the core.
An extension adds entries to them; the core does not name an entry.

### Kinds

The core has ten registry kinds (`KINDS`):

| Kind | Key field | What an entry gives |
| --- | --- | --- |
| `edition` | `id` | A feature group of the edition tables |
| `web` | `id` | Django apps, routes and pages |
| `tools` | `id` | A tool kind of the agent |
| `connectors` | `provider` | A connector kind |
| `chat_actions` | `name` | A chat action |
| `launch` | `name` | A launch service (see [Launch services](#launch-services)) |
| `link_actions` | `name` | A host-link action with its closed request fields |
| `guest_overlays` | `component` | Files or a patch for a guest component, and its image labels |
| `hooks` | `id` | A handler of a core event (see [Hooks](#hooks)) |
| `providers` | `id` | The value of an extension point, or a named part of the core |

An extension registers the entries of a kind in the Python entry point group `dezk.<kind>`, with the entry name `registrations`.
The value of the entry point is a tuple of entries.
An entry is a mapping of data and callables, and its import runs no other code.
The entries are in the order of their `order` value and then of their identifier.

`KIND_SCOPES` names the processes that read each kind.
A process that declares its scope refuses a kind of another scope.

### The manifest

An extension declares the manifest `dezk.extensions` with the interface version (`INTERFACE`, now 2) and its kinds.
A commercial launch refuses when the manifest is missing, has another interface version, or does not declare each kind of `REQUIRED_KINDS`.

### Failure semantics

- Community loads no extension, so each registry is empty.
- A consumer that walks an empty registry does nothing more.
- A lookup of an identifier that no extension registered raises `NotOffered`, whose text names no feature.
  The web edge answers 404, and the chat edge answers not found.
- A consumer keeps its own open keys in an allowlist, so an empty registry never opens a branch that is not open.
- A commercial edition whose `dezk.<kind>` entry point is missing refuses (`EditionRefused`); it never uses an empty registry in place of the extension.
- A malformed entry, or two entries with one identifier, also refuse.
- The registry checks each entry against the shape of its kind before a caller gets it.
  Each required field must be present, and each field must have the type of its shape.
- An unknown field refuses, unless the extension names it as a field of its own code in its `registry_fields` part.
- Some fields work only as a unit, and an incomplete unit refuses.
  A tool kind with guest requests must give a redaction.
  An admin tool kind must give its held read kinds (`held_reads`).
  A tool kind with host tools must give the tools that a delegated child never gets (`child_blocked`).
  A chat action must give its audit record (`audited`), or None for an action that keeps no record.
- A veto refusal is a text that is not empty; a refusal of another type refuses.
- An extension can promise the keys of a guard hook that contributes; a contribution without those keys refuses.
- The open edition reserves the `dezk.*` entry point groups for plugins.
  A tree that declares a `dezk.*` group but no `dezk.settings` is damaged, and it refuses to start.
  It never runs as Community.
- A tree runs as Community only when it holds the exact open marker that the export writes (`workspaces/open_edition.json`) and its `pyproject.toml` declares no `dezk.*` group.
  A tree without the marker is commercial, so a commercial tree that loses its `dezk.*` groups never runs as Community.
  An installed `dezk.settings` entry point makes a tree commercial, also beside an open package that has the marker.
- A tree whose `pyproject.toml` is not well formed refuses to start.
  Its `project` value and its `entry-points` value must be tables.
  Each `dezk.*` group must be a table with at least one entry, and each `dezk.*` entry point must have a name and a target.
- A commercial edition whose `edition` registry gives no feature group refuses to start.

### Hooks

The core announces the events of `EVENTS` to the `hooks` registry.
A hook takes part in an event in one of four ways (`HOOK_KINDS`):

| Kind | Call | With no hook |
| --- | --- | --- |
| `notify` | `run(event, **arguments)` | Nothing runs |
| `veto` | `veto(event, **arguments)` | The event is allowed |
| `around` | `around(event, call)` | The call runs directly |
| `contribute` | `contribute(event, **arguments)` | Nothing is added |

This is correct for Community, which has no policy of its own at these events.

### Providers and parts

`provider(point)` reads the value of an extension point of `workspaces.edition.EXTENSION_POINTS` from the `providers` registry.
In Community it gives None, and the caller keeps its open answer.
`provided(name)` loads a named part of the core that one extension gives whole, in the same way.
`require_provided(name)` refuses when the value is missing.

### Launch services

A `launch` entry is a process set that the launcher starts.
The launcher runs each phase of `LAUNCH_PHASES` in the `after` order of the services: `options`, `check`, `compose`, `prepare`, `environment`, `start`, `attach`, `tick` and `finish`.
`launch_services()` and `launch_phase(phase)` give the services and the callables of one phase.
`launch_part(name)` gives a named part of the `harness` of a service.
A service declares its own launcher options in the `options` phase.
The open launcher declares none of them, so Community refuses such an option as an unrecognized argument and does not ignore it.
The `compose` phase gives a launch the features of its services, and a composition with a feature that no service of the edition gives is refused.
The `markers` of a service name the state paths, launcher options and environment names that only that service writes, and `check_launch_markers` refuses them when the service is not registered.

### Claim class

The registries are packaging.
The plugin load check is an application guard, not an authorization or operating-system boundary.

## Amendments

Comments cite some parts of the record as an amendment, or as an owner decision, with its date.
This list gives the subject of each one and the decision above that holds its result.

<a id="amendments-2026-11-23"></a>

### 2026-11-23

- Two repositories and a pinned copy of `dezk`: decision 2.
- The open hostname egress component: decision 5.
- The open secret store keeps the seeds of the sign-in authenticators: decision 4a.

<a id="amendments-2026-11-24"></a>

### 2026-11-24

- The decisions on the keep-open review: decision 1 and decision 5.
- The format of `dezk.lock`: decision 2.
- No service tiers in the open edition: decision 2.
- The frontend seam: decision 3.
- Same-host key files in the open edition: decision 4.

<a id="amendments-2026-11-25"></a>

### 2026-11-25

- Company prices only in the open edition: decision 1 and decision 2g.
- The decisions on the cutover: decision 2 and decision 9.
- A guest image for each edition: decision 2.
- The repair journal of the open edition: decision 5.
- The browser relay of the Community guest has no action that fills a stored sign-in: decision 4a.
- The owner decisions of 2026-11-25:
  - a hold of records against deletion is commercial, so Community places and releases no hold: decision 2;
  - the list prices are commercial, and Community uses the company rates only: decision 1 and decision 2g;
  - the routes, write operations and approvals of the connectors of the product to office suites are commercial, and so are the platform skills that need them: decision 2b;
  - the export ships no commercial code, also no inert branch: decision 2b;
  - capacity across cloud hosts is commercial: decision 1.

<a id="amendments-2026-11-26"></a>

### 2026-11-26

- Feature-neutral registries in place of per-feature seams: [The registry seam](#the-registry-seam).
- The vocabulary check: decision 2.

<a id="amendments-2026-11-28"></a>

### 2026-11-28

- The owner decisions of 2026-11-28: this public summary, and neutral text in place of private references: decision 2.
- The owner decisions of 2026-11-28: the parts of decision records that only the commercial edition covers are cut at export: decision 2.
- The owner decisions of 2026-11-28: the footer of the public pages, and the former internal names in images and on disk: decision 2a.
- The owner decisions of 2026-11-28: one skills hub for both editions, with an edition tag in each skill: decision 2c.
- The owner decisions of 2026-11-28: Community runs on one host: decision 1 and decision 2c.
- The commercial behavior leaves the open files: each part moves behind a registry, and Community refuses it or offers nothing: [The registry seam](#the-registry-seam).
- The launcher options and the `compose` phase of the launch services: [Launch services](#launch-services).

<a id="amendments-2026-12-02"></a>

### 2026-12-02

- GitHub is the source repository of `dezk`, and the former GitLab copies are archived: decision 2a.

## Control classification

- `NullAudit` is not a control.
- The plugin load check is an application guard.
- The per-user microVM is the operating-system boundary in both editions.
- The encryption with same-host key files is an application guard, not a key management service and not a protection at rest.
- The open checks of the tree are review aids, not security boundaries.
