import * as ort from 'onnxruntime-web/wasm';

export const SAMPLE_RATE = 16000;
export const CONTEXT_SAMPLES = 64;
export const PREROLL_FRAMES = 20; // 20 * 32 ms = 640 ms
export const WAKE_PREROLL_FRAMES = 16; // 16 * 32 ms = 512 ms pre-roll before VAD speech onset so soft "H" in "Hey" is kept
export const WAKE_POSTROLL_FRAMES = 7; // 7 * 32 ms = 224 ms tail after last speech frame so quiet trailing "sk" is kept
export const WAKE_SILENCE_RESET_FRAMES = 60; // 60 * 32 ms = 1.92 s trailing silence resets onset state after wake-check/handoff
export const WAKE_MAX_FRAMES = 128; // 128 * 32 ms = 4.10 s max speech burst for local wake check
export const WAKE_SPEECH_PROB = 0.35;
export const WAKE_FALLBACK_RMS = 0.025;
export const CAPTURE_SPEECH_PROB = 0.45;
export const CAPTURE_FALLBACK_RMS = 0.03;

export const MOONSHINE_LAYERS = 6;
export const MOONSHINE_HEADS = 8;
export const MOONSHINE_HEAD_DIM = 36;
export const MOONSHINE_BOS = 1;
export const MOONSHINE_EOS = 2;
export const MOONSHINE_MAX_TOKENS = 12;
export const MOONSHINE_PREVIEW_MAX_TOKENS = 32;
export const PREVIEW_MAX_FRAMES = 160; // 160 * 32 ms = 5.12 s trailing capture window for live preview & endpointing

export const MAX_PENDING_FRAMES = 96; // cap queued standby frames (~3 s) so slow model init or busy CPU never builds unbounded lag
export const MAX_CAPTURE_PENDING_FRAMES = 3840; // hard ceiling (~120 s, matching MAX_SECONDS) so stalled capture cannot grow memory unboundedly
export const WAKE_HANDOFF_TIMEOUT_MS = 2000; // max window to hold expanded wakeFrames across postMessage waiting for capture-start
export const FRAME_DRAIN_SLICE = 16; // yield back to control commands on queue every 16 frames (~512 ms) so wake-check never starves

export const OWW_STEP_SAMPLES = 1280; // 80 ms at 16 kHz
export const OWW_OVERLAP_SAMPLES = 480; // 30 ms overlap -> 1760 samples yield 8 exact mel frames per 80 ms step
export const OWW_MEL_BINS = 32;
export const OWW_MEL_WINDOW = 76;
export const OWW_EMB_WINDOW = 16;
export const OWW_HEY_DEZK_THRESHOLD = 0.65;
export const OWW_DEBOUNCE_FRAMES = 2;
export const OWW_COOLDOWN_FRAMES = 25; // 2.0 s cooldown after a neural wake trigger

export type WakeEngineMode = 'hey_dezk' | 'custom' | 'asr';
export type WakePreloadSpec = {needOww?: boolean; needHeyDezk?: boolean; needAsr?: boolean};

export type InitMessage = {type: 'init'; baseUrl: string; fileHashes?: Record<string, string>; preload?: WakePreloadSpec};
export type ResetMessage = {type: 'reset'; sessionId: number};
export type FrameMessage = {type: 'frame'; samples: Float32Array; seq?: number};
export type CaptureStartMessage = {type: 'capture-start'; includePreRoll?: boolean; useWakeFrames?: boolean; afterSeq?: number};
export type CaptureStopMessage = {type: 'capture-stop'; maxSamples: number};
export type CaptureCancelMessage = {type: 'capture-cancel'};
export type WakeInitMessage = {
  type: 'wake-init';
  sessionId?: number;
  baseUrl: string;
  fileHashes?: Record<string, string>;
  activate?: boolean;
  needOww?: boolean;
  needHeyDezk?: boolean;
  needAsr?: boolean;
};
export type WakeModeMessage = {type: 'wake-mode'; active: boolean};
export type WakeConfigMessage = {type: 'wake-config'; mode: WakeEngineMode; templates?: number[][]};
export type WakeEnrollExtractMessage = {type: 'wake-enroll-extract'; sessionId: number; requestId: number};
export type WakeClearMessage = {type: 'wake-clear'; upToSeq?: number};
export type WakeCheckMessage = {type: 'wake-check'; sessionId: number; requestId: number; phrase?: string};
export type CapturePreviewMessage = {type: 'capture-preview'; sessionId: number; requestId: number; forPause?: boolean};
export type LocalSttTranscribeMessage = {
  type: 'local-stt-transcribe';
  requestId: number;
  baseUrl: string;
  fileHashes?: Record<string, string>;
  pcm: Float32Array;
  lang?: string;
};

