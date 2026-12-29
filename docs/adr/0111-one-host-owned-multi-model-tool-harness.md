# ADR 0111: One Host-Owned Multi-Model Tool Harness

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-25
- Decision owners: Product, model and agent, security, and evidence maintainers

## Amendment — 2026-12-29: a new version takes the settings of the closest earlier one

The product owner decided this on 2026-12-29.
Before this amendment, a model name that the family table did not list ran on the neutral profile until someone qualified it.
Claude Sonnet 5.6 and Claude Opus 5.6 therefore ran without the settings that version 5.5 has.

A model name that the table does not list now takes the family of the closest earlier listed version.
The earlier version must be of the same line and the same major version: Claude Sonnet 5.6 takes the family of Claude Sonnet 5.5, and GPT-6.3 Sol takes the family of GPT-6.2 Sol.
A new major version, a line without an earlier listed version, and a version older than each listed one stay on the neutral profile.
The host reads the line and the version from the names that Anthropic and OpenAI give their models.
It does not do this for a self-hosted model, because its operator chooses the name, or for a model on Amazon Bedrock.

These rules win over an inherited family, in this order:

1. The exact name in the family table.
2. The Behaves like choice of an administrator ([ADR 0289](0289-model-settings-in-admin.md)).

A family can forbid thinking.
A model that thinks does not inherit such a family, because it would refuse each turn; it runs on the neutral profile.
The profile version of the round record names the family, so a record shows which settings a turn had.

An inherited family is a starting point and not a qualification.
A new version still joins the table only after it passes tool-use qualification, and its own entry then replaces what it inherited.
A family remains an application guard over presentation: it changes no authority, schema, approval or evidence rule.

## Amendment — 2026-12-28, dezk-ai/dezk#720: the GPT-6 Luna family on the Responses API

The product owner accepted this amendment on 2026-12-29.
The `gpt-luna` family, for GPT-5.6 Luna, GPT-6 Luna and GPT-6 Sol, now uses the Responses API.
This changes the amendment of 2026-11-23, which kept this family on Chat Completions.
`gpt`, for GPT-5.5, stays on Chat Completions.

On GPT-6 Luna with no reasoning, the same requests with tools gave their first output after 0.40 s, and after 0.69 s on Chat Completions (medians of 40 calls).
Pinned Hermes uses the Responses API for these models too.

On the Responses API, GPT-6 Luna wrote a `todo_list` plan in most requests that have one result, because the host text asked for a plan for "multi-step work".
The text now asks for a plan when a request asks for several separate results.
This text is the same for every model. Its effect was measured on GPT-6 Luna only.
In a replay of 50 spreadsheet tasks, 2 times each, a task took 4.84 calls, and 4.81 on Chat Completions with the former text.

The host gives the OpenAI prompt cache one key for each member of a company, and not one for each conversation.
A new conversation then reads the instructions and tools that the member's last one cached.
The key is a digest of the company and the member. Members never share a key.
The key is a cache hint to the provider, not a security boundary.

A newly registered model of this family keeps strict tool rules on, as before.
One small request with a tool completed on GPT-6 Sol and on GPT-5.6 Luna. This amendment does not cover their speed or number of calls.

## Amendment — 2026-11-23, an internal change: the Responses API by default for the openai-api dialect

On one install, GPT-6.2 Astra (`gpt-6.2-astra`) failed each turn with `provider-request-refused`.
No family listed the identifier, and no connection test had recorded `api` `responses`, so the turn went to Chat Completions with tools.
The product owner does not want a list of model names for this (2026-11-23).

Every model of the openai-api dialect now uses the Responses API wire of the amendment below.
A family that declares `chat_completions` keeps Chat Completions: `gpt` and `gpt-luna`, for GPT-5.5, GPT-5.6 Luna, GPT-6 Luna and GPT-6 Sol.
These families were measured on Chat Completions, and this change does not move them.
The `responses_api` family field and the connection-test `api` (ADR 0076) are removed.
Other OpenAI-compatible servers, such as vLLM and llama-server, keep Chat Completions.
This is a compatibility setting, not a security boundary.

## Amendment — 2026-10-30, an internal change: the Responses API wire for the openai-api dialect

GPT-6.1 Sol and GPT-6.1 Terra refuse tool calls on Chat Completions.
A family now declares `responses_api`, and the `gpt-responses` family sets it for these two identifiers.
An endpoint whose connection test recorded `api` `responses` (ADR 0076 amendment of 2026-10-30) also uses it.
The host payload, its validation, and its digests do not change.
Only the wire changes, as pinned Hermes builds it in its `codex_responses` mode (`agent/codex_responses_adapter.py`, `agent/transports/codex.py`):

