import * as ort from 'onnxruntime-web/wasm';
import {type AssetLoader, fetchBytesWithStallTimeout} from './asset-loader';
import {
  MOONSHINE_BOS,
  MOONSHINE_EOS,
  MOONSHINE_HEADS,
  MOONSHINE_HEAD_DIM,
  MOONSHINE_LAYERS,
  ORT_SESSION_OPTIONS,
  releaseOrtSession,
} from './types';

export interface MoonshineState {
  encoder: ort.InferenceSession | null;
  decoder: ort.InferenceSession | null;
  vocab: string[] | null;
}

/** Create initial uninitialized Moonshine ASR engine state. */
export function createMoonshineState(): MoonshineState {
  return {
    encoder: null,
    decoder: null,
    vocab: null,
  };
}

/** Return whether Moonshine encoder, decoder, and vocabulary are all loaded. */
export function isMoonshineReady(moonshine: MoonshineState): boolean {
  return Boolean(moonshine.encoder && moonshine.decoder && moonshine.vocab);
}

const utf8Decoder = new TextDecoder('utf-8');
const utf8Encoder = new TextEncoder();

/** Decode Moonshine SentencePiece token IDs into a trimmed UTF-8 string. */
export function decodeMoonshineTokens(ids: number[], vocab: string[]): string {
  const bytes: number[] = [];
  for (const id of ids) {
    const piece = vocab[id] || '';
    if (piece === '<s>' || piece === '</s>' || piece === '<unk>') continue;
    const hex = /^<0x([0-9A-Fa-f]{2})>$/.exec(piece);
    if (hex) {
      bytes.push(parseInt(hex[1], 16));
      continue;
    }
    for (const b of utf8Encoder.encode(piece.replace(/\u2581/g, ' '))) bytes.push(b);
  }
  return utf8Decoder.decode(new Uint8Array(bytes)).trim();
}

/** Load Moonshine Tiny INT8 encoder, decoder, and vocabulary JSON into MoonshineState. */
export async function initMoonshineModels(
  moonshine: MoonshineState,
  url: (name: string) => string,
  signal: AbortSignal,
  wasmReady: Promise<void> = Promise.resolve(),
  loader?: AssetLoader,
): Promise<void> {
  if (isMoonshineReady(moonshine)) return;
  let nextEnc: ort.InferenceSession | null = null;
  let nextDec: ort.InferenceSession | null = null;
  try {
    const takeBytes = (name: string) => (loader
      ? loader.take(url, name, signal)
      : fetchBytesWithStallTimeout(url(name), 0, undefined, signal));
    const takeVocab = loader
      ? loader.takeJson<unknown>(url, 'moonshine-vocab.json', signal)
      : fetchBytesWithStallTimeout(url('moonshine-vocab.json'), 307260, undefined, signal)
          .then(bytes => JSON.parse(utf8Decoder.decode(bytes)) as unknown);
    const [encBytes, decBytes, vocabJson] = await Promise.all([
      takeBytes('moonshine-tiny-encoder-int8.onnx'),
      takeBytes('moonshine-tiny-decoder-int8.onnx'),
      takeVocab,
    ]);
    if (!Array.isArray(vocabJson) || vocabJson.length < 1000) return;
    await wasmReady;
    nextEnc = await ort.InferenceSession.create(encBytes, ORT_SESSION_OPTIONS);
    nextDec = await ort.InferenceSession.create(decBytes, ORT_SESSION_OPTIONS);
    await releaseOrtSession(moonshine.encoder);
    await releaseOrtSession(moonshine.decoder);
    moonshine.encoder = nextEnc;
    moonshine.decoder = nextDec;
    moonshine.vocab = vocabJson as string[];
  } catch {
    await releaseOrtSession(nextEnc);
    await releaseOrtSession(nextDec);
  }
}

/** Run Moonshine Tiny INT8 encoder/decoder greedy search over PCM frames with yield/abort hooks. */
export async function decodeFramesWithMoonshine(
  moonshine: MoonshineState,
  frames: Float32Array[],
  maxTokens: number,
  shouldAbort?: () => boolean,
  onYield?: () => Promise<void>,
  onError?: (reason: string) => void,
  shouldStop?: (partialText: string) => boolean,
): Promise<string> {
  if (!moonshine.encoder || !moonshine.decoder || !moonshine.vocab || !frames.length) return '';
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
    const encOut = await moonshine.encoder.run({input_values: inputTensor});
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
        out = await moonshine.decoder.run({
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
      let best = 0;
      let bestVal = -Infinity;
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
      if (shouldStop && step >= 2 && shouldStop(decodeMoonshineTokens(tokens, moonshine.vocab))) break;
      await onYield?.();
      if (shouldAbort?.()) return '';
    }
    if (shouldAbort?.()) return '';
    return decodeMoonshineTokens(tokens, moonshine.vocab);
  } catch (err) {
    onError?.(err instanceof Error ? err.message : String(err));
    return '';
  } finally {
    inputTensor.dispose();
    if (hidden) { try { hidden.dispose(); } catch { /* ignore */ } }
    disposeMap(past);
  }
}
