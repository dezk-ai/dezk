# ADR 0289: Model settings in admin

- Status: Accepted
- Date: 2026-11-15
- Decision owners: Product owner
- Issue: An internal issue
- Builds on: ADR 0045 (not in this repository), ADR 0076 (not in this repository), [ADR 0119](0119-hybrid-host-tool-catalog.md), [ADR 0141](0141-chat-message-attachments.md)

## Scope

This record makes behaviour that depends on one model a setting of that model in admin.
It covers eight settings: prompt caching, the presentation a model behaves like, image input, the round limit and run time of a turn, the reasoning effort and sampling of a turn, the strict tool rules, the skill list, and a cache warm-up.
Each setting is delivered by its own merge request, and this record says which ones are done.

This record does not move the family guidance text, the directly attached host tools, the final-round switches or the preload counts into admin.
Each of those answers a measured failure of one model family, and ADR 0119 requires paired evaluation evidence to change it.

## Context

Before this record, an administrator set the provider, address, model name, context window, maximum response, key, effort and availability of a model.
Everything else came from `workspaces/model_family.py`, which matches a presentation to an exact model name, or from the host environment.
A model name that the table does not list, such as Claude Fable 5.1 or a self-hosted Gemma, gets the neutral presentation of its dialect.

Prompt caching was an example.
ADR 0045 enabled Anthropic cache breakpoints only for a family whose presentation allowed it and a tenant that the host listed in `AGENT_PLATFORM_ANTHROPIC_CACHE_TENANTS`.
Only the old `claude-sonnet-5` family allowed it, and in a test the list named a tenant that no company has.
In a test, no Claude round read from the cache.
OpenAI rounds, which cache without breakpoints, went from 10% to 83% of their input read from cache after an internal change kept the prompt prefix of each turn stable.

## Decision

### 1. Prompt caching (done)

`ModelEndpoint.prompt_cache` is a setting of each model revision, on by default (owner, 2026-11-15).
The registry answer of an Anthropic model carries `prompt_cache: true` when the setting is on.
No other kind carries it, because those providers cache a matching prefix by themselves.
The worker turns caching on in the profile from that field (`model_prompt_cache`).
The profile then marks its breakpoints as ADR 0045 describes.
A profile that replays its own thinking caches too.
Before that change it kept caching off, so the models that must think (Sonnet 5.5, Opus 5.5 and Fable 5.1) never cached; the rule had no recorded reason.
The breakpoints sit on the system text and tool results only, never on a thinking block, and Anthropic keeps the cache valid when replayed thinking blocks come back unchanged.
The host list `AGENT_PLATFORM_ANTHROPIC_CACHE_TENANTS` and the family flag no longer decide it.
The presentation field stays only so that recorded presentations keep their revision.

ADR 0045 allowed caching only where a tenant has its own provider key.
Every model key is a company key (`ModelKey.organization`), so every Anthropic model in admin obeys that rule.
ADR 0045 also left one question to the product owner: whether the customer terms promise anything stricter than the zero data retention of the provider.
The product owner confirmed on 2026-11-15 that they do not, and chose caching on by default.
Anthropic keeps the cached state in memory only, for the five-minute lifetime, and keeps the cache of each organization separate.

A change of the setting changes no connection, so it needs no new Test.
A form without the field keeps the saved setting, as for effort.

### 2. Behaves like (done)

An administrator chooses the presentation of a model name that the family table does not list.
`ModelEndpoint.family` holds a key of `BEHAVES_LIKE` in `workspaces/model_family.py`, or "" for no choice.
Without a choice, a new version of a listed model takes the family of the closest earlier version, and any other name gets the neutral presentation (ADR 0111 amendment of 2026-12-29).
The form then names that earlier version beside Default.
The choices are the measured families of the dialect that the model's kind and address run with (`endpoint_dialect`).
A model name that the table lists keeps its measured family: a save drops the choice, and the registry answer refuses one.
The registry answer carries `family`, and each endpoint profile resolves its presentation with it.
A save refuses a choice that the model cannot run with, such as a family that forbids thinking for a model that must think.
A change of the choice needs no new Test, like caching.
In a test, this gives Claude Fable 5.1 and a self-hosted Gemma the tested settings of a known model instead of the neutral ones.

### 3. Reads images (done)