- The transport sends `/v1/responses` with `instructions`, `input` items, function tools, `store` false, and no item ids.
- The family's or the administrator's effort goes in `reasoning.effort`, with `include` `reasoning.encrypted_content`.
- The decoder reads text from `response.output_text.delta`, calls and reasoning from `response.output_item.done`, and usage and status from the terminal frame (`agent/codex_runtime.py`).
  It gives the worker the same closed events as Chat Completions, and the host derives the call ids.
- The worker keeps each response's encrypted reasoning items for the turn, in memory only, up to 256 KiB.
  The next round sends them again before the calls that they came with.
  Past the bound, the oldest items are not sent again; the API accepts that because no item has an id (product owner, 2026-10-30).
  The guest, the transcript, and the audit never get these items.

GPT-6 Sol and GPT-6 Luna stay on Chat Completions.
This amendment does not cover `previous_response_id`, stored responses, reasoning summaries, or provider-side tools.

## Amendment — 2026-12-28: no early count of rounds and time

The runtime block at the end of each request gave the round number, the round limit and the time left after every step.
On 50 spreadsheet tasks, replayed on GPT-6 Luna with the same requests and tools, that count made the model take more steps.
Without the count, and with the rule of ADR 0088 for the skills of the computer, a task took 6.6 model calls and not 9.8.
30 tasks passed, and 31 before, so the results did not differ clearly.

- The block gives the count only when more than half of the rounds, or at least half of the turn time, is used.
- The clock, each notice about a limit or repeated work, and the final-round notice do not change.
- The limits do not change, and the host still enforces them.

The replay counts model calls, and it does not measure time.

## Amendment — 2026-12-29: a request does not change what Claude thought about

Claude signs each thinking block together with the system text, the tools and the messages before it.
Claude Sonnet 5.6 and Claude Opus 5.6 refuse a request in which that content changed, with status 400.
The host moved its runtime block to the end of each request, so a turn on these models failed after its first thinking.

- For a model that keeps its thinking, the runtime block of each step now stays where it was sent, as it does for a model with a prompt cache.
- Some content must still change, for example when the host shortens old tool results or sends a correction once.
- The host then leaves out the thinking that no longer matches, and all thinking before it, and sends the rest.
- The model then works without that thinking, and the turn continues.

The host compares its own requests, and it does not use the beta setting of the provider for this.
The rule applies to Claude on the Anthropic API and on Amazon Bedrock.

## Amendment — 2026-12-29: tool call IDs that Kimi can read

A Kimi model writes each tool call with the ID `functions.<name>:<number>` and expects this form in the messages before.
After other IDs it often only describes its next call, or it writes the call in a form that the server drops.
The API of Moonshot renames the IDs, and other servers, such as Amazon Bedrock and vLLM, do not.

- When the name of an OpenAI-compatible model contains `kimi`, the host sends each earlier call with an ID of this form.
- The host keeps its own IDs in the transcript, the audit and the approvals.
- This is a wire format and not guidance, so it is not a family and it has no setting.

In 12 live requests for one step on Kimi K2.5, the model made the next call 12 times with these IDs and once with the IDs of the host.
No other model family was measured.

## Amendment — 2026-12-02: default step limit

The host uses 50 steps per turn when the model and its family give no step limit.
An explicit model setting takes precedence over its family limit.
The host binds the limit at admission.
Existing turn records keep their stored limit.
An admitted eight-step turn can resume with the same authority and profile after the default changes.
An audit record without a step limit still means eight steps.
This amendment changes only the fallback step limit.

## Status review — 2026-10-24

The product owner accepted this record because the family presentation resolution and the exact-identifier family records are built.
The platform maximum is 100 rounds (ADR 0024 amendment 2026-11-14; 32 from 2026-10-03), not sixteen; the default stays eight.
The code has 3 dialects, 6 families, and 7 member identifiers.

## Generated files in one step for claude-sonnet — 2026-10-07

Revision 8 of the claude-sonnet presentation adds one guidance section: build a generated file in one execute_code call rather than several write_file calls.
In one test, two Claude Sonnet 5 daily-finance runs built the HTML report piecewise; one ran out of rounds and one hit the guest tool's guard against overwriting a file not read in full.
The guard is unchanged; this is guidance to the model, not a boundary.

