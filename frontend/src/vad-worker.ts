/* Dedicated Web Worker running local Silero VAD v5 (onnxruntime-web) with a 640 ms PCM
 * pre-roll ring buffer and 16 kHz mono 16-bit WAV encoder (ADR 0305).
 *
 * Single-threaded WASM (numThreads = 1) avoids SharedArrayBuffer / COOP / COEP requirements.
 * Every asset (WASM binary and silero_vad_v5.onnx) loads from the same origin ('self'). */
import * as ort from 'onnxruntime-web/wasm';
import {matchWakePhrase} from './wake-match';

const SAMPLE_RATE = 16000;
const CONTEXT_SAMPLES = 64;
const PREROLL_FRAMES = 20; // 20 * 32 ms = 640 ms
const WAKE_PREROLL_FRAMES = 16; // 16 * 32 ms = 512 ms pre-roll before VAD speech onset so soft "H" in "Hey" is kept
const WAKE_POSTROLL_FRAMES = 7; // 7 * 32 ms = 224 ms tail after last speech frame so quiet trailing "sk" is kept
const WAKE_SILENCE_RESET_FRAMES = 60; // 60 * 32 ms = 1.92 s trailing silence resets onset state after wake-check/handoff
const WAKE_MAX_FRAMES = 128; // 128 * 32 ms = 4.10 s max speech burst for local wake check
const WAKE_SPEECH_PROB = 0.35;
const WAKE_FALLBACK_RMS = 0.025;
const CAPTURE_SPEECH_PROB = 0.45;
const CAPTURE_FALLBACK_RMS = 0.03;
const MOONSHINE_LAYERS = 6;
const MOONSHINE_HEADS = 8;
const MOONSHINE_HEAD_DIM = 36;
const MOONSHINE_BOS = 1;
const MOONSHINE_EOS = 2;
const MOONSHINE_MAX_TOKENS = 12;
const MOONSHINE_PREVIEW_MAX_TOKENS = 32;
const PREVIEW_MAX_FRAMES = 160; // 160 * 32 ms = 5.12 s trailing capture window for live preview & endpointing
const MAX_PENDING_FRAMES = 96; // cap queued standby frames (~3 s) so slow model init or busy CPU never builds unbounded lag
const MAX_CAPTURE_PENDING_FRAMES = 3840; // hard ceiling (~120 s, matching MAX_SECONDS) so stalled capture cannot grow memory unboundedly
const WAKE_HANDOFF_TIMEOUT_MS = 2000; // max window to hold expanded wakeFrames across postMessage waiting for capture-start
const FRAME_DRAIN_SLICE = 16; // yield back to control commands on queue every 16 frames (~512 ms) so wake-check never starves

type InitMessage = {type: 'init'; baseUrl: string};
type ResetMessage = {type: 'reset'; sessionId: number};
type FrameMessage = {type: 'frame'; samples: Float32Array; seq?: number};
type CaptureStartMessage = {type: 'capture-start'; includePreRoll?: boolean; useWakeFrames?: boolean; afterSeq?: number};
type CaptureStopMessage = {type: 'capture-stop'; maxSamples: number};
type CaptureCancelMessage = {type: 'capture-cancel'};
type WakeInitMessage = {type: 'wake-init'; baseUrl: string; activate?: boolean};
type WakeModeMessage = {type: 'wake-mode'; active: boolean};
type WakeClearMessage = {type: 'wake-clear'; upToSeq?: number};
type WakeCheckMessage = {type: 'wake-check'; sessionId: number; requestId: number; phrase?: string};
type CapturePreviewMessage = {type: 'capture-preview'; sessionId: number; requestId: number; forPause?: boolean};
type IncomingMessage = InitMessage | ResetMessage | FrameMessage | CaptureStartMessage | CaptureStopMessage
  | CaptureCancelMessage | WakeInitMessage | WakeModeMessage | WakeClearMessage | WakeCheckMessage
  | CapturePreviewMessage;

let session: ort.InferenceSession | null = null;
let state: ort.Tensor | null = null;
let sr: ort.Tensor | null = null;
let context = new Float32Array(CONTEXT_SAMPLES);
let neural = false;
let sessionId = 0;

type StoredFrame = {samples: Float32Array; seq: number; isSpeech: boolean};

