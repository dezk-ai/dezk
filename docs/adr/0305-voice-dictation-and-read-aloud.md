# ADR 0305: Voice Dictation on the Host and Read-Aloud in the Browser

- Status: Accepted on 2026-12-09 by the product owner; the owner answered its open decisions on 2026-12-05 (section "Owner decisions"), and amended by the owner decisions of 2026-12-06, 2026-12-11 and 2026-12-12
- Implementation: slices 1 and 2 are merged; slice 3 is dropped (owner, 2026-12-10); slice 4 is not built (section "Slices")
- Date: 2026-12-05
- Decision owners: Product owner, model and agent lane, control plane lane
- Issue: An internal issue
- Builds on: [ADR 0259](0259-host-runs-web-tools.md), [ADR 0243](0243-agentic-loop-on-the-host.md)
- Related: ADR 0200 (not in this repository), ADR 0147 (not in this repository), ADR 0148 (not in this repository), ADR 0229 (not in this repository), ADR 0261 (not in this repository), ADR 0303 (not in this repository)

## Scope

This record adds voice to the chat.
A member can speak a message to an agent instead of typing it.
A member can hear an agent reply read aloud.
The first slice is dictation and read-aloud.
The member dictates with push-to-talk, or with the hands-free voice mode `/voice` (owner, 2026-12-06).
By default the member still sends each message; a member can choose to send dictation on release, after a delay to stop it (owner, 2026-12-06).
It is not a realtime conversation mode.
This record does not cover a realtime voice conversation, voice calls, voice in rooms, voice notes from connectors, or voice output that an agent makes as a file.
It does not change the model, the guest, or the pinned Hermes runtime.

## Context

The roadmap row "Vision, image, video, and speech" waits until "a product workflow and supported model route are selected" (`docs/roadmap.md`).
Members ask to talk to their agents, mostly on phones and when their hands are busy.

Pinned Hermes 0.22.5 has full voice support, which Dezk does not use:

- Speech to text is a function of the gateways, the CLI and the desktop app (`tools/transcription_tools.py`, `transcribe_audio`), not a model tool.
  Its providers are local faster-whisper, OpenAI, Groq, Mistral, xAI, ElevenLabs and DeepInfra.
- Text to speech is the model tool `text_to_speech` in the `tts` toolset (`tools/tts_tool.py`).
  Its default provider, edge, sends the text to a Microsoft service with no key.
- The messaging gateways transcribe incoming voice notes and can speak replies (`/voice on`).
- The desktop app has audio routes and a realtime mode.
  Its default `voice.client_direct=true` gives provider keys to the client (`tools/voice_client_config.py`).
- A missing voice package is installed at first use (`pm/extras.py`), which in a guest is a network install.
- The API server that Dezk drives reports `audio_api: False` and `realtime_voice: False` (`gateway/platforms/api_server.py`).

Dezk blocks the `tts` toolset (`guest/hermes/bootstrap.py`, `PROHIBITED_TOOLSETS`).
The guest has no speech packages, and its environment has no provider keys.
The chat UI plays audio files but has no microphone or speech code.

The Hermes voice paths do not fit the Dezk rules:

- Company model keys stay on the host (bring-your-own keys, ADR 0200); the guest never holds them.
- Guest networking passes through the host egress policy; a first-use package install or a direct provider call from the guest is new egress.
- Client-direct voice gives a key to the browser.
- A voice turn that starts the member's computer only to transcribe a clip wastes a boot.

ADR 0259 moved web search to the host for the same reasons.

## Decision

### 1. Dictation runs on the host

The browser records a clip and sends it to a new authenticated chat route.
A host speech service turns the clip into text with the company's own key and returns the text.
The text goes into the composer, and the member reads, edits and sends it as an ordinary message.
The model receives text only.
No guest code and no Hermes code take part, and a dictation does not start the computer.

### 2. Endpoint from the company's registered keys