## Finishing near the limit for claude-sonnet — 2026-10-07

Revision 7 of the claude-sonnet presentation adds one guidance section: a wrap-up notice means build and send the deliverable from what the turn already has, not stop.
In one test, a Claude Sonnet 5 daily-finance run gathered every input, received the round-24 wrap-up notice, and ended by offering to continue in a new turn without sending.
The wrap-up notice and the round limit are unchanged; this is guidance to the model, not a boundary.

## Bounded source checks for claude-sonnet — 2026-10-07

Revision 4 of the claude-sonnet presentation adds one guidance section: stop trying a source after two failed attempts, finish the deliverable, and mark each unchecked source with its reason.
In one test, all three Claude Sonnet 5 ir-research runs spent their rounds on unreachable investor-relations pages and withheld the requested send.
The host's evidence and approval checks are unchanged; this is guidance to the model, not a boundary.

## Final-round notice in the turn — 2026-10-06

A family may set `final_notice_in_turn`.
Its final round at the round limit then also carries the final-round notice at the newest tool result, as the time-limit notice already does.
The notice in the host instructions is unchanged.
Revision 3 of `claude-sonnet` sets it.
In one test, one Claude Sonnet 5 (claude-sonnet-5) final round answered with one output token and no text.
Anthropic requests keep their tools declared on that round, because the conversation holds tool calls; `tool_choice` stays none.
The notice is payload only; transcript records and receipts are unchanged.
This is guidance to the model, not a boundary; the final round still runs no tool.
This amendment does not cover families that preserve thinking, whose notices already reach the newest turn.

## Exact citations for qwen-flash — 2026-10-06

Revision 8 of the qwen-flash presentation adds one guidance section: cite an item with its citation exactly as the tool result gave it, in full.
On iterations 592 and 598 Qwen cited items by shortened identifiers, which name nothing the host read, and the host's evidence check rightly refused those answers.
The check is unchanged; this is guidance to the model, not a boundary.

## Final-round tools — 2026-10-05

A family on an OpenAI-chat server may set `final_tools` to false.
Its answer-only final round then declares no tools; the tool calls and results already in the conversation stay in its messages.
Revision 7 of `qwen-flash` sets it.
In one test, Qwen's empty final rounds streamed only the role and a normal stop while spending output tokens.
With tools declared and `tool_choice` none, the server's tool parser took the model's call text out of the stream and dropped it.
The thinking switch of 2026-10-04 did not change that outcome.
This is guidance to the server, not a boundary; the final round still runs no tool.

## Final-round thinking — 2026-10-04

A family on an OpenAI-chat server may set `final_thinking` to false.
Its answer-only final round then sends `chat_template_kwargs.enable_thinking` false, and no other round changes.
The host's transport validation accepts that field only on a round with `tool_choice` none.
Revision 6 of `qwen-flash` sets it.
In one test, two of five Qwen skill runs ended in that round with output tokens and no answer text.
The decoder ignores reasoning deltas, so reasoning-only output reads as an empty answer.
This is guidance to the server's chat template, not a boundary.
This section does not change any other family or the final round's enforcement.

## Family round limit — 2026-09-26

A family presentation may now set a turn round limit within the ADR 0024 platform maximum of sixteen rounds.
This amends the statements below that the host retains ADR 0024's round limit and that a family profile inherits every presentation limit.
The default stays at eight rounds, and the host binds the limit once per turn at admission.
A family profile still cannot change authority, schemas, approvals, or evidence rules.
See the ADR 0024 amendment of 2026-09-26.

## Scope

This record defines one model-independent host tool loop with versioned provider adapters and model presentation profiles.
It groups models into families whose presentation is tuned from evidence.
It extends ADR 0024 (not in this repository), ADR 0068 (not in this repository), and the tenant endpoint rules in ADR 0076 (not in this repository).
It preserves each accepted provider route, owner binding, credential rule, budget, audit reservation, and connector effect boundary.
It does not add a provider, permit provider-hosted tools, change the guest `model.respond` wire, authorize connector writes, or qualify any model's answer quality.
It does not fix the final family boundaries; evaluation under ADR 0112 decides whether a grouping holds.

## Context

