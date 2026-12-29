# ADR 0290: Compact long conversations with a stored summary

## Status

Proposed (2026-11-15). An internal issue.
The product owner made the two decisions in "Owner decisions" on 2026-11-15.

## Scope

This record replaces the host's drop of old turns with a stored summary of them.
It amends the ADR 0024 section "Opt-in host context projection" (2026-09-21): the summary is now stored, and the host compactor does not use the guest Hermes class.
It covers the agent conversations of members.
It does not cover room turns or agent messages.
The amendment of 2026-11-17 below covers one long turn with many tool calls.
Room turns keep ADR 0133 and ADR 0254: a summary of a member's conversation never enters a room turn.
The current-turn window stays as it is.

## Context

The content service puts the member's message and the agent's final answer of each earlier turn into the model context (`agent.context`).
The broker keeps the newest 112 messages (`MESSAGE_WINDOW`) and drops older turns with no summary.
It tells the model "N earlier messages of this conversation are not shown".
The window counts messages, not tokens.
A history over 576 KiB fails the turn before the broker runs, with "Agent context exceeds the service limit."
On a test install, the longest conversation has 99 turns, so most of its start is not shown to the model.

ADR 0024 connects the pinned Hermes compressor through `ContextCompressor.project` in `workspaces/model_compression.py`.
No launcher passes it to the broker, Hermes is not importable on the host, and the projection is not stored, so each turn would summarize again.

Hermes 0.22.5 (`agent/context_compressor.py`, MIT licence, Nous Research) compacts at a share of the model's context window.
It keeps the system prompt, the first messages and a recent tail of 10K to 25K tokens, and summarizes the middle in one model call.
A later compaction updates the earlier summary.
The summary is one message marked "[CONTEXT COMPACTION — REFERENCE ONLY]".

## Owner decisions (2026-11-15)

1. The threshold is a setting of each model in Admin → Models, "Compact at", as a percentage of the model's context window (the ADR 0289 pattern).
   The default is 75 %, the Hermes value for context windows under 512K tokens.
   The recent tail follows the Hermes rule and is not a setting.
2. Members see a short notice in the conversation when it is compacted, and they have a `/compact` command with an optional focus topic.

## Decision

### 1. The host compactor

`workspaces/conversation_compaction.py` holds the host compactor.
It ports from Hermes 0.22.5 the summary prompt, the update prompt, the summary sections, the reference-only marker and the tail rule.
It keeps the Hermes copyright notice for the ported text.
It does not import Hermes: the host history holds only text turns, so the Hermes parts that shorten tool results and keep tool call pairs do not apply.
`HermesContextCompressor` and its probe script are removed with the slice that wires the host compactor.

The compactor estimates tokens as UTF-8 bytes divided by 4, as Hermes does without a provider count.
The threshold is the model's share of its context window or of the host's context bound (`MAX_CONTEXT_BYTES`, 256 KiB, about 64K tokens), whichever is smaller, because the host refuses a larger context before any model call.
It compacts when the estimate of the instructions and history passes the threshold, or when the history has more messages than the broker's 112-message window, so that turns are summarized before the window drops them.
It keeps as written a tail of the newest whole turns: at least the last turn, and up to 20 % of the threshold, bounded to 10K–25K tokens.
It summarizes the earlier stored summary, if any, and the turns between that summary and the tail.
The summary target is 10 % of the threshold, bounded to 2K–10K tokens.

### 2. The stored summary

The content service stores one summary for each conversation as an encrypted content row of kind `summary`, beside the conversation's `title` row.
The row holds the summary text and the message identifier of the last turn that the summary covers.
A new summary deletes and writes the row in one transaction, as a rename does, because runtime has no UPDATE on content rows.
Saved history stays complete; the summary never replaces a turn.

`agent.context` builds the history from the summary and the turns after the turn that it covers.
The summary is the first message pair: a user message that starts with the reference-only marker and holds the summary, and a fixed assistant reply.
The summary does not go into the instructions, because it is historical content, not an instruction.
The prefix stays the same between rounds of a turn and between turns until the next compaction, so the prompt cache holds.

A new content action `agent.summary` stores a summary for the conversation of the run.
The tenant, subject and conversation come from the grant; the request names only the covered message identifier and the text.
The content service refuses a message identifier that is not an earlier turn of that conversation, and a text over the summary bound.

### 3. When the host compacts

