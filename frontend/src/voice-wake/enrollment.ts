import {type WorkerHandle, type WorkerOut, ensureVadWorker, nextVadSessionId, vadDirUrl, vadFileHashes} from '../vad-worker-client';
import {normalizeWakePhrase} from '../wake-match';
import {REQUIRED_ENROLL_SAMPLES, TEMPLATE_LENGTH, saveWakeTemplates} from '../wake-templates';
import {createWakeAudioPipeline} from './audio-capture';
import {
  ENROLL_MAX_BURST_MS,
  ENROLL_MIN_SPEECH_FRAMES,
  ENROLL_PAUSE_MS,
  ENROLL_TIMEOUT_MS,
  FALLBACK_RMS,
  SPEECH_PROB,
  WAKE_INIT_TIMEOUT_MS,
  type WakeEnrollOptions,
  type WakeEnrollSession,
} from './types';

type EnrollState = {
  readonly phrase: string;
  readonly sessionId: number;
  closed: boolean;
  ready: boolean;
  extracting: boolean;
  speechFrames: number;
  speechStartedAt: number;
  lastSpeechAt: number;
  nextReqId: number;
  pendingReqId: number;
  activeWorker: WorkerHandle | null;
  initTimer: number;
  idleTimer: number;
  templates: Float32Array[];
};

type EnrollActions = {
  cleanup: () => void;
  failWith: (reason?: string) => void;
  armIdleTimeout: () => void;
};

function requestEnrollmentExtract(state: EnrollState): void {
  if (state.closed || !state.ready || state.extracting || !state.activeWorker) return;
  state.extracting = true;
  state.speechFrames = 0;
  state.speechStartedAt = 0;
  state.lastSpeechAt = 0;
  state.pendingReqId = ++state.nextReqId;
  state.activeWorker.worker.postMessage({
    type: 'wake-enroll-extract', sessionId: state.sessionId, requestId: state.pendingReqId,
  });
}

function handleEnrollResult(
  state: EnrollState,
  options: WakeEnrollOptions,
  actions: EnrollActions,
  msg: Extract<WorkerOut, {type: 'wake-enroll-result'}>,
): void {
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
  if (!state.extracting || (msg.requestId !== undefined && msg.requestId !== state.pendingReqId)) return;
  state.extracting = false;
  state.pendingReqId = 0;
  actions.armIdleTimeout();
  if (!msg.ok || !Array.isArray(msg.template) || msg.template.length !== TEMPLATE_LENGTH) {
    options.onRetry?.(msg.reason || 'Could not hear that sample clearly. Say the phrase again.');
    return;
  }
  state.templates.push(Float32Array.from(msg.template));
  options.onSample?.(state.templates.length, REQUIRED_ENROLL_SAMPLES);
  if (state.templates.length >= REQUIRED_ENROLL_SAMPLES) {
    const saved = saveWakeTemplates(state.phrase, state.templates);
    actions.cleanup();
    if (saved) queueMicrotask(() => options.onDone(state.phrase, state.templates.length));
    else queueMicrotask(() => options.onEnded('Could not save wake-phrase samples in this browser.'));
  }
}

function handleEnrollProb(state: EnrollState, msg: Extract<WorkerOut, {type: 'prob'}>): void {
  if (!state.ready || state.extracting) return;
  if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
  const now = Date.now();
  const isSpeech = msg.neural ? msg.p >= SPEECH_PROB : msg.rms >= FALLBACK_RMS;
  if (isSpeech) {
    if (state.speechFrames === 0) state.speechStartedAt = now;
    state.speechFrames++;
    state.lastSpeechAt = now;
    if (now - state.speechStartedAt >= ENROLL_MAX_BURST_MS) requestEnrollmentExtract(state);
  } else if (state.speechFrames > 0 && now - state.lastSpeechAt >= ENROLL_PAUSE_MS) {
    if (state.speechFrames >= ENROLL_MIN_SPEECH_FRAMES) {
      requestEnrollmentExtract(state);
    } else {
      state.speechFrames = 0;
      state.speechStartedAt = 0;
      state.lastSpeechAt = 0;
      state.activeWorker?.worker.postMessage({type: 'wake-clear'});
    }
  }
}