The host broker already reconstructs authoritative history and handles tool rounds for Anthropic and OpenAI-compatible transports.
The embedded Hermes guest sees one loopback compatibility provider and cannot choose a real endpoint or credential.
Upstream Hermes uses a shared agent loop, a tool registry, and provider-specific profiles or adapters.
Its provider flexibility is useful, but the platform's host must remain the authority for model selection and brokered effects.
The standing live suite (not in this repository) passed 19 of 27 Haiku cases on iteration266.
Some failures occurred before a tool ran, while others involved incomplete work or missing evidence.
The matched Opus comparison (not in this repository) also exposed an application guard that rejected two otherwise useful answers.
These results require separate measurement of adapter compatibility, model behavior, tool effects, and answer verification.
An endpoint metadata probe establishes reachability and model identity, not tool-call quality, as ADR 0076 states.

## Decision

### One authoritative turn loop

The host broker owns round order, the admitted run owner, model selection, provider credential, authoritative history, the current tool catalog, tool execution, audit reservation, usage budget, cancellation, and terminal outcome.
The model and guest may propose a tool call but cannot grant it authority.
Each proposed call resolves to one host-known operation and passes its current owner, policy, argument, approval, and effect checks before execution.
Tool discovery and description return only the current catalog and grant no authority.
The same broker boundary applies whether a tool was declared directly or reached through `tool_search` and `tool_call`.
Guest-local tools remain inside the workspace operating-system boundary and do not gain connector credentials or host privilege.
The host retains ADR 0024's round and size limits and ADR 0068's host-owned result reconstruction.
No provider adapter, Hermes hook, or evaluation component runs a privileged effect outside that loop.

### Provider adapters and model profiles

One host turn contract feeds a versioned provider adapter selected from trusted tenant or platform configuration before the first round.
An adapter serializes the host request and normalizes provider text, complete tool calls, usage, terminal state, and errors into bounded host events.
It validates every consumed action discriminator, declared tool name, call identifier, argument type, sequence, usage field, and terminal condition.
It ignores additive metadata only where ADR 0068 permits and never promotes metadata into authority or evidence.
Partial streamed arguments remain inert until the adapter has received and validated a complete call.
The adapter cannot choose another model, endpoint, credential, tool, or retry policy.
The host records the selected endpoint revision, adapter revision, model identifier, family assignment revision, resolved presentation profile revision, and tool catalog revision for each attempted round.
The existing exact-replay and unknown-outcome rules apply across every provider.
An uncertain provider effect is never repeated merely to obtain a cleaner model answer.

A model presentation profile describes supported API dialect, tool-call mode, streaming and parallel-call behavior, schema constraints, context and output bounds, and any server parser or chat-template requirement.
The profile may select a bounded subset, order, description, or direct-versus-deferred presentation of the same host-authorized tool catalog.
It cannot change operation schemas, effect class, approval requirements, identity, result semantics, or evidence rules.
The model does not select or edit its presentation profile.
An unsupported capability fails preflight or the round with a closed diagnostic instead of silently dropping a required parameter or falling back to another model.
The existing tenant selection remains effective per turn and the in-progress turn remains on its selected profile.
An OpenAI-compatible model-list probe is followed by tool-use qualification before that model is considered capable of a tool-bearing production profile.

### Model families

The host resolves a presentation profile in three layers, and the most specific layer wins.
The dialect layer names the provider wire and parser, such as Anthropic Messages or OpenAI-compatible with a named vLLM tool parser.
The dialect layer fixes adapter validation and is never tuned for model behavior.
The family layer holds the tuned presentation and host-authored family guidance.
The exact-model layer holds only overrides with recorded evidence, such as thinking-block support or a known tool-call quirk.
The initial families are `claude-opus` and `claude-haiku`, with one family for each vLLM resident line.
This grouping by product tier is a starting hypothesis, not a finding.
Model generation may predict tool behavior better than tier, and evaluation may split or merge families.

Family membership is an explicit, versioned host record that lists exact model identifiers.
A new model version joins a family only after it passes tool-use qualification under that family's profile.
Until then it takes the family of the closest earlier listed version, or runs on the neutral profile for its dialect (amendment of 2026-12-29).
A model that performs worse under its family profile than under the neutral profile is evidence to split that family.
Family guidance is host-authored text under version control and belongs to the host-owned instructions of ADR 0024.
Tenants, guests, and models do not supply or edit family guidance.
A family profile inherits every limit of a presentation profile and cannot change authority, schemas, approvals, or evidence rules.
A family profile is an application guard, not a security boundary.
A change to a family profile or its membership is promoted only through the ADR 0112 evaluation gate.

### Diagnostic stages