The broker compacts at the start of a turn, before its first model round, when the setting is on and the history passes the threshold.
The amendment of 2026-11-18 also compacts a turn after its answer, from 90 % of the threshold.
The summary call uses the turn's model profile, authority checks, policy decision, budget ledger, audit reservation and cancellation path, as ADR 0024 says.
At most one summary call is made for each admitted message.
A summary is never shown as the answer, and the summary call has no tools.
A failed or refused summary call leaves the stored summary and the history unchanged and continues the turn with the old window, so a compaction failure does not fail a turn that fits.
This changes the ADR 0024 rule that a failed summary call fails the turn; a canceled turn still ends.
A room turn and a delegated child never compact.

### 4. A context that does not fit

When the profile's own check finds a round's built context too large, the broker compacts and builds the round once more.
The check runs before the round's review, policy decision, reservation and provider call, so the refused build has no effect.
It runs even when the setting is off, at the default share of 75 %, because the turn would otherwise fail.
A context that still does not fit fails with the existing `model-context-limit` or `model-context-size-limit` message, which tells the member to start a new conversation.
A refusal by the provider after the call is not retried: the ledger keeps that round's failure, and the next turn compacts by the threshold.
The 576 KiB frame bound stays: an agent context over it leaves out its oldest turns after the summary until it fits, and the broker compacts the rest, instead of failing with "Agent context exceeds the service limit."

### 5. The setting

`ModelEndpoint.compact_at` is a percentage from 20 to 95, or 0 for the platform default.
The registry answer carries `compact_at` only when it is not 0.
The platform default was off until summary quality was proved in a test.
On 2026-11-16 Claude Haiku 5.5 (`claude-haiku-5-5`) and Gemma (`local-agent:latest`) each answered 9 of 9 planted facts after `/compact`, 7 of them only in the summary, and redacted a planted secret.
Qwen 3.8 Flash Next (`qwen3.8-flash-next`) was not checked: its server was down, and the product owner chose Gemma in its place.
Slice 5 sets the platform default to 75 %.

### 6. Members

When a turn compacts, the content service writes a `compacted` mark on that turn in the transaction that stores the summary, and the conversation shows "Earlier messages were summarized to keep this conversation going." under it.
`/compact` with an optional focus topic of up to 200 characters is an ordinary message, as a `/skill-name` message is: the composer lists it and sends it unchanged.
The broker reads it as the turn's request, compacts even under the threshold and with the setting off, and puts the focus topic into the summary prompt as Hermes does.
The runtime block then tells the model to say in one short sentence whether the earlier messages were summarized, without tools.

### 7. The context pill (owner 2026-11-16)

A turn that can compact measures the history that it sends with the estimate of section 3, in percent of its threshold.
A completed finish carries that whole percent, from 0 to 999, as `context`; the content service stores it as a `context_fill` mark on the turn.
A history read with details returns it as `context_percent`, and the chat shows the latest value in a pill with a brain glyph.
At 100 % the next turn compacts; the pill shows at most 100 % and turns amber from 80 %.
The value is an estimate of the turn's start, without its own answer, and it updates when a turn finishes.
A room turn and a delegated child do not compact and carry no value.
The pill is a display; it is not a control and it does not change when the host compacts.

## Slices

1. The setting (section 5) and this record.
2. The host compactor, the stored summary and the compaction at turn start (sections 1–3), off by default.
3. The retry and the message for a context that does not fit (section 4).
4. The notice and `/compact` (section 6).
5. Summary quality on Haiku 5.5 and Qwen 3.8, then the default of 75 %.

## Consequences

- A long conversation keeps its early goals and decisions in a summary instead of losing them.
- Each compaction costs one model call and breaks the prompt cache one time.
- Summary quality depends on the model; a weak summary loses detail that the old window also lost.
- The 112-message window stays as a bound inside the turn; between turns, compaction runs before the window would drop a turn.
- Amendment 2026-11-19: when the window drops steps of the current turn, the round's instructions list each dropped step with its tool, its key argument and its outcome.
  The note that tells the model to ask the user stays for earlier turns only.
  The list adds no message, so the transport bound of 128 messages and call and result pairing stay unchanged.
  The run report counts these messages as `window_summarized`.

## Claim discipline

Compaction is a context feature, not a control.
The summary rules are application guards in the host model broker and the content service.
A summary is historical content: it grants no tool, permission or approval.

## Amendment, 2026-11-23: the context pill's tokens and cache

The product owner asked on 2026-11-23 that the context pill give the context size, the remaining context and whether caching works when a member opens it.