function handleEnrollMessage(
  state: EnrollState,
  options: WakeEnrollOptions,
  actions: EnrollActions,
  msg: WorkerOut,
): void {
  if (state.closed) return;
  if (msg.type === 'wake-ready') {
    if (msg.sessionId !== undefined && msg.sessionId !== state.sessionId) return;
    if (state.initTimer) { clearTimeout(state.initTimer); state.initTimer = 0; }
    if (!msg.ok || !msg.owwReady) {
      actions.failWith('Local speech-embedding model could not load for phrase training.');
      return;
    }
    state.ready = true;
    state.activeWorker?.worker.postMessage({type: 'wake-config', mode: 'asr'});
    state.activeWorker?.worker.postMessage({type: 'wake-mode', active: true});
    actions.armIdleTimeout();
    options.onReady?.();
    return;
  }
  if (msg.type === 'wake-enroll-result') { handleEnrollResult(state, options, actions, msg); return; }
  if (msg.type === 'prob') handleEnrollProb(state, msg);
}

/* Guided 3-sample local enrollment for any custom wake phrase using openWakeWord's speech-embedding
 * ONNX model. Audio and extracted embeddings never leave the browser. */
export function startWakeEnrollment(rawPhrase: string, options: WakeEnrollOptions): WakeEnrollSession {
  const state: EnrollState = {
    phrase: normalizeWakePhrase(rawPhrase),
    sessionId: nextVadSessionId(),
    closed: false,
    ready: false,
    extracting: false,
    speechFrames: 0,
    speechStartedAt: 0,
    lastSpeechAt: 0,
    nextReqId: 0,
    pendingReqId: 0,
    activeWorker: null,
    initTimer: 0,
    idleTimer: 0,
    templates: [],
  };
  const audio = createWakeAudioPipeline();

  const clearTimers = () => {
    if (state.initTimer) { clearTimeout(state.initTimer); state.initTimer = 0; }
    if (state.idleTimer) { clearTimeout(state.idleTimer); state.idleTimer = 0; }
  };

  const cleanup = () => {
    if (state.closed) return;
    state.closed = true;
    clearTimers();
    audio.release();
    if (state.activeWorker) {
      state.activeWorker.onMessage = state.activeWorker.onFatal = null;
      state.activeWorker.worker.postMessage({type: 'wake-mode', active: false});
      state.activeWorker.worker.postMessage({type: 'wake-clear'});
      state.activeWorker = null;
    }
  };

  const failWith = (reason?: string) => {
    if (state.closed) return;
    cleanup();
    queueMicrotask(() => options.onEnded(reason));
  };

  const armIdleTimeout = () => {
    if (state.idleTimer) clearTimeout(state.idleTimer);
    state.idleTimer = window.setTimeout(() => {
      failWith('Wake-phrase training timed out. Try again when ready.');
    }, ENROLL_TIMEOUT_MS);
  };

  const actions: EnrollActions = {cleanup, failWith, armIdleTimeout};

  void (async () => {
    if (!state.phrase) { failWith('Choose a wake phrase before training.'); return; }
    const workerHandle = ensureVadWorker();
    if (!workerHandle) { failWith('This browser cannot run local wake-phrase training.'); return; }
    if (state.closed) return;
    const opened = await audio.open({
      isClosed: () => state.closed,
      onTrackEnded: () => failWith('Training stopped: microphone access ended.'),
    });
    if (opened === 'closed') return;
    if (opened === 'mic-denied') { failWith('The microphone is blocked. Allow it in your browser settings.'); return; }
    if (opened === 'audio-failed') { failWith('Could not start microphone capture for wake-phrase training.'); return; }
    const workerReady = await workerHandle.ready;
    if (state.closed) { clearTimers(); audio.release(); return; }
    if (workerReady === null) { failWith('Could not start local speech worker.'); return; }
    state.activeWorker = workerHandle;
    workerHandle.worker.postMessage({type: 'reset', sessionId: state.sessionId});
    workerHandle.onMessage = msg => handleEnrollMessage(state, options, actions, msg);
    workerHandle.onFatal = () => failWith('Local speech worker stopped unexpectedly.');
    state.initTimer = window.setTimeout(() => {
      if (!state.closed && !state.ready) failWith('Timed out loading local speech-embedding model.');
    }, WAKE_INIT_TIMEOUT_MS);
    workerHandle.worker.postMessage({
      type: 'wake-init', sessionId: state.sessionId, baseUrl: vadDirUrl(), fileHashes: vadFileHashes(), activate: true,
      needOww: true, needHeyDezk: false, needAsr: false,
    });
    audio.setFrameHandler(frame => {
      if (state.closed || !state.activeWorker) return;
      state.activeWorker.worker.postMessage({type: 'frame', samples: frame}, [frame.buffer]);
    });
  })();

  return {cancel: cleanup};
}