let wakeEncoder: ort.InferenceSession | null = null;
let wakeDecoder: ort.InferenceSession | null = null;
let wakeVocab: string[] | null = null;
let wakeStandby = false;
let wakeFrames: StoredFrame[] = [];
let lastWakeSnapshot: StoredFrame[] = [];
let wakeCheckInFlight = false;
let wakeHandoffTimer: ReturnType<typeof setTimeout> | null = null;
let wakeSpeechActive = false;
let wakeLastSpeechIdx = 0;

function trimWakeFramesToStandbyCap() {
  if (wakeFrames.length > WAKE_MAX_FRAMES) {
    const drop = wakeFrames.length - WAKE_MAX_FRAMES;
    wakeFrames.splice(0, drop);
    wakeLastSpeechIdx = Math.max(0, wakeLastSpeechIdx - drop);
  }
}

function clearWakeHandoff(trimStandby = false) {
  if (wakeHandoffTimer !== null) {
    clearTimeout(wakeHandoffTimer);
    wakeHandoffTimer = null;
  }
  wakeCheckInFlight = false;
  lastWakeSnapshot = [];
  if (trimStandby && wakeStandby && !capturing) trimWakeFramesToStandbyCap();
}

let preRoll: StoredFrame[] = [];
let fallbackSeq = 0;
let capturing = false;
let captured: Float32Array[] = [];
let capturedSamples = 0;
let pendingFrames: {samples: Float32Array; seq?: number; epoch: number}[] = [];
let scheduledDrainEpoch = -1;
let previewQueued = false;
let captureEpoch = 0;
let queue: Promise<void> = Promise.resolve();

function newState(): ort.Tensor {
  return new ort.Tensor('float32', new Float32Array(2 * 128), [2, 1, 128]);
}

function resetVad(nextSessionId: number) {
  sessionId = nextSessionId;
  context = new Float32Array(CONTEXT_SAMPLES);
  if (session) {
    state?.dispose();
    state = newState();
  }
  preRoll = [];
  fallbackSeq = 0;
  wakeFrames = [];
  clearWakeHandoff();
  wakeSpeechActive = false;
  wakeLastSpeechIdx = 0;
  wakeStandby = false;
  capturing = false;
  captured = [];
  capturedSamples = 0;
}

const utf8Decoder = new TextDecoder('utf-8');
const utf8Encoder = new TextEncoder();

function decodeMoonshineTokens(ids: number[], vocab: string[]): string {
  const bytes: number[] = [];
  for (const id of ids) {
    const piece = vocab[id] || '';
    if (piece === '<s>' || piece === '</s>' || piece === '<unk>') continue;
    const hex = /^<0x([0-9A-Fa-f]{2})>$/.exec(piece);
    if (hex) { bytes.push(parseInt(hex[1], 16)); continue; }
    for (const b of utf8Encoder.encode(piece.replace(/\u2581/g, ' '))) bytes.push(b);
  }
  return utf8Decoder.decode(new Uint8Array(bytes)).trim();
}

async function initWakeModels(baseUrl: string, activate = false) {
  if (wakeEncoder && wakeDecoder && wakeVocab) {
    if (activate) wakeStandby = true;
    self.postMessage({type: 'wake-ready', ok: true});
    return;
  }
  const controller = new AbortController();
  const fetchTimeout = setTimeout(() => controller.abort(), 30000);
  try {
    const prefix = baseUrl.endsWith('/') ? baseUrl : baseUrl + '/';
    ort.env.wasm.numThreads = 1;
    ort.env.wasm.proxy = false;
    ort.env.wasm.wasmPaths = {
      mjs: prefix + 'ort-wasm-simd-threaded.mjs',
      wasm: prefix + 'ort-wasm-simd-threaded.wasm',
    };
    const [encRes, decRes, vocRes] = await Promise.all([
      fetch(prefix + 'moonshine-tiny-encoder-int8.onnx', {credentials: 'same-origin', signal: controller.signal}),
      fetch(prefix + 'moonshine-tiny-decoder-int8.onnx', {credentials: 'same-origin', signal: controller.signal}),
      fetch(prefix + 'moonshine-vocab.json', {credentials: 'same-origin', signal: controller.signal}),
    ]);
    if (!encRes.ok || !decRes.ok || !vocRes.ok) throw new Error('Wake model HTTP error');
    const [encBytes, decBytes, vocabJson] = await Promise.all([
      encRes.arrayBuffer(),
      decRes.arrayBuffer(),
      vocRes.json(),
    ]);
    if (!Array.isArray(vocabJson) || vocabJson.length < 1000) throw new Error('Invalid Moonshine vocab');
    wakeEncoder = await ort.InferenceSession.create(new Uint8Array(encBytes), {
      executionProviders: ['wasm'],
      graphOptimizationLevel: 'all',
    });
    wakeDecoder = await ort.InferenceSession.create(new Uint8Array(decBytes), {
      executionProviders: ['wasm'],
      graphOptimizationLevel: 'all',
    });
    wakeVocab = vocabJson as string[];
    if (activate) wakeStandby = true;
    self.postMessage({type: 'wake-ready', ok: true});
  } catch {
    wakeEncoder = null;
    wakeDecoder = null;
    wakeVocab = null;
    self.postMessage({type: 'wake-ready', ok: false});
  } finally {
    clearTimeout(fetchTimeout);
  }
}

