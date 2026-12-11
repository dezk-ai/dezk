/* Dedicated Web Worker running local Silero VAD v5 (onnxruntime-web) with a 640 ms PCM
 * pre-roll ring buffer and 16 kHz mono 16-bit WAV encoder (ADR 0305).
 *
 * Single-threaded WASM (numThreads = 1) avoids SharedArrayBuffer / COOP / COEP requirements.
 * Every asset (WASM binary and silero_vad_v5.onnx) loads from the same origin ('self'). */
import * as ort from 'onnxruntime-web/wasm';

const SAMPLE_RATE = 16000;
const CONTEXT_SAMPLES = 64;
const PREROLL_FRAMES = 20; // 20 * 32 ms = 640 ms

type InitMessage = {type: 'init'; baseUrl: string};
type ResetMessage = {type: 'reset'; sessionId: number};
type FrameMessage = {type: 'frame'; samples: Float32Array};
type CaptureStartMessage = {type: 'capture-start'};
type CaptureStopMessage = {type: 'capture-stop'; maxSamples: number};
type CaptureCancelMessage = {type: 'capture-cancel'};
type IncomingMessage = InitMessage | ResetMessage | FrameMessage | CaptureStartMessage | CaptureStopMessage | CaptureCancelMessage;

let session: ort.InferenceSession | null = null;
let state: ort.Tensor | null = null;
let sr: ort.Tensor | null = null;
let context = new Float32Array(CONTEXT_SAMPLES);
let neural = false;
let sessionId = 0;

let preRoll: Float32Array[] = [];
let capturing = false;
let captured: Float32Array[] = [];
let capturedSamples = 0;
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
  capturing = false;
  captured = [];
  capturedSamples = 0;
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

async function processFrame(samples: Float32Array) {
  if (capturing) {
    captured.push(samples);
    capturedSamples += samples.length;
  } else {
    preRoll.push(samples);
    if (preRoll.length > PREROLL_FRAMES) preRoll.shift();
  }
  const rms = computeRms(samples);
  if (!session || !state || !sr) {
    // Graceful non-neural fallback: maps speech-level RMS into [0, 1].
    const p = Math.min(1, Math.max(0, (rms - 0.02) / 0.04));
    self.postMessage({type: 'prob', p, rms, neural: false, sessionId});
    return;
  }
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
    const p = probData && typeof probData[0] === 'number' ? Number(probData[0]) : 0;
    out.output?.dispose();
    self.postMessage({type: 'prob', p, rms, neural: true, sessionId});
  } catch {
    input.dispose();
    const p = Math.min(1, Math.max(0, (rms - 0.02) / 0.04));
    self.postMessage({type: 'prob', p, rms, neural: false, sessionId});
  }
}

self.onmessage = (event: MessageEvent<IncomingMessage>) => {
  const message = event.data;
  if (!message) return;
  if (message.type === 'init') {
    queue = queue.then(() => initSession(message.baseUrl));
    return;
  }
  if (message.type === 'reset') {
    queue = queue.then(() => { resetVad(message.sessionId); });
    return;
  }
  if (message.type === 'frame') {
    queue = queue.then(() => processFrame(message.samples));
    return;
  }
  if (message.type === 'capture-start') {
    queue = queue.then(() => {
      if (capturing) return;
      capturing = true;
      captured = preRoll.slice();
      capturedSamples = captured.reduce((sum, frame) => sum + frame.length, 0);
      preRoll = [];
    });
    return;
  }
  if (message.type === 'capture-stop') {
    queue = queue.then(() => {
      const frames = captured;
      capturing = false;
      captured = [];
      capturedSamples = 0;
      preRoll = [];
      const {buffer, seconds} = encodeWav(frames, message.maxSamples);
      (self as unknown as Worker).postMessage({type: 'wav', buffer, seconds, sessionId}, [buffer]);
    });
    return;
  }
  if (message.type === 'capture-cancel') {
    queue = queue.then(() => {
      capturing = false;
      captured = [];
      capturedSamples = 0;
      preRoll = [];
    });
  }
};
