/* Voice barge-in controller (ADR 0305): monitors the microphone during read-aloud with a lazy-loaded
 * local Silero VAD Web Worker + AudioWorklet, ducks playback on candidate speech, confirms after
 * sustained speech (~224 ms), stops read-aloud, and captures a 16 kHz mono WAV clip including a
 * 640 ms pre-roll ring buffer so the first syllable is never clipped. */

import {chatAsset} from './markdown-document';
import {pauseSeconds, readingStartedAt} from './read-aloud';
import {EARLY_PAUSE_MS, PREVIEW_INTERVAL_MS, looksCompleteUtterance} from './speech-endpoint';
import {type SpeechStreamSession, startSpeechStream, streamingDictationEnabled} from './speech-stream';
import {setReadingDucked} from './voice-aec';

declare const __VAD_WORKER__: string;
declare const __VAD_WORKLET__: string;
declare const __VAD_DIR__: string;

const SAMPLE_RATE = 16000;
const GRACE_MS = 350;
const DUCK_PROB = 0.65;
const HOLD_PROB = 0.55;
const DROP_PROB = 0.40;
const CAPTURE_SPEECH_PROB = 0.45;
const NEURAL_CONFIRM_FRAMES = 7; // ~224 ms
const FALLBACK_CONFIRM_FRAMES = 9; // ~288 ms
const FALLBACK_RMS = 0.05;
const FALLBACK_CAPTURE_RMS = 0.03;

export type WorkerOut =
  | {type: 'ready'; neural: boolean}
  | {type: 'prob'; p: number; rms: number; neural: boolean; sessionId?: number; seq?: number}
  | {type: 'wav'; buffer: ArrayBuffer; seconds: number; sessionId?: number}
  | {type: 'wake-ready'; ok: boolean; owwReady?: boolean; heyDezkReady?: boolean; asrReady?: boolean}
  | {type: 'wake-spot'; sessionId?: number; seq: number; score: number; source: 'hey_dezk' | 'custom'}
  | {type: 'wake-enroll-result'; sessionId?: number; requestId?: number; ok: boolean; template?: number[]; reason?: string}
  | {type: 'wake-result'; sessionId?: number; requestId?: number; text: string; startSeq?: number; checkedEndSeq?: number; aborted?: boolean; error?: string}
  | {type: 'capture-preview-result'; sessionId?: number; requestId?: number; text: string; resumed?: boolean};

export type WorkerHandle = {
  worker: Worker;
  /** true: neural VAD ready; false: RMS fallback ready; null: the worker failed and cannot be used. */
  ready: Promise<boolean | null>;
  /** true once local wake-word models (openWakeWord and/or Moonshine Tiny) have finished loading. */
  wakeReady: boolean;
  /** true once openWakeWord backbone (melspectrogram + embedding_model) is loaded in the worker. */
  owwReady: boolean;
  /** true once built-in hey_dezk.onnx classifier is loaded in the worker. */
  heyDezkReady: boolean;
  /** true once Moonshine Tiny ASR is loaded in the worker. */
  asrReady: boolean;
  onMessage: ((msg: WorkerOut) => void) | null;
  /** Called if the worker fails after it was ready, so a monitor using it can stop and release the microphone. */
  onFatal: (() => void) | null;
  clearTimeout: () => void;
};

let sharedWorker: WorkerHandle | null = null;
let wakeLoadPromise: Promise<boolean> | null = null;
let resolveWakeLoad: ((ok: boolean) => void) | null = null;
let wakeLoadTimer = 0;
let nextSessionId = 0;

function settleWakeLoad(ok: boolean) {
  if (wakeLoadTimer) { window.clearTimeout(wakeLoadTimer); wakeLoadTimer = 0; }
  const resolve = resolveWakeLoad;
  resolveWakeLoad = null;
  if (!ok) wakeLoadPromise = null;
  resolve?.(ok);
}