`ModelEndpoint.reads_images` says whether the model reads images, off by default.
Before this record, only an Anthropic model received the images that a member attaches to a message (ADR 0141).
The registry answer of an OpenAI or self-hosted (llama-server) model carries `images: true` when the setting is on.
No other kind carries it: an Anthropic model always reads images, and the other kinds have no image encoding.
The profile then sends each image as an `image_url` part with a data URL, or as an `input_image` part on the Responses API.
A profile without the setting refuses a message with images, as before.
The size check counts each image as 2,000 tokens and does not count its encoded bytes.
The profile version gets `+images`, so a recorded presentation shows that the model received images.
Images in tool results, such as those that `vision_analyze` reads, also go to a model with the setting.
The OpenAI chat wire has no image part in a `tool` message, so the profile sends them after every result of the round, in a user message.
That message names the tool and the call that the images belong to.
A change of the setting needs no new Test, like caching.
An administrator who turns it on for a model that cannot read images gets a provider error at the turn, not at the save.

### 4. Step limit and run time (done)

`ModelEndpoint.round_limit` and `ModelEndpoint.run_seconds` hold the round limit and run time of a turn with the model.
The value 0, the default, keeps the limit of the family presentation.
A save refuses a value outside the platform bounds: 2 to 100 rounds (ADR 0024) and 300 to 900 seconds.
The registry answer carries `rounds` and `run_seconds` for an Anthropic, OpenAI or llama-server model.
An Ollama profile has no family presentation, so its answer does not carry them.
The profile replaces the limits of its presentation and adds `+rounds-N` and `+time-N` to its version.
A neutral presentation now accepts the two limits, because they are turn bounds and not presentation.
The host binds both limits once at admission, as before, so a change applies from the next turn.
The host drives every turn and counts its rounds, so the guest image sets no maximum (ADR 0024 amendment 2026-11-16).
The form names the round limit "Step limit", and shows the fields only when it edits a model.
A change needs no new Test, like caching.

### 5. Effort and sampling (done)

An administrator already sets the reasoning effort of every family that has measured levels.
An Anthropic model takes the levels that its connection test reads from the provider.
The GPT-6 and GPT-6.1 families take the levels of `ADMIN_EFFORTS`.
The GPT-5.5, Qwen and neutral presentations declare no level, so this record adds none.
A level that is not measured can fail at the provider, and the platform has no evidence for one.
An administrator can choose Behaves like to give an unlisted model the levels of a measured family.

Amendment (2026-12-09, product owner): `AnthropicProfileV2.max_output_tokens` defaults to 16,384, and `KNOWN_OUTPUT_LIMITS` includes `claude-opus-5` (128,000) and `claude-haiku-5-5` (128,000), clamped by `OUTPUT_TOKENS` in the Admin Models form.
When an Anthropic model requires thinking and no effort is saved, the runtime and the picker default to `medium` at `max_output_tokens >= 16384` and keep `low` below that ceiling so smaller legacy limits leave room for visible output.
The `gpt-responses` family presentation (revision 3) also defaults to `medium` reasoning effort, and `default_effort` resolves OpenAI endpoints with their saved `family` so unlisted models using Behaves like match the runtime.

`ModelEndpoint.sampling` holds the sampling of a self-hosted model: any of temperature, top-p, top-k, min-p and presence penalty.
An empty value, the default, keeps the sampling of the family presentation.
Only a llama-server model or an OpenAI-compatible server that is not the OpenAI API takes it, because the OpenAI API refuses most of these fields.
A save refuses a value outside the bounds that a family presentation has, and drops the setting for another kind.
The registry answer carries `sampling`, and the profile replaces the sampling of its presentation with it.
A neutral presentation now accepts sampling, because it is an administrator's setting of one model and not measured presentation.
The profile version gets `+sampling-` and a digest of the values, so a recorded turn shows which sampling it used.
The form shows the fields in an Advanced sampling section when it edits a self-hosted model.
A change needs no new Test, like caching.

### 6. Strict tool rules (done)

