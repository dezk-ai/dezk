# ADR 0238: Workspace Image Inspection Through the Selected Model

- Status: Accepted on 2026-11-02 by the product owner
- Date: 2026-11-01
- Decision owners: Product owner, model and agent, host and lifecycle
- Issue: An internal issue
- Amends: [ADR 0141](0141-chat-message-attachments.md), ADR 0024 (not in this repository), [ADR 0232](0232-hermes-public-embedding-interfaces.md)

## Scope

This record lets a bot inspect a raster image from its owner's workspace through its selected model.
It extends ADR 0141 beyond images attached by the member.
It uses the existing admitted turn, model connection, and file-copy frames.
It does not add a provider, credential, model call outside the turn budget, or image service.
It does not enable the native vision toolset, remote image URLs, data URLs from model arguments, video, or browser screenshots.
It does not authorize a deployment, image build, paid test, or company policy change.
It does not change the limits of file.show.

## Context

The guided run rendered the unchanged DOCX and delivered a real page image.
The model accurately reported that its permitted tools could not inspect that image.
Hermes 0.21.5 has native image preparation and a native image-result path.
Its complete vision handler can also call an auxiliary model and fetch remote URLs.
Those paths do not meet this scope.
The host already adds image blocks for member attachments to an image-capable profile.
It binds their digests to the model payload and accounts for images in the round reservation.

## Decision

### Tool and owner

The host offers vision_analyze only when the selected profile accepts images inside tool results and the turn has the existing workspace-file tool service.
An assistant or room turn does not receive it.
Room disclosure and room-image workflows are outside this first slice.
The booted image must carry the exact feature label workspace-images-v1.
The launcher reads that revision from its host-maintained serving-image map.
It passes host_workspace_image_tools as a boolean in the private worker configuration.
Missing is False; a non-boolean is refused.
The label is a compatibility gate, not guest identity or an execution grant.
An old guest receives no new tool or field on its turn wire.
The native vision toolset stays prohibited.
The host tool keeps the native name and argument shape.
Its closed arguments are image_url and question, with optional region.
image_url is a relative workspace path or an absolute path inside the workspace home.
question is printable text of at most 4,096 UTF-8 bytes.
region is four non-negative integer pixel coordinates [x1, y1, x2, y2], with positive width and height.
Unknown fields, URLs, data URLs, and paths outside the workspace home are refused.
Neither the call nor its copy frames name an owner or a provider.
The authenticated dispatch channel supplies the owner, run, and generation.
A cache entry cannot cross that binding.

### Guest preparation and transfer

The guest opens a regular local file through the existing workspace-source path checks.
It refuses a source larger than 5 MiB.
It reads the opened file, so a later path replacement does not select different input.
It uses the pinned native preparation helpers to decode, normalize, crop, and resize those bytes.
The helper receives an internal data URL made from the bounded file bytes.
It never receives a model-supplied remote or data URL.
The adapter calls the preparation helpers directly, not the auxiliary-model dispatcher.
The original source and skill files stay unchanged.

The prepared image has a 256 KiB byte limit.
Native resizing targets a 256 KiB data URL and a 1,024-pixel long edge.
An output that still exceeds the bound is refused.
The normal case retains an already small image without resizing.
The image uses the existing tool.copy begin, chunk, finish, acknowledgment, and source-error frames.
Each chunk and the whole image have checked SHA-256 values.
The host checks the prepared-byte bound before it accepts chunks.
The guest converts the first frame of a PNG, JPEG, GIF, or WebP source to a static PNG.
An already small single-frame PNG stays unchanged.
The host accepts only a PNG with a valid IHDR CRC, positive dimensions of at most 1,024 pixels per side, and a final IEND chunk.
The host checks these bounded headers without decoding image data.
A prepared image that does not meet these limits is refused.
The native decode and path checks are guest application guards, not boundaries.

### Host result and model input

The host keeps at most four prepared images in the worker memory for this turn.
It does not create a public link or a chat attachment.
A ready tool result carries only the path, media type, byte count, digest, and an explanation.
It states that preparation is not visual analysis.
The result is host-observed preparation, not proof that the model inspected the image.

