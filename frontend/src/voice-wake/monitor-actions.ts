import {wakePhrase} from '../read-aloud';
import {type WorkerHandle, vadDirUrl, vadFileHashes} from '../vad-worker-client';
import {stripWakeByMode} from '../wake-match';
import {resolveWakeEngine} from './monitor-stream';
import {
  SAMPLE_RATE,
  WAKE_CHECK_TIMEOUT_MS,
  type WakeDiagnostics,
  type WakeMonitorContext,
  type WakeMonitorState,
  type WakeOptions,
} from './types';

type ArmWakeLoad = (workerHandle: WorkerHandle, timeoutReason: string, resetProgress?: boolean) => void;

export function createInitialWakeState(sessionId: number): WakeMonitorState {
  return {
    sessionId,
    closed: false,
    wakeReady: false,
    capturing: false,
    finishing: false,
    singleBreath: false,
    stripMode: 'none',
    commandHeard: false,
    commandSpeechFrames: 0,
    wakeGreetingFired: false,
    tickTimer: 0,
    wakeInitTimer: 0,
    wakeCheckTimer: 0,
    activeWorker: null,
    diagNeural: null,
    diagEngine: 'asr',
    diagLastScore: 0,
    diagFrames: 0,
    diagMaxRms: 0,
    diagMaxProb: 0,
    diagChecks: 0,
    diagLastHeard: '',
    diagLastError: '',
    owwReady: false,
    heyDezkReady: false,
    asrReady: false,
    asrFallbackRequested: false,
    configuredPhrase: '',
    configuredEngine: null,
    configuredTemplateCount: -1,
    speechFrames: 0,
    speechStartedAt: 0,
    lastSpeechAt: 0,
    lastContinuousCheckAt: 0,
    checking: false,
    checkWasPause: false,
    checkedPhrase: '',
    postCheckSpeech: [],
    sentFrameSeq: 0,
    standbyFrames: [],
    nextRequestId: 0,
    pendingRequestId: 0,
    captureStartedAt: 0,
    captureLastSpeechAt: 0,
    previewInFlight: false,
    previewForPause: false,
    previewPauseCheckedAt: 0,
    previewRequestSpeechAt: 0,
    lastPreviewAt: 0,
    previewSeq: 0,
    pendingPreviewId: 0,
    speechStream: null,
    streamHasText: false,
  };
}

export function buildWakeDiagnostics(
  state: WakeMonitorState,
  audioState: string,
  micSettings: WakeDiagnostics['micSettings'] = null,
): WakeDiagnostics {
  return {
    audioState,
    micSettings,
    ready: state.wakeReady,
    neural: state.diagNeural,
    engine: state.diagEngine,
    lastScore: state.diagLastScore,
    frames: state.diagFrames,
    maxRms: state.diagMaxRms,
    maxProb: state.diagMaxProb,
    checks: state.diagChecks,
    lastHeard: state.diagLastHeard,
    lastError: state.diagLastError,
  };
}

export function clearWakeTimers(state: WakeMonitorState): void {
  if (state.tickTimer) { clearInterval(state.tickTimer); state.tickTimer = 0; }
  if (state.wakeInitTimer) { clearTimeout(state.wakeInitTimer); state.wakeInitTimer = 0; }
  if (state.wakeCheckTimer) { clearTimeout(state.wakeCheckTimer); state.wakeCheckTimer = 0; }
}

function stopOrEndCapture(state: WakeMonitorState, options: WakeOptions): void {
  if (state.activeWorker) {
    state.activeWorker.worker.postMessage({type: 'capture-stop', maxSamples: options.maxSeconds * SAMPLE_RATE});
  } else {
    state.closed = true;
    options.onEnded();
  }
}

function syncWakeConfigFor(
  state: WakeMonitorState,
  endWithReason: (reason?: string, terminate?: boolean) => void,
  armWakeLoad: ArmWakeLoad,
  force = false,
): boolean {
  if (state.closed || !state.wakeReady || !state.activeWorker) return false;
  const resolved = resolveWakeEngine(wakePhrase(), {
    heyDezkReady: state.heyDezkReady,
    owwReady: state.owwReady,
    asrReady: state.asrReady,
  });
  if (!resolved.ok) {
    if (!state.asrReady && !state.asrFallbackRequested && state.activeWorker && !state.closed) {
      state.asrFallbackRequested = true;
      state.wakeReady = false;
      armWakeLoad(state.activeWorker, 'Wake-word standby timed out loading local speech recognition.', true);
      state.activeWorker.worker.postMessage({
        type: 'wake-init', sessionId: state.sessionId, baseUrl: vadDirUrl(), fileHashes: vadFileHashes(), activate: true,
        needOww: false, needHeyDezk: false, needAsr: true,
      });
      return false;
    }
    endWithReason(resolved.reason, false);
    return false;
  }
  const count = resolved.templates ? resolved.templates.length : 0;
  if (!force && resolved.engine === state.configuredEngine
      && resolved.phrase === state.configuredPhrase && count === state.configuredTemplateCount) {
    return true;
  }
  state.configuredEngine = resolved.engine;
  state.configuredPhrase = resolved.phrase;
  state.configuredTemplateCount = count;
  state.diagEngine = resolved.engine;
  state.activeWorker.worker.postMessage({
    type: 'wake-config',
    mode: resolved.engine,
    ...(resolved.templates ? {templates: resolved.templates} : {}),
  });
  return true;
}

