/* Lazy-loaded single-threaded TinyASR English v11 WebAssembly engine (ADR 0305 amendment).
 * Reuses the existing same-origin silero_vad_v5.onnx and needs no COOP/COEP headers. */
import {supportsRelaxedSimd} from '../wasm-simd';
import {type AssetLoader, fetchBytesWithStallTimeout} from './asset-loader';
import {assetUrl} from './types';

type TinyAsrExports = {
  memory: WebAssembly.Memory;
  tinyasr_alloc: (len: number) => number;
  tinyasr_dealloc: (ptr: number, len: number) => void;
  tinyasr_load: (
    modelPtr: number,
    modelLen: number,
    vadPtr: number,
    vadLen: number,
    errPtr: number,
    errCap: number,
  ) => number;
  tinyasr_file_new: (modelPtr: number, langPtr: number, beam: number, errPtr: number, errCap: number) => number;
  tinyasr_file_push: (filePtr: number, pcmPtr: number, sampleCount: number) => void;
  tinyasr_file_finish: (filePtr: number) => void;
  tinyasr_file_next: (filePtr: number) => number;
  tinyasr_file_free: (filePtr: number) => void;
};

export interface TinyAsrState {
  exports: TinyAsrExports | null;
  modelPtr: number;
  initPromise: Promise<void> | null;
}

const utf8Decoder = new TextDecoder('utf-8');
const utf8Encoder = new TextEncoder();
const PUSH_CHUNK_SAMPLES = 80000;
const ASYNC_CHUNK_SAMPLES = 16000;

export {supportsRelaxedSimd};

/** Return the TinyASR WASM filename matching this runtime's relaxed-SIMD support. */
export function preferredTinyAsrWasm(): 'tinyasr-relaxed.wasm' | 'tinyasr.wasm' {
  return supportsRelaxedSimd() ? 'tinyasr-relaxed.wasm' : 'tinyasr.wasm';
}

function yieldToTaskQueue(): Promise<void> {
  return new Promise(resolve => { setTimeout(resolve, 0); });
}

/** Create initial uninitialized TinyASR engine state. */
export function createTinyAsrState(): TinyAsrState {
  return {exports: null, modelPtr: 0, initPromise: null};
}

/** Return whether TinyASR WASM and its English model pack are loaded in memory. */
export function isTinyAsrReady(state: TinyAsrState): boolean {
  return Boolean(state.exports && state.modelPtr);
}

function readCString(mem: Uint8Array, ptr: number): string {
  if (!ptr) return '';
  let end = ptr;
  while (end < mem.length && mem[end] !== 0) end++;
  return utf8Decoder.decode(mem.slice(ptr, end));
}

function allocBytes(ex: TinyAsrExports, bytes: Uint8Array): [number, number] {
  const ptr = ex.tinyasr_alloc(bytes.length);
  new Uint8Array(ex.memory.buffer).set(bytes, ptr);
  return [ptr, bytes.length];
}

function freeBytes(ex: TinyAsrExports, pair: [number, number]): void {
  ex.tinyasr_dealloc(pair[0], pair[1]);
}

