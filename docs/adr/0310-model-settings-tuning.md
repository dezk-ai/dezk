# ADR 0310: Admin-Triggered Model Settings Tuning

- Status: Proposed
- Date: 2026-12-10
- Area: Control plane, Model and agent

## Context

Dezk sets initial model behavior options from model-name tables in `workspaces/model_family.py`, `workspaces/model_endpoint.py`, and `tenancy/model_endpoints.py`.
When a provider releases a new model, or when a company registers a self-hosted server, those tables can lag behind the model's real behavior.
The existing **Test model** check sends one tool-free prompt (`Reply with the single word OK.`).
It confirms that the model answers, but it cannot show whether the model needs strict tool rules, an ending check, a reduced skill list, a cache warm-up, or a specific effort level.

## Decision

1. **Admin-triggered probe and recommendation.**
   An administrator with `Manage models and provider keys` permission can run **Tune settings** on an enabled registered model in **Admin → Models**, or call `tune_model` in the interactive Admin assistant.
   Tuning never changes a saved model endpoint by itself.
   It records a recommendation summary and lets the administrator confirm which recommended ergonomic settings to apply, either directly on the Models page or by confirming a `propose_model_tuning` proposal card.
   Scheduled Admin assistant routines never offer `tune_model` or `propose_model_tuning`.

2. **Reuse the administrative round broker boundary.**
   Every tuning prompt runs through `ADMIN_ROUND_SOCKET` (`workspaces/admin_model_round.py`) with per-round `AdminRoundGrant` reservations, company model-origin checks (`tenancy.model_access.allowed`), and audit records under the administrator's identity.
   The control plane never resolves a provider key or contacts a provider directly.
   Tuning uses fixed in-memory synthetic tool schemas and tool results.
   It starts no Firecracker microVM, runs no connector, and reads no tenant data.

3. **Bounded cost, rounds, and wall time.**
   One tuning run executes at most 6 model rounds, reserves at most `$1.00` (`1_000_000` micro-USD) across those rounds, and stops after 45 seconds of wall time.
   A loopback Ollama endpoint returns `not-run` because the administrative round service does not hold the host model gate (ADR 0076).
   The UI states before running that tuning sends up to 6 short test prompts, may use provider credits, and produces starting recommendations rather than proof of production quality.

4. **Ergonomic settings only.**
   Tuning may recommend and apply only these closed ergonomic fields: `strict_tool_rules`, `check_ending`, `skill_list`, `effort`, `max_output_tokens` (raised to `16,384` for thinking models whose current ceiling is lower and whose context window and known limit permit it), and (for self-hosted endpoints where `sampling_kind` is true) `cache_warmup`.
   It may also display read-only advisories when a probe cannot be resolved automatically.
   Tuning never recommends or modifies security, approval, egress, automated review, group access, or budget settings.
   Applying recommendations validates an optimistic endpoint `revision` and writes a new immutable `ModelEndpoint` revision through `revise_model_endpoint`.

5. **Zero-migration storage.**
   The tuning report is stored inside `ModelEndpointTest.generation` under the closed `tuning` key on the same test record that stores connectivity results.
   This keeps the existing audit trail without adding a database table or migration.

6. **Claim discipline.**
   The tuning runner and its recommendation rules are application guards and diagnostics.
   Key handling and provider egress remain enforced by the existing `ADMIN_ROUND_SOCKET` broker boundary.

## What this document does not cover

- Automatic or scheduled background re-tuning of company models (including Admin assistant routines).
- Sampling parameter searches (`temperature`, `top_p`, `top_k`, `min_p`, `presence_penalty`).
- Changes to `workspaces/model_family.py` presentation revisions, which remain governed by ADR 0119 paired evaluations.