function resetStandbyFor(state: WakeMonitorState): void {
  state.speechFrames = 0;
  state.speechStartedAt = 0;
  state.lastSpeechAt = 0;
  state.lastContinuousCheckAt = 0;
  state.checking = false;
  state.pendingRequestId = 0;
  state.postCheckSpeech = [];
  state.standbyFrames = [];
  state.activeWorker?.worker.postMessage({type: 'wake-clear'});
}

function returnToStandbyFor(state: WakeMonitorState): void {
  if (state.tickTimer) { clearInterval(state.tickTimer); state.tickTimer = 0; }
  state.capturing = false;
  state.finishing = false;
  state.singleBreath = false;
  state.stripMode = 'none';
  state.commandHeard = false;
  state.commandSpeechFrames = 0;
  state.wakeGreetingFired = false;
  state.previewInFlight = false;
  state.previewForPause = false;
  state.previewPauseCheckedAt = 0;
  state.lastPreviewAt = 0;
  state.pendingPreviewId = 0;
  state.speechStream?.close();
  state.speechStream = null;
  state.streamHasText = false;
  state.activeWorker?.worker.postMessage({type: 'capture-cancel'});
  state.activeWorker?.worker.postMessage({type: 'wake-mode', active: true});
  resetStandbyFor(state);
}

function finishCaptureFor(
  state: WakeMonitorState,
  options: WakeOptions,
  releaseAudio: () => void,
): void {
  if (state.closed || !state.capturing || state.finishing) return;
  if (!state.commandHeard && !state.singleBreath) {
    returnToStandbyFor(state);
    options.onCommandTimeout?.();
    return;
  }
  state.finishing = true;
  releaseAudio();
  const activeStream = state.speechStream;
  state.speechStream = null;
  const stripMode = state.stripMode;
  if (activeStream && activeStream.isHealthy() && options.onTranscript) {
    void activeStream.commit().then(text => {
      if (state.closed) return;
      const trimmed = text ? text.trim() : '';
      const usable = stripWakeByMode(trimmed, stripMode, wakePhrase());
      if (usable) {
        state.closed = true;
        state.capturing = false;
        state.finishing = false;
        if (state.activeWorker) {
          state.activeWorker.onMessage = state.activeWorker.onProgress = state.activeWorker.onFatal = null;
          state.activeWorker.worker.postMessage({type: 'capture-cancel'});
          state.activeWorker = null;
        }
        options.onTranscript?.(trimmed, stripMode);
        return;
      }
      stopOrEndCapture(state, options);
    });
    return;
  }
  activeStream?.close();
  stopOrEndCapture(state, options);
}

function requestCapturePreviewFor(state: WakeMonitorState, forPause: boolean, now: number): void {
  if (state.closed || !state.wakeReady || !state.asrReady || !state.capturing || state.finishing
      || state.previewInFlight || !state.activeWorker) return;
  state.previewInFlight = true;
  state.previewForPause = forPause;
  state.previewRequestSpeechAt = state.captureLastSpeechAt;
  state.lastPreviewAt = now;
  if (forPause) state.previewPauseCheckedAt = state.captureLastSpeechAt;
  state.pendingPreviewId = ++state.previewSeq;
  state.activeWorker.worker.postMessage({
    type: 'capture-preview', sessionId: state.sessionId, requestId: state.pendingPreviewId, forPause,
  });
}

function requestWakeCheckFor(state: WakeMonitorState, wasPause: boolean): void {
  if (state.closed || !state.wakeReady || !state.asrReady || state.diagEngine !== 'asr'
      || state.capturing || state.checking || !state.activeWorker) return;
  state.checking = true;
  state.checkWasPause = wasPause;
  state.checkedPhrase = wakePhrase();
  state.postCheckSpeech = [];
  state.pendingRequestId = ++state.nextRequestId;
  state.diagChecks++;
  if (state.wakeCheckTimer) clearTimeout(state.wakeCheckTimer);
  const reqId = state.pendingRequestId;
  state.wakeCheckTimer = window.setTimeout(() => {
    if (state.closed || !state.checking || state.pendingRequestId !== reqId) return;
    state.wakeCheckTimer = 0;
    state.checking = false;
    state.pendingRequestId = 0;
    state.diagLastError = 'wake check timed out';
    if (state.checkWasPause) resetStandbyFor(state);
  }, WAKE_CHECK_TIMEOUT_MS);
  state.activeWorker.worker.postMessage({
    type: 'wake-check', sessionId: state.sessionId, requestId: state.pendingRequestId, phrase: state.checkedPhrase,
  });
}

export function createWakeMonitorContext(
  state: WakeMonitorState,
  options: WakeOptions,
  releaseAudio: () => void,
  endWithReason: (reason?: string, terminate?: boolean) => void,
  armWakeLoad: ArmWakeLoad,
): WakeMonitorContext {
  return {
    state,
    options,
    armWakeLoad,
    syncWakeConfig: (force = false) => syncWakeConfigFor(state, endWithReason, armWakeLoad, force),
    requestWakeCheck: wasPause => requestWakeCheckFor(state, wasPause),
    requestCapturePreview: (forPause, now) => requestCapturePreviewFor(state, forPause, now),
    resetStandby: () => resetStandbyFor(state),
    returnToStandby: () => returnToStandbyFor(state),
    finishCapture: () => finishCaptureFor(state, options, releaseAudio),
    endWithReason,
  };
}