The published instructions carry two blocks of the pinned Hermes prompt: tool-use enforcement and execution discipline.
They were written for Qwen, and every model received them, about 6 KB in each request.
`ModelEndpoint.strict_tool_rules` says whether a model gets them, on by default, so no model changes until an administrator acts.
The registry answer carries `strict_tools: false` only when the setting is off.
The broker then removes the two blocks from the instructions of that model's turn.
The product owner refused to choose the blocks by a list of model names in code (2026-11-15), so the setting decides.
A change needs no new Test, like caching.

Amendment (2026-12-09, product owner): existing model revisions keep their saved setting unchanged.
When an administrator registers a new thinking Anthropic model (`claude-thinking` or thinking required) or a new OpenAI Responses API model without specifying `strict_tool_rules`, `register_model_endpoint` initializes `strict_tool_rules` to `False` so those models do not pay 6 KB of Qwen-targeted enforcement and verification instructions by default.
Self-hosted, Ollama, Haiku, and OpenAI Chat Completions models still start with `strict_tool_rules` on, and an administrator can toggle the setting on any model at any time.

### 7. Skill list (done)

The instructions list each skill that a turn may read, with a description of up to 200 characters, in about 8 KB.
On Gemma 4 (`local-agent:latest`, 25.2B parameters, Q4_K_M), a replay of 13 prompts found the right skill 12 times in 26 with that list.
It found it 8 times without a list, 12 times with names only, and 24 times with names only and the three best matches described in the turn.
Anthropic, OpenAI Codex and Hermes 0.21.5 all keep every skill name in context, and none removes the list.
`ModelEndpoint.skill_list` is `described` by default, so no model changes until an administrator acts.
With `matches`, the registry answer carries `skill_list: "matches"`.
The broker then lists every skill by name only, in a fixed order, so the cached prefix does not change with the message.
The runtime block of each round describes at most three skills that share the rarest words of the member's message.
The skills that the host reads for the turn are not named again.
The match is model guidance, not an authorization control: the tool that reads a skill checks it again.
A change needs no new Test, like caching.

### 8. Cache warm-up (done)

Each turn's first request extends the previous turn's request only up to the end of the previous member message.
After it, the previous request held that turn's host preload and runtime block, about 1,500 to 8,000 tokens.
llama.cpp resumes a sliding-window model's prompt cache (Gemma 4 on Ollama) only from a checkpoint, and it keeps its last checkpoint about 513 tokens before a prompt's end, so every turn processed the whole prompt again: 18 s for 37K tokens in a test.
With `ModelEndpoint.cache_warmup` on, the broker sends one request of one output token before the model's first round of a turn.
It has the round's reviewed instructions and tools and its messages up to the member's message, so the server keeps a checkpoint there and the next turn resumes from it.
In a test, the prompt processing of a turn of 10K to 12K tokens went from about 4.6 s to 0.8 s.
The request uses the single-call path of the context summary: the turn's policy decision, audit reservation, budget, key handling and cancellation; its answer is dropped, and a failed warm-up changes nothing.
The setting is offered for the kinds that take sampling, llama-server and an OpenAI-compatible server that is not the OpenAI API; it is off by default, because other servers gain nothing from the extra request.
It helps models whose cache llama.cpp can only restore from a checkpoint: sliding-window attention (Gemma 2–4, gpt-oss, Llama 4) and hybrid linear attention (Qwen3-Next, Kimi Linear).
Models with full attention (DeepSeek V3, Kimi K2, most Qwen3 models) cut their cache back to the divergence and reuse the rest, so they do not need it.
These examples are from the models' published architectures; only Gemma 4 was measured in a test.
An administrator can tell from the server log: llama.cpp writes "forcing full prompt re-processing" on every turn when the setting would help.
The registry answer carries `cache_warmup: true` only when it is on for such a kind.

### 9. Effort for an unlisted self-hosted model (done)

An OpenAI-compatible server that is not the OpenAI API now offers the effort levels `none`, `low`, `medium` and `high` for a model that has no measured family.
Before, such a model had no effort setting and always reasoned at the server's default.
In a test, Gemma 4 on Ollama gave a one-sentence answer with 682 output tokens by default, 439 at `low` and 31 at `none`, at about 96 tokens a second.
The level is an administrator's setting of one model, as sampling is, so a neutral presentation takes it.
The request carries it at the top level, where Ollama and vLLM read it, and in `chat_template_kwargs`, where llama-server templates read it.
Ollama ignored the level when it was only in `chat_template_kwargs`.
A model that has a measured family keeps that family's levels.
A model can ignore the level; the administrator checks the output token counts after a change.

