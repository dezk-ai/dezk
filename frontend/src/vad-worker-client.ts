/* Shared Silero VAD Web Worker lifecycle, asset URL helpers, and AudioContext resume utility (ADR 0305, ADR 0312). */

import {chatAsset} from './markdown-document';
import type {WakePreloadSpec} from './vad-worker/types';

declare const __VAD_WORKER__: string;
declare const __VAD_WORKLET__: string;
declare const __VAD_DIR__: string;
declare const __VAD_FILE_HASHES__: Record<string, string>;

const WORKER_BOOT_TIMEOUT_MS = 15000;
const WORKER_INIT_TIMEOUT_MS = 60000;
const WORKER_STALL_TIMEOUT_MS = 45000;
const WORKER_MAX_INIT_MS = 300000;
const WAKE_MODEL_LOAD_TIMEOUT_MS = 125000;

export type WorkerOut =
  | {type: 'alive'}
  | {type: 'load-progress'; loaded: number; total: number}
  | {type: 'ready'; neural: boolean}
  | {type: 'prob'; p: number; rms: number; neural: boolean; sessionId?: number; seq?: number}
  | {type: 'wav'; buffer: ArrayBuffer; seconds: number; sessionId?: number}
  | {type: 'wake-ready'; sessionId?: number; ok: boolean; owwReady?: boolean; heyDezkReady?: boolean; asrReady?: boolean}
  | {type: 'wake-spot'; sessionId?: number; seq: number; score: number; source: 'hey_dezk' | 'custom'}
  | {type: 'wake-enroll-result'; sessionId?: number; requestId?: number; ok: boolean; template?: number[]; reason?: string}
  | {type: 'wake-result'; sessionId?: number; requestId?: number; text: string; startSeq?: number; checkedEndSeq?: number; aborted?: boolean; error?: string}
  | {type: 'capture-preview-result'; sessionId?: number; requestId?: number; text: string; resumed?: boolean}
  | {type: 'local-stt-ready'; ready: boolean}
  | {type: 'local-stt-result'; requestId: number; text: string; error?: string};

export type WorkerHandle = {
  worker: Worker;
  /** true: neural VAD ready; false: RMS fallback ready; null: the worker failed and cannot be used. */
  ready: Promise<boolean | null>;
  /** true once local wake-word models (openWakeWord and/or TinyASR) have finished loading. */
  wakeReady: boolean;
  /** true once openWakeWord backbone (melspectrogram + embedding_model) is loaded in the worker. */
  owwReady: boolean;
  /** true once built-in hey_dezk.onnx classifier is loaded in the worker. */
  heyDezkReady: boolean;
  /** true once TinyASR is loaded in the worker. */
  asrReady: boolean;
  onMessage: ((msg: WorkerOut) => void) | null;
  onProgress: ((loaded: number, total: number) => void) | null;
  /** Called if the worker fails after it was ready, so a monitor using it can stop and release the microphone. */
  onFatal: (() => void) | null;
  clearTimeout: () => void;
};

let sharedWorker: WorkerHandle | null = null;
let wakeLoadPromise: Promise<boolean> | null = null;
let resolveWakeLoad: ((ok: boolean) => void) | null = null;
let wakeLoadTimer = 0;
let wakeLoadStartedAt = 0;
let wakeLoadDeadline = 0;
let wakeLoadLastLoaded = -1;
let nextSessionId = 0;
let nextLocalSttRequestId = 0;
type PendingLocalStt = {
  resolve: (text: string) => void;
  reject: (err: Error) => void;
  onProgress?: (loaded: number, total: number) => void;
  timer: number;
  startedAt: number;
  deadline: number;
  lastLoaded: number;
};
const pendingLocalStt = new Map<number, PendingLocalStt>();

function rejectAllLocalStt(message: string) {
  for (const [, entry] of pendingLocalStt) {
    if (entry.timer) window.clearTimeout(entry.timer);
    entry.reject(new Error(message));
  }
  pendingLocalStt.clear();
}

function extendLocalSttTimers(loaded: number, total: number) {
  const now = Date.now();
  for (const entry of pendingLocalStt.values()) {
    entry.onProgress?.(loaded, total);
    if (loaded <= entry.lastLoaded) continue;
    entry.lastLoaded = loaded;
    const capped = Math.min(entry.startedAt + WORKER_MAX_INIT_MS, now + WORKER_STALL_TIMEOUT_MS);
    if (capped <= entry.deadline) continue;
    entry.deadline = capped;
    if (entry.timer) window.clearTimeout(entry.timer);
    entry.timer = window.setTimeout(() => {
      pendingLocalStt.forEach((p, id) => {
        if (p === entry) pendingLocalStt.delete(id);
      });
      entry.reject(new Error('Local speech model took too long to load. Try again, or type your message.'));
    }, Math.max(0, entry.deadline - now));
  }
}