async function maybeGunzip(bytes: Uint8Array): Promise<Uint8Array> {
  if (bytes.byteLength < 2 || bytes[0] !== 0x1f || bytes[1] !== 0x8b) return bytes;
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('This browser cannot unpack compressed local speech models.');
  }
  const stream = new Blob([bytes as BlobPart]).stream().pipeThrough(new DecompressionStream('gzip'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

/** Lazy-load TinyASR WASM (relaxed-SIMD when valid, standard SIMD fallback), silero_vad_v5.onnx, and en.tzf. */
export async function initTinyAsr(
  state: TinyAsrState,
  baseUrl: string,
  fileHashes: Record<string, string> | undefined,
  loader: AssetLoader,
  signal?: AbortSignal,
  resetProgress = true,
): Promise<void> {
  if (isTinyAsrReady(state)) return;
  if (state.initPromise) return state.initPromise;
  const run = (async () => {
    const prefix = baseUrl.endsWith('/') ? baseUrl : baseUrl + '/';
    const url = (name: string) => assetUrl(prefix, name, fileHashes);
    const takeBytes = (name: string) => (loader
      ? loader.take(url, name, signal)
      : fetchBytesWithStallTimeout(url(name), 0, undefined, signal));
    const wasmPromise = (async () => {
      if (preferredTinyAsrWasm() === 'tinyasr-relaxed.wasm') {
        try {
          const relaxed = await takeBytes('tinyasr-relaxed.wasm');
          if (WebAssembly.validate(relaxed as BufferSource)) return relaxed;
        } catch {
          /* fall back to standard SIMD build */
        }
      }
      return await takeBytes('tinyasr.wasm');
    })();
    const [wasmBytes, vadBytes, modelGzBytes] = await Promise.all([
      wasmPromise,
      takeBytes('silero_vad_v5.onnx'),
      takeBytes('tinyasr-en.tzf.gz'),
    ]);
    const modelBytes = await maybeGunzip(modelGzBytes);
    const wasmCopy = new ArrayBuffer(wasmBytes.byteLength);
    new Uint8Array(wasmCopy).set(wasmBytes);
    const instance = new WebAssembly.Instance(new WebAssembly.Module(wasmCopy), {
      env: {now: () => performance.now() / 1000},
    });
    const ex = instance.exports as unknown as TinyAsrExports;
    const modelAlloc = allocBytes(ex, modelBytes);
    const vadAlloc = allocBytes(ex, vadBytes);
    const errPtr = ex.tinyasr_alloc(256);
    new Uint8Array(ex.memory.buffer)[errPtr] = 0;
    const modelPtr = ex.tinyasr_load(modelAlloc[0], modelAlloc[1], vadAlloc[0], vadAlloc[1], errPtr, 256);
    freeBytes(ex, modelAlloc);
    freeBytes(ex, vadAlloc);
    const errText = readCString(new Uint8Array(ex.memory.buffer), errPtr);
    ex.tinyasr_dealloc(errPtr, 256);
    if (!modelPtr) throw new Error(errText || 'Could not load the local speech model.');
    state.exports = ex;
    state.modelPtr = modelPtr;
  })();
  state.initPromise = run;
  try {
    await run;
  } finally {
    if (!isTinyAsrReady(state)) state.initPromise = null;
    if (resetProgress) loader.resetProgress();
  }
}

/** Merge queued 16 kHz mono PCM frame chunks into one contiguous buffer. */
export function concatFrames(frames: Float32Array[]): Float32Array {
  let total = 0;
  for (const frame of frames) total += frame.length;
  const out = new Float32Array(total);
  let offset = 0;
  for (const frame of frames) {
    out.set(frame, offset);
    offset += frame.length;
  }
  return out;
}

type TinyAsrWord = {text?: string; join?: boolean};

function joinWords(words: TinyAsrWord[]): string {
  let out = '';
  for (const word of words) {
    if (!word || typeof word.text !== 'string') continue;
    if (word.text === '\n' || word.text === '\n\n') {
      out += word.text;
      continue;
    }
    if (out && !out.endsWith('\n') && !word.join) out += ' ';
    out += word.text;
  }
  return out.trim();
}

/** Transcribe 16 kHz mono Float32 PCM using the loaded TinyASR English model. */
export function transcribePcmWithTinyAsr(state: TinyAsrState, pcm: Float32Array, lang = 'en-US'): string {
  const ex = state.exports;
  if (!ex || !state.modelPtr) throw new Error('Local speech model is not loaded.');
  const langAlloc = allocBytes(ex, utf8Encoder.encode(`${lang}\0`));
  const errPtr = ex.tinyasr_alloc(512);
  new Uint8Array(ex.memory.buffer)[errPtr] = 0;
  const filePtr = ex.tinyasr_file_new(state.modelPtr, langAlloc[0], 0, errPtr, 512);
  const errText = readCString(new Uint8Array(ex.memory.buffer), errPtr);
  freeBytes(ex, langAlloc);
  ex.tinyasr_dealloc(errPtr, 512);
  if (!filePtr) throw new Error(errText || 'Could not start local transcription.');
  const words: TinyAsrWord[] = [];
  const drain = () => {
    for (let resPtr; (resPtr = ex.tinyasr_file_next(filePtr));) {
      const parsed = JSON.parse(readCString(new Uint8Array(ex.memory.buffer), resPtr)) as unknown;
      if (Array.isArray(parsed)) words.push(...(parsed as TinyAsrWord[]));
    }
  };
  try {
    for (let off = 0; off < pcm.length; off += PUSH_CHUNK_SAMPLES) {
      const chunk = pcm.subarray(off, Math.min(off + PUSH_CHUNK_SAMPLES, pcm.length));
      const pcmPtr = ex.tinyasr_alloc(chunk.length * 4);
      new Float32Array(ex.memory.buffer, pcmPtr, chunk.length).set(chunk);
      try {
        ex.tinyasr_file_push(filePtr, pcmPtr, chunk.length);
      } finally {
        ex.tinyasr_dealloc(pcmPtr, chunk.length * 4);
      }
      drain();
    }
    ex.tinyasr_file_finish(filePtr);
    drain();
  } finally {
    ex.tinyasr_file_free(filePtr);
  }
  return joinWords(words);
}

export type AsyncTinyAsrOptions = {
  chunkSamples?: number;
  shouldAbort?: () => boolean;
  onYield?: () => Promise<void> | void;
};

/** Transcribe 16 kHz mono Float32 PCM incrementally, yielding to the worker task queue between chunks
 * and after finish so incoming audio frames and cancel messages can run before a result is accepted. */
export async function transcribePcmWithTinyAsrAsync(
  state: TinyAsrState,
  pcm: Float32Array,
  lang = 'en-US',
  opts: AsyncTinyAsrOptions = {},
): Promise<string> {
  const ex = state.exports;
  if (!ex || !state.modelPtr) throw new Error('Local speech model is not loaded.');
  const chunkSamples = Math.max(1600, opts.chunkSamples ?? ASYNC_CHUNK_SAMPLES);
  const langAlloc = allocBytes(ex, utf8Encoder.encode(`${lang}\0`));
  const errPtr = ex.tinyasr_alloc(512);
  new Uint8Array(ex.memory.buffer)[errPtr] = 0;
  const filePtr = ex.tinyasr_file_new(state.modelPtr, langAlloc[0], 0, errPtr, 512);
  const errText = readCString(new Uint8Array(ex.memory.buffer), errPtr);
  freeBytes(ex, langAlloc);
  ex.tinyasr_dealloc(errPtr, 512);
  if (!filePtr) throw new Error(errText || 'Could not start local transcription.');
  const words: TinyAsrWord[] = [];
  const drain = () => {
    for (let resPtr; (resPtr = ex.tinyasr_file_next(filePtr));) {
      const parsed = JSON.parse(readCString(new Uint8Array(ex.memory.buffer), resPtr)) as unknown;
      if (Array.isArray(parsed)) words.push(...(parsed as TinyAsrWord[]));
    }
  };
  try {
    for (let off = 0; off < pcm.length; off += chunkSamples) {
      if (opts.shouldAbort?.()) return '';
      const chunk = pcm.subarray(off, Math.min(off + chunkSamples, pcm.length));
      const pcmPtr = ex.tinyasr_alloc(chunk.length * 4);
      new Float32Array(ex.memory.buffer, pcmPtr, chunk.length).set(chunk);
      try {
        ex.tinyasr_file_push(filePtr, pcmPtr, chunk.length);
      } finally {
        ex.tinyasr_dealloc(pcmPtr, chunk.length * 4);
      }
      drain();
      await yieldToTaskQueue();
      await opts.onYield?.();
      if (opts.shouldAbort?.()) return '';
    }
    if (opts.shouldAbort?.()) return '';
    ex.tinyasr_file_finish(filePtr);
    drain();
    await yieldToTaskQueue();
    await opts.onYield?.();
    if (opts.shouldAbort?.()) return '';
  } finally {
    ex.tinyasr_file_free(filePtr);
  }
  return joinWords(words);
}
