import * as ort from 'onnxruntime-web/wasm';
import {type AssetLoader, fetchBytesWithStallTimeout} from './asset-loader';
import {
  CUSTOM_WAKE_THRESHOLD,
  EMBEDDING_DIM,
  buildTemplateBank,
  normalizeWakeTemplate,
  scoreEmbeddingWindow,
} from '../wake-templates';
import {
  ORT_SESSION_OPTIONS,
  OWW_COOLDOWN_FRAMES,
  OWW_DEBOUNCE_FRAMES,
  OWW_EMB_WINDOW,
  OWW_HEY_DEZK_THRESHOLD,
  OWW_MEL_BINS,
  OWW_MEL_WINDOW,
  OWW_OVERLAP_SAMPLES,
  OWW_STEP_SAMPLES,
  type WakeEngineMode,
  releaseOrtSession,
} from './types';

export interface OwwState {
  mel: ort.InferenceSession | null;
  emb: ort.InferenceSession | null;
  heyDezk: ort.InferenceSession | null;
  mode: WakeEngineMode;
  customBank: Float32Array[];
  overlap: Float32Array;
  pcmBuf: Float32Array;
  pcmLen: number;
  melBuf: Float32Array[];
  embBuf: Float32Array[];
  consecHits: number;
  cooldownFrames: number;
}

export type OwwSpotHit = {score: number; source: WakeEngineMode};

export type EnrollExtractResult =
  | {ok: true; template: number[]}
  | {ok: false; reason: string};

/** Create initial openWakeWord streaming state. */
export function createOwwState(): OwwState {
  return {
    mel: null,
    emb: null,
    heyDezk: null,
    mode: 'hey_dezk',
    customBank: [],
    overlap: new Float32Array(OWW_OVERLAP_SAMPLES),
    pcmBuf: new Float32Array(OWW_STEP_SAMPLES * 4),
    pcmLen: 0,
    melBuf: [],
    embBuf: [],
    consecHits: 0,
    cooldownFrames: 0,
  };
}

/** Clear openWakeWord streaming buffers, hit counters, and cooldown state. */
export function resetOwwState(oww: OwwState): void {
  oww.overlap = new Float32Array(OWW_OVERLAP_SAMPLES);
  oww.pcmLen = 0;
  oww.melBuf = [];
  oww.embBuf = [];
  oww.consecHits = 0;
  oww.cooldownFrames = 0;
}

/** Update wake-engine mode and normalized custom template bank, resetting streaming buffers. */
export function configureOww(oww: OwwState, mode: WakeEngineMode, templates?: number[][]): void {
  oww.mode = mode;
  oww.customBank = mode === 'custom' && Array.isArray(templates)
    ? buildTemplateBank(templates)
    : [];
  resetOwwState(oww);
}

/** Load melspectrogram, embedding, and optionally hey_dezk ONNX sessions into OwwState. */
export async function initOwwModels(
  oww: OwwState,
  url: (name: string) => string,
  signal: AbortSignal,
  loadHeyDezk: boolean,
  wasmReady: Promise<void> = Promise.resolve(),
  loader?: AssetLoader,
): Promise<void> {
  const needBackbone = !oww.mel || !oww.emb;
  const needClf = loadHeyDezk && !oww.heyDezk;
  if (!needBackbone && !needClf) return;

  const takeBytes = (name: string) => (loader
    ? loader.take(url, name, signal)
    : fetchBytesWithStallTimeout(url(name), 0, undefined, signal));

  // Fetch all required OWW models in one wave before awaiting WASM/session init.
  const melPromise = needBackbone ? takeBytes('melspectrogram.onnx') : null;
  const embPromise = needBackbone ? takeBytes('embedding_model.onnx') : null;
  const clfPromise = needClf ? takeBytes('hey_dezk.onnx') : null;

  if (melPromise && embPromise) {
    let nextMel: ort.InferenceSession | null = null;
    let nextEmb: ort.InferenceSession | null = null;
    try {
      const [melBytes, embBytes] = await Promise.all([melPromise, embPromise]);
      await wasmReady;
      nextMel = await ort.InferenceSession.create(melBytes, ORT_SESSION_OPTIONS);
      nextEmb = await ort.InferenceSession.create(embBytes, ORT_SESSION_OPTIONS);
      await releaseOrtSession(oww.mel);
      await releaseOrtSession(oww.emb);
      oww.mel = nextMel;
      oww.emb = nextEmb;
    } catch {
      await releaseOrtSession(nextMel);
      await releaseOrtSession(nextEmb);
      void clfPromise?.catch(() => {});
      return;
    }
  }
  if (clfPromise && oww.mel && oww.emb && !oww.heyDezk) {
    let nextClf: ort.InferenceSession | null = null;
    try {
      const clfBytes = await clfPromise;
      await wasmReady;
      nextClf = await ort.InferenceSession.create(clfBytes, ORT_SESSION_OPTIONS);
      await releaseOrtSession(oww.heyDezk);
      oww.heyDezk = nextClf;
    } catch {
      await releaseOrtSession(nextClf);
    }
  } else {
    void clfPromise?.catch(() => {});
  }
}