function settleWakeLoad(ok: boolean) {
  if (wakeLoadTimer) { window.clearTimeout(wakeLoadTimer); wakeLoadTimer = 0; }
  wakeLoadStartedAt = 0;
  wakeLoadDeadline = 0;
  wakeLoadLastLoaded = -1;
  const resolve = resolveWakeLoad;
  resolveWakeLoad = null;
  if (!ok) wakeLoadPromise = null;
  resolve?.(ok);
}

function extendWakeLoadTimer(loaded: number) {
  if (!resolveWakeLoad || loaded <= wakeLoadLastLoaded) return;
  wakeLoadLastLoaded = loaded;
  const now = Date.now();
  const capped = Math.min(wakeLoadStartedAt + WORKER_MAX_INIT_MS, now + WORKER_STALL_TIMEOUT_MS);
  if (capped <= wakeLoadDeadline) return;
  wakeLoadDeadline = capped;
  if (wakeLoadTimer) window.clearTimeout(wakeLoadTimer);
  wakeLoadTimer = window.setTimeout(() => settleWakeLoad(false), Math.max(0, wakeLoadDeadline - now));
}

export function nextVadSessionId(): number { return ++nextSessionId; }
export function isWakeModelLoaded(): boolean { return sharedWorker?.asrReady === true; }
export function isLocalSttLoaded(): boolean { return sharedWorker?.asrReady === true; }
export function isVadWorkerActive(): boolean { return sharedWorker !== null; }
export function vadWorkletUrl(): string { return chatAsset(__VAD_WORKLET__); }
export function vadDirUrl(): string { return new URL('/static/tenancy/chat-assets/' + __VAD_DIR__, window.location.href).href; }
export function vadFileHashes(): Record<string, string> {
  return typeof __VAD_FILE_HASHES__ === 'object' && __VAD_FILE_HASHES__ ? __VAD_FILE_HASHES__ : {};
}

/* Resume a suspended AudioContext without blocking startup when there is no recent user gesture
 * (such as auto-restoring wake-word standby on page reload or starting barge-in during a reply). */
export function attachAudioResume(audioCtx: AudioContext, onStateChange?: (suspended: boolean) => void): () => void {
  let detached = false;
  let gestureAttached = false;
  let lastSuspended: boolean | null = null;
  const report = () => {
    const suspended = audioCtx.state === 'suspended';
    if (suspended !== lastSuspended) {
      lastSuspended = suspended;
      onStateChange?.(suspended);
    }
  };
  const detachGesture = () => {
    if (!gestureAttached) return;
    gestureAttached = false;
    window.removeEventListener('pointerdown', unlock, true);
    window.removeEventListener('keydown', unlock, true);
  };
  const attachGesture = () => {
    if (detached || gestureAttached || typeof audioCtx.resume !== 'function') return;
    gestureAttached = true;
    window.addEventListener('pointerdown', unlock, true);
    window.addEventListener('keydown', unlock, true);
  };
  const onCtxState = () => {
    if (detached) return;
    report();
    if (audioCtx.state === 'suspended') attachGesture();
    else detachGesture();
  };
  const detach = () => {
    if (detached) return;
    detached = true;
    detachGesture();
    audioCtx.removeEventListener?.('statechange', onCtxState);
  };
  const unlock = () => {
    if (detached || audioCtx.state !== 'suspended') { report(); detachGesture(); return; }
    if (typeof audioCtx.resume !== 'function') return;
    void audioCtx.resume().then(() => {
      report();
      if (audioCtx.state !== 'suspended') detachGesture();
    }, () => { report(); });
  };
  audioCtx.addEventListener?.('statechange', onCtxState);
  report();
  if (audioCtx.state === 'suspended' && typeof audioCtx.resume === 'function') {
    attachGesture();
    unlock();
  }
  return detach;
}

/* Lazy-load local TinyASR inside the shared worker so plain /voice mode gets live preview
 * and semantic endpointing even when always-on wake-word standby was never turned on. */
