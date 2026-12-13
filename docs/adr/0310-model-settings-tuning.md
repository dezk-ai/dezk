# ADR 0310: Admin-Triggered Model Settings Tuning

- Status: Proposed
- Date: 2026-12-10 (amended 2026-12-11, 2026-12-13)
- Area: Control plane, Model and agent

## Context

Dezk sets initial model behavior options from model-name tables in `workspaces/model_family.py`, `workspaces/model_endpoint.py`, and `tenancy/model_endpoints.py`.
When a provider releases a new model, or when a company registers a self-hosted server, those tables can lag behind the model's real behavior.
The existing **Test model** check sends one tool-free prompt (`Reply with the single word OK.`).
It confirms that the model answers, but it cannot show whether the model needs strict tool rules, an ending check, a reduced skill list, a cache warm-up, or a specific effort level.

## Decision

1. **Admin-triggered probe, freshness tracking, and opt-out auto-tuning on add.**
   An administrator with `Manage models and provider keys` permission can run **Tune settings** on an enabled registered model in **Admin → Models**, run the bulk **Tune untuned models** action for enabled models that need tuning, or call `tune_model` in the interactive Admin assistant.
   Each completed tuning report records `suite_version` (`TUNING_SUITE_VERSION`) and `config_fingerprint` (a SHA-256 digest of the model's non-tunable configuration and Ollama digest).
   Applying recommended ergonomic settings keeps `config_fingerprint` unchanged, so the model stays `tuned`.
   Changing the model's non-tunable configuration or shipping a new `TUNING_SUITE_VERSION` marks the model `stale` (`Needs re-tuning`) and hides the stale apply button until the model is tuned again.
   Per the owner decision of 2026-12-11, the **Add a model** form offers a checked-by-default **Tune settings automatically** option (`auto_tune`) that runs tuning after the model is saved and automatically applies completed recommendations from the closed `TUNABLE_FIELDS` set as a new immutable revision.
   The bulk **Tune untuned models** action offers the same opt-out automatic apply toggle and skips already-tuned models.
   Manual **Tune settings** on one model and interactive Admin assistant `tune_model` calls continue to change nothing until the administrator confirms the recommendations.
   Scheduled Admin assistant routines never offer `tune_model` or `propose_model_tuning`, though they may read `tuning_state` from `model_endpoints`.

2. **Reuse the administrative round broker boundary.**
   Every tuning prompt runs through `ADMIN_ROUND_SOCKET` (`workspaces/admin_model_round.py`) with per-round `AdminRoundGrant` reservations, company model-origin checks (`tenancy.model_access.allowed`), and audit records under the administrator's identity.
   The control plane never resolves a provider key or contacts a provider directly.
   Tuning uses fixed in-memory synthetic tool schemas and tool results.
   It starts no Firecracker microVM, runs no connector, and reads no tenant data.

3. **Bounded cost, rounds, and wall time.**
   One tuning run executes at most 8 model rounds (`TUNING_MAX_ROUNDS`), reserves at most `$1.00` (`1_000_000` micro-USD) across those rounds, and enforces the remaining 45-second wall-time budget on each round request.
   A loopback Ollama endpoint returns `not-run` because the administrative round service does not hold the host model gate (ADR 0076).
   Remote `llama-server` and non-loopback `ollama` endpoints resolve their prompt-test profile in `tenancy/admin_round_client.py` so their cost reservations match `workspaces/admin_model_round.py` instead of falling back to the `$20.00` reserve cap.
   The UI states before running that tuning sends up to 8 short test prompts, may use provider credits, and produces starting recommendations rather than proof of production quality.

4. **Ergonomic settings only.**
   Tuning may recommend and apply only these closed ergonomic fields: `strict_tool_rules`, `check_ending`, `skill_list`, `effort`, `max_output_tokens` (raised to `16,384` for known thinking models whose current ceiling is lower and whose context window and known limit permit it), `reads_images` (for `openai` and `llama-server` endpoints, verified with an in-memory 16x16 red PNG probe), and `cache_warmup` (for private self-hosted endpoints where `sampling_kind` is true).
   Suite version 2 (`TUNING_SUITE_VERSION = 2`) hardens the probes:
   - Probe 1 (`tool_discipline`) strips host-only tool references, tests exact opaque ID preservation across two records without calling `send_notice`, and validates JSON argument shapes.
   - Probe 3 (`skill_selection`) selects one target skill from an 18-skill catalog with domain distractors using an indirect request.
   - Probe 4 (`effort_check`) requires an exact integer response (`14`) and verifies `'low'` effort fallback when budget permits; unlisted `openai-chat` endpoints are not assumed to be thinking models.
   - Probe 5 (`vision_check`) probes `reads_images` on `openai` and `llama-server` endpoints using a synthetic 16x16 red PNG; a provider rejection recommends `reads_images=False` without failing the run.
   - Probe 6 (`cache_warmup`) runs only on private self-hosted servers (not public SaaS OpenAI-compatible hosts) with a prefix above 1,200 tokens, records `skipped` when the round budget is spent, and ignores sub-500 ms latency jitter when cache metrics are absent.
   It may also display read-only advisories when a probe cannot be resolved automatically.
   Tuning never recommends or modifies security, approval, egress, automated review, group access, or budget settings.
   Applying recommendations validates an optimistic endpoint `revision` and writes a new immutable `ModelEndpoint` revision through `revise_model_endpoint`.

5. **Zero-migration storage.**
   The tuning report, including `suite_version` and `config_fingerprint`, is stored inside `ModelEndpointTest.generation` under the closed `tuning` key on the same test record that stores connectivity results.
   This keeps the existing audit trail without adding a database table or migration.

6. **Claim discipline.**
   The tuning runner and its recommendation rules are application guards and diagnostics.
   Key handling and provider egress remain enforced by the existing `ADMIN_ROUND_SOCKET` broker boundary.

## What this document does not cover

- Automatic or scheduled background re-tuning of company models (including Admin assistant routines).
- Sampling parameter searches (`temperature`, `top_p`, `top_k`, `min_p`, `presence_penalty`).
- Changes to `workspaces/model_family.py` presentation revisions, which remain governed by ADR 0119 paired evaluations.