export function nextVadSessionId(): number { return ++nextSessionId; }
export function isWakeModelLoaded(): boolean { return sharedWorker?.asrReady === true; }
export function vadWorkletUrl(): string { return chatAsset(__VAD_WORKLET__); }
export function vadDirUrl(): string { return new URL(chatAsset(__VAD_DIR__), window.location.href).href; }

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

/* Lazy-load local Moonshine Tiny inside the shared worker so plain /voice mode gets live preview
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
      wakeLoadTimer = window.setTimeout(() => settleWakeLoad(false), 30000);
      handle.worker.postMessage({type: 'wake-init', baseUrl: vadDirUrl(), needOww: false, needHeyDezk: false, needAsr: true});
    });
  })();
  wakeLoadPromise = promise;
  return promise;
}

export function ensureVadWorker(): WorkerHandle | null {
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
    onFatal: null,
    clearTimeout: () => {},
  };
  handle.ready = new Promise<boolean | null>(resolve => {
    let settled = false;
    const done = (ok: boolean | null) => { if (!settled) { settled = true; resolve(ok); } };
    // A worker that hangs during init, fails to load, or crashes is terminated and dropped so
    // the monitor releases the microphone instead of queuing frames behind a stuck init.
    let timeout = 0;
    const clearInitTimeout = () => { if (timeout) { window.clearTimeout(timeout); timeout = 0; } };
    handle.clearTimeout = clearInitTimeout;
    const fail = () => {
      clearInitTimeout();
      if (sharedWorker === handle) { sharedWorker = null; settleWakeLoad(false); }
      try { worker.terminate(); } catch { /* ignore */ }
      done(null);
      const fatal = handle.onFatal;
      handle.onMessage = handle.onFatal = null;
      fatal?.();
    };
    timeout = window.setTimeout(fail, 15000);
    worker.onmessage = (event: MessageEvent<WorkerOut>) => {
      const msg = event.data;
      if (!msg) return;
      if (msg.type === 'ready') {
        clearInitTimeout();
        done(msg.neural);
        return;
      }
      if (msg.type === 'wake-ready') {
        handle.wakeReady = msg.ok;
        handle.owwReady = msg.owwReady === true;
        handle.heyDezkReady = msg.heyDezkReady === true;
        handle.asrReady = msg.asrReady ?? msg.ok;
        if (sharedWorker === handle && resolveWakeLoad && (handle.asrReady || !msg.ok)) {
          settleWakeLoad(handle.asrReady);
        }
      }
      handle.onMessage?.(msg);
    };
    worker.onerror = fail;
    const baseUrl = new URL(chatAsset(__VAD_DIR__), window.location.href).href;
    worker.postMessage({type: 'init', baseUrl});
  });
  sharedWorker = handle;
  return handle;
}