A company administrator turns dictation on and chooses its endpoint from the company's registered model keys.
Dictation is off by default.
The first slice accepts an `openai-api` key and an OpenAI-compatible endpoint that serves `/v1/audio/transcriptions`, which covers OpenAI, Groq and a self-hosted whisper server.
The endpoint, the model name and the key handle are settings; the key bytes stay in the model-provider key store.
No platform-held key or platform model is added, because ADR 0200 removed platform models.

### 3. The route

The route takes one clip of at most 120 seconds and at most 4 MiB, in a WebM/Opus, MP4/AAC or RIFF/WAVE container.
It refuses a clip from a member whose company has dictation off, before any audio is read.
For each clip it does these steps in order:

1. Authorize the member and the conversation as a chat submit does.
2. Reserve audit capacity, then check the company's speech allowance (section 5).
3. Call the provider with a deadline of 30 seconds.
4. Record the exact outcome: member, company, endpoint, model, clip seconds, result size, and success or the failure class.
5. Discard the audio.

The audit record holds no audio and no transcript.
The transcript reaches the conversation record only if the member sends it.

### 4. Read-aloud in the browser

Each agent reply gets a "Listen" control.
The first slice uses the browser's own speech synthesis (`speechSynthesis`) with no network call from Dezk.
The browser itself can send the text to its vendor (section 4a).
Provider speech output on the host, with the same key, audit and allowance rules, is slice 2.

A member can turn on "Auto-read replies" (owner, 2026-12-05).
Then the browser reads each new agent reply aloud when the reply is complete, with the same `speechSynthesis` voice.
The member still speaks with the push-to-talk button and still sends each message.
The owner decisions of 2026-12-06 add voice mode and send on release; section "Owner decisions of 2026-12-06" gives them.

- The setting is a browser preference of the member on that device, kept under the member's local storage key, with no server setting and no host code.
- The browser reads only a reply that completes while the conversation is open: not the history, a reply in another conversation, or a room message from another member.
- The speech text comes from the reply's markdown with the rules of the Hermes desktop app (`apps/desktop/src/lib/speech-text.ts`, `sanitizeTextForSpeech`): code blocks, URLs, file paths, identifiers and emoji are silent, a link becomes its text, a table becomes a short summary, and a colon at the end of a line becomes a stop.
  Silence, not an English placeholder word, keeps the speech right for a voice in another language.
- The text is spoken in sentence parts of about 200 characters, because some browsers stop a long utterance.
- Speech stops when the member presses the microphone button, types in the composer, switches conversation, presses "Stop reading", or leaves the page, so a reply is not recorded into a dictation.
- The browser starts speech only after a click by the member on that page; turning the setting on is that click.
- On a phone the browser speaks only after a tap on that page, also for a reply that arrives later.
  Turning the setting on and each tap on "Send" start an empty utterance, so the next reply can be spoken.
  The provider voice of slice 2 plays its audio under the same rule.
- iOS stops browser speech when the screen locks or the member opens another app; the next reply is spoken when the page is in front again.
- Where the browser has no `speechSynthesis`, the setting is not shown.

### 4a. Local and online browser voices

A browser voice is local or online (`SpeechSynthesisVoice.localService`).
A local voice speaks on the device.
An online voice sends the reply text to the browser vendor, with no company contract, no key and no Dezk audit.
A prototype on 2026-12-05 found these voices:

| Browser | Local voices | Online voices |
| --- | --- | --- |
| Chrome on Linux | none | all 19 voices (Google) |
| Chrome on macOS and Windows | the operating system voices | Google voices |
| Edge on Windows | Microsoft voices of low quality | Microsoft "Natural" voices of high quality |
| Safari on macOS and iOS | Apple voices; "Enhanced" and "Premium" voices after a download | none |
| Chrome on Android | the voices of the speech engine of the phone, after a download | some engine voices |
| Firefox | the operating system voices | none |

Only the Chrome on Linux row was measured; the other rows come from the browser documentation and are not measured.

Dezk does these things:

- The default voice is a local voice in the language of the member's browser.
  If there is no local voice in that language, the default is the browser default voice.