async function decodeFramesWithMoonshine(
  frames: Float32Array[],
  maxTokens: number,
  shouldAbort?: () => boolean,
  onYield?: () => Promise<void>,
  onError?: (reason: string) => void,
  shouldStop?: (partialText: string) => boolean,
): Promise<string> {
  if (!wakeEncoder || !wakeDecoder || !wakeVocab || !frames.length) return '';
  let total = 0;
  for (const frame of frames) total += frame.length;
  if (total === 0) return '';
  const pcm = new Float32Array(total);
  let pos = 0;
  let mean = 0;
  for (const frame of frames) {
    pcm.set(frame, pos);
    for (let i = 0; i < frame.length; i++) mean += frame[i];
    pos += frame.length;
  }
  // Remove DC offset and peak-normalize quiet microphone bursts so Moonshine Tiny INT8 gets full dynamic range.
  mean /= total;
  let peak = 0;
  for (let i = 0; i < total; i++) {
    const v = pcm[i] - mean;
    pcm[i] = v;
    const a = Math.abs(v);
    if (a > peak) peak = a;
  }
  if (peak > 0.005 && peak < 0.75) {
    const scale = Math.min(10, 0.85 / peak);
    for (let i = 0; i < total; i++) pcm[i] = Math.max(-1, Math.min(1, pcm[i] * scale));
  }
  const inputTensor = new ort.Tensor('float32', pcm, [1, pcm.length]);
  let hidden: ort.Tensor | null = null;
  let past: Record<string, ort.Tensor> = {};
  const disposeMap = (map: Record<string, ort.Tensor>) => {
    for (const tensor of Object.values(map)) { try { tensor.dispose(); } catch { /* ignore */ } }
  };
  try {
    if (shouldAbort?.()) return '';
    const encOut = await wakeEncoder.run({input_values: inputTensor});
    hidden = encOut.last_hidden_state;
    await onYield?.();
    if (shouldAbort?.()) return '';
    const empty = () => new ort.Tensor('float32', new Float32Array(0), [1, MOONSHINE_HEADS, 0, MOONSHINE_HEAD_DIM]);
    for (let l = 0; l < MOONSHINE_LAYERS; l++) {
      past[`past_key_values.${l}.decoder.key`] = empty();
      past[`past_key_values.${l}.decoder.value`] = empty();
      past[`past_key_values.${l}.encoder.key`] = empty();
      past[`past_key_values.${l}.encoder.value`] = empty();
    }
    const tokens = [MOONSHINE_BOS];
    for (let step = 0; step < maxTokens; step++) {
      if (shouldAbort?.()) return '';
      const inputIds = new ort.Tensor('int64', BigInt64Array.from([BigInt(tokens[tokens.length - 1])]), [1, 1]);
      const useCache = new ort.Tensor('bool', [step > 0], [1]);
      let out: ort.InferenceSession.OnnxValueMapType;
      try {
        out = await wakeDecoder.run({
          input_ids: inputIds,
          encoder_hidden_states: hidden,
          use_cache_branch: useCache,
          ...past,
        });
      } finally {
        inputIds.dispose();
        useCache.dispose();
      }
      const logits = out.logits.data as Float32Array;
      let best = 0, bestVal = -Infinity;
      for (let i = 0; i < logits.length; i++) if (logits[i] > bestVal) { bestVal = logits[i]; best = i; }
      out.logits.dispose();
      if (best === MOONSHINE_EOS) {
        for (const [k, tensor] of Object.entries(out)) if (k !== 'logits') tensor.dispose();
        break;
      }
      tokens.push(best);
      const nextPast: Record<string, ort.Tensor> = {};
      for (let l = 0; l < MOONSHINE_LAYERS; l++) {
        past[`past_key_values.${l}.decoder.key`].dispose();
        past[`past_key_values.${l}.decoder.value`].dispose();
        nextPast[`past_key_values.${l}.decoder.key`] = out[`present.${l}.decoder.key`];
        nextPast[`past_key_values.${l}.decoder.value`] = out[`present.${l}.decoder.value`];
        if (step === 0) {
          past[`past_key_values.${l}.encoder.key`].dispose();
          past[`past_key_values.${l}.encoder.value`].dispose();
          nextPast[`past_key_values.${l}.encoder.key`] = out[`present.${l}.encoder.key`];
          nextPast[`past_key_values.${l}.encoder.value`] = out[`present.${l}.encoder.value`];
        } else {
          out[`present.${l}.encoder.key`].dispose();
          out[`present.${l}.encoder.value`].dispose();
          nextPast[`past_key_values.${l}.encoder.key`] = past[`past_key_values.${l}.encoder.key`];
          nextPast[`past_key_values.${l}.encoder.value`] = past[`past_key_values.${l}.encoder.value`];
        }
      }
      past = nextPast;
      if (shouldStop && step >= 2 && shouldStop(decodeMoonshineTokens(tokens, wakeVocab))) break;
      await onYield?.();
      if (shouldAbort?.()) return '';
    }
    if (shouldAbort?.()) return '';
    return decodeMoonshineTokens(tokens, wakeVocab);
  } catch (err) {
    onError?.(err instanceof Error ? err.message : String(err));
    return '';
  } finally {
    inputTensor.dispose();
    if (hidden) { try { hidden.dispose(); } catch { /* ignore */ } }
    disposeMap(past);
  }
}