The host classifies a failed turn at the first established failing stage: endpoint selection, transport, provider protocol, adapter schema, tool routing, authority review, tool execution, evidence verification, or answer completion.
The diagnosis states an observed failure and does not infer model intent from an absent tool call.
Each adapter emits fixed non-content reason codes and static schema field paths for rejected provider shapes.
Operator diagnostics may include a safe correlation identifier and bounded counts but no provider text, unknown attacker-chosen field names, connector bodies, prompts, reasoning, or credentials.
Public failure text remains the closed catalog required by ADR 0068.
Diagnostic refinement does not authorize a retry or change a terminal outcome.

## Consequences

The same broker logic can serve more than one selected model without copying tool policy into each transport.
Different model presentations can improve reliability while preserving a common effect contract.
Provider upgrades and server parser changes need versioned compatibility evidence.
The host must distinguish a malformed provider event from a valid model call that fails a tool schema or policy check.
The existing broker is the broker boundary for host-relayed effects.
Presentation selection and diagnostic classification are application guards, not new security boundaries.

## Rejected defaults

- Giving each provider its own tool executor, approval path, or audit ledger would create inconsistent effect rules.
- Sending every model an identical large tool declaration set would make model compatibility an unmeasured assumption.
- Repairing arbitrary malformed calls into executable operations would turn guesses into effects.
- Treating model discovery, one successful chat reply, or a passing fake-provider test as tool-use qualification would overstate the evidence.
- Silently switching providers after refusal or an uncertain attempt would break the selected route and accounting contract.
- Enabling upstream Hermes provider fallback or auxiliary inference in the guest would bypass host selection and reservations.

## Open implementation decisions

- Choose the smallest profile metadata and revision format that fits the existing endpoint and ledger records.
- Decide whether a provider needs an explicit compatibility variant or whether an existing adapter can represent its accepted wire without ambiguity.
- Measure direct and deferred tool presentation per family before making either a default.
- Choose the neutral profile for each dialect and the qualification cases that admit a model to a family.
- Decide whether pinned guest tool declarations become a pinned table per family or stay identical for all families.
- Decide whether tier, generation, or observed behavior best predicts family membership once more than one version of a tier has been measured.
- Choose bounded diagnostic codes for the Anthropic `tool_use` start rejection without retaining response content.
- Define the minimum tool-use qualification for each new vLLM server configuration and model revision.

## Required behavioral tests

1. Run the same synthetic read-only tool scenario through two provider adapters and observe the same authorized host operation and evidence requirements.
2. Send a fragmented valid tool call and observe no effect until the complete declared name and arguments pass validation.
3. Send an undeclared name, malformed arguments, duplicate call identifier, unsupported action type, or incomplete stream and observe a closed denial with no effect.
4. Change a model presentation profile and observe unchanged host authorization, approval, audit, and tool-result semantics.
5. Select a model whose server lacks its declared tool parser or capability and observe refusal before a privileged effect.
6. Cancel or disconnect after an uncertain provider attempt and observe no replacement inference or duplicate tool effect.
7. Switch a tenant's model between turns and observe distinct recorded revisions while an active turn stays on its original profile.
8. Compare a direct tool and a deferred wrapper that resolve to the same operation and observe identical final host checks.
9. Reject a foreign or stale owner and observe the same denial regardless of provider or presentation profile.
10. Inspect operator and public diagnostics after a malformed synthetic stream and observe the fixed stage and code without provider content or secrets.
11. Select a model identifier absent from every family record and observe the family of the closest earlier listed version in the round record, or the neutral profile for its dialect when there is none.
12. Add a model identifier to a family record and observe the family profile only on turns admitted after that membership revision.
13. Define a family, an exact-model override, and a dialect default for the same setting and observe the exact-model value in the resolved profile.
14. Run the standing suite under a family profile and under the neutral profile for the same model and observe both results bound to their profile revisions.

## Sources

- [Hermes agent loop](https://hermes-agent.nousresearch.com/docs/developer-guide/agent-loop) and [tool runtime](https://hermes-agent.nousresearch.com/docs/developer-guide/tools-runtime).
- [Hermes model provider plugins](https://hermes-agent.nousresearch.com/docs/developer-guide/model-provider-plugin).
- [Anthropic tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/how-tool-use-works) and [streaming tool input](https://platform.claude.com/docs/en/docs/agents-and-tools/tool-use/fine-grained-tool-streaming).
- [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling) and [vLLM tool calling](https://docs.vllm.ai/en/latest/features/tool_calling/).
