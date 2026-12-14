# ADR 0312: Always-On Voice Mode with Local Wake Word

- Status: Accepted on 2026-12-12 by the product owner
- Date: 2026-12-11
- Area: Control plane, Model and agent

## Context

ADR 0305 adds push-to-talk dictation, hands-free voice mode (`/voice`), and local Silero VAD talk-back interruption.
Today, voice mode ends automatically after the configured idle timeout (default 30 seconds, maximum 2 minutes) so the browser does not leave an unattended open recording loop or send ambient room speech to the transcription provider.
A member who works hands-free throughout the day must re-enable `/voice` before each interaction.

The product needs an always-on voice standby mode that listens locally for a wake phrase (for example, "Hey Dezk") and starts a voice turn only when the member speaks that phrase.
No audio may leave the browser while the page waits for the wake phrase.

## Decision

1. **Local, zero-network wake-word spotting in the browser.**
   Wake-word detection runs locally in the dedicated `onnxruntime-web` (MIT) Web Worker using Silero VAD (MIT), the Apache-2.0 `openWakeWord` v0.5.1 speech-embedding backbone (`melspectrogram.onnx` and `embedding_model.onnx`) with a compact `hey_dezk.onnx` classifier for the default `"Hey Dezk"` phrase, and quantized Moonshine Tiny INT8 ONNX (`onnx-community/moonshine-tiny-ONNX`, MIT) as the local fallback for untrained custom wake phrases (owner, 2026-12-13).
   `frontend/models/hey_dezk.onnx` (236 KB, opset 17 Temporal Conv1D) is trained exclusively on permissively licensed data: Piper TTS (MIT) with `en_US-libritts_r-medium` (LibriTTS-R, CC BY 4.0) and `en_GB-vctk-medium` (VCTK, CC BY 4.0) for synthetic positives and adversarial negatives across an 85/15 unseen-speaker split, plus 42.9 hours of LibriSpeech `train-clean-100` (CC BY 4.0) and procedural synthetic noise for real-speech and ambient negatives, evaluated at 0.000 false activations per hour on 10.5 hours of held-out LibriSpeech `test-clean` and `test-other` (CC BY 4.0) and 97.0% 2-frame single-breath recall on unseen speakers.
   The global 96-dimensional `EMBEDDING_MEAN` vector in `frontend/src/wake-templates.ts` is computed from the same LibriSpeech `train-clean-100` (CC BY 4.0) corpus.
   A member who sets a custom wake phrase can optionally record three local samples in the browser (via Account → Dictation or `/voice wake train`) to extract and store mean-centered `openWakeWord` speech-embedding templates in member-scoped `localStorage` that clears on sign-out; neither audio nor templates leave the device.
   All WASM, ONNX, and vocabulary files are staged with pinned SHA-256 verification and served from `'self'` under the existing `'wasm-unsafe-eval'` Content-Security-Policy and explicit path-scoped response limits in `control_plane/web_templates.py` and `scripts/desktop_edge.py`.
   Dezk uses no proprietary wake-word engine, no non-commercial pre-trained weights, no per-seat runtime license, and no third-party CDN.
   No audio leaves the browser during wake-word standby, and standby generates zero transcription requests, zero provider cost, and zero audit noise.

2. **Two-stage capture pipeline with rolling pre-roll.**
   An `AudioWorklet` captures 16 kHz mono PCM frames from the microphone and maintains a short rolling pre-roll buffer (1.5 to 2.0 seconds).
   Stage 1 gates wake-word inference with lightweight speech activity detection so idle CPU and battery use remain low in a quiet room.
   Stage 2 runs the wake-word classifier on active speech frames.
   When the wake-phrase score stays above threshold across consecutive confirmation frames, the page plays a brief wake acknowledgment cue, cuts any active read-aloud, and transitions into the existing voice-mode capture flow.
   The spoken command immediately after the wake phrase (or after a short pause) is encoded and sent through `/api/speech/transcribe` under the existing ADR 0305 size, duration, audit, and allowance guards.
   If the member speaks only the wake phrase and pauses without a command, capture times out cleanly without calling `/api/speech/transcribe` and returns to wake-word standby.

3. **Always-on standby loop with active follow-up conversation.**
   When wake-word standby is enabled, voice mode does not turn off after the idle silence timeout.
   After a wake-triggered prompt completes and its reply finishes reading aloud (with ADR 0305 talk-back interruption active during read-aloud), the page stays in active voice listening mode so follow-up turns do not require repeating the wake phrase.
   When active voice mode hears no speech for the configured idle timeout, it returns automatically to wake-word standby instead of turning voice off.

4. **Explicit opt-in, visible state, and company policy.**
   Wake-word standby is off by default and requires explicit member opt-in in Account → Voice or via `/voice wake on`.
   While wake-word standby is active, the composer status bar shows a persistent status line (for example, `Listening for "Hey Dezk"`) with a one-click **Turn off** control, alongside the browser and operating system microphone indicator.
   The wake phrase defaults to `"Hey Dezk"` and can be customized per device in Account → Voice or via `/voice wake phrase <words>` (with `/voice wake phrase reset` restoring the default).
   Turning wake-word standby off, revoking microphone permission, hiding the tab, or closing the tab immediately stops all microphone tracks and terminates the worker.
   An administrator can disable wake-word standby for the company in Admin → Voice (allowed by default when company dictation is on, owner 2026-12-12), and turning company dictation off disables wake-word standby automatically.

5. **Claim discipline.**
   The browser microphone permission prompt and operating-system microphone indicator are browser and operating-system boundaries.
   The company Admin → Voice toggle, tab-visibility stop rule, and local-only standby gate are application guards.
   Wake-word detection is an ergonomic trigger, not a security or speaker-authentication boundary; session authorization remains the authenticated browser session.

## What this document does not cover

- Background or hidden-tab wake-word listening when the tab is hidden or the browser or desktop app is closed.
- Per-company server-stored wake-word models; custom wake-phrase training stays local to the member's browser.
- Speaker verification or voice biometrics; any voice near the microphone can trigger the wake phrase while the session is unlocked.
- Full-duplex realtime speech-to-speech streaming, which remains ADR 0305 slice 4.

## Required behavioral tests

- While wake-word standby is active and the wake phrase has not triggered, ambient audio produces zero requests to `/api/speech/transcribe`.
- Confirming the wake phrase plays the wake cue, stops active read-aloud, captures the spoken command, submits only the post-wake command to `/api/speech/transcribe`, and returns to wake-word standby after the reply finishes.
- Speaking only the wake phrase with no follow-up command times out cleanly without calling `/api/speech/transcribe` and returns to wake-word standby.
- Turning wake-word standby off, hiding the tab, or revoking microphone permission stops every `MediaStreamTrack` and terminates the worker.
- When company dictation or company wake-word policy is off, activation is refused and any active standby session stops immediately.
- All wake-word WASM and ONNX assets load from `'self'` with zero external requests and pass the edge response-size allowlist test.
