import * as ort from 'onnxruntime-web/wasm';
import {CONTEXT_SAMPLES, ORT_SESSION_OPTIONS, SAMPLE_RATE, configureOrtWasm, ensureOrtWasm} from './types';

export interface SileroState {
  session: ort.InferenceSession | null;
  state: ort.Tensor | null;
  sr: ort.Tensor | null;
  context: Float32Array;
  neural: boolean;
  sessionId: number;
}

/** Create initial uninitialized Silero VAD engine state. */
export function createSileroState(): SileroState {
  return {
    session: null,
    state: null,
    sr: null,
    context: new Float32Array(CONTEXT_SAMPLES),
    neural: false,
    sessionId: 0,
  };
}

function newHiddenState(): ort.Tensor {
  return new ort.Tensor('float32', new Float32Array(2 * 128), [2, 1, 128]);
}

function rmsFallbackProb(rms: number): number {
  // Graceful non-neural fallback: maps speech-level RMS into [0, 1].
  return Math.min(1, Math.max(0, (rms - 0.02) / 0.04));
}

/** Load silero_vad_v5.onnx and initialize Silero WASM session state; returns whether neural mode succeeded. */
export async function initSilero(
  silero: SileroState,
  baseUrl: string,
  fileHashes?: Record<string, string>,
): Promise<boolean> {
  const controller = new AbortController();
  const fetchTimeout = setTimeout(() => controller.abort(), 45000);
  try {
    const {url} = configureOrtWasm(baseUrl, fileHashes);
    const [, response] = await Promise.all([
      ensureOrtWasm(url('ort-wasm-simd-threaded.wasm'), controller.signal),
      fetch(url('silero_vad_v5.onnx'), {
        credentials: 'same-origin',
        signal: controller.signal,
      }),
    ]);
    if (!response.ok) throw new Error(`Model HTTP ${response.status}`);
    const modelBytes = new Uint8Array(await response.arrayBuffer());
    silero.session = await ort.InferenceSession.create(modelBytes, ORT_SESSION_OPTIONS);
    silero.sr = new ort.Tensor('int64', BigInt64Array.from([BigInt(SAMPLE_RATE)]), [1]);
    silero.state = newHiddenState();
    silero.context = new Float32Array(CONTEXT_SAMPLES);
    silero.neural = true;
  } catch {
    silero.session = null;
    silero.neural = false;
  } finally {
    clearTimeout(fetchTimeout);
  }
  return silero.neural;
}

/** Reset Silero recurrent state and bind the active session identifier. */
export function resetSilero(silero: SileroState, nextSessionId: number): void {
  silero.sessionId = nextSessionId;
  silero.context = new Float32Array(CONTEXT_SAMPLES);
  if (silero.session) {
    silero.state?.dispose();
    silero.state = newHiddenState();
  }
}

/** Score a 32 ms PCM frame with Silero VAD, falling back to RMS mapping when neural inference is unavailable. */
export async function scoreSileroFrame(
  silero: SileroState,
  samples: Float32Array,
  rms: number,
): Promise<{prob: number; usedNeural: boolean}> {
  if (!silero.session || !silero.state || !silero.sr) {
    return {prob: rmsFallbackProb(rms), usedNeural: false};
  }
  const withContext = new Float32Array(CONTEXT_SAMPLES + samples.length);
  withContext.set(silero.context, 0);
  withContext.set(samples, CONTEXT_SAMPLES);
  silero.context = samples.slice(-CONTEXT_SAMPLES);
  const input = new ort.Tensor('float32', withContext, [1, withContext.length]);
  try {
    const out = await silero.session.run({input, state: silero.state, sr: silero.sr});
    input.dispose();
    const nextState = out.stateN;
    if (nextState) {
      silero.state.dispose();
      silero.state = nextState;
    }
    const probData = out.output?.data;
    const prob = probData && typeof probData[0] === 'number' ? Number(probData[0]) : 0;
    out.output?.dispose();
    return {prob, usedNeural: true};
  } catch {
    input.dispose();
    return {prob: rmsFallbackProb(rms), usedNeural: false};
  }
}