async function drainPendingFrames(maxEpoch: number, maxCount = Infinity): Promise<boolean> {
  let sawSpeech = false;
  let processed = 0;
  while (processed < maxCount && pendingFrames.length > 0 && pendingFrames[0].epoch <= maxEpoch) {
    const item = pendingFrames.shift()!;
    processed++;
    if (await processFrame(item.samples, item.seq)) sawSpeech = true;
  }
  return sawSpeech;
}

function scheduleFrameDrain(epoch: number) {
  if (scheduledDrainEpoch === epoch) return;
  scheduledDrainEpoch = epoch;
  queue = queue.then(async () => {
    if (scheduledDrainEpoch === epoch) scheduledDrainEpoch = -1;
    await drainPendingFrames(epoch, FRAME_DRAIN_SLICE);
    if (pendingFrames.length > 0 && pendingFrames[0].epoch <= epoch) {
      scheduleFrameDrain(epoch);
    }
  });
}

async function runWakeCheck(reqSessionId: number, requestId: number, checkEpoch: number, phrase?: string) {
  await drainPendingFrames(checkEpoch, MAX_PENDING_FRAMES);
  if (reqSessionId !== sessionId) return;
  if (checkEpoch !== captureEpoch) {
    clearWakeHandoff(true);
    self.postMessage({type: 'wake-result', sessionId: reqSessionId, requestId, text: '', aborted: true});
    return;
  }
  if (!wakeEncoder || !wakeDecoder || !wakeVocab || !wakeFrames.length) {
    clearWakeHandoff(true);
    self.postMessage({type: 'wake-result', sessionId: reqSessionId, requestId, text: ''});
    return;
  }
  if (wakeHandoffTimer !== null) {
    clearTimeout(wakeHandoffTimer);
    wakeHandoffTimer = null;
  }
  const endIdx = wakeLastSpeechIdx > 0
    ? Math.min(wakeFrames.length, wakeLastSpeechIdx + WAKE_POSTROLL_FRAMES)
    : wakeFrames.length;
  const slice = wakeFrames.slice(0, endIdx);
  lastWakeSnapshot = slice;
  const startSeq = slice[0].seq;
  const checkedEndSeq = slice[slice.length - 1].seq;
  let error = '';
  const shouldAbort = () => reqSessionId !== sessionId || checkEpoch !== captureEpoch;
  const onYield = async () => {
    if (shouldAbort()) return;
    await drainPendingFrames(checkEpoch, FRAME_DRAIN_SLICE);
  };
  // Stop decoding as soon as the wake phrase plus at least one remainder word is confirmed,
  // avoiding wasted decoder steps on single-breath commands without cutting off dropped-H checks.
  const shouldStop = phrase
    ? (partial: string) => {
      const m = matchWakePhrase(partial, phrase);
      return m.matched && m.remainder.length >= 3;
    }
    : undefined;
  wakeCheckInFlight = true;
  let text = '';
  try {
    text = await decodeFramesWithMoonshine(
      slice.map(f => f.samples),
      MOONSHINE_MAX_TOKENS,
      shouldAbort,
      onYield,
      reason => { error = reason; },
      shouldStop,
    );
  } catch (err) {
    clearWakeHandoff(true);
    throw err;
  }
  if (reqSessionId !== sessionId) {
    clearWakeHandoff();
    return;
  }
  if (checkEpoch !== captureEpoch) {
    clearWakeHandoff(true);
    self.postMessage({type: 'wake-result', sessionId: reqSessionId, requestId, text: '', aborted: true});
    return;
  }
  // Keep wakeCheckInFlight + lastWakeSnapshot alive across the postMessage handoff when matched so
  // frames arriving before capture-start cannot trim wakeFrames back to 128; bound it with a 2 s
  // deadline so a dropped or timed-out result on the main thread can never retain audio indefinitely.
  const matched = !error && text.trim().length > 0 && matchWakePhrase(text, phrase || undefined).matched;
  if (matched) {
    wakeHandoffTimer = setTimeout(() => { clearWakeHandoff(true); }, WAKE_HANDOFF_TIMEOUT_MS);
  } else {
    clearWakeHandoff(true);
  }
  self.postMessage({
    type: 'wake-result',
    sessionId: reqSessionId,
    requestId,
    text,
    startSeq,
    checkedEndSeq,
    ...(error ? {error} : {}),
  });
}