export function ensureWakeModelLoaded(): Promise<boolean> {
  const handle = ensureVadWorker();
  if (!handle) return Promise.resolve(false);
  if (handle.asrReady) return Promise.resolve(true);
  if (wakeLoadPromise) return wakeLoadPromise;
  let promise: Promise<boolean> | null = null;
  promise = (async () => {
    const ready = await handle.ready;
    if (ready === null || sharedWorker !== handle) {
      if (wakeLoadPromise === promise) wakeLoadPromise = null;
      return false;
    }
    if (handle.asrReady) return true;
    return await new Promise<boolean>(resolve => {
      resolveWakeLoad = resolve;
      wakeLoadStartedAt = Date.now();
      wakeLoadDeadline = wakeLoadStartedAt + WAKE_MODEL_LOAD_TIMEOUT_MS;
      wakeLoadLastLoaded = -1;
      wakeLoadTimer = window.setTimeout(() => settleWakeLoad(false), WAKE_MODEL_LOAD_TIMEOUT_MS);
      handle.worker.postMessage({
        type: 'wake-init',
        sessionId: 0,
        baseUrl: vadDirUrl(),
        fileHashes: vadFileHashes(),
        needOww: false,
        needHeyDezk: false,
        needAsr: true,
      });
    });
  })();
  wakeLoadPromise = promise;
  return promise;
}

export function ensureVadWorker(preload?: WakePreloadSpec): WorkerHandle | null {
  if (sharedWorker) return sharedWorker;
  if (typeof Worker === 'undefined') return null;
  let worker: Worker;
  try {
    worker = new Worker(chatAsset(__VAD_WORKER__), {type: 'module', name: 'voice-vad'});
  } catch {
    return null;
  }
  const handle: WorkerHandle = {
    worker,
    ready: Promise.resolve(false),
    wakeReady: false,
    owwReady: false,
    heyDezkReady: false,
    asrReady: false,
    onMessage: null,
    onProgress: null,
    onFatal: null,
    clearTimeout: () => {},
  };
  handle.ready = new Promise<boolean | null>(resolve => {
    let settled = false;
    let alive = false;
    const initStartedAt = Date.now();
    let initDeadline = initStartedAt + WORKER_BOOT_TIMEOUT_MS;
    let initLastLoaded = -1;
    const done = (ok: boolean | null) => { if (!settled) { settled = true; resolve(ok); } };
    // A worker that hangs during init, fails to load, or crashes is terminated and dropped so
    // the monitor releases the microphone instead of queuing frames behind a stuck init.
    let timeout = 0;
    const clearInitTimeout = () => { if (timeout) { window.clearTimeout(timeout); timeout = 0; } };
    handle.clearTimeout = clearInitTimeout;
    const fail = () => {
      clearInitTimeout();
      if (sharedWorker === handle) {
        sharedWorker = null;
        settleWakeLoad(false);
        rejectAllLocalStt('Local dictation stopped unexpectedly. Try again, or type your message.');
      }
      try { worker.terminate(); } catch { /* ignore */ }
      done(null);
      const fatal = handle.onFatal;
      handle.onMessage = handle.onProgress = handle.onFatal = null;
      fatal?.();
    };
    timeout = window.setTimeout(fail, WORKER_BOOT_TIMEOUT_MS);
    worker.onmessage = (event: MessageEvent<WorkerOut>) => {
      const msg = event.data;
      if (!msg) return;
      if (msg.type === 'alive') {
        if (!settled) {
          alive = true;
          clearInitTimeout();
          initDeadline = Math.max(initDeadline, Date.now() + WORKER_INIT_TIMEOUT_MS);
          timeout = window.setTimeout(fail, Math.max(0, initDeadline - Date.now()));
        }
        return;
      }
      if (msg.type === 'load-progress') {
        if (!settled && alive && msg.loaded > initLastLoaded) {
          initLastLoaded = msg.loaded;
          const now = Date.now();
          const capped = Math.min(initStartedAt + WORKER_MAX_INIT_MS, now + WORKER_STALL_TIMEOUT_MS);
          if (capped > initDeadline) {
            initDeadline = capped;
            clearInitTimeout();
            timeout = window.setTimeout(fail, Math.max(0, initDeadline - now));
          }
        }
        if (sharedWorker === handle) {
          extendWakeLoadTimer(msg.loaded);
          extendLocalSttTimers(msg.loaded, msg.total);
        }
        handle.onProgress?.(msg.loaded, msg.total);
        handle.onMessage?.(msg);
        return;
      }
      if (msg.type === 'ready') {
        clearInitTimeout();
        done(msg.neural);
        return;
      }
      if (msg.type === 'local-stt-ready') {
        handle.asrReady = msg.ready === true;
        handle.onMessage?.(msg);
        return;
      }
      if (msg.type === 'local-stt-result') {
        if (!msg.error) handle.asrReady = true;
        const entry = pendingLocalStt.get(msg.requestId);
        if (entry) {
          pendingLocalStt.delete(msg.requestId);
          if (entry.timer) window.clearTimeout(entry.timer);
          if (msg.error) entry.reject(new Error(msg.error));
          else entry.resolve(msg.text);
        }
        handle.onMessage?.(msg);
        return;
      }
      if (msg.type === 'wake-ready') {
        handle.owwReady = msg.owwReady === true;
        handle.heyDezkReady = msg.heyDezkReady === true;
        handle.asrReady = msg.asrReady ?? msg.ok;
        if (msg.sessionId !== 0) handle.wakeReady = msg.ok;
        else if (msg.ok) handle.wakeReady = true;
        if (sharedWorker === handle && resolveWakeLoad && (handle.asrReady || !msg.ok)) {
          settleWakeLoad(handle.asrReady);
        }
      }
      handle.onMessage?.(msg);
    };
    worker.onerror = fail;
    worker.postMessage({
      type: 'init',
      baseUrl: vadDirUrl(),
      fileHashes: vadFileHashes(),
      ...(preload ? {preload} : {}),
    });
  });
  sharedWorker = handle;
  return handle;
}