Only a matching host-observed tool result makes a cached image eligible for model input.
After alignment review, the broker adds eligible images to their matching tool-result messages.
A changed or removed result receives no image.
The provider serializer nests pixels inside that exact tool_result, alongside its untrusted result text.
This preserves the tool sequence and the image position on later rounds, including signed-thinking replay.
The Anthropic profile declares this tool-image capability separately from member-image support.
The format follows [Anthropic tool-result image blocks](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls).
No guest-supplied text becomes a host instruction.
The broker uses the existing image-capable profile, routing check, model policy, audit reservation, payload digest, and token accounting.
It makes no auxiliary call and does not resolve another credential.
Images remain available on later rounds of this turn.
The existing member-attachment images keep their separate bounds.
A provider refusal remains a failure on the selected model and never selects another provider.
Image bytes never enter transcript text, a tool-result string, or audit metadata.
The model payload digest binds their exact encoded bytes as for member attachments.
A later turn must read the image again.

### Refusal and failure semantics

| Condition | Result |
| --- | --- |
| Unsupported model profile or missing workspace-file service | Tool absent |
| Invalid path, arguments, crop, or unavailable native dependency | Repairable source or argument refusal; no pixels sent to the model |
| Oversized source or prepared image | Refusal before model input |
| Fifth prepared image in the turn | Repairable refusal; previous images stay bound to the turn |
| Invalid chunk, offset, transfer, or whole digest | Fail the transfer; no image becomes eligible |
| Missing host-observed result | Do not supply that cached image |
| Result or owner binding conflicts | Fail closed |
| Current authority, model selection, policy, or reservation refuses | No provider call |
| Worker exits | Discard prepared-image memory |

The image-transfer executor implements the WorkspaceImages protocol.
The model broker consumes that interface, not a guest path or a content-store lookup.
The transfer reuses the file.show executor's checked byte assembly through a completion hook.
The file.show completion still writes and delivers the member's file as before.

## Consequences

Unchanged skills can use vision_analyze on their rendered local pages.
An image-capable model sees pixels through its ordinary next round.
A prepared result does not establish model adherence or visual accuracy.
The guest adapter needs qualification and a later image rollout before live use.
The native preparation imports add one documented private adapter to the exceptions planned in ADR 0232.
It uses three checked helper functions until Hermes exposes a suitable public preparation interface.
This amendment preserves the ACP direction and runtime pin cadence.
ADR 0232's migration can carry that small adapter without enabling an auxiliary provider.

Owner and result checks are application guards inside the existing model broker boundary.
The broker remains the boundary that withholds provider input without current authority and policy.
The per-user microVM is the operating-system boundary.
This record adds no reviewed security guarantee.

## Rejected defaults

- Enabling the whole native vision toolset or its auxiliary-model fallback.
- Copying image bytes into text, increasing model frame limits, or trusting guest identity fields.
- Fetching model-supplied image URLs or reading a guest-named host path.
- Treating file.show, helper success, or a prepared result as visual inspection.
- Changing the installed skill or adding dependencies to the guest image for this skill.

## Open implementation decisions

Qualify the guest adapter with the maintained runtime pin and its replacement under an internal issue.
Live qualification needs an approved image rollout and a fresh bounded model-call budget.
Neither is granted by this record.

## Required behavioral tests

1. Transfer a synthetic local page through the existing copy frames and verify exact pixels in a scripted image-capable profile request.
2. Keep the image out of transcript records and audit metadata, while changing its bytes changes the model payload digest and image accounting.
3. Refuse owner, result, source, size, crop, transfer, chunk, digest, type, and count conflicts.
4. Keep file.show delivery unchanged and offer no image tool to unsupported or assistant profiles.
5. Apply the existing routing and authority refusal before any provider call with an image.
6. Run the pinned native preparation code offline and prove that no auxiliary model, provider credential, or remote image fetch is used.
7. After guest rollout, ask Haiku to inspect a changed synthetic page and record its actual image call and answer, separately from scripted evidence.