async function runCapturePreview(reqSessionId: number, requestId: number, reqEpoch: number, forPause: boolean) {
  if (reqSessionId !== sessionId || reqEpoch !== captureEpoch || !capturing || !wakeEncoder || !wakeDecoder || !wakeVocab || !captured.length) {
    self.postMessage({type: 'capture-preview-result', sessionId: reqSessionId, requestId, text: ''});
    return;
  }
  // Drain any queued VAD frames for this epoch before, between, and after Moonshine steps so prob messages never
  // stall behind preview decoding and resumed speech immediately invalidates a pause endpoint check.
  let speechResumed = await drainPendingFrames(reqEpoch);
  if (reqSessionId !== sessionId || reqEpoch !== captureEpoch || !capturing) {
    self.postMessage({type: 'capture-preview-result', sessionId: reqSessionId, requestId, text: ''});
    return;
  }
  if (forPause && speechResumed) {
    self.postMessage({type: 'capture-preview-result', sessionId: reqSessionId, requestId, text: '', resumed: true});
    return;
  }
  const tail = captured.length > PREVIEW_MAX_FRAMES ? captured.slice(-PREVIEW_MAX_FRAMES) : captured.slice();
  const shouldAbort = () => reqEpoch !== captureEpoch || reqSessionId !== sessionId || (forPause && speechResumed);
  const onYield = async () => {
    if (reqEpoch !== captureEpoch || reqSessionId !== sessionId) return;
    if (await drainPendingFrames(reqEpoch)) speechResumed = true;
  };
  const text = await decodeFramesWithMoonshine(tail, MOONSHINE_PREVIEW_MAX_TOKENS, shouldAbort, onYield);
  if (reqEpoch === captureEpoch && reqSessionId === sessionId) {
    if (await drainPendingFrames(reqEpoch)) speechResumed = true;
  }
  const stale = reqEpoch !== captureEpoch || reqSessionId !== sessionId || (forPause && speechResumed);
  self.postMessage({
    type: 'capture-preview-result',
    sessionId: reqSessionId,
    requestId,
    text: stale ? '' : text,
    resumed: speechResumed,
  });
}