### 10. Check before ending (done)

ADR 0250 "Corrections" states how many corrections a turn may take, in one place.
Some models end a turn with a progress line between steps, so the work stops before it is done.
In a test, Qwen 3.8 ended a 15-item research turn in this way again and again, each time with new wording ("5 confirmed. Continuing with batch 2.", "Let me confirm ...", "That's 11. Need 4 more ..."), so the word checks of ADR 0250 did not catch every stop.
With `ModelEndpoint.check_ending` on, the `stopped_early` row of ADR 0250 corrects every text-only end of a turn that made a tool call, before half the turn's round limit, whatever its wording.
The corrective round asks the model to continue with the next tool call or to give the complete final answer.
A correction after the first needs a tool round since the previous one, so a finished answer costs exactly one more round.
The setting is offered for every kind and is off by default, because a model that finishes on its own gains nothing and pays for one more round.
The registry answer carries `check_ending: true` only when it is on.

Amendment of 2026-11-19.
A finished answer did not cost exactly one more round.
In a test, Haiku 5.5 with the check on answered, was checked, made one tool call to look at its run, gave the same finished answer, and was checked again: eight times in one turn.
The host shows the member's request again after each check, and the model read that copy as a new request and started the finished work again.
The check now reads no wording only once in a turn: after one `stopped_early` correction, an answer is checked again only when it says that more work follows, as without the setting.
The corrective text says that the member has already seen the answer and that the request shown again is the same request.
This does not change the decision of an internal issue: a turn still has no fixed limit on corrections.

Amendment of 2026-11-20 (step A).
The single check of an internal change still corrected finished answers: in a test, five of five Haiku 5.5 tool turns got one `stopped_early` correction, and at least four answers were already finished.
After the correction Haiku 5.5 ran a finished command again and said that the member's message repeated the earlier request.
A corrective round no longer shows the member's request again; it ends on a short host line that continues the same request (ADR 0250).
The corrective text no longer says that the request is shown again.
Step B of an internal change makes the check a model call without tools that decides whether the turn is finished; it is not done yet.

Amendment of 2026-11-20 (step B).
The setting is now a model check.
When the `stopped_early` row would correct a turn only because the setting is on, the host first sends one call of the turn's model without tools.
The call gets the member's request, the names of the turn's tool calls and the answer, and answers `FINISHED` or `NOT FINISHED:` with the open step.
Only `NOT FINISHED` corrects, once in a turn, and the correction names the open step.
A finished turn costs one short call, not a corrective round with tools.
A refused or unclear check corrects nothing.
An answer that says that more work follows is still corrected by its wording, without the call.
The call uses the brokered single call of the turn (ADR 0024): the turn's policy decision, audit reservation, budget, key handling and cancellation.
Its request identifier comes from the message and the round, so a replay reads the recorded verdict.
The run report lists the checks in `ending_checks`, with the round and the verdict and no model text; they are not corrections.
This is an application guard on the model's answer, not a security boundary.

Correction of 2026-11-20.
In a test, every check was `unavailable` on Qwen 3.8 Flash Next and Haiku 5.5, so no check corrected a turn.
The call reused the call observer that the last round left on the transport, and the transport refused it before it sent the request.
Each host-only call now gets its own transport without that observer.
An `unavailable` check also records the reason in `ending_checks`: the fixed text of the refusal, or only the error type.

Amendment of 2026-11-20 (owner decision of the same day).
In a test, Qwen 3.8 Flash Next stopped again after its one correction, and its narration stood as the answer.
A later stop is now checked again and corrected again when the check says `NOT FINISHED`.
The ledger still allows a correction only after a round with tool calls and within the turn's limit.
The check applies only in the first half of the round limit, as before.
At the model's correction limit (section 11) the final answer round without tools of an internal change follows.
Each host-only call of a turn keeps its own ledger row, keyed by its request identifier, so a turn can have more than one check.
When the model sets no correction limit, the check corrects a turn at most three times (`REPEAT_CORRECTIONS`): in a test, Haiku 5.5 stopped again after each of 8 corrections and never answered.
At a limit a stop is checked once more, and only a `NOT FINISHED` stop gets the final answer round; a finished answer stands.
A stop again right after a correction, with no tool round since it, is treated as a limit too (owner, 2026-11-20): in a test, Haiku 5.5 answered its correction by asking the member again whether to continue.