async function runOwwMelChunk(mel: ort.InferenceSession | null, samples1760: Float32Array): Promise<Float32Array[]> {
  if (!mel) return [];
  const scaled = new Float32Array(samples1760.length);
  for (let i = 0; i < samples1760.length; i++) {
    scaled[i] = Math.max(-32768, Math.min(32767, samples1760[i] * 32767));
  }
  const input = new ort.Tensor('float32', scaled, [1, scaled.length]);
  let out: ort.InferenceSession.OnnxValueMapType | null = null;
  try {
    out = await mel.run({input});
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

async function runOwwEmbedding(
  emb: ort.InferenceSession | null,
  melFrames76: Float32Array[],
): Promise<Float32Array | null> {
  if (!emb || melFrames76.length !== OWW_MEL_WINDOW) return null;
  const packed = new Float32Array(OWW_MEL_WINDOW * OWW_MEL_BINS);
  for (let t = 0; t < OWW_MEL_WINDOW; t++) packed.set(melFrames76[t], t * OWW_MEL_BINS);
  const input = new ort.Tensor('float32', packed, [1, OWW_MEL_WINDOW, OWW_MEL_BINS, 1]);
  let out: ort.InferenceSession.OnnxValueMapType | null = null;
  try {
    out = await emb.run({input_1: input});
    const tensor = out.conv2d_19 || Object.values(out)[0];
    const data = tensor.data as Float32Array;
    if (data.length < EMBEDDING_DIM) return null;
    return new Float32Array(data.subarray(0, EMBEDDING_DIM));
  } finally {
    input.dispose();
    if (out) for (const t of Object.values(out)) { try { t.dispose(); } catch { /* ignore */ } }
  }
}

/** Feed a standby PCM frame through openWakeWord and return a debounced wake spot hit if triggered. */
export async function runOwwStep(
  oww: OwwState,
  samples: Float32Array,
  wakeCheckInFlight: boolean,
): Promise<OwwSpotHit | null> {
  if (!oww.mel || !oww.emb || oww.mode === 'asr' || wakeCheckInFlight) return null;
  if (oww.mode === 'hey_dezk' && !oww.heyDezk) return null;
  if (oww.mode === 'custom' && !oww.customBank.length) return null;
  if (oww.pcmLen + samples.length > oww.pcmBuf.length) {
    const grown = new Float32Array((oww.pcmLen + samples.length) * 2);
    grown.set(oww.pcmBuf.subarray(0, oww.pcmLen), 0);
    oww.pcmBuf = grown;
  }
  oww.pcmBuf.set(samples, oww.pcmLen);
  oww.pcmLen += samples.length;
  while (oww.pcmLen >= OWW_STEP_SAMPLES) {
    const chunk = oww.pcmBuf.subarray(0, OWW_STEP_SAMPLES);
    const melIn = new Float32Array(OWW_OVERLAP_SAMPLES + OWW_STEP_SAMPLES);
    melIn.set(oww.overlap, 0);
    melIn.set(chunk, OWW_OVERLAP_SAMPLES);
    oww.overlap.set(chunk.subarray(OWW_STEP_SAMPLES - OWW_OVERLAP_SAMPLES));
    const remaining = oww.pcmLen - OWW_STEP_SAMPLES;
    if (remaining > 0) oww.pcmBuf.copyWithin(0, OWW_STEP_SAMPLES, oww.pcmLen);
    oww.pcmLen = remaining;
    try {
      const mels = await runOwwMelChunk(oww.mel, melIn);
      for (const m of mels) oww.melBuf.push(m);
      if (oww.melBuf.length > OWW_MEL_WINDOW) oww.melBuf.splice(0, oww.melBuf.length - OWW_MEL_WINDOW);
      if (oww.melBuf.length < OWW_MEL_WINDOW) continue;
      const emb = await runOwwEmbedding(oww.emb, oww.melBuf);
      if (!emb) continue;
      oww.embBuf.push(emb);
      if (oww.embBuf.length > OWW_EMB_WINDOW) oww.embBuf.splice(0, oww.embBuf.length - OWW_EMB_WINDOW);
      if (oww.embBuf.length < OWW_EMB_WINDOW) continue;
      if (oww.cooldownFrames > 0) {
        oww.cooldownFrames--;
        oww.consecHits = 0;
        continue;
      }
      let score = 0;
      let threshold = OWW_HEY_DEZK_THRESHOLD;
      if (oww.mode === 'hey_dezk' && oww.heyDezk) {
        const packed = new Float32Array(OWW_EMB_WINDOW * EMBEDDING_DIM);
        for (let t = 0; t < OWW_EMB_WINDOW; t++) packed.set(oww.embBuf[t], t * EMBEDDING_DIM);
        const clfIn = new ort.Tensor('float32', packed, [1, OWW_EMB_WINDOW, EMBEDDING_DIM]);
        let clfOut: ort.InferenceSession.OnnxValueMapType | null = null;
        try {
          clfOut = await oww.heyDezk.run({input: clfIn});
          const outTensor = clfOut.output || Object.values(clfOut)[0];
          score = Number((outTensor.data as Float32Array)[0] ?? 0);
        } finally {
          clfIn.dispose();
          if (clfOut) for (const t of Object.values(clfOut)) { try { t.dispose(); } catch { /* ignore */ } }
        }
      } else if (oww.mode === 'custom' && oww.customBank.length) {
        threshold = CUSTOM_WAKE_THRESHOLD;
        score = scoreEmbeddingWindow(oww.embBuf, oww.customBank);
      }
      if (score >= threshold) oww.consecHits++;
      else oww.consecHits = 0;
      if (oww.consecHits >= OWW_DEBOUNCE_FRAMES) {
        oww.consecHits = 0;
        oww.cooldownFrames = OWW_COOLDOWN_FRAMES;
        return {score, source: oww.mode};
      }
    } catch {
      /* keep audio loop alive if a single inference step throws */
    }
  }
  return null;
}

/** Extract a normalized custom wake template from recorded enrollment PCM frames. */
export async function runEnrollExtract(
  oww: OwwState,
  clipFrames: Float32Array[],
  speechSamples: number,
): Promise<EnrollExtractResult> {
  if (!oww.mel || !oww.emb) {
    return {ok: false, reason: 'Speech embedding model is not loaded.'};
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
      const mels = await runOwwMelChunk(oww.mel, melIn);
      for (const m of mels) melFrames.push(m);
    }
    // Align 76-frame windows to the end of melFrames (multiples of 8) so saved templates have
    // the exact same phase alignment as live runOwwStep windows.
    const embs: Float32Array[] = [];
    for (let end = melFrames.length; end >= OWW_MEL_WINDOW; end -= 8) {
      const emb = await runOwwEmbedding(oww.emb, melFrames.slice(end - OWW_MEL_WINDOW, end));
      if (emb) embs.push(emb);
    }
    embs.reverse();
    const tmpl = normalizeWakeTemplate(embs);
    if (!tmpl) {
      return {ok: false, reason: 'Could not extract speech features. Try speaking slightly louder.'};
    }
    return {ok: true, template: Array.from(tmpl)};
  } catch (err) {
    return {
      ok: false,
      reason: err instanceof Error ? err.message : 'Enrollment failed.',
    };
  }
}