function computeRms(samples: Float32Array): number {
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / Math.max(1, samples.length));
}

function encodeWav(frames: Float32Array[], maxSamples: number): {buffer: ArrayBuffer; seconds: number} {
  let total = 0;
  for (const frame of frames) total += frame.length;
  const count = Math.min(total, Math.max(0, maxSamples));
  const dataBytes = count * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);
  const writeAscii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };
  writeAscii(0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  writeAscii(8, 'WAVE');
  writeAscii(12, 'fmt ');
  view.setUint32(16, 16, true); // PCM subchunk size
  view.setUint16(20, 1, true); // Linear PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, SAMPLE_RATE, true);
  view.setUint32(28, SAMPLE_RATE * 2, true); // Byte rate
  view.setUint16(32, 2, true); // Block align
  view.setUint16(34, 16, true); // Bits per sample
  writeAscii(36, 'data');
  view.setUint32(40, dataBytes, true);
  let pos = 44;
  let written = 0;
  for (const frame of frames) {
    for (let i = 0; i < frame.length && written < count; i++, written++, pos += 2) {
      const clamped = Math.max(-1, Math.min(1, frame[i]));
      view.setInt16(pos, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    }
    if (written >= count) break;
  }
  return {buffer, seconds: count / SAMPLE_RATE};
}

async function initSession(baseUrl: string) {
  const controller = new AbortController();
  const fetchTimeout = setTimeout(() => controller.abort(), 12000);
  try {
    const prefix = baseUrl.endsWith('/') ? baseUrl : baseUrl + '/';
    ort.env.wasm.numThreads = 1;
    ort.env.wasm.proxy = false;
    ort.env.wasm.wasmPaths = {
      mjs: prefix + 'ort-wasm-simd-threaded.mjs',
      wasm: prefix + 'ort-wasm-simd-threaded.wasm',
    };
    const response = await fetch(prefix + 'silero_vad_v5.onnx', {credentials: 'same-origin', signal: controller.signal});
    if (!response.ok) throw new Error(`Model HTTP ${response.status}`);
    const modelBytes = new Uint8Array(await response.arrayBuffer());
    session = await ort.InferenceSession.create(modelBytes, {
      executionProviders: ['wasm'],
      graphOptimizationLevel: 'all',
    });
    sr = new ort.Tensor('int64', BigInt64Array.from([BigInt(SAMPLE_RATE)]), [1]);
    state = newState();
    context = new Float32Array(CONTEXT_SAMPLES);
    neural = true;
  } catch {
    session = null;
    neural = false;
  } finally {
    clearTimeout(fetchTimeout);
  }
  self.postMessage({type: 'ready', neural});
}

async function processFrame(samples: Float32Array, seq?: number): Promise<boolean> {
  const rms = computeRms(samples);
  let p: number;
  let usedNeural = false;
  if (!session || !state || !sr) {
    // Graceful non-neural fallback: maps speech-level RMS into [0, 1].
    p = Math.min(1, Math.max(0, (rms - 0.02) / 0.04));
  } else {
    const withContext = new Float32Array(CONTEXT_SAMPLES + samples.length);
    withContext.set(context, 0);
    withContext.set(samples, CONTEXT_SAMPLES);
    context = samples.slice(-CONTEXT_SAMPLES);
    const input = new ort.Tensor('float32', withContext, [1, withContext.length]);
    try {
      const out = await session.run({input, state, sr});
      input.dispose();
      const nextState = out.stateN;
      if (nextState) {
        state.dispose();
        state = nextState;
      }
      const probData = out.output?.data;
      p = probData && typeof probData[0] === 'number' ? Number(probData[0]) : 0;
      out.output?.dispose();
      usedNeural = true;
    } catch {
      input.dispose();
      p = Math.min(1, Math.max(0, (rms - 0.02) / 0.04));
    }
  }
  let emittedSeq: number | undefined = typeof seq === 'number' ? seq : undefined;
  if (capturing) {
    captured.push(samples);
    capturedSamples += samples.length;
  } else {
    const frameSeq = typeof seq === 'number' ? seq : ++fallbackSeq;
    emittedSeq = frameSeq;
    const isWakeSpeech = usedNeural ? p >= WAKE_SPEECH_PROB : rms >= WAKE_FALLBACK_RMS;
    const stored: StoredFrame = {samples, seq: frameSeq, isSpeech: isWakeSpeech};
    if (wakeStandby) {
      // Seed wakeFrames from preRoll at VAD speech onset so Moonshine decodes a tight speech burst
      // (~512 ms leading pre-roll) instead of multi-second leading silence that suppresses short wake phrases.
      if (!wakeSpeechActive) {
        if (isWakeSpeech) {
          wakeSpeechActive = true;
          wakeFrames = preRoll.slice(-WAKE_PREROLL_FRAMES);
          wakeFrames.push(stored);
          wakeLastSpeechIdx = wakeFrames.length;
        }
      } else {
        wakeFrames.push(stored);
        if (isWakeSpeech) wakeLastSpeechIdx = wakeFrames.length;
        else if (!wakeCheckInFlight && wakeFrames.length - wakeLastSpeechIdx >= WAKE_SILENCE_RESET_FRAMES) {
          wakeSpeechActive = false;
          wakeFrames = [];
          wakeLastSpeechIdx = 0;
        }
        const wakeCap = wakeCheckInFlight ? MAX_CAPTURE_PENDING_FRAMES : WAKE_MAX_FRAMES;
        if (wakeFrames.length > wakeCap) {
          const drop = wakeFrames.length - wakeCap;
          wakeFrames.splice(0, drop);
          wakeLastSpeechIdx = Math.max(0, wakeLastSpeechIdx - drop);
        }
      }
    }
    preRoll.push(stored);
    if (preRoll.length > PREROLL_FRAMES) preRoll.shift();
  }
  self.postMessage({type: 'prob', p, rms, neural: usedNeural, sessionId, ...(typeof emittedSeq === 'number' ? {seq: emittedSeq} : {})});
  return usedNeural ? p >= CAPTURE_SPEECH_PROB : rms >= CAPTURE_FALLBACK_RMS;
}

self.onmessage = (event: MessageEvent<IncomingMessage>) => {
  const message = event.data;
  if (!message) return;
  if (message.type === 'init') {
    queue = queue.then(() => initSession(message.baseUrl));
    return;
  }
  if (message.type === 'reset') {
    captureEpoch++;
    pendingFrames = [];
    queue = queue.then(() => { resetVad(message.sessionId); });
    return;
  }
  if (message.type === 'frame') {
    const epoch = captureEpoch;
    pendingFrames.push({samples: message.samples, seq: message.seq, epoch});
    const cap = capturing ? MAX_CAPTURE_PENDING_FRAMES : MAX_PENDING_FRAMES;
    if (pendingFrames.length > cap) {
      pendingFrames.splice(0, pendingFrames.length - cap);
    }
    scheduleFrameDrain(epoch);
    return;
  }
  if (message.type === 'capture-start') {
    const startEpoch = captureEpoch;
    queue = queue.then(async () => {
      await drainPendingFrames(startEpoch);
      if (capturing) return;
      capturing = true;
      if (message.useWakeFrames) {
        // Merge the exact checked wake snapshot with every subsequent standby frame so a long
        // single-breath utterance or slow decode never drops the start of the command.
        const merged = lastWakeSnapshot.slice();
        const after = merged.length > 0 ? merged[merged.length - 1].seq : -1;
        for (const f of wakeFrames) {
          if (f.seq > after) merged.push(f);
        }
        captured = merged.map(f => f.samples);
      } else if (typeof message.afterSeq === 'number') {
        const after = message.afterSeq;
        const fromWake = wakeFrames.filter(f => f.seq > after);
        captured = (fromWake.length > 0 ? fromWake : preRoll.filter(f => f.seq > after)).map(f => f.samples);
      } else {
        captured = message.includePreRoll === false ? [] : preRoll.map(f => f.samples);
      }
      capturedSamples = captured.reduce((sum, frame) => sum + frame.length, 0);
      preRoll = [];
      wakeFrames = [];
      clearWakeHandoff();
      wakeSpeechActive = false;
      wakeLastSpeechIdx = 0;
    });
    return;
  }
  if (message.type === 'capture-stop') {
    const stopEpoch = captureEpoch;
    captureEpoch++;
    queue = queue.then(async () => {
      await drainPendingFrames(stopEpoch);
      const frames = captured;
      capturing = false;
      captured = [];
      capturedSamples = 0;
      preRoll = [];
      wakeFrames = [];
      clearWakeHandoff();
      wakeSpeechActive = false;
      wakeLastSpeechIdx = 0;
      const {buffer, seconds} = encodeWav(frames, message.maxSamples);
      (self as unknown as Worker).postMessage({type: 'wav', buffer, seconds, sessionId}, [buffer]);
    });
    return;
  }
  if (message.type === 'capture-cancel') {
    captureEpoch++;
    pendingFrames = [];
    queue = queue.then(() => {
      capturing = false;
      captured = [];
      capturedSamples = 0;
      preRoll = [];
      wakeFrames = [];
      clearWakeHandoff();
      wakeSpeechActive = false;
      wakeLastSpeechIdx = 0;
    });
    return;
  }
  if (message.type === 'wake-init') {
    const activate = message.activate === true;
    queue = queue.then(() => initWakeModels(message.baseUrl, activate));
    return;
  }
  if (message.type === 'wake-mode') {
    queue = queue.then(() => {
      wakeStandby = message.active;
      if (!wakeStandby) {
        wakeFrames = [];
        clearWakeHandoff();
        wakeSpeechActive = false;
        wakeLastSpeechIdx = 0;
      }
    });
    return;
  }
  if (message.type === 'wake-clear') {
    const upToSeq = message.upToSeq;
    const clearEpoch = captureEpoch;
    queue = queue.then(async () => {
      clearWakeHandoff();
      if (typeof upToSeq === 'number') {
        await drainPendingFrames(clearEpoch, MAX_PENDING_FRAMES);
        if (clearEpoch !== captureEpoch || capturing || !wakeStandby) return;
        // Preserve any retry speech spoken while Moonshine was decoding the previous burst,
        // plus leading non-speech frames before it so soft /h/ onsets stay intact.
        const firstAfter = wakeFrames.findIndex(f => f.seq > upToSeq);
        if (firstAfter >= 0) {
          const firstSpeechRel = wakeFrames.slice(firstAfter).findIndex(f => f.isSpeech);
          if (firstSpeechRel >= 0) {
            const firstSpeechAbs = firstAfter + firstSpeechRel;
            let startAbs = firstSpeechAbs;
            const minStart = Math.max(0, firstSpeechAbs - WAKE_PREROLL_FRAMES);
            while (startAbs > minStart && !wakeFrames[startAbs - 1].isSpeech) startAbs--;
            wakeFrames = wakeFrames.slice(startAbs);
            if (wakeFrames.length > WAKE_MAX_FRAMES) {
              wakeFrames = wakeFrames.slice(-WAKE_MAX_FRAMES);
            }
            wakeSpeechActive = true;
            let lastSpeech = 0;
            for (let i = 0; i < wakeFrames.length; i++) {
              if (wakeFrames[i].isSpeech) lastSpeech = i + 1;
            }
            wakeLastSpeechIdx = lastSpeech;
            return;
          }
        }
      }
      wakeFrames = [];
      wakeSpeechActive = false;
      wakeLastSpeechIdx = 0;
    });
    return;
  }
  if (message.type === 'wake-check') {
    const checkEpoch = captureEpoch;
    queue = queue.then(() => runWakeCheck(message.sessionId, message.requestId, checkEpoch, message.phrase));
    return;
  }
  if (message.type === 'capture-preview') {
    if (previewQueued) {
      self.postMessage({type: 'capture-preview-result', sessionId: message.sessionId, requestId: message.requestId, text: ''});
      return;
    }
    previewQueued = true;
    const reqEpoch = captureEpoch;
    const forPause = message.forPause === true;
    queue = queue.then(async () => {
      try {
        await runCapturePreview(message.sessionId, message.requestId, reqEpoch, forPause);
      } finally {
        previewQueued = false;
      }
    });
  }
};
