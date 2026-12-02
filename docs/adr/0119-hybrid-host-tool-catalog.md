# ADR 0119: Hybrid Host Tool Catalog and Deferred Discovery

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-01
- Decision owners: Product, model and agent, host and lifecycle, security, and evidence maintainers

## Status review — 2026-10-24

The product owner accepted this record because the bounded host registry, the `catalog.ready` acknowledgement, the `tool_search`, `tool_describe`, and `tool_call` bridge, and the preload hints are built.
[ADR 0125](0125-retire-legacy-company-skills.md) removed the hints from company skills named in the prompt.
Hints now come from the schedule, the conversation attachments, the bot's selected attachments, and the bot's selected catalog revisions (`preload_hints` in `workspaces/bot_effects.py`).
When any skill is offered, the skill list and view tools come first (an internal issue).
The "Tools to preload" field is on Company catalog authoring (`tenancy/tenant_skills.py`), not on a pasted company skill.
That field needs the `CATALOG` capability, which the company administrator and the company owner hold; a security administrator holds it only through the legacy role mapping.
The paired comparison of preload counts 0, 3, and 5 has not run.
The owner keeps it for later, when spend allows.

## Scope

This record defines a hybrid presentation of the host's authorized tool catalog.
It extends [ADR 0111](0111-one-host-owned-multi-model-tool-harness.md) and uses the qualification rules of ADR 0112 (not in this repository).
It covers direct tools, deferred discovery, routine and skill preload hints, catalog bounds, and rollout evidence.
It does not choose a model, authorize an operation, enable provider-hosted execution, or change tool argument schemas or effect semantics.
It does not claim an optimal preload count.

## Context

A live check stopped before inference with `Invalid v2 tools` and zero host calls.
The prior description reduction had already been deployed.
The current implementation sends every host declaration through a bounded guest turn event even when the model sees a deferred bridge.
The host registry therefore competes with the size budget intended for one model request.
The catalog fitter removes whole optional MCP connectors when the table is too large and can still leave the remaining table over its limit.
Catalog growth can consequently remove capabilities or prevent every tool-bearing turn from starting.