1. A completed finish may carry `context_tokens` beside its percent: `window`, `threshold` and `used` (the estimate of section 3), in tokens, and `caching_off` true when the company turned prompt caching off for an Anthropic model (ADR 0289).
   The content service checks the closed shape and stores it in the turn's `context_fill` record; a turn finished before this has only its percent.
2. The run usage read adds `cache_read_tokens` and `cache_write_tokens` when a round of the run reported a cache count, and `largest_input_tokens`, the largest provider-counted request of the run.
   A run whose provider reported no cache count has no cache fields, never 0.
3. The pill's explanation shows the window, the summary point, the history and what is left of it, the largest request of the latest reply, and the share of input read from cache, or "Off for this model", or "Not reported by this model's provider".
   It says that the history counts only the messages kept between replies, so a reply that reads long documents shows them in its largest request.

These are display facts; they grant nothing and are not a boundary.

## Amendment, 2026-11-23: the Hermes threshold for long windows

The product owner decided on 2026-11-23 to let a model use more of a long window, as pinned Hermes 0.21.5 does.
Before this amendment, the host context bound of 256 KiB set the threshold for every window over about 64K tokens.
Fable 5.2 and GPT-6.2 Astra, with windows of 1M tokens, compacted at about 48K tokens.

Hermes compacts at 50 % of a window of 512K tokens or more, and at 75 % of a smaller window (`compression.threshold`).
It never lets the trigger pass 256,000 tokens (`compression.threshold_tokens`).

1. The default share is 50 % for a window of 512K tokens or more, and 75 % for a smaller window.
   A model's "Compact at" setting replaces the default, as before.
2. The threshold is the share of the window, and at most 256,000 tokens (`THRESHOLD_CAP_TOKENS`).
   The host context bound no longer sets it.
3. The host context bound (`MAX_CONTEXT_BYTES`) is 1,280 KiB.
   The cap at four bytes for each token is about 1,000,000 bytes, and the rest is room for the instructions, the tools and the rounds of one turn.
   The guest frame bound (`MAX_FRAME_BYTES`, 576 KiB) does not change, because the host assembles the context and no guest frame carries it.
4. A request holds at most 256 messages (`MAX_CONTEXT_MESSAGES`, 128 before), and the broker keeps 224 (`MESSAGE_WINDOW`, 112 before).
   Without this change, the message count stopped a long window at about 85K tokens.
5. The kept tail holds at most 56 messages, as before, and at most half the threshold.
   With the larger window, a small threshold no longer limits the tail by its count, and a tail over the threshold compacted again on each turn.
6. One summary call takes at most 768 KiB of turns (`SUMMARY_INPUT_BYTES`, 160 KiB before), and at most one byte for each token of the window, as before.
7. The company guidance checker accepts the same bound as the context (`CHECK_INPUT_LIMIT`, ADR 0024).

Consequences:

- A long conversation on a long-window model sends more tokens in each round before it compacts, and it costs more.
  At 200K tokens on GPT-6.2 Astra, one round is about $1.60 of input before prompt caching.
  The cap and the "Compact at" setting are the controls.
- The ledger keeps a digest of each request, not the request, so the larger bound adds no stored data.
- The answer bound (`MAX_ANSWER_BYTES`, 128 KiB) and the reply limit of 32,768 tokens do not change.

This amendment does not cover provider-side compaction or a larger reply limit.

## Amendment, 2026-11-17: one long turn

In a test, Qwen 3.8 ran 22 rounds in one turn of a new conversation, read 39 web sources, and failed with `model-context-limit`.
The summary of earlier turns cannot help a turn whose own tool results fill the window.

Each round, the broker now clears old tool results of the current turn, as Hermes does in `agent/context_compressor.py` (`_prune_old_tool_results`).
When the compacted prefix and the turn's messages pass the threshold of section 3, the oldest tool results longer than 200 characters become one line: `[Old tool output cleared to save context space: NAME, SIZE characters. Call the tool again if you need it.]`.
The broker clears oldest first, until the estimate is at most half the threshold, and it never clears the newest 8 messages.
The tool calls stay, so each result still answers its call.
The cleared context depends only on the transcript, so a replayed round builds the same context.
The ledger keeps every tool result in full; only the model request is shorter.
A round that clears a result changes the prompt prefix, so that round does not use the prompt cache.
This does not summarize the cleared results, and it does not cover images.

## Amendment, 2026-11-19: keep web sources when the broker clears