/* Terminate the lazy Silero VAD worker when voice mode turns off or the composer unmounts. */
export function terminateVadWorker() {
  if (!sharedWorker) return;
  const current = sharedWorker;
  sharedWorker = null;
  settleWakeLoad(false);
  wakeLoadPromise = null;
  current.clearTimeout();
  current.onMessage = current.onFatal = null;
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

export type BargeSession = {
  /** Whether the user has already interrupted and we are actively capturing their speech. */
  isCapturing(): boolean;
  /** Manually finish an active capture (e.g. user pressed Stop) and deliver the WAV clip. */
  finishCapture(): void;
  /** Immediately abort monitoring or capture and release the microphone. */
  cancel(): void;
};

export type BargeOptions = {
  maxSeconds: number;
  /** Called the instant barge-in confirms: stop read-aloud and switch UI to Listening. */
  onInterrupt: () => void;
  /** Called periodically while capturing with elapsed seconds. */
  onTick?: (seconds: number) => void;
  /** Called with a local or live-streaming preview transcript while capturing. */
  onPreview?: (text: string, live?: boolean) => void;
  /** Called once the interrupted utterance finishes with the encoded 16 kHz mono WAV clip. */
  onClip: (blob: Blob, seconds: number) => void;
  /** Called directly when real-time streaming STT produces the final transcript without a WAV upload. */
  onTranscript?: (text: string) => void;
  /** Called if monitoring could not start or ended without a clip (never an error if cancelled). */
  onEnded: () => void;
};

/* Start monitoring the microphone during read-aloud. If sustained user speech is detected,
 * interrupts playback, records from the 640 ms pre-roll ring buffer until pauseSeconds() of
 * silence (or maxSeconds), and delivers a 16 kHz mono WAV clip. */
export function startBargeMonitor(options: BargeOptions): BargeSession {
  const sessionId = nextVadSessionId();
  let closed = false;
  let capturing = false;
  let finishing = false;
  let stream: MediaStream | null = null;
  let context: AudioContext | null = null;
  let sourceNode: MediaStreamAudioSourceNode | null = null;
  let silentGain: GainNode | null = null;
  let worklet: AudioWorkletNode | null = null;
  let tickTimer = 0;
  let streak = 0;
  let ducked = false;
  let captureStartedAt = 0;
  let lastSpeechAt = 0;
  let previewInFlight = false;
  let previewForPause = false;
  let previewPauseCheckedAt = 0;
  let previewRequestSpeechAt = 0;
  let lastPreviewAt = 0;
  let previewSeq = 0;
  let pendingPreviewId = 0;
  let activeWorker: WorkerHandle | null = null;
  let speechStream: SpeechStreamSession | null = null;
  let streamHasText = false;
  let streamPreRoll: Float32Array[] = [];
  let detachResume: (() => void) | null = null;

  const requestPreview = (forPause: boolean, now: number) => {
    if (closed || !capturing || finishing || previewInFlight || !activeWorker?.wakeReady) return;
    previewInFlight = true;
    previewForPause = forPause;
    previewRequestSpeechAt = lastSpeechAt;
    lastPreviewAt = now;
    if (forPause) previewPauseCheckedAt = lastSpeechAt;
    pendingPreviewId = ++previewSeq;
    activeWorker.worker.postMessage({type: 'capture-preview', sessionId, requestId: pendingPreviewId, forPause});
  };

  const releaseAudio = () => {
    if (tickTimer) { clearInterval(tickTimer); tickTimer = 0; }
    if (detachResume) { detachResume(); detachResume = null; }
    if (worklet) {
      try { worklet.port.postMessage({type: 'stop'}); worklet.port.onmessage = null; worklet.disconnect(); } catch { /* ignore */ }
      worklet = null;
    }
    if (sourceNode) {
      try { sourceNode.disconnect(); } catch { /* ignore */ }
      sourceNode = null;
    }
    if (silentGain) {
      try { silentGain.disconnect(); } catch { /* ignore */ }
      silentGain = null;
    }
    if (stream) {
      stream.getTracks().forEach(track => track.stop());
      stream = null;
    }
    if (context) {
      void context.close().catch(() => undefined);
      context = null;
    }
    if (ducked) { ducked = false; setReadingDucked(false, true); }
  };

  const finishCapture = () => {
    if (closed || !capturing || finishing) return;
    finishing = true;
    releaseAudio();
    const activeStream = speechStream;
    speechStream = null;
    if (activeStream && activeStream.isHealthy() && options.onTranscript) {
      void activeStream.commit().then(text => {
        if (closed) return;
        if (text && text.trim()) {
          closed = true;
          capturing = false;
          finishing = false;
          if (activeWorker) {
            activeWorker.onMessage = activeWorker.onFatal = null;
            activeWorker.worker.postMessage({type: 'capture-cancel'});
            activeWorker = null;
          }
          options.onTranscript?.(text.trim());
          return;
        }
        if (activeWorker) {
          activeWorker.worker.postMessage({type: 'capture-stop', maxSamples: options.maxSeconds * SAMPLE_RATE});
        } else {
          closed = true;
          options.onEnded();
        }
      });
      return;
    }
    activeStream?.close();
    if (activeWorker) {
      activeWorker.worker.postMessage({type: 'capture-stop', maxSamples: options.maxSeconds * SAMPLE_RATE});
    } else {
      closed = true;
      options.onEnded();
    }
  };

  const cancel = () => {
    if (closed) return;
    closed = true;
    capturing = false;
    finishing = false;
    speechStream?.close();
    speechStream = null;
    streamPreRoll = [];
    releaseAudio();
    if (activeWorker) {
      activeWorker.onMessage = activeWorker.onFatal = null;
      activeWorker.worker.postMessage({type: 'capture-cancel'});
      activeWorker = null;
    }
  };

  // Monitoring ends without a clip: release everything, then tell the caller. A session already cancelled stays
  // silent, and the call waits a microtask so it never runs before startBargeMonitor has returned the session.
  const endWithoutClip = () => {
    if (closed) return;
    cancel();
    queueMicrotask(() => options.onEnded());
  };

  const handleMessage = (msg: WorkerOut) => {
    if (closed) return;
    if (msg.type === 'wav') {
      if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
      closed = true;
      capturing = false;
      finishing = false;
      if (activeWorker) { activeWorker.onMessage = activeWorker.onFatal = null; activeWorker = null; }
      const blob = new Blob([msg.buffer], {type: 'audio/wav'});
      options.onClip(blob, Math.min(options.maxSeconds, Math.max(0.1, msg.seconds)));
      return;
    }
    if (msg.type === 'capture-preview-result') {
      if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
      if (msg.requestId !== undefined && msg.requestId !== pendingPreviewId) return;
      const wasPauseCheck = previewForPause;
      const speechAtRequest = previewRequestSpeechAt;
      previewInFlight = false;
      previewForPause = false;
      if (!capturing || finishing) return;
      const preview = (msg.text || '').trim();
      if (preview && !(streamHasText && speechStream?.isHealthy())) options.onPreview?.(preview);
      if (wasPauseCheck && !msg.resumed && lastSpeechAt === speechAtRequest
          && Date.now() - lastSpeechAt >= EARLY_PAUSE_MS && looksCompleteUtterance(preview)) {
        finishCapture();
      }
      return;
    }
    if (msg.type !== 'prob') return;
    if (msg.sessionId !== undefined && msg.sessionId !== sessionId) return;
    const now = Date.now();
    if (!capturing) {
      // Ignore playback-start acoustic transients during the startup grace window.
      const startedAt = readingStartedAt();
      if (startedAt > 0 && now - startedAt < GRACE_MS) return;
      const isSpeech = msg.neural ? msg.p >= DUCK_PROB : msg.rms >= FALLBACK_RMS;
      const isHold = msg.neural ? msg.p >= HOLD_PROB : msg.rms >= FALLBACK_RMS;
      const isDrop = msg.neural ? msg.p < DROP_PROB : msg.rms < FALLBACK_CAPTURE_RMS;
      const needed = msg.neural ? NEURAL_CONFIRM_FRAMES : FALLBACK_CONFIRM_FRAMES;
      if (isSpeech || (streak > 0 && isHold)) {
        streak++;
        if (!ducked) { ducked = true; setReadingDucked(true); }
        if (streak >= needed) {
          capturing = true;
          ducked = false;
          setReadingDucked(false, true);
          captureStartedAt = now;
          lastSpeechAt = now;
          activeWorker?.worker.postMessage({type: 'capture-start'});
          if (streamingDictationEnabled() && options.onTranscript) {
            const session = startSpeechStream({
              onText: preview => { if (!closed && capturing && !finishing) { streamHasText = true; options.onPreview?.(preview, true); } },
              onSegmentComplete: fullText => {
                if (!closed && capturing && !finishing) {
                  streamHasText = true;
                  if (Date.now() - lastSpeechAt >= EARLY_PAUSE_MS && looksCompleteUtterance(fullText)) finishCapture();
                }
              },
              onError: () => { streamHasText = false; },
            });
            if (session) {
              speechStream = session;
              for (const frame of streamPreRoll) session.sendAudio(frame);
            }
          }
          streamPreRoll = [];
          options.onInterrupt();
          tickTimer = window.setInterval(() => {
            if (closed || !capturing || finishing) return;
            const elapsed = Math.floor((Date.now() - captureStartedAt) / 1000);
            options.onTick?.(elapsed);
            if (Date.now() - captureStartedAt >= options.maxSeconds * 1000) finishCapture();
          }, 250);
        }
      } else if (isDrop && streak > 0) {
        streak = Math.max(0, streak - 1);
        if (streak === 0 && ducked) { ducked = false; setReadingDucked(false); }
      }
      return;
    }
    if (finishing) return;
    const stillSpeaking = msg.neural ? msg.p >= CAPTURE_SPEECH_PROB : msg.rms >= FALLBACK_CAPTURE_RMS;
    if (stillSpeaking) {
      lastSpeechAt = now;
      if (!(streamHasText && speechStream?.isHealthy()) && now - lastPreviewAt >= PREVIEW_INTERVAL_MS && now - captureStartedAt >= 400) {
        requestPreview(false, now);
      }
    } else if (speechStream && speechStream.isHealthy() && streamHasText) {
      if (now - lastSpeechAt >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
          && looksCompleteUtterance(speechStream.currentText())) {
        finishCapture();
      }
    } else if (now - lastSpeechAt >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
        && previewPauseCheckedAt !== lastSpeechAt) {
      requestPreview(true, now);
    }
    if (now - lastSpeechAt >= pauseSeconds() * 1000 || now - captureStartedAt >= options.maxSeconds * 1000) {
      finishCapture();
    }
  };

  void (async () => {
    const workerHandle = ensureVadWorker();
    if (!workerHandle) { endWithoutClip(); return; }
    if (closed) return;
    let mediaStream: MediaStream;
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true},
      });
    } catch {
      endWithoutClip();
      return;
    }
    if (closed) { mediaStream.getTracks().forEach(t => t.stop()); return; }
    stream = mediaStream;
    let audioCtx: AudioContext;
    let node: AudioWorkletNode;
    try {
      audioCtx = new AudioContext();
      context = audioCtx;
      detachResume = attachAudioResume(audioCtx);
      await audioCtx.audioWorklet.addModule(chatAsset(__VAD_WORKLET__));
      if (closed) { releaseAudio(); return; }
      node = new AudioWorkletNode(audioCtx, 'dezk-vad-capture', {numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1]});
      worklet = node;
      const source = audioCtx.createMediaStreamSource(mediaStream);
      sourceNode = source;
      source.connect(node);
      if (typeof node.connect === 'function' && typeof audioCtx.createGain === 'function' && audioCtx.destination) {
        const gain = audioCtx.createGain();
        if (gain.gain) gain.gain.value = 0;
        node.connect(gain);
        gain.connect(audioCtx.destination);
        silentGain = gain;
      }
    } catch {
      endWithoutClip();
      return;
    }
    const ready = await workerHandle.ready;
    if (closed) { releaseAudio(); return; }
    // The worker failed: the microphone closes instead of feeding frames to a worker that never answers.
    if (ready === null) { endWithoutClip(); return; }
    activeWorker = workerHandle;
    workerHandle.worker.postMessage({type: 'reset', sessionId});
    workerHandle.onMessage = handleMessage;
    workerHandle.onFatal = endWithoutClip;
    node.port.onmessage = (event: MessageEvent<Float32Array>) => {
      if (closed || finishing || !activeWorker) return;
      const frame = event.data;
      if (frame instanceof Float32Array && frame.length > 0) {
        if (capturing && speechStream && speechStream.isHealthy()) {
          speechStream.sendAudio(frame);
        } else if (!capturing && streamingDictationEnabled()) {
          streamPreRoll.push(frame.slice());
          if (streamPreRoll.length > 20) streamPreRoll.shift();
        }
        activeWorker.worker.postMessage({type: 'frame', samples: frame}, [frame.buffer]);
      }
    };
  })();

  return {
    isCapturing: () => capturing,
    finishCapture,
    cancel,
  };
}
