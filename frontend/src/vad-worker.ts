/* Dedicated Web Worker running local Silero VAD v5 (onnxruntime-web) with a 640 ms PCM
 * pre-roll ring buffer and 16 kHz mono 16-bit WAV encoder (ADR 0305).
 *
 * Single-threaded WASM (numThreads = 1) avoids SharedArrayBuffer / COOP / COEP requirements.
 * Every asset (WASM binary and silero_vad_v5.onnx) loads from the same origin ('self'). */
import * as ort from 'onnxruntime-web/wasm';
import {matchWakePhrase} from './wake-match';
import {CUSTOM_WAKE_THRESHOLD, EMBEDDING_DIM, buildTemplateBank, normalizeWakeTemplate, scoreEmbeddingWindow} from './wake-templates';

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
const OWW_STEP_SAMPLES = 1280; // 80 ms at 16 kHz
const OWW_OVERLAP_SAMPLES = 480; // 30 ms overlap -> 1760 samples yield 8 exact mel frames per 80 ms step
const OWW_MEL_BINS = 32;
const OWW_MEL_WINDOW = 76;
const OWW_EMB_WINDOW = 16;
const OWW_HEY_DEZK_THRESHOLD = 0.65;
const OWW_DEBOUNCE_FRAMES = 2;
const OWW_COOLDOWN_FRAMES = 25; // 2.0 s cooldown after a neural wake trigger

type WakeEngineMode = 'hey_dezk' | 'custom' | 'asr';

type InitMessage = {type: 'init'; baseUrl: string};
type ResetMessage = {type: 'reset'; sessionId: number};
type FrameMessage = {type: 'frame'; samples: Float32Array; seq?: number};
type CaptureStartMessage = {type: 'capture-start'; includePreRoll?: boolean; useWakeFrames?: boolean; afterSeq?: number};
type CaptureStopMessage = {type: 'capture-stop'; maxSamples: number};
type CaptureCancelMessage = {type: 'capture-cancel'};
type WakeInitMessage = {
  type: 'wake-init'; baseUrl: string; activate?: boolean;
  needOww?: boolean; needHeyDezk?: boolean; needAsr?: boolean;
};
type WakeModeMessage = {type: 'wake-mode'; active: boolean};
type WakeConfigMessage = {type: 'wake-config'; mode: WakeEngineMode; templates?: number[][]};
type WakeEnrollExtractMessage = {type: 'wake-enroll-extract'; sessionId: number; requestId: number};
type WakeClearMessage = {type: 'wake-clear'; upToSeq?: number};
type WakeCheckMessage = {type: 'wake-check'; sessionId: number; requestId: number; phrase?: string};
type CapturePreviewMessage = {type: 'capture-preview'; sessionId: number; requestId: number; forPause?: boolean};
type IncomingMessage = InitMessage | ResetMessage | FrameMessage | CaptureStartMessage | CaptureStopMessage
  | CaptureCancelMessage | WakeInitMessage | WakeModeMessage | WakeConfigMessage | WakeEnrollExtractMessage
  | WakeClearMessage | WakeCheckMessage | CapturePreviewMessage;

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
let owwMel: ort.InferenceSession | null = null;
let owwEmb: ort.InferenceSession | null = null;
let owwHeyDezk: ort.InferenceSession | null = null;
let owwMode: WakeEngineMode = 'hey_dezk';
let owwCustomBank: Float32Array[] = [];
let owwOverlap = new Float32Array(OWW_OVERLAP_SAMPLES);
let owwPcmBuf = new Float32Array(OWW_STEP_SAMPLES * 4);
let owwPcmLen = 0;
let owwMelBuf: Float32Array[] = [];
let owwEmbBuf: Float32Array[] = [];
let owwConsecHits = 0;
let owwCooldownFrames = 0;
let wakeStandby = false;
let wakeFrames: StoredFrame[] = [];
let lastWakeSnapshot: StoredFrame[] = [];
let wakeCheckInFlight = false;
let wakeHandoffTimer: ReturnType<typeof setTimeout> | null = null;
let wakeSpeechActive = false;
let wakeLastSpeechIdx = 0;