- The voice list marks each online voice "online", with a short text that the reply text goes to the browser vendor.
- A company administrator sets "Browser voices" for the company: "Local and online" (the default), "Local only", or "Off".
  With "Local only", the page does not offer an online voice; if the device has no local voice, "Listen" and "Auto-read replies" are not shown.
  With "Off", the page shows neither.
- A company that needs good voices with no browser vendor uses the provider voice of slice 2, with the company's key, audit and allowance.

"Browser voices" is a company setting in the shared core, as the dictation switch is.
An install policy that forces it for each company is part of the Enterprise extension (section 7).
The setting is an application guard: a member can still use a reader of the operating system or another browser on the page text.

### 5. Allowance and cost

Each company has a daily allowance of dictated seconds, set by an administrator.
The service refuses a clip that would pass the allowance, before the provider call.
The provider bills the company's own key, as for model turns.
Dictated minutes appear in the company usage report.
They do not count against the spend caps of ADR 0148 until a price table for audio exists (owner, 2026-12-05).

### 6. Microphone permission

The app pages send `Permissions-Policy: microphone=(self)`.
The browser asks the member for the microphone at the first press of the button.
A refusal shows a plain message and keeps typing available.

### 7. Editions

The owner confirmed this split on 2026-12-05.
Speech itself is open; the governance around it is commercial.

The shared core, in Community and Enterprise:

- browser read-aloud, "Listen" and "Auto-read replies";
- dictation: the microphone button, the host route and the speech service;
- provider speech output on the host for talk-back (slice 2) and Slack voice notes (slice 3), with the company's own key.

The Enterprise extension:

- the daily allowance of dictated and spoken seconds for each company;
- the dictated and spoken minutes in the usage report, and the spend caps when a price table for audio exists;
- an install policy for each company, for example voice off, or only one self-hosted endpoint.

The core has one extension point that checks the allowance and records the usage, as web search does (ADR 0259); in Community it has no effect.
A realtime conversation mode (slice 4) is decided in its own record, which also decides its edition.

### 8. Host code, not a skill

The owner rule is to add a feature as a skill where a skill can do it.
A skill cannot use the member's microphone or a host-held company key, so dictation is host code.
Guidance on how an agent answers a dictated message can be a skill later.
Owner decision 11 puts a short host note on each spoken message instead, because a skill cannot know which message was spoken.

### Implementation notes (slice 1)

These notes record the choices of the first implementation.
They do not change the decisions above, except where a note says so.

- The route is `POST /api/speech/transcribe` in the web application, not in the chat service.
  The web application already holds the session, the company settings and the audit sink.
- The route takes no conversation.
  A transcription reads no conversation data and writes none, so step 1 authorizes the signed-in member of the selected company only.
  This differs from step 1 of section 3; the required test about another conversation does not apply.
- The model-selection registry is the host speech service.
  It already resolves a company key for the Models tab Test.
  It resolves the dictation key under the new key reason `speech.transcribe` and calls the provider; the web process never reads the key.
  The key store admits that reason only from the registry's identity.
- The desktop edge admits the route's body up to 4 MiB and forwards its clip length and language headers on that path alone.
  It waits up to 50 seconds for the answer, longer than the 40-second wait for the speech service.
- The clip length is the length that the browser states.
  It is an application guard; the host checks the byte size and the container signature itself.
- An `openai-api` key goes only to the OpenAI API origin, and an OpenAI-compatible key needs its server URL.
  That URL can keep a path prefix, such as Groq's `https://api.groq.com/openai/v1`, and the clip goes to `audio/transcriptions` under it.
  The company's allowed model origins also apply to the dictation endpoint.