In a test, a ten-firm news tick lost all ten web search results in one clearing pass.
The model searched again and reached the 16-search turn limit of ADR 0259, so it reported every firm as a coverage gap.
Haiku 5.5 stopped and said that the results were no longer visible.

The broker now clears until the estimate is at most 80 % of the threshold (`CLEAR_TARGET_PERCENT`), not half of it.
A cleared `web_search` or `web_extract` result keeps its first 10 sources: the title, the URL, and the first 120 characters of the description or page text, or the read error.
Its first line says that the result was condensed and that the turn's web limit still applies, so the model uses these sources and does not search again.
Other tools keep the one-line placeholder of the amendment.
A result whose condensed form is not shorter stays in full.
The condensed form depends only on the stored result, so a replayed round builds the same context.
Clearing now runs more often, because fewer results go in one pass, so more rounds miss the prompt cache.
This does not change the threshold, the host context bound or the newest 8 messages that the broker keeps.

## Amendment, 2026-11-18: compact after the answer

A turn that compacts at its start makes the member wait for the summary call, and on a local model for the full prompt of the new prefix as well.
This amendment adds a second time to compact to section 3.
It does not change the summary prompt, the threshold setting, the stored summary or the tail rule.

### Decision of the amendment

A completed turn whose history filled 90 % or more of its threshold (`AFTER_ANSWER_PERCENT`, the share of section 7) compacts after its answer, before its finish.
So the member reads the answer while the summary call runs, and the next turn starts from the stored summary.
The compaction is the one of section 3, forced as for `/compact`: the same plan, prompt, summary call, stored summary and failure rule.
It runs in the turn's own run, under the turn's grant, model profile, authority checks, policy decision, budget ledger, audit reservation and cancellation path.
It makes no summary call when the turn compacted at its start or tried to, so each admitted message still has at most one summary call.
A `/compact` turn, a clarification, a room turn and a delegated child do not compact after the answer.
A failed, canceled or refused summary call leaves the stored summary and the history as they were, and the turn stays completed.
The `compacted` mark goes on the turn, so the notice of section 6 shows under the last turn before the summary is used.
The finish then carries the fill of the compacted history, so the context pill shows what the next turn sends.

### Owner decisions of the amendment

The product owner decided this on 2026-11-18, for all models, charged to the owner as a turn.
A compaction while the conversation is idle, some minutes after the turn, was rejected: no member message admits that run, and a session or conversation identifier is not authorization.
A one-use follow-up authority for such a run was also rejected for now; it needs a new authority type and a security review.

### Not covered by the amendment

A member who sends the next message during the summary call waits for it, as at a turn's start.
The amendment does not warm the prompt cache of the new prefix after the summary.
It does not change compaction at a turn's start, in one long turn, or when a context does not fit (section 4).

## Amendment, 2026-12-28: a summary covers only the turns that its call got

Status: Proposed. The product owner has not accepted this amendment.

### The defect

A summary call took at most one byte of turns for each token of the window.
When the folded turns were longer, the call got the newest ones and a line that the earlier ones were left out.
The stored summary still covered all of them, so the model never saw the oldest turns again.
A history over the 576 KiB frame bound had the same defect: section 4 left out its oldest turns, and the next summary covered them.

### Decision of the amendment

1. A stored summary covers a turn only when its summary call got that turn.
2. The call takes the oldest folded turns that fit, whole and in order.
   The other turns stay in the history as they are, and the next compaction folds them.
   Section 3 does not change: at most one summary call for each admitted message.
3. The model profile's own request check decides what fits, with the company statement that the review adds.
   So the size is in the tokens that the check counts, and the output of the call stays reserved: twice the summary target, or the model's output maximum when that is smaller.
   This replaces item 6 of the amendment "the Hermes threshold for long windows" (`SUMMARY_INPUT_BYTES` and one byte for each token).
4. Some histories must become small in one call: a round that the check refused, and a history whose remaining turns would still be refused.
   Then every turn but the last earlier one goes to the call, and the long messages are cut to one length that fits.
   A cut message keeps its head and its tail, at least 200 characters, and says how many characters are missing.
5. A first turn that is longer than one call is cut in the same way, and so is a stored summary that leaves no room for a turn.
   When not even that fits, the host makes no call and the history does not change.
6. A context over the frame bound leaves out turns from the middle of the history, not the oldest.
   The context names the place and the count (`omitted`).
   The broker then compacts at the start of the turn, also under the threshold, and folds only turns before that place.
   The model reads how many earlier messages are not shown.