Correction of 2026-11-20.
In a test, Haiku 5.5 as the checker said `NOT FINISHED` when the answer rightly waited for the member: a request to sign in and a request to confirm a host fingerprint.
The request still had steps after that member step, and the check read them as open work.
The check now asks only whether the assistant stopped before work that it can do now without the member.
An answer that asks the member to sign in, approve, confirm, choose, reply or give information is finished.

### 11. Maximum corrections per turn (done)

ADR 0250 "Corrections" states the current rule in one place, with every source of a turn's correction limit.
The amendments below record how the rule came to be.

Amendment of 2026-11-19 (owner decision of the same day).
The owner decision of 2026-11-17 gives a turn no fixed limit on follow-through corrections.
That default does not change.
In a test, a Law Firm Watch turn on Qwen 3.8 Flash Next took 8 or more corrections, gave a complete answer at round 29, and then ran the finished task again until round 51.
`ModelEndpoint.correction_limit` lets the administrator set the most corrections one turn may take on a model, from 1 to 99.
0, an empty field in the form, keeps the default: no limit.
The host binds the limit to the turn's ledger row when the turn starts.
The ledger counts the turn's corrective continuations, so a reconnected worker decides the same way.
When the turn has used the limit, a follow-through finding does not correct and does not fail: the model's answer stands as it wrote it.
The run report records the round where this happened as `correction_limit_reached`.
The run report also records every correction as `follow_through_correction_count`; the list `follow_through_corrections` keeps the first 8.
The registry answer carries `correction_limit` only when a limit is set.
This is an application guard, not a security boundary.

Amendment of 2026-11-19 (owner decision of the same day).
In a test, a Qwen 3.8 turn with a limit of 3 reached the limit at round 16, and the member got a mid-work sentence as the answer: "Let me audit which in-window candidates are already recorded."
The answer no longer stands as the model wrote it.
When the turn has used the limit and a follow-through finding would correct, the round ends as a corrective continuation with the code `correction-limit-final`.
The ledger accepts this one continuation past the limit.
The next round is the turn's final answer round: it offers no tools and carries the final answer instruction, as at the step and time limits (ADR 0131).
Its answer is marked `stopped: corrections`, and the chat shows it paused at the correction limit, with a request to check the answer and a Continue control.
The run report records the final answer round as `correction_limit_final_round`.
Amendment of 2026-11-20.
In a test, the Qwen 3.8 final answer round wrote only a tool call as text, so its answer was empty and the turn failed with `model-answer-empty`.
When a final answer round with no tools writes only a tool call as text, and a round and run time remain, the round ends as a corrective continuation with the code `final-tool-call-retry`.
The ledger accepts this continuation once in a turn, with no stored text and no declarations.
The next round is again the final answer round, and its instruction says that tools are closed and the call did not run.
Pinned Hermes retries an empty iteration-limit summary once in the same way.
A second empty reply fails with `model-answer-empty`, as before.

Proposed amendment of 2026-12-28. The product owner has not accepted it.
A model can end an ordinary round with no text and no tool call, and one such reply failed the whole turn.
The round now ends as a corrective continuation with the code `empty-answer-retry`, and the next round tells the model that its reply was empty.
The tools stay open in that round.
This is a correction: it counts toward the correction limit of the turn, a turn takes it once, and it needs a later round and run time.
When no round or correction remains, or the second reply is also empty, the turn fails with `model-answer-empty`, as before.

## Consequences

- At the upgrade that adds the field, every Anthropic model has caching on. A cached round charges the cache write rate once and the cache read rate after it, so a turn of several rounds costs less and a single round costs a little more.
- The registry answer changes for every Anthropic model, so node model settings and their document digests change once.
- Caching is a cost control, not an isolation or confidentiality boundary (ADR 0045).

## Amendment — 2026-11-20, issue 1323: the only check of an ending

ADR 0250 (amendment of 2026-11-20) removes the wording checks of an answer.
After that change, Check before ending of section 10 is the only way that the host corrects a turn that ends before its work is done.
Its `stopped_early` row reads no wording.
