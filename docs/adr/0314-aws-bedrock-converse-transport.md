# ADR 0314: Native AWS Bedrock Converse and SigV4 Transport

- Status: Proposed
- Date: 2026-12-15
- Area: Model and agent, Control plane

## Context

Companies that run Dezk inside AWS or under AWS cloud agreements often access Claude and partner models through Amazon Bedrock rather than the direct Anthropic API or Bedrock's OpenAI-compatible compatibility endpoint.
Amazon Bedrock's native Converse and ConverseStream APIs provide full Bedrock model support, Anthropic prompt-cache checkpoints, multimodal image inputs, and AWS IAM authentication across regional, FIPS, GovCloud, and China partitions.
Previously, `workspaces/bedrock_model.py` and `workspaces/aws_sigv4.py` implemented the runtime Bedrock Converse engine, while the control-plane schema, key registration, endpoint registration, and UI lacked the `aws-bedrock` key provider and `bedrock` endpoint kind.

## Decision

1. **Native Bedrock Converse transport with SigV4 and STS AssumeRole.**
   Dezk uses its pure-stdlib AWS Signature Version 4 implementation (`workspaces/aws_sigv4.py`) and native Converse / ConverseStream decoder (`workspaces/bedrock_model.py`, `workspaces/aws_eventstream.py`) for `bedrock` endpoints.
   No third-party AWS SDK is added to the host or runtime dependencies.
   Each request signs the canonical URI with double URI encoding and signs headers for the `bedrock` service in the endpoint's region.
   When a registered credential includes `role_arn`, the runtime or probe exchanges the base access key via STS `AssumeRole` over HTTPS with XML entity expansion disabled and caches short-lived session credentials inside the resolver until five minutes before expiration.

2. **Supported AWS Bedrock endpoint host shapes.**
   `ModelEndpoint.Kind.BEDROCK` (`bedrock`, label `AWS Bedrock`) requires `https` with no path, query, fragment, or custom port.
   `parse_bedrock_host` accepts regional (`bedrock-runtime.<region>.amazonaws.com`), FIPS (`bedrock-runtime-fips.<region>.amazonaws.com`), GovCloud (`bedrock-runtime.<region>.amazonaws.com` and `bedrock-runtime-fips.<region>.amazonaws.com`), and China (`bedrock-runtime.<region>.amazonaws.com.cn`) runtime hosts.
   Control-plane API calls derive the matching control host (`bedrock.<region>...` or `bedrock-fips.<region>...`), and STS exchanges derive the matching partition STS host (`sts.<region>...` or `sts-fips.<region>...`, using `sts.us-gov-*.amazonaws.com` for GovCloud).

3. **Zero-schema-change JSON credential storage in existing custody.**
   `ModelProviderKey.Provider.AWS_BEDROCK` (`aws-bedrock`, label `AWS Bedrock`) stores credentials inside the existing `model-provider-key` custody store without adding custody schema or columns.
   `tenancy/model_provider_keys.py` (`checked_key`) validates and normalizes the credential into compact JSON (`{"mode":"access_key","access_key_id":...,"secret_access_key":...,"session_token":...,"role_arn":...,"external_id":...}`) using `parse_bedrock_credential`.
   Optional `session_token`, `role_arn`, and `external_id` fields are omitted when absent, and `external_id` requires `role_arn`.
   The control-plane database stores only the custody handle, binding metadata, and a masked access-key hint (`AKIA…XXXX`) in `key_id`; secrets are never stored in Django tables, drafts, notices, or logs.

4. **Discovery, preflight probe, and model options.**
   Discovery (`discover_models`) queries `GET /inference-profiles` and `GET /foundation-models` on the derived Bedrock control host, keeping streaming-capable inference profiles and on-demand foundation models.
   The connection probe (`_probe_bedrock`) checks `/inference-profiles/<id>` and `/foundation-models/<id>` on the control host and falls back to `POST /model/<id>/converse` with an empty message list on `403` or `404`, returning `reachable` with `model_unverified=True` when the route accepts authentication without verifying model access.
   `bedrock` endpoints run on the `bedrock-converse` dialect, support `prompt_cache` and `reads_images`, and disable `strict_tool_rules` by default for frontier Claude 4+ Sonnet, Opus, and Fable model IDs.
   In the UI, `frontend/src/model-templates.ts` matches `kind === 'bedrock'` before host URL matching in `providerOf`, `frontend/src/model-setup.tsx` collects structured AWS credentials and serializes them into compact JSON, and `frontend/src/model-logo.tsx` matches Bedrock Claude model IDs and inference profiles (such as `us.anthropic.claude-sonnet-4-5-20250929-v1:0`).

5. **Claim discipline.**
   `parse_bedrock_credential`, `parse_bedrock_host`, `checked_key`, and frontend validation are application guards.
   Key custody isolation, SigV4 signing, and model-origin checks remain enforced by the host key store, model-selection registry, and administrative round service broker boundaries.

## What this document does not cover

- IAM role assumption via ambient EC2 or EKS IMDS instance metadata; explicit IAM access keys (with optional session token or STS `AssumeRole`) are required.
- Bedrock Mantle or Bedrock OpenAI-compatible bearer-key endpoints, which continue to use the `openai` endpoint kind and `openai` provider key.
- Amazon Bedrock Agent, Knowledge Base, or provisioned-throughput management APIs.