/* Warm up TinyASR in the shared worker while the user starts speaking or enters /voice mode. */
export function warmLocalStt(): void {
  const handle = ensureVadWorker();
  if (!handle || handle.asrReady) return;
  void handle.ready.then(ready => {
    if (ready === null || sharedWorker !== handle || handle.asrReady) return;
    try {
      handle.worker.postMessage({
        type: 'local-stt-warmup',
        baseUrl: vadDirUrl(),
        fileHashes: vadFileHashes(),
      });
    } catch { /* ignore */ }
  });
}

/* Transcribe 16 kHz mono Float32 PCM using the lazy TinyASR English WASM engine in the shared worker. */
export async function transcribeWithLocalStt(
  pcm: Float32Array,
  onProgress?: (loaded: number, total: number) => void,
): Promise<string> {
  const handle = ensureVadWorker();
  if (!handle) {
    throw new Error('Local dictation is not supported in this browser. Ask your administrator to configure a speech provider.');
  }
  const ready = await handle.ready;
  if (ready === null || sharedWorker !== handle) {
    throw new Error('Local dictation could not start. Try again, or type your message.');
  }
  const requestId = ++nextLocalSttRequestId;
  const startedAt = Date.now();
  const deadline = startedAt + WAKE_MODEL_LOAD_TIMEOUT_MS;
  return await new Promise<string>((resolve, reject) => {
    const entry: PendingLocalStt = {
      resolve,
      reject,
      onProgress,
      startedAt,
      deadline,
      lastLoaded: -1,
      timer: window.setTimeout(() => {
        pendingLocalStt.delete(requestId);
        reject(new Error('Local dictation timed out. Try again, or type your message.'));
      }, WAKE_MODEL_LOAD_TIMEOUT_MS),
    };
    pendingLocalStt.set(requestId, entry);
    const copy = pcm.slice();
    handle.worker.postMessage({
      type: 'local-stt-transcribe',
      requestId,
      baseUrl: vadDirUrl(),
      fileHashes: vadFileHashes(),
      pcm: copy,
    }, [copy.buffer]);
  });
}

/* Terminate the lazy Silero VAD worker when voice mode turns off or the composer unmounts. */
export function terminateVadWorker() {
  if (!sharedWorker) return;
  const current = sharedWorker;
  sharedWorker = null;
  settleWakeLoad(false);
  rejectAllLocalStt('Local dictation was cancelled.');
  wakeLoadPromise = null;
  current.clearTimeout();
  current.onMessage = current.onProgress = current.onFatal = null;
  try { current.worker.terminate(); } catch { /* ignore */ }
}

export function bargeInSupported(): boolean {
  return typeof window !== 'undefined'
    && typeof window.AudioContext !== 'undefined'
    && 'audioWorklet' in window.AudioContext.prototype
    && typeof window.AudioWorkletNode !== 'undefined'
    && typeof window.Worker !== 'undefined'
    && !!navigator.mediaDevices?.getUserMedia;
}