[Hermes](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/tool-search.md) uses `tool_search`, `tool_describe`, and `tool_call` with a manifest that degrades from descriptions to names to source summaries.
Its manifest addresses a discovery failure in which models assume an unlisted capability is unavailable.
[Anthropic](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool) recommends deferring most schemas while retaining a few frequent tools directly.
[OpenAI](https://developers.openai.com/api/docs/guides/tools-tool-search) supports application-executed discovery for catalogs that depend on tenant or project state.
[Semantic Kernel](https://learn.microsoft.com/en-us/semantic-kernel/frameworks/agent/agent-contextual-function-selection) offers experimental contextual selection and documents the risk of excluding needed tools when the selected set is too small.
These approaches support progressive disclosure but do not establish which preload policy works best for this platform's models.

## Decision

### Separate the registry from a model request

The trusted runtime host retains validated full tool definitions and their executor bindings.
The complete registry has its own explicit storage, entry-count, schema, and construction-work bounds.
It is not serialized as one model request or guest turn payload.
Existing model request, frame, round, and result limits remain enforced.
The control plane remains outside the run data path.
The runtime uses its existing published authority to build the eligible catalog.

This explicitly replaces the full-host-catalog transfer assumed by the current guest turn event and its aggregate validation.
It refines ADR 0111's retention of size limits: a bounded discovery exchange and a bounded model request are separate from the complete host registry.
It preserves ADR 0024's per-message bounds and ADR 0068's host reconstruction and closed protocol validation.
A versioned guest/host discovery contract and compatible pinned guest image are required before rollout.
Unsupported protocol versions fail before inference with a fixed diagnostic.

### Hybrid model presentation

Each versioned model presentation profile selects a small direct set of frequently needed tools.
The remaining eligible tools stay reachable through discovery.
The initial model context includes a bounded manifest of available capabilities and the discovery bridge.
The manifest degrades deterministically from names and short descriptions to names alone and then to capability-family summaries.
An oversized family cannot consume the entire manifest budget or erase the existence of other eligible families.
Overflowing a presentation budget defers tools rather than removing their executors or silently dropping an entire connector.

A routine or attached skill may name tools that it expects to use.
The host treats those names as untrusted preload hints and intersects them with current owner permissions, bot restrictions, and available executors.
Hints cannot add tools, grant authority, supply replacement schemas, or displace discovery from the bounded direct set.
Duplicate hints are deduplicated and their count and processing work are bounded.
A required tool that is actually unavailable is reported as unavailable rather than silently ignored.
Tools that exceed the preload budget remain discoverable.

The direct set may differ by model family under ADR 0111.
An initial experimental range of three to five frequent tools is a candidate, not an accepted performance finding.
The chosen count, ordering, and preload policy must pass ADR 0112's evaluation gate.

### Discovery and execution contract

The model-facing bridge retains the logical calls `tool_search(queries, limit)`, `tool_describe(names)`, and `tool_call(calls)`.
Search returns a bounded set of eligible names and short descriptions.
Describe loads full schemas only for the requested eligible tools, within a separate response budget.
Call resolves to the same host-known operation and executor used by direct presentation.
The implementation defines the closed versioned wire envelopes and a Python protocol or fake before changing the guest and host sides.
Each request and reply rejects unknown fields and bounds text lengths, batch sizes, schema complexity, and total encoded bytes.
An oversized description request receives an explicit bounded response indicating that fewer tools must be requested.
It does not receive a truncated executable schema.

The trusted channel adapter binds every catalog view and call to an explicit current run owner.
The guest and model never supply a tenant principal.
Catalog revisions and schema digests identify definitions and replay context but do not authorize access.
Search and describe expose only the current run's eligible tools.
An unavailable, foreign, or unauthorized tool is not discoverable through names, descriptions, counts, or error details.
The host rechecks current identity, policy, arguments, approvals, audit capacity, and executor availability before an effect.
Revocation between discovery and execution denies the effect.
Prior discovery, a cached schema, a skill hint, or an identifier cannot preserve revoked authority.

Every underlying call keeps its existing operation identity and host-observed evidence through the wrapper.
Direct and deferred calls retain identical approval, exact-outcome, and uncertain-retry rules.
Guest-local tools remain subject to the workspace operating-system boundary.
Catalog selection and retrieval are application guards.
The existing broker boundary remains responsible for privileged effects.

### Retrieval, freshness, and diagnostics

The initial retrieval candidate uses deterministic lexical matching with exact-name lookup, service names, descriptions, parameter names, and curated action aliases.
BM25 is a candidate for ranking that index.
Semantic retrieval or an additional inference call is not required for the initial implementation.
Search misses return an honest empty result and a bounded list of eligible capability families so the model can reformulate the query.
The fallback never expands the run's authority.
Catalog views refresh when their definitions, policy, or available executors change.
Any cache is scoped to the owner and relevant revisions and cannot become a process-wide source of tenant data.
Stable ordering and revisioned definitions keep unchanged context reproducible.

Preflight reports safe catalog counts, encoded sizes, active limits, and a fixed failure stage.
It distinguishes an invalid individual schema, exhausted registry capacity, and a presentation or response budget failure.
Diagnostics do not retain prompts, tool arguments, connector bodies, credentials, or hidden tool names.
Presentation overflow must not appear solely as the undifferentiated `Invalid v2 tools` error.

### Qualification and rollout

Compare the deployed presentation, discovery-only presentation, and hybrid candidates on the same fixed synthetic cases and held-out cases.
Include Luna, Haiku, and Qwen profiles with exact model and catalog revisions recorded.
Measure task success, false claims that tools are missing, schema mistakes, search misses, discovery rounds, latency, and input tokens.
Security and effect-contract cases must pass before comparing performance.
Success is the primary selection criterion under ADR 0112; cost and latency break ties.
The comparison determines the preload count and policy rather than assuming that one count fits every model.
The first live gate is a bulk import followed by create, update, and delete with exact effect and hash checks.
The queued Skills Hub live check then exercises discovery of a skill, installation, and use with bounded preload hints.
This record authorizes no additional provider spend or connector effect beyond the session's existing grants.

## Consequences

Adding valid catalog entries within registry bounds need not enlarge every model request or disable unrelated capabilities.
Deferred discovery adds round trips for tools outside the direct set.
Preloading can reduce those round trips but may reduce reliability when it advertises irrelevant tools.
The new discovery exchange requires coordinated broker and guest changes and a compatible image deployment.
The rollback target includes the host and guest protocol versions, model presentation revision, and retained catalog evidence.

## Rejected defaults

- Repeatedly shortening descriptions to keep the complete catalog below one request limit.
- Raising the aggregate limit without separating registry and presentation budgets.
- Dropping whole connectors because their schemas are large.
- Deferring every tool without a visible capability manifest or measured direct set.
- Selecting a fixed top set without discovery fallback.
- Treating skill instructions, discovery results, or model relevance scores as permission grants.
- Implementing a separate execution or authorization path for each model provider.

## Open implementation decisions

### Implementation contract, 2026-10-01

The registry permits 1024 definitions, 4 MiB of canonical definitions, and 8 KiB per definition.
Each definition retains the existing schema depth, node, and closed-object validation.
The manifest permits 4096 UTF-8 bytes and gives each eligible family an equal share.
If the family names alone exceed that budget, the manifest explicitly directs discovery instead of implying a complete list.
Discovery content permits 12 KiB and must also fit the existing 16 KiB encoded durable result record.
The host-only `Catalog` protocol takes an explicit `RunOwner` for every lookup.
Its implementation owns immutable copies of eligible definitions and never executes effects.

Turn schema 2 retains `operation`, `schema`, `text`, `cache_label`, `round_limit`, optional `plugins`, and optional `observation_sequence_start`.
It replaces `host_tools` and `programmatic_reads` with a required `catalog` object containing exactly `schema: 1` and `revision: <64 lowercase hex characters>`.
The guest acknowledges with exactly `{"operation":"catalog.ready","schema":1,"revision":<same revision>}` before plugin frames and before inference.
An unsupported envelope or acknowledgement fails with `catalog-version-mismatch`.
Both sides pin the three bridge declarations in the guest protocol package.
Search and describe travel as ordinary observed model tool calls and return host-observed results through the existing result path.
No new execution RPC is introduced.
The guest dispatches a wrapper only when its exact name and arguments match an outstanding host-observed call.
Programmatic reads remain bound to the outstanding `execute_code` parent and the host checks their eligibility.
The guest does not receive an unbounded read-name list.

Search accepts exactly `queries` and optional `limit`.
It accepts one to four nonempty queries of at most 256 UTF-8 bytes, and one to ten hits per query, default five.
Describe accepts exactly `names`, with one to five exact tool names.
Search returns a revision and ordered result groups with eligible matches.
Describe returns a revision and complete declarations with schema digests and programmatic-read flags.
Unknown and unauthorized names both produce no match.
An oversized describe returns `response-budget` and requests fewer names without returning partial schemas.
The wrapper accepts exactly one entry in `calls`, containing exactly `name` and `arguments`.
Identifiers and revisions never authorize discovery or execution.
Model audit v2 metadata accepts optional `catalog_revision` as a 64-character lowercase hexadecimal digest.
Schema-2 catalog turns include that digest in each round's audit reservation and model policy arguments.
The digest does not contain a capability name or authorize any lookup or effect.

The routine hint extension adds optional `preload_tools` to schedule metadata, limited to sixteen exact names.
Immutable skill bundles may include `tool-preload.json` containing exactly `{"schema":1,"tools":[<names>]}` with the same bound.
This explicitly amends this record's earlier exclusion of tool argument schema changes only for that additive schedule metadata.
Hints do not alter effect semantics or authority.
The schedule store persists normalized `preload_tools` as JSON with an empty-list default for existing rows.
A schedule wake copies those names into the encrypted user-turn record through the existing authorized submit path.
Ordinary UI submission cannot set this metadata.
The host `agent.context` reply accepts optional `preload_tools` and `preload_hint_issues` fields.
The former is a deduplicated list of at most sixteen exact names.
The latter is a bounded count of invalid or omitted hint sources, without their content.
Attached conversation skills contribute hints from their immutable bundles.
Company skills contribute hints only when their exact name appears in the admitted prompt or bot instructions, and only if the subject's current eligible library contains that name.
At most twelve company bundles are inspected per turn.
Schedule hints precede attached-skill hints, which precede referenced company-skill hints.
The merged list is bounded before it reaches the model worker.
The broker intersects it with the eligible catalog again and reports unavailable hint counts without revealing whether a missing name exists elsewhere.
Malformed optional sidecars produce an issue count and never prevent the skill's ordinary use.

- Choose independent registry, manifest, search-result, and schema-response bounds with explicit diagnostics.
- Specify the closed discovery wire and Python protocol or fake before host/guest implementation.
- Choose the smallest guest adapter change compatible with the pinned Hermes bridge and host-owned search.
- Measure whether search should return a small schema subset immediately or require a separate describe call.
- Choose a bounded routine and skill hint format and its behavior when a named dependency is unavailable.
- Select each model family's preload count and ranking from paired evaluation results.

## Required behavioral tests

1. Register a valid authorized catalog larger than the current aggregate 32 KB transfer bound and observe a successful admitted turn with bounded discovery and model messages.
2. Add a large unrelated connector and still discover and invoke the original operation without disabling another eligible connector.
3. Exceed each registry or per-definition bound and observe its fixed preflight diagnostic without inference or a privileged effect.
4. Overflow a manifest family and still discover its tools and the other eligible families through the bounded manifest and search.
5. Search for a tool by its exact name and by service/action synonyms and observe the matching currently eligible definition.
6. Receive an empty search result and discover an eligible tool with a reformulated query without expanding authority.
7. Request too many full schemas and observe a bounded retry instruction without truncated schemas or an unbounded response.
8. Revoke a permission after describe and observe denial before the corresponding effect through both direct and deferred presentation.
9. Reuse a foreign owner, stale revision, or cached schema and observe no cross-tenant metadata or effect.
10. Attach a skill with unknown, foreign, duplicated, or excessive preload hints and observe only bounded selection from the current authorized catalog.
11. Execute a routine without an interactive UI session and observe the same current-owner discovery and effect checks.
12. Invoke the same write directly and through the bridge and observe identical approval, audit reservation, result evidence, and uncertain-outcome handling.
13. Run paired Luna, Haiku, and Qwen evaluations and record success, missing-tool claims, schema errors, discovery rounds, latency, and token counts before promoting a profile.
14. Complete the synthetic bulk, create, update, and delete live stages with exact counts and hashes, excluded-file preservation, and no repeated uncertain write.
15. Deploy an incompatible guest discovery version and observe a specific preflight refusal while the supported rollback pair remains usable.

## Amendment: administrators name a company skill's tools — 2026-10-03

A security administrator can enter "Tools to preload" when adding a pasted company skill or editing one.
The host writes them as the skill's `tool-preload.json` sidecar, checked by the same name rules and the 16-name bound.
An empty field removes the sidecar.
The hints still apply only to a turn whose prompt or bot instructions name the skill, and they remain untrusted presentation hints that grant nothing.
On a test install, multi-step skills spent four to six rounds per run on `tool_search` and `tool_describe`; this lets a company skill avoid that.

## Amendment: the skill reader comes first — 2026-11-13

When the turn's skill index lists catalog skills, `catalog_skills.view` is the first directly presented tool.
When it lists attached or platform skills, `attached_skills.view` is the first directly presented tool.
The host-run provider tools and `message_agent` come after the reader, and then the ranked tools.
With two connectors connected, the provider tools filled the count and the reader stayed in deferred discovery.
Haiku 5.5 then named it wrongly twice and answered without the skill (test, 2026-11-13).
This changes only the presentation order; it grants no tool and changes no authorization.

## Amendment: the ranked tools follow the conversation, not each message — 2026-11-16

The tools that the catalog ranks into the directly presented list, the families a task names and the remote MCP servers a task names now follow the conversation's first member message, or its stored summary after a compaction (ADR 0290), not each member message.
A provider prompt cache keys on the tool list first, so a list that changed with every message made every Claude turn write its whole prompt to the cache again and read nothing: in a test, 11 Haiku 5.5 turns each declared a different list of 39 to 44 tools, and each turn's first round read 0 cached tokens.
The product owner chose this over Anthropic's mid-conversation tool additions, which need a beta and a change to the model-context contract (2026-11-16).
A later message that needs a tool outside the list reaches it through `tool_search`, as every deferred tool is; the catalog manifest still names its family.
A delegated child keeps its own task, which is its only message.
This changes only the presentation; it grants no tool and changes no authorization.

## Amendment, 2026-11-17: the browser and the preload count

A family's `host_preload_count` no longer cuts the browser tools when the turn's task names the browser or gives a web address.
GPT-6 Sol (gpt-luna, count 5) got only `browser_dialog` and `browser_navigate` for a LinkedIn scan, read pages through `tool_call`, and reported that the browser stopped accepting reads.
A part of the browser does not let a model read a page, so the browser tools are declared past the count, within `MAX_DECLARED_TOOLS` and the byte bound.
Other families that a task names still stop at the count.