export type IncomingMessage =
  | InitMessage
  | ResetMessage
  | FrameMessage
  | CaptureStartMessage
  | CaptureStopMessage
  | CaptureCancelMessage
  | WakeInitMessage
  | WakeModeMessage
  | WakeConfigMessage
  | WakeEnrollExtractMessage
  | WakeClearMessage
  | WakeCheckMessage
  | CapturePreviewMessage
  | LocalSttTranscribeMessage;

export type StoredFrame = {samples: Float32Array; seq: number; isSpeech: boolean};

export type PendingFrame = {samples: Float32Array; seq?: number; epoch: number};

export const ORT_SESSION_OPTIONS: ort.InferenceSession.SessionOptions = {
  executionProviders: ['wasm'],
  graphOptimizationLevel: 'basic',
};

const FILE_HASH_RE = /^[0-9a-f]{16}$/;
let cachedWasmBinary: ArrayBuffer | null = null;
let wasmPromise: Promise<ArrayBuffer> | null = null;

/** Extract the content-hash query parameter from the worker script URL so fetched assets share the cache-busting version. */
export function assetVersionQuery(): string {
  const href = typeof self !== 'undefined' && self.location ? self.location.href : '';
  const match = /\/worker-([A-Za-z0-9_-]+)\.js(?:[?#]|$)/.exec(href);
  return match ? `?v=${match[1]}` : '';
}

/** Build the content-addressed URL for a VAD asset using its 16-hex SHA-256 digest when available. */
export function assetUrl(prefix: string, name: string, fileHashes?: Record<string, string>): string {
  const hash = fileHashes?.[name];
  if (typeof hash === 'string' && FILE_HASH_RE.test(hash)) return `${prefix}${name}?m=${hash}`;
  return `${prefix}${name}${assetVersionQuery()}`;
}

/** Configure single-threaded same-origin ORT WASM paths and return an asset URL resolver for the VAD directory. */
export function configureOrtWasm(
  baseUrl: string,
  fileHashes?: Record<string, string>,
): {prefix: string; url: (name: string) => string} {
  const prefix = baseUrl.endsWith('/') ? baseUrl : baseUrl + '/';
  const url = (name: string) => assetUrl(prefix, name, fileHashes);
  ort.env.wasm.numThreads = 1;
  ort.env.wasm.proxy = false;
  ort.env.wasm.initTimeout = 60000;
  ort.env.wasm.wasmPaths = {
    mjs: url('ort-wasm-simd-threaded.mjs'),
    wasm: url('ort-wasm-simd-threaded.wasm'),
  };
  return {prefix, url};
}

/** Return whether ORT WASM binary has already been cached in memory for this worker. */
export function hasCachedOrtWasm(): boolean {
  return cachedWasmBinary !== null;
}

/** Pre-fetch the ORT WASM binary under an explicit AbortSignal so slow downloads are bounded and reused across sessions. */
export async function ensureOrtWasm(
  wasmUrl: string,
  signal: AbortSignal,
  loadBytes?: () => Promise<Uint8Array>,
): Promise<void> {
  if (!cachedWasmBinary) {
    if (!wasmPromise) {
      wasmPromise = (async () => {
        if (loadBytes) {
          const bytes = await loadBytes();
          const copy = new ArrayBuffer(bytes.byteLength);
          new Uint8Array(copy).set(bytes);
          return copy;
        }
        const response = await fetch(wasmUrl, {credentials: 'same-origin', signal});
        if (!response.ok) throw new Error(`WASM HTTP ${response.status}`);
        return await response.arrayBuffer();
      })().catch(err => {
        wasmPromise = null;
        throw err;
      });
    }
    cachedWasmBinary = await wasmPromise;
  }
  ort.env.wasm.wasmBinary = cachedWasmBinary;
}

/** Best-effort release of an ONNX Runtime inference session. */
export async function releaseOrtSession(session: ort.InferenceSession | null): Promise<void> {
  if (!session) return;
  try {
    await session.release();
  } catch {
    /* ignore */
  }
}