- In the open edition there is no allowance.
  The schema of an edition allowance is shared: `SpeechSetting.daily_minutes` (default 60 minutes, the owner's choice) and `SpeechUsage` (seconds per company and UTC day), which the open edition keeps empty.
  An edition extension can give a `speech_records` part that reserves and records each clip's seconds.
- While the microphone records, read-aloud holds its queue; a transcript that returns after a switch of conversation is dropped.
- The provider deadline covers the whole exchange, and at most two clips run in the registry at once.
- Auto-read keeps a queue of the replies that complete in the open conversation and speaks them in order.
- Voice mode (`/voice`, owner 2026-12-06) is a browser command with no model turn.
  The microphone listens without a press, a level meter marks speech, and a configurable silence pause (default 1.5 seconds) after speech ends the recording.
  The transcript goes into the message box; it is sent only by Send, or by send on release when the member chose it.
  Each reply is read aloud by default while voice mode is on, and the microphone listens again after the reading ends.
  The member can turn read-back on or off at any time with `/voice read on|off` or the inline read-back control in the composer without opening Account settings.
  `/voice` also supports `on`, `off`, `stop`, `replay`, `send on|off`, `speed`, `pause`, `delay`, `timeout`, and `status`, and is offered whenever dictation or read-aloud is available.
  A recording with no speech is not transcribed and uses no allowance; a configurable idle timeout (default 30 seconds, up to 2 minutes, the recording cap) with no speech ends voice mode and closes the microphone.
  A switch of conversation, the company turning dictation off, or `/voice` again end it at once.
- "Send dictation when I release" (owner 2026-12-06) is a member choice on that device, off by default, on the Account "Voice" page.
  With it on, dictated words that go into an empty message box are sent after a configurable delay (default 2 seconds, 1 to 5 seconds), and the status line offers "Edit".
  Edit, a change to the text, a switch of conversation or a disabled box stop the send.
  Words added to text the member typed are never sent by themselves.
  The send is ordinary text, so a dictated message never runs a command.
- Admin "Voice" offers speech provider and model templates, as Admin "Models" does: OpenAI, Groq, and a self-hosted or other OpenAI-compatible server.
  A named template keeps its endpoint fixed, and the page shows the exact destination before Save.

### Implementation notes (slice 2)

These notes record the choices of the provider speech output for "Listen" and "Auto-read replies".
They add to section 4 and do not change the other decisions.

- A company administrator chooses the "Company voice" in Admin "Voice": a speech provider, a key, a speech model and a voice name.
  It is off by default.
  Its key, server URL and model follow the rules of the dictation key in section 2, with a separate key and URL, so a company can use one provider for dictation and another for speech.
  The voice name is 1 to 64 letters, digits and the characters `_ . : -`.
- Admin "Voice" offers an OpenAI template (`gpt-4o-mini-tts`, `tts-1`, `tts-1-hd` and the OpenAI voices) and a self-hosted or other OpenAI-compatible server that serves `/v1/audio/speech` with MP3 audio.
- When the company voice is on and can work, "Listen" and "Auto-read replies" play its audio in place of a browser voice, whatever the "Browser voices" setting is.
  When the key has no current version or the company's allowed model origins do not permit the server, the page uses the browser voices again.
- The page never sends the reply text.
  The page names the conversation, the reply and a part number to the chat edge (`POST /chat/speech`).
  The chat edge authorizes the member and the conversation as a history read does, reads the reply from the member's own conversation, and makes its speech text with the rules of section 4.
  A conversation or reply that is not the member's, a reply that is not complete, and a part past the end are not found.
  So the provider gets only text that the member can read in Dezk, and the route cannot speak other text.
- The speech text is cut into sentence parts of at most 400 characters.
  The page asks for the first part and, while a part plays, for the next part, so the audio starts soon and the parts play in order.
- The chat edge sends one part to the web application route `POST /api/speech/speak` with the member's session.
  The edge's proxy refuses that path from a browser, and only the edge sets its header; this is an application guard.
- The web application route has the order of a clip: the member and the company setting, the part's shape, the audit reservation, the allowance, the registry call, and the exact outcome.
  The outcome names the conversation, the reply, the part, the endpoint, the model, the voice, the key version, the text size, the estimated seconds, the audio size and the failure class.
  It holds no text and no audio.
- The model-selection registry sends the part with the company key under the new key reason `speech.speak`, which has the admission of `speech.transcribe`.
  It asks for MP3 audio, takes only an answer that starts as MP3 audio, and refuses an answer larger than 2 MiB.
  The provider deadline is 30 seconds, as for a clip.
  Dictation clips and speech parts share the registry's limit of two provider calls at once; a third call is `busy`.
- The allowance unit is the estimated spoken second: the part's characters divided by 15, rounded up, at least 1 second (about 150 words a minute).
  The edition's allowance part reserves these seconds before the call and gives them back when no provider call took place, as for a clip.
  Dictated and spoken seconds count against the same daily allowance (`SpeechSetting.daily_minutes`) and the same use of the day (`SpeechUsage`), and the usage report shows them together as speech minutes.
- The page plays the audio with one audio element.
  The tap and stop rules of section 4 apply: a tap on "Send" or turning Auto-read on plays a short silent sound to unlock the element on a phone, and speech stops for the microphone, typing, a switch of conversation, "Stop reading", a hidden page and leaving the page.
  The member's speed choice sets the playback rate.
  A refusal shows its plain sentence beside the "Listen" control.

## Control classification

- The member and conversation check of the route is an application guard.
- The key separation is the existing model-provider key store boundary; the browser and the guest never receive a key.
- The audit reservation before the provider call follows the non-negotiable audit rule.
- The allowance is an application guard, not a boundary.
- Browser read-aloud is a client convenience with no Dezk network effect.
  An online browser voice sends the reply text to the browser vendor; "Local only" is an application guard against that, not a boundary.
- This record does not claim that a provider keeps or deletes audio; that depends on the company's provider contract.

## Consequences

- Members can dictate on phones and desktops without a new model route.
- Dictation works when the computer is asleep.
- Each company needs a key that serves speech to text; an Anthropic-only company has no dictation until it adds one.
- A dictated message is an ordinary text message in the conversation, audit and retention (ADR 0229).
- The `tts` toolset stays blocked in the guest.

## Slices

1. Dictation: company setting and endpoint choice, the composer microphone button, the host route and service with audit and allowance, browser read-aloud with "Auto-read replies" and the "Browser voices" setting, the microphone permission header.
2. Provider speech output on the host for "Listen", with the same rules.
3. Voice notes from Slack (ADR 0261) through the same service. Dropped by the owner on 2026-12-10: the scope of this record leaves out voice notes from connectors.
4. A realtime conversation mode, only after a separate decision record.

## Rejected defaults

- Hermes speech in the guest: it needs keys or new egress in the guest and starts the computer.
- Hermes client-direct voice: it gives a provider key to the browser.
- The browser Web Speech recognition API: Chrome sends the audio to Google with no company key, no audit and no allowance, and Firefox does not have it.
- The edge text-to-speech default: it sends reply text to a Microsoft service with no company contract.
- Model-native audio input or a WebRTC realtime session in the first slice: it ties voice to one or two providers, is priced per minute outside the token ledger, and in the WebRTC form the audio goes from the browser to the provider outside host audit.

## Owner decisions

The owner answered the open decisions on 2026-12-05:

1. The first slice is dictation with browser read-aloud; provider speech output stays slice 2.
2. Dictation reuses the `openai-api` and OpenAI-compatible key kinds; no speech provider kind is added.
3. Dezk offers no shared local whisper endpoint; ADR 0200 stays as it is. The dev environment uses a company key, and an administrator can choose a self-hosted whisper server as an OpenAI-compatible endpoint.
4. A sent dictated message is ordinary text, with no dictated mark; the audit record of the transcription call stays. Decision 11 amends this decision.
5. The transcript always goes into the composer for review; there is no option to send it at once. (Changed on 2026-12-06: decision B below.)
6. A daily allowance of dictated seconds limits each company, and the usage report shows the minutes; they do not count against the ADR 0148 spend caps in slice 1.
7. A realtime conversation mode stays on the roadmap as slice 4, after its own decision record and after dictation is in use.
8. Slice 1 includes "Auto-read replies": the browser reads each completed agent reply aloud with its own voice. A hands-free mode that sends without review is not part of it. (Changed on 2026-12-06: decisions A and B below.)
9. Speech is open and its governance is commercial (decision 7): read-aloud, dictation and provider speech output are in the core; allowances, usage reporting, spend caps and the per-company install policy are in the Enterprise extension.
10. The owner judged the quality of dictation and voices in the prototype as good (2026-12-06), and accepted section 4a: a local voice first, online voices marked, the company "Browser voices" setting, and the first-tap rule for phones.
11. On 2026-12-07 the owner amended decision 4: a message that dictation wrote, fully or in part, carries a spoken mark.
    In a test, a model answered a voice mode message with "I can't hear or speak", because nothing told it that the page does the speech.
    The page sends `spoken: true` with the message, and the content service keeps the mark with the member's message.
    Only a member's own message can carry the mark; a scheduled wake, an agent message or another value is refused.
    The host adds a note to the spoken message in the model context.
    The note says that the text came from speech and can hold wrong words, that the page can read the answer aloud, and that short spoken sentences without tables or code blocks are best.
    The note is guidance to the model, not a control.
    The host reads a command such as `/compact` and the skill keywords from the member's text without the note.
    The page keeps the mark with each saved draft. An edit that keeps fewer than three characters of the draft replaces it, and the replacement is typed text.
    The history shows the mark to the member's own page only; the page shows no change.

## Owner decisions of 2026-12-06

These decisions change decisions 5 and 8 above for slice 1.

A. Slice 1 has a hands-free voice mode, `/voice`: the microphone listens after each reply is read, and a pause ends each recording.
   The member still sends each message, unless decision B applies.
B. A member can choose "Send dictation when I release": dictated words in an empty message box are sent after 2 seconds, unless the member stops it.
   The choice is off by default, and a dictated message is still ordinary text.

A realtime conversation mode stays slice 4, after its own decision record.

## Owner decision of 2026-12-11

In voice mode (`/voice`), a member can interrupt talk-back by speaking.

- Talk-back interruption is on by default in voice mode.
  A member can turn it off in Account settings or with `/voice interrupt off`.
- Speaking during read-aloud or an in-flight turn stops read-aloud and cancels the active in-flight turn in the open conversation through the existing cancel route (amended by the owner on 2026-12-12; previously read-aloud only).
  Suppressed interrupted turns do not resume read-aloud or re-arm voice mode when their canceled state arrives.
- A lazy-loaded local Web Worker runs Silero VAD (MIT) via single-threaded `onnxruntime-web` (MIT) with all WASM and model assets served from `'self'`.
  The default page `Content-Security-Policy` adds `'wasm-unsafe-eval'` to `script-src` while keeping JavaScript `eval()` blocked.
- For the company voice, playback routes through a local `RTCPeerConnection` loopback and a `GainNode` so browser acoustic echo cancellation receives a clean reference signal and can duck playback while confirming speech.
- An `AudioWorklet` keeps a 640 ms 16 kHz mono PCM pre-roll ring buffer so the first syllable is kept.
  When interruption confirms after sustained speech (~224 ms, after a 350 ms playback-start grace window), read-aloud stops and the clip is encoded as 16 kHz mono WAV (`audio/wav`, checked by `RIFF....WAVE` header) and sent through the existing `/api/speech/transcribe` route under the same size, duration, audit and allowance bounds.
- Leaving the tab, switching conversations, or turning voice mode off closes the microphone and terminates the VAD worker.

## Owner decision of 2027-01-02

Companies without a speech key can enable on-device browser dictation (`SpeechSetting.dictation_engine = "local"`).

- A real-microphone benchmark on 2027-01-02 (8 Dezk prompts in Chrome) ruled out Moonshine Tiny (`q4/int8`, ~2/8 usable) and Moonshine Base (`q4/int8`, ~6/8 usable, 2x larger and slower).
  TinyASR English v11 (Apache-2.0, `dkaraush/tinyasr` pinned by commit SHA and asset digests) passed with 8/8 usable transcripts in 216-836 ms.
- On-device dictation runs TinyASR in the existing single-threaded same-origin WebAssembly worker (`vad-worker`), reusing `silero_vad_v5.onnx`.
  No new COOP/COEP headers and no third-party origins are required.
- The worker lazy-loads `tinyasr.wasm` (or `tinyasr-relaxed.wasm` when supported by `WebAssembly.validate`) and `tinyasr-en.tzf.gz` (~35 MiB gzipped) on demand from `'self'`.
  Immutable `?m=<hash>` query strings let the browser cache the model across sessions.
- No company speech key is required for local dictation.
  Recordings stay inside the browser and are never sent to the Dezk host or a third-party provider.
- While `dictation_engine = "local"`, `/api/speech/transcribe` and `/chat/speech/stream` refuse requests (404).
- Server-side provider dictation (`dictation_engine = "provider"`) remains available for Managed AI and BYOK configurations.
- On 2027-01-02 the product owner made on-device TinyASR dictation and browser voices the defaults for new companies and for companies with no saved `SpeechSetting` row.
  Migration `0273` alters column defaults only and performs no data migration, so every existing `SpeechSetting` row keeps its saved values.
  Dezk Managed AI setup keeps on-device TinyASR dictation and browser voices unless an administrator explicitly selects a cloud speech provider or turns voice off.
- TinyASR also replaces Moonshine Tiny INT8 for unenrolled custom wake-word spotting and live capture previews, and the Moonshine ONNX assets are removed.
- Wake-word checks and capture previews decode PCM in 1-second chunks, yielding to the worker task queue (`setTimeout(0)`) between chunks and after finish so incoming audio frames run before a pause preview is accepted.
  Preloading selects `tinyasr-relaxed.wasm` only when `WebAssembly.validate` accepts relaxed SIMD, and otherwise preloads `tinyasr.wasm`.
  When local dictation starts or `/voice` mode opens, the page posts `local-stt-warmup` so TinyASR loads while the member speaks their first sentence.
- A read-only host tool `voice.status` (application guard) returns the member's latest browser voice diagnostics (dictation engine, voice mode, browser capabilities, read-aloud, wake counters, noise gate, preferences, and `last_error`).
  Interactive `/chat/api/submit` requests attach a strictly validated closed snapshot (`<= 2 KiB`) that the content service holds only in bounded in-memory state per `(tenant, subject)`.
  It carries no audio, transcripts, `lastHeard`, wake phrase text, keys, or URLs (`last_error` is mapped to a closed set of diagnostic error codes), is never persisted to disk, and is never injected into normal prompt tokens.
  An invalid optional snapshot is dropped so it never blocks message submission.
- Single-threaded TinyASR performance on Firefox and Safari remains to be checked in follow-up browser testing.
- This amendment does not cover multilingual TinyASR language packs or bundling the model inside the desktop installer (tracked separately).

## Required behavioral tests

- A clip from a member of a company with dictation off is refused before the provider is called, and no audit record of a provider call exists.
- A clip that passes the daily allowance is refused before the provider is called.
- A successful clip returns the provider text, records one audit outcome with no audio and no transcript, and keeps no audio file on the host.
- A provider timeout or error records the failure class and returns a plain message; the composer keeps any text the member typed.
- A member of company A cannot use company B's endpoint or key, and a request that names another conversation is refused as not found.
- A clip over 120 seconds or 4 MiB, or in another container, is refused before the provider is called.
- The model request of a sent dictated message contains text only.
- The app pages send `Permissions-Policy: microphone=(self)`.
- "Listen" on a reply makes no request from the page to Dezk or a provider when the company uses browser voices.
- With the company voice, "Listen" sends the conversation, the reply and the part number, never the text; the chat edge reads the reply from the member's own conversation, and a reply of another member or company is not found.
- A part of speech output reserves audit and the estimated spoken seconds before the provider call, records one outcome with no text and no audio, and is refused before the provider call when the company voice is off or the allowance is used.
- A browser cannot reach the web application's speech output route.
- The default voice is a local voice in the browser language when one exists, and the voice list marks each online voice.
- With "Browser voices" set to "Local only", the page offers no online voice; with "Off", it shows no "Listen" and no "Auto-read replies".
- With "Auto-read replies" on, a reply that completes in the open conversation is spoken in parts with its code blocks and URLs silent, a reply in the history or another conversation is not spoken, and pressing the microphone button stops the speech before recording starts.