function resetOwwState() {
  owwOverlap = new Float32Array(OWW_OVERLAP_SAMPLES);
  owwPcmLen = 0;
  owwMelBuf = [];
  owwEmbBuf = [];
  owwConsecHits = 0;
  owwCooldownFrames = 0;
}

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
  resetOwwState();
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

try {
  self.caches?.delete('dezk-vad-models-v1').catch(() => {});
} catch { /* ignore restricted storage contexts */ }

function assetVersionQuery(): string {
  const href = typeof self !== 'undefined' && self.location ? self.location.href : '';
  const match = /\/worker-([A-Za-z0-9_-]+)\.js(?:[?#]|$)/.exec(href);
  return match ? `?v=${match[1]}` : '';
}

async function initWakeModels(
  baseUrl: string,
  activate = false,
  optsIn: {needOww?: boolean; needHeyDezk?: boolean; needAsr?: boolean} = {},
) {
  const wantOww = optsIn.needOww !== false;
  const wantHeyDezk = wantOww && optsIn.needHeyDezk !== false;
  const wantAsr = optsIn.needAsr !== false;
  const hasAsr = Boolean(wakeEncoder && wakeDecoder && wakeVocab);
  const hasOww = Boolean(owwMel && owwEmb);
  const hasHeyDezk = Boolean(hasOww && owwHeyDezk);
  if ((!wantOww || hasOww) && (!wantHeyDezk || hasHeyDezk) && (!wantAsr || hasAsr)) {
    if (activate) wakeStandby = true;
    self.postMessage({type: 'wake-ready', ok: true, owwReady: hasOww, heyDezkReady: hasHeyDezk, asrReady: hasAsr});
    return;
  }
  const controller = new AbortController();
  const fetchTimeout = setTimeout(() => controller.abort(), 30000);
  try {
    const prefix = baseUrl.endsWith('/') ? baseUrl : baseUrl + '/';
    const ver = assetVersionQuery();
    ort.env.wasm.numThreads = 1;
    ort.env.wasm.proxy = false;
    ort.env.wasm.wasmPaths = {
      mjs: prefix + 'ort-wasm-simd-threaded.mjs' + ver,
      wasm: prefix + 'ort-wasm-simd-threaded.wasm' + ver,
    };
    const opts: ort.InferenceSession.SessionOptions = {
      executionProviders: ['wasm'],
      graphOptimizationLevel: 'basic',
    };
    const releaseSession = async (s: ort.InferenceSession | null) => {
      if (!s) return;
      try { await s.release(); } catch { /* ignore */ }
    };
    const loadOww = async (loadHeyDezk: boolean) => {
      if (!owwMel || !owwEmb) {
        let nextMel: ort.InferenceSession | null = null;
        let nextEmb: ort.InferenceSession | null = null;
        try {
          const [melRes, embRes] = await Promise.all([
            fetch(prefix + 'melspectrogram.onnx' + ver, {credentials: 'same-origin', signal: controller.signal}),
            fetch(prefix + 'embedding_model.onnx' + ver, {credentials: 'same-origin', signal: controller.signal}),
          ]);
          if (melRes.ok && embRes.ok) {
            const [melBytes, embBytes] = await Promise.all([melRes.arrayBuffer(), embRes.arrayBuffer()]);
            nextMel = await ort.InferenceSession.create(new Uint8Array(melBytes), opts);
            nextEmb = await ort.InferenceSession.create(new Uint8Array(embBytes), opts);
            await releaseSession(owwMel);
            await releaseSession(owwEmb);
            owwMel = nextMel;
            owwEmb = nextEmb;
          }
        } catch {
          await releaseSession(nextMel);
          await releaseSession(nextEmb);
        }
      }
      if (loadHeyDezk && owwMel && owwEmb && !owwHeyDezk) {
        let nextClf: ort.InferenceSession | null = null;
        try {
          const clfRes = await fetch(prefix + 'hey_dezk.onnx' + ver, {credentials: 'same-origin', signal: controller.signal});
          if (clfRes.ok) {
            const clfBytes = await clfRes.arrayBuffer();
            nextClf = await ort.InferenceSession.create(new Uint8Array(clfBytes), opts);
            await releaseSession(owwHeyDezk);
            owwHeyDezk = nextClf;
          }
        } catch {
          await releaseSession(nextClf);
        }
      }
    };
    const loadAsr = async () => {
      if (wakeEncoder && wakeDecoder && wakeVocab) return;
      let nextEnc: ort.InferenceSession | null = null;
      let nextDec: ort.InferenceSession | null = null;
      try {
        const [encRes, decRes, vocRes] = await Promise.all([
          fetch(prefix + 'moonshine-tiny-encoder-int8.onnx' + ver, {credentials: 'same-origin', signal: controller.signal}),
          fetch(prefix + 'moonshine-tiny-decoder-int8.onnx' + ver, {credentials: 'same-origin', signal: controller.signal}),
          fetch(prefix + 'moonshine-vocab.json' + ver, {credentials: 'same-origin', signal: controller.signal}),
        ]);
        if (!encRes.ok || !decRes.ok || !vocRes.ok) return;
        const [encBytes, decBytes, vocabJson] = await Promise.all([
          encRes.arrayBuffer(),
          decRes.arrayBuffer(),
          vocRes.json(),
        ]);
        if (!Array.isArray(vocabJson) || vocabJson.length < 1000) return;
        nextEnc = await ort.InferenceSession.create(new Uint8Array(encBytes), opts);
        nextDec = await ort.InferenceSession.create(new Uint8Array(decBytes), opts);
        await releaseSession(wakeEncoder);
        await releaseSession(wakeDecoder);
        wakeEncoder = nextEnc;
        wakeDecoder = nextDec;
        wakeVocab = vocabJson as string[];
      } catch {
        await releaseSession(nextEnc);
        await releaseSession(nextDec);
      }
    };
    if (wantOww) await loadOww(wantHeyDezk);
    if (wantAsr) await loadAsr();
    const owwReady = Boolean(owwMel && owwEmb);
    const heyDezkReady = Boolean(owwReady && owwHeyDezk);
    const asrReady = Boolean(wakeEncoder && wakeDecoder && wakeVocab);
    const ok = (wantOww && owwReady) || (wantAsr && asrReady);
    if (ok && activate) wakeStandby = true;
    self.postMessage({type: 'wake-ready', ok, owwReady, heyDezkReady, asrReady});
  } catch {
    self.postMessage({type: 'wake-ready', ok: false, owwReady: false, heyDezkReady: false, asrReady: false});
  } finally {
    clearTimeout(fetchTimeout);
  }
}

async function runOwwMelChunk(samples1760: Float32Array): Promise<Float32Array[]> {
  if (!owwMel) return [];
  const scaled = new Float32Array(samples1760.length);
  for (let i = 0; i < samples1760.length; i++) {
    scaled[i] = Math.max(-32768, Math.min(32767, samples1760[i] * 32767));
  }
  const input = new ort.Tensor('float32', scaled, [1, scaled.length]);
  let out: ort.InferenceSession.OnnxValueMapType | null = null;
  try {
    out = await owwMel.run({input});
    const tensor = out.output || Object.values(out)[0];
    const data = tensor.data as Float32Array;
    const nFrames = Math.floor(data.length / OWW_MEL_BINS);
    const frames: Float32Array[] = [];
    for (let t = 0; t < nFrames; t++) {
      const f = new Float32Array(OWW_MEL_BINS);
      const base = t * OWW_MEL_BINS;
      for (let b = 0; b < OWW_MEL_BINS; b++) f[b] = data[base + b] / 10.0 + 2.0;
      frames.push(f);
    }
    return frames;
  } finally {
    input.dispose();
    if (out) for (const t of Object.values(out)) { try { t.dispose(); } catch { /* ignore */ } }
  }
}

async function runOwwEmbedding(melFrames76: Float32Array[]): Promise<Float32Array | null> {
  if (!owwEmb || melFrames76.length !== OWW_MEL_WINDOW) return null;
  const packed = new Float32Array(OWW_MEL_WINDOW * OWW_MEL_BINS);
  for (let t = 0; t < OWW_MEL_WINDOW; t++) packed.set(melFrames76[t], t * OWW_MEL_BINS);
  const input = new ort.Tensor('float32', packed, [1, OWW_MEL_WINDOW, OWW_MEL_BINS, 1]);
  let out: ort.InferenceSession.OnnxValueMapType | null = null;
  try {
    out = await owwEmb.run({input_1: input});
    const tensor = out.conv2d_19 || Object.values(out)[0];
    const data = tensor.data as Float32Array;
    if (data.length < EMBEDDING_DIM) return null;
    return new Float32Array(data.subarray(0, EMBEDDING_DIM));
  } finally {
    input.dispose();
    if (out) for (const t of Object.values(out)) { try { t.dispose(); } catch { /* ignore */ } }
  }
}

async function runOwwStep(samples: Float32Array, frameSeq: number): Promise<void> {
  if (!owwMel || !owwEmb || owwMode === 'asr' || wakeCheckInFlight) return;
  if (owwMode === 'hey_dezk' && !owwHeyDezk) return;
  if (owwMode === 'custom' && !owwCustomBank.length) return;
  if (owwPcmLen + samples.length > owwPcmBuf.length) {
    const grown = new Float32Array((owwPcmLen + samples.length) * 2);
    grown.set(owwPcmBuf.subarray(0, owwPcmLen), 0);
    owwPcmBuf = grown;
  }
  owwPcmBuf.set(samples, owwPcmLen);
  owwPcmLen += samples.length;
  while (owwPcmLen >= OWW_STEP_SAMPLES) {
    const chunk = owwPcmBuf.subarray(0, OWW_STEP_SAMPLES);
    const melIn = new Float32Array(OWW_OVERLAP_SAMPLES + OWW_STEP_SAMPLES);
    melIn.set(owwOverlap, 0);
    melIn.set(chunk, OWW_OVERLAP_SAMPLES);
    owwOverlap.set(chunk.subarray(OWW_STEP_SAMPLES - OWW_OVERLAP_SAMPLES));
    const remaining = owwPcmLen - OWW_STEP_SAMPLES;
    if (remaining > 0) owwPcmBuf.copyWithin(0, OWW_STEP_SAMPLES, owwPcmLen);
    owwPcmLen = remaining;
    try {
      const mels = await runOwwMelChunk(melIn);
      for (const m of mels) owwMelBuf.push(m);
      if (owwMelBuf.length > OWW_MEL_WINDOW) owwMelBuf.splice(0, owwMelBuf.length - OWW_MEL_WINDOW);
      if (owwMelBuf.length < OWW_MEL_WINDOW) continue;
      const emb = await runOwwEmbedding(owwMelBuf);
      if (!emb) continue;
      owwEmbBuf.push(emb);
      if (owwEmbBuf.length > OWW_EMB_WINDOW) owwEmbBuf.splice(0, owwEmbBuf.length - OWW_EMB_WINDOW);
      if (owwEmbBuf.length < OWW_EMB_WINDOW) continue;
      if (owwCooldownFrames > 0) {
        owwCooldownFrames--;
        owwConsecHits = 0;
        continue;
      }
      let score = 0;
      let threshold = OWW_HEY_DEZK_THRESHOLD;
      if (owwMode === 'hey_dezk' && owwHeyDezk) {
        const packed = new Float32Array(OWW_EMB_WINDOW * EMBEDDING_DIM);
        for (let t = 0; t < OWW_EMB_WINDOW; t++) packed.set(owwEmbBuf[t], t * EMBEDDING_DIM);
        const clfIn = new ort.Tensor('float32', packed, [1, OWW_EMB_WINDOW, EMBEDDING_DIM]);
        let clfOut: ort.InferenceSession.OnnxValueMapType | null = null;
        try {
          clfOut = await owwHeyDezk.run({input: clfIn});
          const outTensor = clfOut.output || Object.values(clfOut)[0];
          score = Number((outTensor.data as Float32Array)[0] ?? 0);
        } finally {
          clfIn.dispose();
          if (clfOut) for (const t of Object.values(clfOut)) { try { t.dispose(); } catch { /* ignore */ } }
        }
      } else if (owwMode === 'custom' && owwCustomBank.length) {
        threshold = CUSTOM_WAKE_THRESHOLD;
        score = scoreEmbeddingWindow(owwEmbBuf, owwCustomBank);
      }
      if (score >= threshold) owwConsecHits++;
      else owwConsecHits = 0;
      if (owwConsecHits >= OWW_DEBOUNCE_FRAMES) {
        owwConsecHits = 0;
        owwCooldownFrames = OWW_COOLDOWN_FRAMES;
        wakeCheckInFlight = true;
        if (wakeHandoffTimer !== null) clearTimeout(wakeHandoffTimer);
        wakeHandoffTimer = setTimeout(() => { clearWakeHandoff(true); }, WAKE_HANDOFF_TIMEOUT_MS);
        self.postMessage({type: 'wake-spot', sessionId, seq: frameSeq, score, source: owwMode});
        break;
      }
    } catch {
      /* keep audio loop alive if a single inference step throws */
    }
  }
}

async function runEnrollExtract(reqSessionId: number, requestId: number, reqEpoch: number) {
  await drainPendingFrames(reqEpoch, MAX_PENDING_FRAMES);
  if (reqEpoch !== captureEpoch || reqSessionId !== sessionId || capturing) {
    self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: false, reason: 'cancelled'});
    return;
  }
  if (!owwMel || !owwEmb) {
    self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: false, reason: 'Speech embedding model is not loaded.'});
    return;
  }
  const endIdx = wakeLastSpeechIdx > 0 ? Math.min(wakeFrames.length, wakeLastSpeechIdx + WAKE_POSTROLL_FRAMES) : wakeFrames.length;
  const slice = wakeFrames.slice(0, endIdx);
  const speechFrameCount = slice.reduce((acc, f) => acc + (f.isSpeech ? 1 : 0), 0);
  const clipFrames = slice.map(f => f.samples);
  wakeFrames = [];
  wakeSpeechActive = false;
  wakeLastSpeechIdx = 0;
  let speechSamples = 0;
  for (const f of clipFrames) speechSamples += f.length;
  if (speechFrameCount < 6 || speechSamples < 4000) {
    self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: false, reason: 'Sample was too short. Speak your wake phrase clearly.'});
    return;
  }
  // Prepend 1.2 s leading silence so the utterance produces >= 16 embeddings aligned at the right end,
  // matching the exact streaming context during live wake standby.
  const leadPad = 19200;
  const combined = new Float32Array(leadPad + speechSamples);
  let pos = leadPad;
  for (const f of clipFrames) {
    combined.set(f, pos);
    pos += f.length;
  }
  try {
    const melFrames: Float32Array[] = [];
    const overlap = new Float32Array(OWW_OVERLAP_SAMPLES);
    for (let offset = 0; offset + OWW_STEP_SAMPLES <= combined.length; offset += OWW_STEP_SAMPLES) {
      const chunk = combined.subarray(offset, offset + OWW_STEP_SAMPLES);
      const melIn = new Float32Array(OWW_OVERLAP_SAMPLES + OWW_STEP_SAMPLES);
      melIn.set(overlap, 0);
      melIn.set(chunk, OWW_OVERLAP_SAMPLES);
      overlap.set(chunk.subarray(OWW_STEP_SAMPLES - OWW_OVERLAP_SAMPLES));
      const mels = await runOwwMelChunk(melIn);
      for (const m of mels) melFrames.push(m);
    }
    // Align 76-frame windows to the end of melFrames (multiples of 8) so saved templates have
    // the exact same phase alignment as live runOwwStep windows.
    const embs: Float32Array[] = [];
    for (let end = melFrames.length; end >= OWW_MEL_WINDOW; end -= 8) {
      const emb = await runOwwEmbedding(melFrames.slice(end - OWW_MEL_WINDOW, end));
      if (emb) embs.push(emb);
    }
    embs.reverse();
    const tmpl = normalizeWakeTemplate(embs);
    if (!tmpl) {
      self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: false, reason: 'Could not extract speech features. Try speaking slightly louder.'});
      return;
    }
    self.postMessage({type: 'wake-enroll-result', sessionId: reqSessionId, requestId, ok: true, template: Array.from(tmpl)});
  } catch (err) {
    self.postMessage({
      type: 'wake-enroll-result',
      sessionId: reqSessionId,
      requestId,
      ok: false,
      reason: err instanceof Error ? err.message : 'Enrollment failed.',
    });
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
    const ver = assetVersionQuery();
    ort.env.wasm.numThreads = 1;
    ort.env.wasm.proxy = false;
    ort.env.wasm.wasmPaths = {
      mjs: prefix + 'ort-wasm-simd-threaded.mjs' + ver,
      wasm: prefix + 'ort-wasm-simd-threaded.wasm' + ver,
    };
    const response = await fetch(prefix + 'silero_vad_v5.onnx' + ver, {credentials: 'same-origin', signal: controller.signal});
    if (!response.ok) throw new Error(`Model HTTP ${response.status}`);
    const modelBytes = new Uint8Array(await response.arrayBuffer());
    session = await ort.InferenceSession.create(modelBytes, {
      executionProviders: ['wasm'],
      graphOptimizationLevel: 'basic',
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
    self.postMessage({type: 'prob', p, rms, neural: usedNeural, sessionId, ...(typeof emittedSeq === 'number' ? {seq: emittedSeq} : {})});
    if (wakeStandby && owwMode !== 'asr') await runOwwStep(samples, frameSeq);
    return usedNeural ? p >= CAPTURE_SPEECH_PROB : rms >= CAPTURE_FALLBACK_RMS;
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
      resetOwwState();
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
      resetOwwState();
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
      resetOwwState();
      wakeSpeechActive = false;
      wakeLastSpeechIdx = 0;
    });
    return;
  }
  if (message.type === 'wake-init') {
    const activate = message.activate === true;
    const initOpts = {
      needOww: message.needOww,
      needHeyDezk: message.needHeyDezk,
      needAsr: message.needAsr,
    };
    queue = queue.then(() => initWakeModels(message.baseUrl, activate, initOpts));
    return;
  }
  if (message.type === 'wake-mode') {
    queue = queue.then(() => {
      wakeStandby = message.active;
      if (!wakeStandby) {
        wakeFrames = [];
        clearWakeHandoff();
        resetOwwState();
        wakeSpeechActive = false;
        wakeLastSpeechIdx = 0;
      }
    });
    return;
  }
  if (message.type === 'wake-config') {
    queue = queue.then(() => {
      owwMode = message.mode;
      owwCustomBank = message.mode === 'custom' && Array.isArray(message.templates)
        ? buildTemplateBank(message.templates)
        : [];
      resetOwwState();
    });
    return;
  }
  if (message.type === 'wake-enroll-extract') {
    const enrollEpoch = captureEpoch;
    queue = queue.then(() => runEnrollExtract(message.sessionId, message.requestId, enrollEpoch));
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