7. A turn that has compacted does not try a second summary call when a later round is too large.
   It keeps its compacted history and shortens its tool results.
   Before, the second call was refused as a conflict, and the round went back to the full history and failed.
8. The check that a round fits also counts the company statement.
   Before, a round whose tool results were cut to the last free token failed when the review added the statement.
9. The review of an assembled request uses the host context bound (1,280 KiB), as item 3 of the amendment of 2026-11-23 says.
   Before, it used the frame bound, so a history just under 576 KiB failed when the review added the statement.

### Consequences

- A long history can need more than one compaction, one for each message, and each one costs a summary call.
- A cut message loses its middle in the summary. The saved history keeps it.
- A round that is still too large fails with its existing message (section 4).
- A model with a window over about 295K tokens now compacts when its history passes the frame bound.
  A smaller window reaches its own limit first.
  Before, it lost the oldest turns from its context at that size with no summary.

## Amendment, 2026-12-28: the provider's count sizes the later rounds of a turn

Status: Proposed. The product owner has not accepted this amendment.

### The defect

The host estimates tokens from bytes: two bytes for each token when it checks a request, and four when it plans a compaction.
The first is about twice the real count of English text, so a long turn on Claude lost tool results that would fit.
The second underestimates Anthropic's newer Claude tokenizers (Anthropic's documentation puts 1M tokens near 2.5M chars, roughly 30 % or more tokens than older Claude tokenizers), so compaction on Claude began late.
The provider reports the real count at the end of each round, and only the OpenAI-compatible profiles used it.

### Decision of the amendment

1. Without a provider count, the default compaction and context-pill estimate stays `bytes // 4` so OpenAI (`o200k`) and local models keep their existing thresholds.
   Claude profiles (`BaseClaudeProfile`) apply `unmeasured_plan_scale = 1.5` (~2.67 B/tok, within the ~2.5–3.0 chars/token range of Anthropic's documented ratio) when planning compaction or showing the context pill before the first provider count.
2. The broker keeps one prefix measurement `(input_tokens, request_estimate)` per turn and model for the newest finished round, plus a monotonic max `clear_ratio` per turn and model for clearing tool results.
   The measured `plan_ratio` is keyed by `(conversation, model, version)` in-memory so it carries across turns of the same conversation and model in the same worker process without a database schema migration; a fresh worker process or another model starts unmeasured.
3. When computing `plan_ratio` and `clear_ratio`, UTF-8 bytes of replayed thinking blocks (excluding cryptographic signatures and visible text/tool calls already in `raw_context`) are included in each denominator in that estimator's unit so replayed thinking does not inflate the history density ratio.
4. A round freezes `(measurement, clear_ratio, plan_ratio)` in `_round_measurements` when it first reads them, so a replay in the same process builds the same request and compaction decision.
5. The Anthropic and Bedrock profiles use the measurement only for a request that their fail-closed estimate refuses.
   When appending (`estimate >= before`), the counted prefix takes the provider's exact count with a 5 % cushion (`ceil(count * 1.05)`) rather than re-scaling it, and only the unmeasured delta (`estimate - before`) takes the full fail-closed estimate.
   When shrinking (`estimate < before`, after clearing older tool results), the estimate scales by `count / before` with a 10 % density-shift margin, clamped to `[0.5, 1.0]`.
6. A request admitted by a measurement reserves the whole room of the window for its input, so its real count does not pass the reserve.
7. Clearing of tool results uses the monotonic max `clear_ratio` across rounds of the turn (with the bound margin, capped at 1 unless the ratio itself exceeds 1), so a cleared result does not reappear and bust the prompt cache.
8. The compaction plan and the shown fill use `plan_ratio` without an extra margin, so the post-answer decision reflects the current conversation's measured density.
9. A summary call does not use a measurement, because its text is another request.
10. The size check of a round gets the names of the closed tools, as its request does.
    Before, a Claude history with a refused call could not be read by the check, and the round was not compacted.

### Consequences

- A turn on Claude keeps more tool results and avoids double-taxing an already-counted prefix. Such a round reserves the full window in the budget until it settles.
- Compaction starts earlier on denser Claude models even before the first provider count, and keeps the measured density across turns within the same worker process.
- OpenAI and local models keep their existing `bytes // 4` unmeasured compaction thresholds.
- When the count is near the estimate, an OpenAI-compatible model no longer falls back to three bytes for each token.
- There is no new network call and no database schema migration.
